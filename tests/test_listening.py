"""Stage 4 listening features: play history, resume points, dedupe, playlist show/rename/import/export, radio size."""

from __future__ import annotations

import json
import time
import unittest
from unittest import mock

from helpers import IsolatedCase, yt, yurl
from test_robustness import FakeJob, write_tool

from ytmterm import jobs, paths, playlist_io, plays

A, B, C = yurl("aaaaaaaaaaa"), yurl("bbbbbbbbbbb"), yurl("ccccccccccc")


def connect(app) -> None:
    app.mpv.connect()
    time.sleep(0.05)
    app.mpv.pump()
    app.mpv.events.clear()


# ───────────────────────────── pure helpers ─────────────────────────────────

class PlaysStoreTest(IsolatedCase):
    def test_append_load_roundtrip_skips_corrupt_lines(self) -> None:
        log: list = []
        plays.append_play(paths.PLAYS_PATH, log, {"ts": 1, "url": A, "title": "A"})
        with paths.PLAYS_PATH.open("a") as fh:
            fh.write("{not json\n[]\n{\"title\": \"no url\"}\n")
        plays.append_play(paths.PLAYS_PATH, log, {"ts": 2, "url": B, "title": "B"})
        self.assertEqual([r["url"] for r in plays.load_plays(paths.PLAYS_PATH)], [A, B])

    def test_log_is_compacted_to_limit(self) -> None:
        log: list = []
        for i in range(13):
            plays.append_play(paths.PLAYS_PATH, log, {"ts": i, "url": f"u{i}"}, limit=10)
        self.assertLessEqual(len(paths.PLAYS_PATH.read_text().splitlines()), 12)
        self.assertEqual(plays.load_plays(paths.PLAYS_PATH, 10)[-1]["url"], "u12")
        self.assertEqual(log[-1]["url"], "u12")

    def test_missing_file_is_empty(self) -> None:
        self.assertEqual(plays.load_plays(paths.PLAYS_PATH), [])
        self.assertEqual(plays.load_resume(paths.RESUME_PATH), {})

    def test_is_repeat_and_ago(self) -> None:
        log = [{"url": A, "ch": 2}]
        self.assertTrue(plays.is_repeat(log, A, 2))
        self.assertFalse(plays.is_repeat(log, A, 3))
        self.assertFalse(plays.is_repeat([], A, None))
        self.assertEqual(plays.ago(1000, 1010), "just now")
        self.assertEqual(plays.ago(0, 300), "5m ago")
        self.assertEqual(plays.ago(0, 7200), "2h ago")
        self.assertEqual(plays.ago(0, 3 * 86400), "3d ago")
        self.assertEqual(plays.ago(None, 5), "")

    def test_update_resume_rules(self) -> None:
        st: dict = {}
        self.assertFalse(plays.update_resume(st, "k", 600, 900, 1200))  # too short to track
        self.assertFalse(plays.update_resume(st, "k", 10, 3600, 1200))  # first 30 s ignored
        self.assertTrue(plays.update_resume(st, "k", 600, 3600, 1200, "T"))
        self.assertEqual((st["k"]["pos"], st["k"]["title"]), (600, "T"))
        self.assertTrue(plays.update_resume(st, "k", 3570, 3600, 1200))  # last minute = finished
        self.assertNotIn("k", st)
        self.assertFalse(plays.update_resume(st, "k", 600, 3600, 0))  # disabled

    def test_resume_store_keeps_newest_and_drops_bad_entries(self) -> None:
        store = {f"k{i}": {"pos": 100.0, "ts": i} for i in range(plays.MAX_RESUME + 5)}
        plays.save_resume(paths.RESUME_PATH, store)
        loaded = plays.load_resume(paths.RESUME_PATH)
        self.assertEqual(len(loaded), plays.MAX_RESUME)
        self.assertNotIn("k0", loaded)
        paths.RESUME_PATH.write_text(json.dumps({"x": {"pos": "bad"}, "y": {"pos": 5}}))
        self.assertEqual(list(plays.load_resume(paths.RESUME_PATH)), ["y"])


