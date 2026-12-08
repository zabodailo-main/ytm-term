"""Command routing (`dispatch` / `handle_line`), natural-query detection, Tab completion, config."""

from __future__ import annotations

import json
import re
import unittest
from unittest import mock

from helpers import IsolatedCase, yt, yurl


class NaturalQueryTest(unittest.TestCase):
    def test_conversational_requests_go_to_dj(self) -> None:
        for q in ("me something chill", "some jazz", "something like Boards of Canada",
                  "the one with the flute", "an old classic", "radiohead please", "what is this?"):
            with self.subTest(q=q):
                self.assertTrue(yt.App._is_natural_query(q))

    def test_plain_queries_stay_local(self) -> None:
        for q in ("Aphex Twin Xtal", "https://youtu.be/x?y", '"me something"', "the beatles abbey road", ""):
            with self.subTest(q=q):
                self.assertFalse(yt.App._is_natural_query(q))


class DispatchRoutingTest(IsolatedCase):
    def setUp(self) -> None:
        super().setUp()
        self.app = self.make_app()

    def patch(self, name: str) -> mock.Mock:
        m = mock.Mock()
        setattr(self.app, name, m)
        return m

    def test_play_album_add_search(self) -> None:
        play = self.patch("start_play")
        add = self.patch("add_to_queue")
        search = self.patch("search")
        self.assertTrue(self.app.dispatch("play Aphex Twin"))
        play.assert_called_with("Aphex Twin", allow_dj_fallback=True)
        self.assertTrue(self.app.dispatch("album SAW II"))
        play.assert_called_with("SAW II", chapters=True, allow_dj_fallback=True)
        self.assertTrue(self.app.dispatch("play X", from_dj=True))
        play.assert_called_with("X", allow_dj_fallback=False)
        self.app.dispatch("add 2")
        add.assert_called_with("2")
        self.app.dispatch("search boc")
        search.assert_called_with("boc")

    def test_natural_play_is_not_a_command_unless_from_dj(self) -> None:
        play = self.patch("start_play")
        self.assertFalse(self.app.dispatch("play me something chill"))
        play.assert_not_called()
        self.assertTrue(self.app.dispatch("play me something chill", from_dj=True))
        play.assert_called_once()

    def test_volume_shorthands(self) -> None:
        vol = self.patch("set_volume")
        cases = {"===": "+15", "---": "-15", "+": "+5", "= 7": "+7", "- 3": "-3",
                 "-3": "-3", "=12": "+12", "v 70": "70", "vol -5": "-5"}
        for line, expected in cases.items():
            with self.subTest(line=line):
                self.assertTrue(self.app.dispatch(line))
                vol.assert_called_with(expected)

    def test_navigation_and_queue_commands(self) -> None:
        step = self.patch("step_queue")
        jump = self.patch("jump_queue")
        rm = self.patch("remove_queue")
        sh = self.patch("shuffle_queue")
        unsh = self.patch("unshuffle_queue")
        ch = self.patch("chapter")
        self.app.dispatch("n")
        step.assert_called_with(+1)
        self.app.dispatch("prev")
        step.assert_called_with(-1)
        self.app.dispatch("jump 4")
        jump.assert_called_with(4)
        self.app.dispatch("rm 2")
        rm.assert_called_with(2)
        self.app.dispatch("shuffle")
        sh.assert_called_once()
        self.app.dispatch("shuffle off")
        self.app.dispatch("unshuffle")
        self.assertEqual(unsh.call_count, 2)
        self.app.dispatch("]")
        ch.assert_called_with("+1")
        self.app.dispatch("[3")
        ch.assert_called_with("-3")
        self.app.dispatch("ch list")
        ch.assert_called_with("list")

    def test_number_pick_modes(self) -> None:
        jump = self.patch("jump_queue")
        play = self.patch("start_play")
        choose = self.patch("choose_option")
        self.app.pick_mode = "queue"
        self.assertTrue(self.app.dispatch("3"))
        jump.assert_called_with(3)
        self.app.pick_mode = "options"
        self.app.options = [("a", ""), ("b", "")]
        self.app.dispatch("2")
        choose.assert_called_with(1)
        self.app.pick_mode = None
        self.app.results = [{"url": yurl("aaaaaaaaaaa"), "title": "A"}]
        self.app.dispatch("1")
        play.assert_called_with(yurl("aaaaaaaaaaa"), label="A")
        self.assertFalse(self.app.dispatch("1", from_dj=True))

    def test_settings_toggles(self) -> None:
        self.app.dispatch("continue off")
        self.assertIs(self.app.cfg["auto_continue"], False)
        self.app.dispatch("continue dj")
        self.assertEqual(self.app.cfg["auto_continue"], "dj")
        self.app.dispatch("web off")
        self.assertFalse(self.app.cfg["web"])
        self.app.dispatch("autoclean off")
        self.assertFalse(self.app.cfg["auto_clean"])
        self.app.dispatch("session on")
        self.assertTrue(self.app.cfg["session"])

    def test_dj_cannot_quit_or_switch_model(self) -> None:
        self.assertFalse(self.app.dispatch("quit", from_dj=True))
        self.assertFalse(self.app.dispatch("model x", from_dj=True))
        self.assertFalse(self.app.quitting)
        self.app.dispatch("quit")
        self.assertTrue(self.app.quitting)
        self.assertFalse(self.app.stopped_by_user)

    def test_dj_options_are_collected(self) -> None:
        self.assertTrue(self.app.dispatch("option Boards of Canada -- similar vibe", from_dj=True))
        self.assertEqual(self.app.options, [("Boards of Canada", "similar vibe")])
        self.assertFalse(self.app.dispatch("option x -- y"))

    def test_unknown_text_is_not_a_command(self) -> None:
        self.assertFalse(self.app.dispatch("tell me about this album"))
        self.assertFalse(self.app.dispatch("loop sideways"))

    def test_handle_line_routes_to_dj_help_and_status(self) -> None:
        ask = self.patch("ask")
        status = self.patch("show_status")
        self.app.handle_line("?play me something")
        ask.assert_called_with("play me something")
        self.app.handle_line("what year is this from")
        ask.assert_called_with("what year is this from")
        self.app.handle_line("")
        status.assert_called_once()
        ask.reset_mock()
        self.app.handle_line("!!!")
        ask.assert_not_called()
        self.assertIn("ignored", self.output())
        self.app.handle_line("loop ?")
        self.assertIn("loop file|all|off", self.output())
        ask.assert_not_called()

    def test_dj_render_defers_commands_after_play(self) -> None:
        dispatched: list[str] = []
        self.app.dispatch = lambda line, from_dj=False: dispatched.append(line) or True  # type: ignore[method-assign]
        said, cmds = self.app.render_dj("Here you go\n>> play Artist - Song\n>> loop file\n")
        self.assertEqual(said, "Here you go")
        self.assertEqual(cmds, ["play Artist - Song", "loop file"])
        self.assertEqual(dispatched, ["play Artist - Song"])
        self.assertEqual(self.app.after_play, ["loop file"])


