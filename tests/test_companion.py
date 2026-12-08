"""Stage 5 companion: history-aware DJ prompts ([RECENT], skips) and the per-session token budget."""

from __future__ import annotations

import json
import time
import unittest
from unittest import mock

from helpers import IsolatedCase, yt, yurl
from test_robustness import FakeJob, write_tool

from ytmterm import jobs, paths

A, B, C = yurl("aaaaaaaaaaa"), yurl("bbbbbbbbbbb"), yurl("ccccccccccc")


class AgyJob(FakeJob):
    def read_err(self) -> str:
        return ""

    def discard_err(self) -> None:
        pass


def ok_reply(tokens: int) -> str:
    return json.dumps({"status": "SUCCESS", "usage": {"total_tokens": tokens}, "response": "hello",
                       "conversation_id": "", "duration_seconds": 1.0})


class RecentBlockTest(IsolatedCase):
    def setUp(self) -> None:
        super().setUp()
        self.app = self.make_app({"auto_continue": "off"})
        now = int(time.time())
        self.app.plays = [{"ts": now - 300, "url": A, "title": "Song A"},
                          {"ts": now - 200, "url": B, "title": "Song B"},
                          {"ts": now - 100, "url": A, "title": "Song A"},
                          {"ts": now - 50, "url": C, "title": "Album C: Track 2", "ch": 1, "t": 200}]

    def test_newest_first_distinct_and_limited(self) -> None:
        block = self.app._recent_block()
        self.assertTrue(block.startswith("\n[RECENT]"))
        self.assertEqual([ln[2:] for ln in block.splitlines()[2:]], ["Album C: Track 2", "Song A", "Song B"])
        self.app.cfg["dj_recent"] = 2
        self.assertEqual(len(self.app._recent_block().splitlines()), 4)

    def test_off_or_empty(self) -> None:
        self.app.cfg["dj_recent"] = 0
        self.assertEqual(self.app._recent_block(), "")
        self.app.cfg["dj_recent"] = 10
        self.app.plays = []
        self.assertEqual(self.app._recent_block(), "")

    def test_skipped_marked(self) -> None:
        self.app.skipped.add((C, 1))
        self.assertIn("- Album C: Track 2 (skipped)", self.app._recent_block())
        self.assertIn("- Song B\n", self.app._recent_block() + "\n")

    def test_prompts_include_recent(self) -> None:
        prompts: dict[str, str] = {}
        with mock.patch.object(self.app, "run_agy", side_effect=lambda kind, prompt, *a, **k: prompts.setdefault(kind, prompt)):
            self.app.ask("something mellow")
            self.app._request_shortlist_dj({})
            self.app._start_radio_dj(query="rainy day", target_count=12)
        self.assertIn("[RECENT]", prompts["chat"])
        self.assertLess(prompts["chat"].index("[RECENT]"), prompts["chat"].index("[USER]"))
        self.assertIn("[RECENT]", prompts["shortlist"])
        self.assertIn("or in [RECENT]", prompts["shortlist"])

    def test_dj_radio_prompt_includes_recent(self) -> None:
        with mock.patch.object(self.app, "run_agy") as ra:
            self.app._start_radio_dj(query="rainy day", target_count=12)
        prompt = ra.call_args[0][1]
        self.assertIn("[RECENT]", prompt)
        self.assertIn("12 tracks", prompt)


class SkipTrackingTest(IsolatedCase):
    def setUp(self) -> None:
        super().setUp()
        self.srv = self.start_server([{"filename": A, "title": "Song A", "duration": 200.0},
                                      {"filename": B, "title": "Song B", "duration": 200.0},
                                      {"filename": C, "title": "Song C", "duration": 200.0}])
        self.app = self.make_app({"auto_continue": "off"})
        self.app.mpv.connect()
        self.app.announce()

    def test_quick_next_marks_skip(self) -> None:
        self.app.dispatch("n")
        self.assertIn((A, None), self.app.skipped)

    def test_session_mode_card_on_announce_is_automatic(self) -> None:
        self.app.cfg["session"] = True
        self.srv._set_pos(1)
        with mock.patch.object(self.app, "request_card") as rc:
            self.app.announce()
        self.assertTrue(rc.call_args.kwargs.get("auto"))

    def test_next_after_30s_is_not_a_skip_and_prev_never_is(self) -> None:
        self.app.plays[-1]["ts"] -= 31
        self.app.dispatch("n")
        self.app.announce()
        self.app.dispatch("b")
        self.assertEqual(self.app.skipped, set())