class PlaylistFormatTest(IsolatedCase):
    def test_m3u_roundtrip(self) -> None:
        srcs = [{"url": A, "title": "Song\nOne", "duration": "3:05"}, {"url": B, "title": ""}, {"url": ""}]
        text = playlist_io.to_m3u(srcs)
        self.assertEqual(text, f"#EXTM3U\n#EXTINF:185,Song One\n{A}\n{B}\n")
        got = playlist_io.parse_playlist_text(text)
        self.assertEqual(got, [{"url": A, "title": "Song One", "duration": "3:05"},
                               {"url": B, "title": "", "duration": ""}])

    def test_plain_list_with_local_files_and_junk(self) -> None:
        (self.tmp / "song.mp3").write_bytes(b"")
        text = f"\ufeff# comment\n{A}\nsong.mp3\nmissing.mp3\nnot a url\n#EXTINF:-1,Live\nhttps://x.example/s\n"
        got = playlist_io.parse_playlist_text(text, base=self.tmp)
        self.assertEqual([e["url"] for e in got], [A, str((self.tmp / "song.mp3").resolve()), "https://x.example/s"])
        self.assertEqual((got[2]["title"], got[2]["duration"]), ("Live", ""))

    def test_is_remote_playlist(self) -> None:
        self.assertTrue(playlist_io.is_remote_playlist("https://www.youtube.com/playlist?list=PL1"))
        self.assertTrue(playlist_io.is_remote_playlist("https://music.youtube.com/playlist?list=OLAK5"))
        self.assertFalse(playlist_io.is_remote_playlist(A))
        self.assertFalse(playlist_io.is_remote_playlist("https://example.com/?list=1"))


# ───────────────────────────── history ──────────────────────────────────────

class HistoryTest(IsolatedCase):
    def setUp(self) -> None:
        super().setUp()
        self.srv = self.start_server([{"filename": A, "title": "Song A", "duration": 200.0},
                                      {"filename": B, "title": "Song B", "duration": 180.0}])
        self.app = self.make_app({"auto_continue": "off"})
        connect(self.app)

    def test_announce_logs_each_track_once(self) -> None:
        self.app.announce()
        self.app.announce(force=True)  # re-announce same item: not a new play
        self.srv._set_pos(1)
        self.app.announce()
        self.assertEqual([r["title"] for r in self.app.plays], ["Song A", "Song B"])
        on_disk = plays.load_plays(paths.PLAYS_PATH)
        self.assertEqual([r["url"] for r in on_disk], [A, B])
        self.assertEqual(on_disk[0]["dur"], "3:20")

    def test_hist_lists_newest_first_and_number_replays(self) -> None:
        self.app.announce()
        self.srv._set_pos(1)
        self.app.announce()
        self.out.clear()
        self.app.dispatch("history")
        self.assertRegex(self.output(), r"(?s)1.*Song B.*2.*Song A")
        self.assertEqual(self.app.pick_mode, "history")
        with mock.patch.object(self.app, "start_play") as sp:
            self.app.dispatch("2")
        sp.assert_called_once()
        self.assertEqual(sp.call_args[0][0], A)

    def test_hist_clear_and_bad_arg(self) -> None:
        self.app.announce()
        self.app.dispatch("hist clear")
        self.assertEqual(self.app.plays, [])
        self.assertFalse(paths.PLAYS_PATH.exists())
        self.out.clear()
        self.app.dispatch("hist foo")
        self.assertIn("usage: hist", self.output())

    def test_recent_plays_are_skipped_by_radio(self) -> None:
        paths.PLAYS_PATH.write_text(json.dumps({"ts": 1, "url": C, "title": "C"}) + "\n")
        app = self.make_app({"auto_continue": "off"})
        self.assertIn("ccccccccccc", app._recent_vids())
        app.cfg["radio_skip_recent"] = 0
        self.assertNotIn("ccccccccccc", app._recent_vids())


# ───────────────────────────── resume points ────────────────────────────────

