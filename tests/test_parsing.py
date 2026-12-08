"""Pure helper functions: time/seek parsing, tracklist extraction, URL/notes keys, text helpers."""

from __future__ import annotations

import json
import unittest

from helpers import IsolatedCase, yt


class TimeParsingTest(unittest.TestCase):
    def test_fmt_time(self) -> None:
        self.assertEqual(yt.fmt_time(None), "--:--")
        self.assertEqual(yt.fmt_time("1:00"), "--:--")
        self.assertEqual(yt.fmt_time(65), "1:05")
        self.assertEqual(yt.fmt_time(3725.9), "1:02:05")
        self.assertEqual(yt.fmt_time(-5), "0:00")

    def test_parse_dur_sec(self) -> None:
        self.assertEqual(yt.parse_dur_sec("3:04:54"), 11094.0)
        self.assertEqual(yt.parse_dur_sec("4:05"), 245.0)
        self.assertEqual(yt.parse_dur_sec(12), 12.0)
        self.assertIsNone(yt.parse_dur_sec("45"))
        self.assertIsNone(yt.parse_dur_sec("1:xx"))
        self.assertIsNone(yt.parse_dur_sec(None))

    def test_parse_seek(self) -> None:
        self.assertEqual(yt.parse_seek("+30"), (30.0, "relative"))
        self.assertEqual(yt.parse_seek("-10"), (-10.0, "relative"))
        self.assertEqual(yt.parse_seek("1:30"), (90.0, "absolute"))
        self.assertEqual(yt.parse_seek("1:02:03"), (3723.0, "absolute"))
        self.assertEqual(yt.parse_seek(" 45 "), (45.0, "absolute"))
        with self.assertRaises(ValueError):
            yt.parse_seek("abc")


class DescTracklistTest(unittest.TestCase):
    def test_numbered_tracklist_with_durations(self) -> None:
        desc = "Great album!\n1. 0:00 Intro\n2. 3:15 Second Song\n3) 7:02 Third\nfollow us"
        got = yt.parse_desc_tracks(desc, 600.0)
        self.assertEqual([t["title"] for t in got], ["Intro", "Second Song", "Third"])
        self.assertEqual([t["time"] for t in got], [0.0, 195.0, 422.0])
        self.assertEqual([t["duration"] for t in got], ["3:15", "3:47", "2:58"])

    def test_bracketed_and_range_formats(self) -> None:
        self.assertEqual([t["title"] for t in yt.parse_desc_tracks("[00:00] Alpha\n[02:30] Beta")], ["Alpha", "Beta"])
        rng = yt.parse_desc_tracks("0:00 - 4:46 First\n4:46 - 9:00 Second")
        self.assertEqual([(t["time"], t["title"]) for t in rng], [(0.0, "First"), (286.0, "Second")])

    def test_title_before_timestamp(self) -> None:
        got = yt.parse_desc_tracks("Artist - Song A 0:00\nArtist - Song B 4:00")
        self.assertEqual([t["title"] for t in got], ["Artist - Song A", "Artist - Song B"])

    def test_rejects_non_tracklists(self) -> None:
        self.assertEqual(yt.parse_desc_tracks(None), [])
        self.assertEqual(yt.parse_desc_tracks("   "), [])
        self.assertEqual(yt.parse_desc_tracks("0:00 Only one"), [])
        # first timestamp > 2 minutes → not a tracklist (e.g. "skip to 5:00")
        self.assertEqual(yt.parse_desc_tracks("5:00 A\n8:00 B"), [])

    def test_drops_out_of_range_and_non_increasing(self) -> None:
        desc = "0:00 A\n2:00 B\n1:00 Back\n9:00 Past end"
        got = yt.parse_desc_tracks(desc, 300.0)
        self.assertEqual([t["title"] for t in got], ["A", "B"])
        self.assertEqual(got[-1]["duration"], "3:00")