class TokenBudgetTest(IsolatedCase):
    def setUp(self) -> None:
        super().setUp()
        write_tool(self.bin / "agy", "")
        self.app = self.make_app({"auto_continue": "off", "token_budget": 1000})
        FakeJob.made.clear()
        self.patch = mock.patch.object(jobs, "Job", AgyJob)
        self.patch.start()

    def tearDown(self) -> None:
        self.patch.stop()
        super().tearDown()

    def call(self, tokens: int, auto: bool = False) -> int:
        n = len(FakeJob.made)
        self.app.run_agy("chat", "[USER]\nhi", lambda _t: None, "dj", auto=auto)
        if len(FakeJob.made) > n:
            FakeJob.made[-1].on_done(0, ok_reply(tokens))
        return len(FakeJob.made) - n

    def test_warns_once_at_80_and_100(self) -> None:
        self.call(500)
        self.assertNotIn("budget", self.output())
        self.call(350)
        self.call(10)
        self.assertEqual(self.output().count("80% of token budget"), 0)
        self.assertEqual(self.output().count("85% of token budget"), 1)
        self.call(200)
        self.assertEqual(self.output().count("token budget reached"), 1)
        self.call(10)  # explicit call over budget: warns and still runs
        self.assertEqual(self.output().count("token budget reached"), 1)
        self.assertIn("over token budget", self.output())
        self.assertEqual(self.app.tok_total, 1070)

    def test_automatic_calls_paused_over_budget(self) -> None:
        self.call(1000)
        self.assertEqual(self.call(5, auto=True), 0)
        self.assertIn("skipped automatic chat", self.output())
        self.assertEqual(self.call(5), 1)

    def test_dj_up_next_is_automatic(self) -> None:
        with mock.patch.object(self.app, "run_agy") as ra:
            self.app._request_shortlist_dj({})
        self.assertTrue(ra.call_args.kwargs.get("auto"))

    def test_session_card_on_track_change_is_automatic(self) -> None:
        self.call(1000)
        with mock.patch.object(self.app, "run_agy") as ra:
            self.app.request_card({"path": A, "media-title": "Song A"}, auto=True)
        self.assertTrue(ra.call_args.kwargs.get("auto"))

    def test_tokens_command(self) -> None:
        self.call(300)
        self.out.clear()
        self.app.dispatch("tokens")
        self.assertIn("1 DJ calls · 300 tokens this session · budget 1,000 (30%)", self.output())
        self.app.dispatch("tokens budget 50k")
        self.assertEqual(self.app.cfg["token_budget"], 50000)
        self.app.dispatch("tokens budget off")
        self.assertEqual(self.app.cfg["token_budget"], 0)
        self.out.clear()
        self.app.dispatch("tokens")
        self.assertNotIn("budget", self.output())
        self.app.dispatch("tokens budget lots")
        self.assertIn("usage: tokens", self.output())

    def test_lowering_budget_warns_immediately(self) -> None:
        self.call(300)
        self.app.dispatch("tokens budget 200")
        self.assertIn("token budget reached", self.output())
        self.assertEqual(self.call(5, auto=True), 0)

    def test_no_budget_never_blocks(self) -> None:
        self.app.cfg["token_budget"] = 0
        self.call(10 ** 6)
        self.assertEqual(self.call(5, auto=True), 1)
        self.assertNotIn("budget", self.output())


class CompanionConfigTest(IsolatedCase):
    def test_validation(self) -> None:
        paths.CONFIG_PATH.write_text(json.dumps({"dj_recent": 60, "token_budget": -5}))
        cfg, warns = yt.load_config(paths.CONFIG_PATH)
        self.assertEqual((cfg["dj_recent"], cfg["token_budget"]), (10, 0))
        self.assertEqual(len(warns), 2)


if __name__ == "__main__":
    unittest.main()