class ResumeTest(IsolatedCase):
    LONG = 3600.0

    def setUp(self) -> None:
        super().setUp()
        self.srv = self.start_server([{"filename": A, "title": "Long mix", "duration": self.LONG},
                                      {"filename": B, "title": "Next", "duration": 200.0}])
        self.app = self.make_app({"auto_continue": "off"})
        connect(self.app)
        self.app.announce()

    def seeks(self) -> list:
        return [c for c in self.srv.log if c[0] == "seek"]

    def test_skip_saves_and_next_start_restores(self) -> None:
        self.srv.props["time-pos"] = 754.0
        self.app.dispatch("n")
        key = self.app._meta_key(A)
        self.assertEqual(plays.load_resume(paths.RESUME_PATH)[key]["pos"], 754.0)
        self.app.announce()  # B starts: A was left by the user, so its point is kept
        self.assertIn(key, self.app.resume)
        self.srv._set_pos(0)
        self.app.announce()
        self.assertEqual(self.seeks()[-1], ["seek", 754.0, "absolute"])
        self.assertIn("resumed at 12:34", self.output())

    def test_natural_finish_clears_point(self) -> None:
        key = self.app._meta_key(A)
        self.app.resume[key] = {"pos": 900.0, "ts": 1}
        self.srv._set_pos(1)  # mpv moved on by itself
        self.app.announce()
        self.assertNotIn(key, self.app.resume)

    def test_short_media_and_disabled_config_not_saved(self) -> None:
        self.srv._set_pos(1)
        self.app.announce()
        self.srv.props["time-pos"] = 100.0
        self.app._save_resume_point()
        self.assertEqual(self.app.resume, {})
        self.app.cfg["resume_min"] = 0
        self.srv._set_pos(0)
        self.srv.props["time-pos"] = 600.0
        self.app._save_resume_point()
        self.assertEqual(self.app.resume, {})

    def test_not_restored_on_explicit_chapter_jump_or_near_end(self) -> None:
        key = self.app._meta_key(A)
        self.app.resume[key] = {"pos": 900.0, "ts": 1}
        self.app.resume_skip = key
        self.app.last_key = None
        self.app.announce()
        self.assertEqual(self.seeks(), [])
        self.app.resume[key] = {"pos": self.LONG - 30, "ts": 1}
        self.app.last_key = None
        self.app.announce()
        self.assertEqual(self.seeks(), [])

    def test_not_restored_when_already_playing_past_start(self) -> None:
        self.app.resume[self.app._meta_key(A)] = {"pos": 900.0, "ts": 1}
        self.srv.props["time-pos"] = 1500.0  # e.g. re-attaching to a running mpv
        self.app.last_key = None
        self.app.announce()
        self.assertEqual(self.seeks(), [])

    def test_pause_saves_point(self) -> None:
        self.srv.props["time-pos"] = 300.0
        for val in (False, True):  # the first change is mpv's initial snapshot after observe_property
            self.srv.push_event({"event": "property-change", "name": "pause", "data": val})
            deadline = time.monotonic() + 1
            while not self.app.mpv.events and time.monotonic() < deadline:
                self.app.mpv.pump()
            self.app.process_events()
        self.assertEqual(self.app.resume[self.app._meta_key(A)]["pos"], 300.0)


# ───────────────────────────── dedupe ───────────────────────────────────────

class DedupeTest(IsolatedCase):
    def test_keeps_current_and_first_occurrences(self) -> None:
        srv = self.start_server([{"filename": A}, {"filename": B}, {"filename": A},
                                 {"filename": C}, {"filename": B}])
        srv._set_pos(2)
        app = self.make_app()
        app.dispatch("dedupe")
        self.assertEqual([it["filename"] for it in srv.items], [B, A, C])
        self.assertEqual(srv.cur["filename"], A)
        self.assertIn("removed 2", self.output())
        self.out.clear()
        app.dispatch("dedupe")
        self.assertIn("no duplicates", self.output())


# ───────────────────────────── playlists ────────────────────────────────────