class PlaybackControlTest(IsolatedCase):
    """Commands that talk to mpv directly (fake server)."""

    def setUp(self) -> None:
        super().setUp()
        self.srv = self.start_server([{"filename": yurl("aaaaaaaaaaa"), "title": "A", "duration": 200.0}])
        self.app = self.make_app()

    def test_seek_and_pause_commands(self) -> None:
        self.app.dispatch(".")
        self.app.dispatch(", 30")
        self.app.dispatch(".45")
        self.app.dispatch("seek 1:30")
        self.assertEqual(self.srv.cmds("seek"), [["seek", 15, "relative"], ["seek", -30.0, "relative"],
                                                 ["seek", 45.0, "relative"], ["seek", 90.0, "absolute"]])
        self.app.dispatch("pause")
        self.app.dispatch("t")
        self.assertEqual(self.srv.sets("pause"), [True])
        self.assertEqual(self.srv.cmds("cycle"), [["cycle", "pause"]])

    def test_speed_is_clamped_and_loop_sets_both_props(self) -> None:
        self.app.dispatch("speed 9")
        self.assertEqual(self.srv.sets("speed"), [4.0])
        self.app.dispatch("loop file")
        self.assertEqual(self.srv.sets("loop-file"), ["inf"])
        self.assertEqual(self.srv.sets("loop-playlist"), ["no"])

    def test_quit_bang_stops_playback(self) -> None:
        self.app.dispatch("quit!")
        self.assertTrue(self.app.quitting and self.app.stopped_by_user)
        self.assertEqual(self.srv.cmds("quit"), [["quit"]])