class UrlKeyTest(unittest.TestCase):
    def test_video_id(self) -> None:
        self.assertEqual(yt.video_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RDx"), "dQw4w9WgXcQ")
        self.assertEqual(yt.video_id("https://youtu.be/dQw4w9WgXcQ?t=10"), "dQw4w9WgXcQ")
        self.assertEqual(yt.video_id("https://music.youtube.com/watch?v=abc_DEF-12"), "abc_DEF-12")
        self.assertIsNone(yt.video_id("https://example.com/song.mp3"))
        self.assertIsNone(yt.video_id("https://www.youtube.com/watch?v=bad!id"))
        self.assertIsNone(yt.video_id(None))

    def test_notes_key_matches_ytm_ctl_scheme(self) -> None:
        self.assertEqual(yt.notes_key("https://youtu.be/dQw4w9WgXcQ"), "yt_dQw4w9WgXcQ")
        k = yt.notes_key(" /music/file.mp3 ")
        self.assertRegex(k, r"^h_[0-9a-f]{16}$")
        self.assertEqual(k, yt.notes_key("/music/file.mp3"))

    def test_meta_key(self) -> None:
        self.assertEqual(yt.App._meta_key("https://youtu.be/dQw4w9WgXcQ"), "dQw4w9WgXcQ")
        self.assertEqual(yt.App._meta_key(" /x/y.mp3 "), "/x/y.mp3")


class TextHelpersTest(unittest.TestCase):
    def test_is_urlish(self) -> None:
        self.assertTrue(yt.is_urlish(None))
        self.assertTrue(yt.is_urlish(""))
        self.assertTrue(yt.is_urlish("watch?v=abc"))
        self.assertTrue(yt.is_urlish("https://x"))
        self.assertFalse(yt.is_urlish("Real Title"))

    def test_short(self) -> None:
        self.assertEqual(yt.short("abcdef", 4), "abc…")
        self.assertEqual(yt.short("abc", 4), "abc")
        self.assertEqual(yt.short(None, 4), "")

    def test_md_inline_plain(self) -> None:
        self.assertEqual(yt.md_inline("**Bold** and *it* `code`"), "Bold and it code")

    def test_clean_description(self) -> None:
        raw = "Track info\nhttps://link\nFollow on Instagram\n\nRecorded 1994"
        self.assertEqual(yt.clean_description(raw), "Track info\nRecorded 1994")
        self.assertIsNone(yt.clean_description(None))
        self.assertIsNone(yt.clean_description("https://only.link"))
        self.assertTrue(yt.clean_description("x" * 50, max_chars=10).endswith(" …"))

    def test_parse_json_skips_preamble(self) -> None:
        self.assertEqual(yt.App._parse_json('log line\n[{"a": 1}]'), [{"a": 1}])
        self.assertEqual(yt.App._parse_json('noise {"ok": true}'), {"ok": True})
        self.assertIsNone(yt.App._parse_json("no json"))
        self.assertIsNone(yt.App._parse_json("[broken"))


class NotesCacheTest(IsolatedCase):
    def test_roundtrip_and_corrupt(self) -> None:
        self.assertIsNone(yt.notes_read("yt_x"))
        yt.notes_write("yt_x", "  Liner notes  ", "https://youtu.be/x#card")
        self.assertEqual(yt.notes_read("yt_x"), "Liner notes")
        payload = json.loads((yt.NOTES_DIR / "yt_x.json").read_text())
        self.assertEqual(payload["key"], "https://youtu.be/x#card")
        (yt.NOTES_DIR / "yt_bad.json").write_text("{not json")
        self.assertIsNone(yt.notes_read("yt_bad"))
        (yt.NOTES_DIR / "yt_empty.json").write_text(json.dumps({"notes": "  "}))
        self.assertIsNone(yt.notes_read("yt_empty"))


if __name__ == "__main__":
    unittest.main()