class PlaylistCommandsTest(IsolatedCase):
    def setUp(self) -> None:
        super().setUp()
        self.app = self.make_app()
        paths.PLAYLISTS_DIR.mkdir()
        payload = {"name": "road trip", "updated_at": "2026-01-01 10:00:00", "shuffled": True, "tracks_count": 3,
                   "sources": [{"url": A, "title": "Song A", "duration": "3:05", "chapters": None},
                               {"url": B, "title": "Mix B", "duration": "1:00:00",
                                "chapters": {"items": [{"t": 0}, {"t": 60}]}}],
                   "removed_items": [], "queue_order": None}
        (paths.PLAYLISTS_DIR / "road-trip.json").write_text(json.dumps(payload))

    def test_show(self) -> None:
        self.app.dispatch("pl show road trip")
        out = self.output()
        self.assertRegex(out, r"road trip.*2 source\(s\).*shuffled")
        self.assertRegex(out, r"2\. Mix B.*1:00:00 · 2 tracks")

    def test_rename_moves_file_and_refuses_clash(self) -> None:
        self.app.dispatch("pl rename road trip Summer 26")
        self.assertFalse((paths.PLAYLISTS_DIR / "road-trip.json").exists())
        new = json.loads((paths.PLAYLISTS_DIR / f"{self.app._playlist_slug('Summer 26')}.json").read_text())
        self.assertEqual((new["name"], len(new["sources"])), ("Summer 26", 2))
        (paths.PLAYLISTS_DIR / "other.json").write_text(json.dumps({"name": "other", "sources": []}))
        self.out.clear()
        self.app.dispatch("pl rename other Summer 26")
        self.assertIn("already exists", self.output())
        self.assertTrue((paths.PLAYLISTS_DIR / "other.json").exists())

    def test_export_then_import_roundtrip(self) -> None:
        dest = self.tmp / "out"
        dest.mkdir()
        self.app.dispatch(f"pl export 1 {dest}")
        m3u = dest / "road-trip.m3u"
        self.assertTrue(m3u.read_text().startswith("#EXTM3U\n#EXTINF:185,Song A\n"))
        self.app.dispatch(f"pl import {m3u}")
        self.assertIn("already exists", self.output())  # default name = file stem
        self.app.dispatch(f"pl import {m3u} copy of trip")
        data = json.loads((paths.PLAYLISTS_DIR / f"{self.app._playlist_slug('copy of trip')}.json").read_text())
        self.assertEqual([s["url"] for s in data["sources"]], [A, B])
        self.assertEqual(data["sources"][1]["duration"], "1:00:00")

    def test_import_missing_file(self) -> None:
        self.app.dispatch("pl import /no/such/file.m3u")
        self.assertIn("no such file", self.output())

    def test_import_youtube_playlist(self) -> None:
        write_tool(self.bin / "yt-dlp", "")
        FakeJob.made.clear()
        url = "https://www.youtube.com/playlist?list=PLx"
        with mock.patch.object(jobs, "Job", FakeJob):
            self.app.dispatch(f"pl import {url}")
        job = FakeJob.made[-1]
        self.assertIn("--flat-playlist", job.argv)
        job.on_done(0, f"Chill Set\tOne\t4:01\t{A}\nwarning junk\nChill Set\tTwo\tNA\t{B}\n")
        data = json.loads((paths.PLAYLISTS_DIR / "chill_set.json").read_text())
        self.assertEqual([(s["title"], s["duration"]) for s in data["sources"]], [("One", "4:01"), ("Two", "")])

    def test_import_youtube_playlist_without_ytdlp(self) -> None:
        with mock.patch.object(jobs, "Job", side_effect=AssertionError("must not spawn")):
            self.app.dispatch("pl import https://www.youtube.com/playlist?list=PLx")
        self.assertIn("yt-dlp not found", self.output())


# ───────────────────────────── radio size / config ──────────────────────────

class RadioSizeTest(IsolatedCase):
    def test_leading_number_sets_size(self) -> None:
        app = self.make_app()
        with mock.patch.object(app, "start_radio") as sr:
            app.handle_radio("yt 40 lofi beats")
            app.handle_radio("3 doors down")
        self.assertEqual(sr.call_args_list[0].kwargs.get("target_count"), 40)
        self.assertIn("lofi beats", str(sr.call_args_list[0]))
        self.assertNotEqual(sr.call_args_list[1].kwargs.get("target_count"), 3)  # 3 < 5: part of the query
        self.assertIn("3 doors down", str(sr.call_args_list[1]))

    def test_config_validation(self) -> None:
        paths.CONFIG_PATH.write_text(json.dumps({"radio_size": 500, "resume_min": -1, "radio_skip_recent": 10}))
        cfg, warns = yt.load_config(paths.CONFIG_PATH)
        self.assertEqual((cfg["radio_size"], cfg["resume_min"], cfg["radio_skip_recent"]), (18, 20, 10))
        self.assertEqual(len(warns), 2)
        self.assertTrue(any("radio_size" in w for w in warns) and any("resume_min" in w for w in warns))


if __name__ == "__main__":
    unittest.main()
