"""Stage 1 robustness: atomic writes, config validation, error classes, non-blocking IPC/status, per-run stderr."""

from __future__ import annotations

import json
import os
import sys
import time
import unittest
from pathlib import Path
from typing import Any, Callable
from unittest import mock

from helpers import IsolatedCase, yt, yurl


def write_tool(path: Path, body: str) -> str:
    """Create an executable Python 'binary' used in place of yt-dlp / agy / ytm-ctl."""
    path.write_text(f"#!{sys.executable}\nimport sys, time\n{body}\n")
    path.chmod(0o755)
    return str(path)


class FakeJob:
    """Stands in for Job: records argv/on_done so tests can feed canned (rc, output)."""

    made: list["FakeJob"] = []

    def __init__(self, kind: str, argv: list[str], on_done: Callable[[int, str], None], **_: Any) -> None:
        self.kind, self.argv, self.on_done = kind, argv, on_done
        FakeJob.made.append(self)

    def kill(self) -> None:
        pass


# ───────────────────────────── atomic writes ────────────────────────────────

class AtomicWriteTest(IsolatedCase):
    def test_writes_content_and_leaves_no_temp_files(self) -> None:
        target = self.tmp / "sub" / "f.json"
        yt.atomic_write_text(target, '{"a": 1}')
        self.assertEqual(target.read_text(), '{"a": 1}')
        self.assertEqual([p.name for p in target.parent.iterdir()], ["f.json"])

    def test_failed_replace_keeps_old_file_and_cleans_temp(self) -> None:
        target = self.tmp / "f.json"
        target.write_text("old")
        with mock.patch.object(yt.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                yt.atomic_write_text(target, "new")
        self.assertEqual(target.read_text(), "old")
        self.assertEqual([p.name for p in self.tmp.iterdir() if p.name.startswith(".f.json")], [])

    def test_url_cache_and_active_queue_survive_failed_save(self) -> None:
        srv = self.start_server([{"filename": yurl("aaaaaaaaaaa")}])
        app = self.make_app()
        app.mpv.connect()
        app.url_meta["aaaaaaaaaaa"] = {"title": "A"}
        app._save_url_cache()
        app._save_active_queue()
        before = (yt.URL_CACHE_PATH.read_text(), yt.ACTIVE_QUEUE_PATH.read_text())
        app.url_meta["aaaaaaaaaaa"] = {"title": "B"}
        srv.add_item(yurl("bbbbbbbbbbb"))
        with mock.patch.object(yt.os, "replace", side_effect=OSError("disk full")):
            app._save_url_cache()  # must swallow the error
            app._save_active_queue()
        self.assertEqual((yt.URL_CACHE_PATH.read_text(), yt.ACTIVE_QUEUE_PATH.read_text()), before)

    def test_notes_round_trip_and_corrupt_notes(self) -> None:
        yt.notes_write("yt_x", "  liner notes  ", "Album")
        self.assertEqual(yt.notes_read("yt_x"), "liner notes")
        (yt.NOTES_DIR / "yt_bad.json").write_text('{"notes": "trunc')
        self.assertIsNone(yt.notes_read("yt_bad"))


class CorruptStateFilesTest(IsolatedCase):
    """Truncated/partial files (e.g. from a crash before atomic writes) must not break startup."""

    def test_truncated_url_cache_is_ignored(self) -> None:
        yt.URL_CACHE_PATH.write_text('{"aaaaaaaaaaa": {"meta": {"title": "A"')
        app = self.make_app()
        app._load_url_cache()
        self.assertEqual(app.url_meta, {})

    def test_truncated_active_queue_is_ignored(self) -> None:
        srv = self.start_server([{"filename": yurl("aaaaaaaaaaa")}])
        yt.ACTIVE_QUEUE_PATH.write_text('{"sig": [[1, "aaa')
        app = self.make_app()
        app.mpv.connect()
        app._restore_active_queue()
        self.assertFalse(app.shuffled)
        self.assertIsNone(app.queue_order)
        self.assertEqual(srv.cmds("loadfile"), [])

    def test_truncated_playlist_is_skipped(self) -> None:
        yt.PLAYLISTS_DIR.mkdir()
        (yt.PLAYLISTS_DIR / "bad.json").write_text('{"name": "bad", "sources": [')
        (yt.PLAYLISTS_DIR / "good.json").write_text(json.dumps({"name": "good", "sources": []}))
        app = self.make_app()
        self.assertEqual([p.get("name") for p in app._read_playlists()], ["good"])


# ───────────────────────────── config validation ────────────────────────────

class ConfigValidationTest(IsolatedCase):
    def load(self, text: str) -> tuple[dict[str, Any], list[str]]:
        yt.CONFIG_PATH.write_text(text)
        return yt.load_config(yt.CONFIG_PATH)

    def test_missing_config_is_silent(self) -> None:
        cfg, warns = yt.load_config(self.tmp / "nope.json")
        self.assertEqual((cfg, warns), (yt.DEFAULTS, []))

    def test_invalid_json_reports_line_and_uses_defaults(self) -> None:
        cfg, warns = self.load('{\n  "model": "x",\n}')
        self.assertEqual(cfg, yt.DEFAULTS)
        self.assertEqual(len(warns), 1)
        self.assertIn("invalid JSON", warns[0])
        self.assertRegex(warns[0], r"\(line \d+, col \d+\)")

    def test_non_object_config(self) -> None:
        cfg, warns = self.load('["model"]')
        self.assertEqual(cfg, yt.DEFAULTS)
        self.assertIn("must contain a JSON object", warns[0])

    def test_unknown_key_suggests_close_match(self) -> None:
        cfg, warns = self.load('{"modle": "x", "zzz": 1}')
        self.assertNotIn("modle", cfg)
        self.assertEqual(warns, ["config: unknown key 'modle' (did you mean 'model'?) — ignored",
                                 "config: unknown key 'zzz' — ignored"])

    def test_wrong_types_keep_defaults(self) -> None:
        cfg, warns = self.load(json.dumps({"web": "yes", "history_turns": True, "debounce": -1,
                                           "radio": "spotify", "ipc_timeout": 0, "model": "ok-model"}))
        for key in ("web", "history_turns", "debounce", "radio", "ipc_timeout"):
            self.assertEqual(cfg[key], yt.DEFAULTS[key], key)
        self.assertEqual(cfg["model"], "ok-model")
        self.assertEqual(len(warns), 5)
        self.assertIn("config: 'web' should be true or false, got \"yes\" — using default true", warns)

    def test_valid_enum_values_accepted(self) -> None:
        cfg, warns = self.load(json.dumps({"auto_continue": False, "radio": "DJ", "debounce": 0}))
        self.assertEqual(warns, [])
        self.assertIs(cfg["auto_continue"], False)
        self.assertEqual(cfg["radio"], "DJ")

    def test_every_default_passes_its_own_schema(self) -> None:
        self.assertEqual(set(yt.CONFIG_SCHEMA), set(yt.DEFAULTS))
        for key, val in yt.DEFAULTS.items():
            self.assertTrue(yt.CONFIG_SCHEMA[key][1](val), key)

    def test_app_exposes_warnings_and_ipc_timeout(self) -> None:
        app = self.make_app({"ipc_timeout": 0.25, "bogus": 1})
        self.assertEqual(app.mpv.timeout, 0.25)
        self.assertEqual(len(app.cfg_warnings), 1)


# ───────────────────────────── error classification ─────────────────────────

class RunToolTest(IsolatedCase):
    def test_missing_binary(self) -> None:
        out, err = yt.run_tool([str(self.tmp / "no-such-bin"), "x"], 5)
        self.assertEqual(out, "")
        self.assertIn("no-such-bin not found", err)

    def test_not_executable(self) -> None:
        p = self.tmp / "plain"
        p.write_text("x")
        self.assertIn("not executable", yt.run_tool([str(p)], 5)[1])

    def test_timeout(self) -> None:
        tool = write_tool(self.tmp / "slow", "time.sleep(5)")
        t0 = time.monotonic()
        out, err = yt.run_tool([tool], 0.3)
        self.assertLess(time.monotonic() - t0, 3)
        self.assertEqual(err, "slow timed out after 0.3s")

    def test_nonzero_exit_reports_last_stderr_line(self) -> None:
        tool = write_tool(self.tmp / "fail", "sys.stderr.write('warn\\nERROR: Video unavailable\\n'); sys.exit(1)")
        self.assertEqual(yt.run_tool([tool], 5), ("", "fail exited 1: ERROR: Video unavailable"))

    def test_nonzero_exit_with_output_is_success(self) -> None:
        tool = write_tool(self.tmp / "partial", "print('row'); sys.exit(1)")
        self.assertEqual(yt.run_tool([tool], 5), ("row\n", None))


class SearchOutcomeTest(unittest.TestCase):
    def test_classes(self) -> None:
        ok = json.dumps([{"url": yurl("aaaaaaaaaaa"), "title": "A"}, {"title": "no url"}, "junk"])
        self.assertEqual(yt.search_outcome(0, ok), ([{"url": yurl("aaaaaaaaaaa"), "title": "A"}], None))
        self.assertEqual(yt.search_outcome(0, "[]"), ([], None))
        self.assertEqual(yt.search_outcome(0, ""), ([], None))
        self.assertEqual(yt.search_outcome(2, "Traceback\nRuntimeError: yt-dlp missing\n"),
                         ([], "RuntimeError: yt-dlp missing"))
        self.assertEqual(yt.search_outcome(3, ""), ([], "search exited 3"))
        self.assertEqual(yt.search_outcome(0, "garbage"), ([], "unexpected search output: garbage"))
        self.assertEqual(yt.search_outcome(0, '{"error": "x"}'), ([], "unexpected search output (not a result list)"))


class SearchCallbackTest(IsolatedCase):
    """User-facing messages distinguish tool failures from genuinely empty results."""

    def setUp(self) -> None:
        super().setUp()
        FakeJob.made = []
        patcher = mock.patch.object(yt, "Job", FakeJob)
        patcher.start()
        self.addCleanup(patcher.stop)
        ctl = self.tmp / "ytm-ctl"
        ctl.write_text("")
        self.app = self.make_app({"ytm_ctl": str(ctl)})

    def finish(self, rc: int, out: str) -> None:
        FakeJob.made[-1].on_done(rc, out)

    def test_search_error_vs_no_results(self) -> None:
        self.app.search("foo")
        self.finish(1, "boom: network unreachable")
        self.assertIn("search failed: boom: network unreachable", self.output())
        self.app.search("foo")
        self.finish(0, "[]")
        self.assertIn("no results for foo", self.output())

    def test_add_error(self) -> None:
        self.app.add_to_queue("some song")
        self.finish(0, "not json at all")
        self.assertIn("search failed: unexpected search output", self.output())

    def test_play_search_error_does_not_fall_back_to_dj(self) -> None:
        with mock.patch.object(self.app, "ask") as ask:
            self.app.start_play("a long natural language query here", allow_dj_fallback=True)
            self.finish(1, "ytm-ctl: yt-dlp not found")
            ask.assert_not_called()
            self.assertIn("search failed: ytm-ctl: yt-dlp not found", self.output())
            self.assertFalse(self.app.loading)
            self.app.start_play("a long natural language query here", allow_dj_fallback=True)
            self.finish(0, "[]")
            ask.assert_called_once()

    def test_radio_seed_error(self) -> None:
        with mock.patch.object(self.app, "_start_radio_dj") as dj:
            self.app._start_radio_yt(query="three word query", target_count=5)
            self.finish(1, "rate limited")
            dj.assert_not_called()
        self.assertIn("radio: search failed: rate limited", self.output())


class YtDlpFailureTest(IsolatedCase):
    def make(self, body: str) -> Any:
        return self.make_app({"ytdlp": write_tool(self.tmp / "yt-dlp", body)})

    def test_probe_error_classes(self) -> None:
        app = self.make("sys.stderr.write('ERROR: Private video\\n'); sys.exit(1)")
        self.assertEqual(app._probe_url("u"), ("u", {}, "yt-dlp exited 1: ERROR: Private video"))
        app = self.make("print('{broken')")
        self.assertEqual(app._probe_url("u")[2], "yt-dlp returned invalid JSON")
        app = self.make("print('{\"title\": \"T\"}')")
        self.assertEqual(app._probe_url("u"), ("u", {"title": "T"}, None))

    def test_rd_mix_error_and_success(self) -> None:
        app = self.make("sys.exit(2)")
        self.assertEqual(app._fetch_rd_mix("aaaaaaaaaaa"), ([], "yt-dlp exited 2"))
        app = self.make("print('T\\t3:00\\thttps://www.youtube.com/watch?v=bbbbbbbbbbb')")
        rows, err = app._fetch_rd_mix("aaaaaaaaaaa")
        self.assertIsNone(err)
        self.assertEqual(rows, [{"title": "T", "duration": "3:00", "url": yurl("bbbbbbbbbbb")}])

    def test_radio_reports_mix_failure_instead_of_no_tracks(self) -> None:
        app = self.make("sys.stderr.write('HTTP Error 429\\n'); sys.exit(1)")
        app.played_vids = set()
        self.start_server([{"filename": yurl("aaaaaaaaaaa")}])
        app.mpv.connect()
        app._start_radio_yt(query=None, target_count=5)
        self.drain(app)
        self.assertIn("radio: YouTube mix fetch failed: yt-dlp exited 1: HTTP Error 429", self.output())
        self.assertNotIn("radio: no tracks found", self.output())

    def test_failed_probe_warns_once_and_is_not_persisted(self) -> None:
        app = self.make("sys.exit(1)")
        url = yurl("ccccccccccc")
        app._resolve_queue_async([url], [], verbose=False, announce_splits=True)
        self.drain(app)
        self.assertIn("⚠ could not inspect 1 queued item(s): yt-dlp exited 1", self.output())
        self.assertIn("ccccccccccc", app.probed_urls)  # no retry loop this session
        cache = json.loads(yt.URL_CACHE_PATH.read_text())
        self.assertNotIn("probed", cache.get("ccccccccccc", {}))  # but retried next session

    @staticmethod
    def drain(app: Any, timeout: float = 5.0) -> None:
        """Wait for a worker thread's callback and run it like the select loop would."""
        deadline = time.monotonic() + timeout
        while app.cbq.empty() and time.monotonic() < deadline:
            time.sleep(0.01)
        while not app.cbq.empty():
            app.cbq.get()()


# ───────────────────────────── non-blocking IPC & status ────────────────────

class IpcTimeoutTest(IsolatedCase):
    def test_slow_mpv_keeps_connection_and_drops_late_reply(self) -> None:
        srv = self.start_server([{"filename": yurl("aaaaaaaaaaa"), "title": "A"}])
        m = yt.Mpv(self.sock_path, timeout=0.1)
        self.assertTrue(m.connect())
        time.sleep(0.05)
        srv.delay = 0.3
        t0 = time.monotonic()
        self.assertEqual(m.request_many([["get_property", "volume"]]), [None])
        self.assertLess(time.monotonic() - t0, 0.25)
        self.assertIsNotNone(m.sock)
        self.assertNotIn({"event": "shutdown"}, list(m.events))
        srv.delay = 0.0
        time.sleep(0.35)  # the late reply arrives now and must not be mistaken for the next answer
        self.assertEqual(m.get("media-title"), "A")
        m.close()


class StatusAfterControlTest(IsolatedCase):
    def setUp(self) -> None:
        super().setUp()
        self.srv = self.start_server([{"filename": yurl("aaaaaaaaaaa"), "title": "A", "duration": 200.0}])
        self.app = self.make_app()

    def test_pause_shows_status_without_sleeping(self) -> None:
        with mock.patch.object(yt.time, "sleep", side_effect=AssertionError("ctl must not sleep")):
            self.app.dispatch("t")
        self.assertIn("A", self.output())
        self.assertIsNone(self.app.status_due)

    def test_seek_defers_status_until_playback_restart(self) -> None:
        self.app.mpv.connect()
        time.sleep(0.05)
        self.app.mpv.pump()
        self.app.process_events()
        self.out.clear()
        t0 = time.monotonic()
        self.app.dispatch(".")
        self.assertEqual(self.out, [])
        self.assertAlmostEqual(self.app.status_due - t0, yt.App.STATUS_FALLBACK, delta=0.1)
        self.srv.push_event({"event": "playback-restart"})
        deadline = time.monotonic() + 1
        while not self.app.mpv.events and time.monotonic() < deadline:
            self.app.mpv.pump()
        self.app.process_events()
        self.assertIsNone(self.app.status_due)
        self.assertIn("0:15", self.output())

    def test_failed_seek_schedules_nothing(self) -> None:
        self.srv.close()
        self.app.mpv.close()
        self.app.dispatch(".")
        self.assertIsNone(self.app.status_due)


# ───────────────────────────── per-run agy stderr ───────────────────────────

class AgyStderrTest(IsolatedCase):
    @staticmethod
    def run_job(job: Any) -> None:
        deadline = time.monotonic() + 5
        while not job.read() and time.monotonic() < deadline:
            pass

    def test_concurrent_jobs_get_separate_stderr_files(self) -> None:
        code = "import sys; sys.stderr.write(sys.argv[1])"
        a = yt.Job("chat", [sys.executable, "-c", code, "first"], lambda rc, out: None, merge_stderr=False)
        b = yt.Job("chat", [sys.executable, "-c", code, "second"], lambda rc, out: None, merge_stderr=False)
        self.run_job(a)
        self.run_job(b)
        self.assertNotEqual(a.err_path, b.err_path)
        self.assertEqual((a.read_err(), b.read_err()), ("first", "second"))
        path = a.err_path
        a.discard_err()
        self.assertFalse(path.exists())
        b.kill()
        self.assertEqual(list(yt.AGY_ERR_DIR.iterdir()), [])

    def test_run_agy_reports_own_stderr_and_cleans_up(self) -> None:
        agy = write_tool(self.tmp / "agy", "sys.stderr.write('auth expired'); sys.exit(3)")
        app = self.make_app({"agy": agy})
        got: list[str] = []
        app.run_agy("chat", "hi", got.append, "test call")
        job = app.jobs[-1]
        self.run_job(job)
        job.on_done(job.proc.returncode, job.out.decode())
        self.assertIn("DJ call failed (rc 3): auth expired", self.output())
        self.assertEqual(got, [])
        self.assertEqual(list(yt.AGY_ERR_DIR.iterdir()), [])

    def test_missing_agy_is_reported(self) -> None:
        app = self.make_app({"agy": str(self.tmp / "missing-agy")})
        app.run_agy("chat", "hi", lambda s: None, "test call")
        self.assertEqual(app.jobs, [])
        self.assertIn("DJ unavailable: agy not found", self.output())
        self.assertEqual(list(yt.AGY_ERR_DIR.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
