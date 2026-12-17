"""Lookalike matching: the same recording uploaded twice must be found, different music must not."""

from __future__ import annotations

import unittest

from helpers import ROOT  # noqa: F401  (puts the repo on sys.path)

from ytmterm.similar import find_lookalikes, is_lookalike, parse_dj_drops, parse_index_spec, split_item


def item(i: int, eid: int, title: str, duration: str, current: bool = False) -> dict:
    return {"key": (eid, i), "id": eid, "title": title, "duration": duration, "current": current}


class SplitItemTest(unittest.TestCase):
    def test_numbering_and_punctuation_are_ignored(self) -> None:
        self.assertEqual(split_item("Skee Mask - Compro · Cerroverb")[1], split_item("Skee Mask : Compro · 01. Cerroverb")[1])
        self.assertEqual(split_item("Skee Mask : Compro · 04. 50 Euro To Break Boost")[1], "50 euro to break boost")

    def test_upload_noise_in_brackets_is_dropped_but_mix_names_stay(self) -> None:
        self.assertEqual(split_item("Artist - Song (Official Audio)")[1], split_item("Artist - Song [HD]")[1])
        self.assertNotEqual(split_item("Calimance (Delay Mix)")[1], split_item("Calimance")[1])


class LookalikeTest(unittest.TestCase):
    def test_same_track_different_upload(self) -> None:
        a = item(0, 1, "Skee Mask - Compro · Calimance (Delay Mix)", "4:31")
        b = item(11, 2, "Skee Mask : Compro · 12. Calimance (Delay Mix)", "4:25")
        c = item(11, 3, "Skee Mask : Compro · 12. Skee Mask - Calimance (Delay Mix)", "4:28")
        d = item(None, 4, "Skee Mask - Calimance (Delay Mix) (Official Audio)", "4:30")
        self.assertTrue(is_lookalike(a, b))
        self.assertTrue(is_lookalike(a, c))
        self.assertTrue(is_lookalike(a, d))

    def test_same_source_never_matches_itself(self) -> None:
        self.assertFalse(is_lookalike(item(0, 1, "Alb · Intro", "1:00"), item(1, 1, "Alb · Intro", "1:00")))

    def test_different_duration_or_album_or_bare_plain_title_do_not_match(self) -> None:
        base = item(0, 1, "Alb One · Intro", "1:30")
        self.assertFalse(is_lookalike(base, item(0, 2, "Alb One · Intro", "5:00")))
        self.assertFalse(is_lookalike(base, item(0, 3, "Completely Different · Intro", "1:30")))
        self.assertFalse(is_lookalike(base, item(None, 4, "Intro", "1:30")))
        self.assertFalse(is_lookalike(base, item(None, 5, "Other Artist - Intro", "1:30")))
        self.assertFalse(is_lookalike(base, item(0, 6, "Alb One · Intro", "")))

    def test_playlist_noise_in_user_queue_is_untouched(self) -> None:
        vq = [item(i, 1, f"Skee Mask - Compro · T{i}", "5:00") for i in range(3)]
        vq.append(item(None, 2, "Compro (Official Video) Lakhi Ghuman", "2:38"))
        vq += [item(i, 3, f"Skee Mask : Compro · 0{i + 1}. T{i}", "5:01") for i in range(3)]
        vq.append(item(None, 4, "Te Lo Compro - 023", "1:21:56"))
        pairs = find_lookalikes(vq)
        self.assertEqual([(d["id"], d["key"][1]) for d, _ in pairs], [(3, 0), (3, 1), (3, 2)])
        self.assertTrue(all(k["id"] == 1 for _, k in pairs))

    def test_playing_item_is_kept_even_if_later(self) -> None:
        a, b = item(None, 1, "Artist - Song", "3:00"), item(None, 2, "Artist - Song (Official Audio)", "3:01", current=True)
        (dropped, kept), = find_lookalikes([a, b])
        self.assertEqual((dropped["id"], kept["id"]), (1, 2))


class DjDedupeParserTest(unittest.TestCase):
    def test_parse_index_spec_ranges_hashes_and_bounds(self) -> None:
        self.assertEqual(parse_index_spec("13-15, #3, 15, 9..8, 99", 20), [13, 14, 15, 3, 8, 9])
        self.assertEqual(parse_index_spec("0-5", 0), [])

    def test_parse_dj_drops_directives(self) -> None:
        ok, groups = parse_dj_drops(
            ">> drop 13-24 -- 0-11: second upload of Skee Mask - Compro\n"
            ">> drop 25: exact reupload\n",
            27,
        )
        self.assertTrue(ok)
        self.assertEqual(groups, [
            (list(range(13, 25)), list(range(0, 12)), "second upload of Skee Mask - Compro"),
            ([25], [], "exact reupload"),
        ])

    def test_parse_dj_drops_nodupes_and_malformed_and_kept_overlap(self) -> None:
        self.assertEqual(parse_dj_drops(">> nodupes\n", 10), (True, []))
        self.assertEqual(parse_dj_drops("random chatter without directives", 10), (False, []))
        ok, groups = parse_dj_drops(">> drop 0-3 -- 0-1: overlap test", 10)
        self.assertTrue(ok)
        self.assertEqual(groups, [([2, 3], [0, 1], "overlap test")])


if __name__ == "__main__":
    unittest.main()