class CompletionTest(IsolatedCase):
    def setUp(self) -> None:
        super().setUp()
        self.app = self.make_app()

    def test_command_names(self) -> None:
        self.assertEqual(self.app._complete_candidates("sea", "sea"), ["search "])
        self.assertEqual(self.app._complete_candidates("shu", "shu"), ["shuffle"])
        self.assertEqual(set(self.app._complete_candidates("pl", "pl")), {"play", "pl", "playlists"})

    def test_subcommands_and_arguments(self) -> None:
        self.assertEqual(self.app._complete_candidates("loop ", ""), ["file", "all", "off"])
        self.assertEqual(self.app._complete_candidates("loop a", "a"), ["all"])
        self.assertEqual(self.app._complete_candidates("pl lo", "lo"), ["load "])
        self.assertEqual(self.app._complete_candidates("radio mode ", ""), ["yt", "dj"])
        self.assertEqual(self.app._complete_candidates("volume ", ""), list(yt.CMD_SPEC["v"][2]))

    def test_saved_playlist_names(self) -> None:
        yt.PLAYLISTS_DIR.mkdir(parents=True)
        (yt.PLAYLISTS_DIR / "chill_mix.json").write_text(json.dumps({"name": "Chill Mix", "sources": []}))
        self.assertEqual(self.app._complete_candidates("pl load ch", "ch"), ["chill_mix"])
        self.assertIn("chill_mix", self.app._complete_candidates("pl ", ""))
        self.assertEqual(self.app._complete_candidates("load ", ""), ["chill_mix"])

    def test_every_alias_targets_a_known_command(self) -> None:
        for alias, target in yt.CMD_ALIASES.items():
            with self.subTest(alias=alias):
                self.assertIn(target, yt.CMD_SPEC)


class ConfigTest(IsolatedCase):
    def test_config_overrides_defaults(self) -> None:
        app = self.make_app({"model": "m-test", "history_turns": 2, "web": False})
        self.assertEqual(app.cfg["model"], "m-test")
        self.assertFalse(app.cfg["web"])
        self.assertEqual(app.history.maxlen, 2)
        self.assertEqual(app.cfg["debounce"], yt.DEFAULTS["debounce"])


if __name__ == "__main__":
    unittest.main()


class HelpRenderTest(IsolatedCase):
    @staticmethod
    def plain(text: str) -> list[str]:
        return re.sub(r"\x1b\[[0-9;]*m", "", text).splitlines()

    def test_every_command_is_documented(self) -> None:
        words: set[str] = set()
        for _, _, _, rows in yt.HELP_SECTIONS:
            for usage, _ in rows:
                words |= set(re.split(r"[\s·|]+", usage))
        self.assertEqual(sorted(k for k in yt.CMD_SPEC if k not in words), [])

    def test_rows_aligned_and_within_width(self) -> None:
        for width, col in ((100, 30), (64, 22)):
            lines = self.plain(yt.render_help(width=width))
            self.assertTrue(all(len(ln) <= width for ln in lines), width)
            short_rows = [(u, d) for _, _, _, rows in yt.HELP_SECTIONS for u, d in rows if len(u) <= col]
            self.assertGreater(len(short_rows), 30)
            for usage, desc in short_rows:  # description starts in the same column on every short-usage row
                prefix = "  " + usage.ljust(col) + "  "
                self.assertTrue(any(ln.startswith(prefix) and desc.startswith(ln[len(prefix):].split()[0])
                                    for ln in lines), usage)

    def test_long_usage_wraps_description_below(self) -> None:
        lines = self.plain(yt.render_help("dj", width=64))
        i = next(i for i, ln in enumerate(lines) if ln.strip().startswith("log ["))
        self.assertEqual(lines[i + 1].strip(), "DJ call log and transcripts")
        self.assertTrue(lines[i + 1].startswith(" " * 26))

    def test_sections_and_dispatch(self) -> None:
        self.assertEqual(self.plain(yt.render_help("dj"))[0], "DJ  (agy, costs tokens)")
        self.assertIsNone(yt.render_help("nope"))
        app = self.make_app()
        with mock.patch.object(app, "run_agy") as ra:
            app.handle_line("help queue")
            app.handle_line("help nope")
        ra.assert_not_called()
        out = self.output()
        self.assertIn("Queue, history & playlists", out)
        self.assertNotIn("Playback", out)
        self.assertIn("no help section 'nope'", out)

