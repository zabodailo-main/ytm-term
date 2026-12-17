"""Flattened logical queue: chapters as items, navigation, shuffle, removal, active-queue restore."""

from __future__ import annotations

import json
import random
import unittest
from unittest import mock

from helpers import IsolatedCase, yt, yurl

A, B, C = "aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"
B_CHAPTERS = [(0.0, "Track 1"), (100.0, "Track 2"), (250.0, "Track 3")]


class QueueCase(IsolatedCase):
    def setUp(self) -> None:
        super().setUp()
        self.srv = self.start_server([
            {"filename": yurl(A), "title": "Song A", "duration": 200.0},
            {"filename": yurl(B), "title": "Album B", "duration": 400.0, "chapters": B_CHAPTERS},
            {"filename": yurl(C), "title": "Song C", "duration": 180.0},
        ])
        self.app = self.new_app()

    def new_app(self):
        app = self.make_app()
        app.url_chapters[B] = {"virtual": False, "items": [
            {"time": 0.0, "title": "Track 1", "duration": "1:40"},
            {"time": 100.0, "title": "Track 2", "duration": "2:30"},
            {"time": 250.0, "title": "Track 3", "duration": "2:30"},
        ]}
        app.probed_urls.update({A, B, C})
        app.mpv.connect()
        return app

    def keys(self) -> list:
        return [x["key"] for x in self.app._sync_queue()[0]]


class FlattenTest(QueueCase):
    def test_chapters_become_queue_items(self) -> None:
        vq, _ = self.app._sync_queue()
        self.assertEqual([x["key"] for x in vq], [(1, None), (2, 0), (2, 1), (2, 2), (3, None)])
        self.assertEqual(vq[2]["title"], "Album B · Track 2")
        self.assertEqual([x["current"] for x in vq], [True, False, False, False, False])
        self.assertEqual(self.app._comp_queue[1], (1, "Album B · Track 1"))

    def test_current_native_chapters_are_cached(self) -> None:
        self.app.url_chapters.pop(B)
        self.srv._set_pos(1)
        self.srv.chapter = 1
        vq, _ = self.app._sync_queue()
        self.assertEqual(len(vq), 5)
        self.assertTrue(vq[2]["current"])
        self.assertFalse(self.app.url_chapters[B]["virtual"])
        self.assertIn(B, json.loads(yt.URL_CACHE_PATH.read_text()))

    def test_virtual_chapters_follow_time_pos(self) -> None:
        p = {"path": yurl(A), "time-pos": 130.0}
        self.app.url_chapters[A] = {"virtual": True, "items": [
            {"time": 0.0, "title": "x", "duration": ""}, {"time": 120.0, "title": "y", "duration": ""}]}
        cur, cnt, title, _, virt = self.app._active_chapters(p)
        self.assertEqual((cur, cnt, title, virt), (1, 2, "y", True))


class NavigationTest(QueueCase):
    def test_next_crosses_into_album_chapter(self) -> None:
        self.app.step_queue(+1)
        self.assertEqual(self.srv.sets("playlist-pos"), [1])
        self.assertEqual(self.app.pending_chapter, (2, 0, None))

    def test_jump_to_chapter_then_seek_after_load(self) -> None:
        self.app.jump_queue(2)
        self.assertEqual(self.srv.sets("playlist-pos"), [1])
        self.app._after_mpv_events()
        self.assertEqual(self.srv.sets("chapter"), [1])
        self.assertIsNone(self.app.pending_chapter)

    def test_step_within_same_file_sets_chapter(self) -> None:
        self.srv._set_pos(1)
        self.srv.chapter = 1
        self.app.step_queue(+1)
        self.assertEqual(self.srv.sets("chapter"), [2])
        self.assertEqual(self.srv.sets("playlist-pos"), [])

    def test_bounds_and_loop_wrap(self) -> None:
        self.app.step_queue(-1)
        self.assertIn("at start of queue", self.output())
        self.app.jump_queue(9)
        self.assertIn("invalid queue index (0-4)", self.output())
        self.srv._set_pos(2)
        self.srv.props["loop-playlist"] = "inf"
        self.app.step_queue(+1)
        self.assertEqual(self.srv.sets("playlist-pos"), [0])


class ShuffleTest(QueueCase):
    def test_shuffle_keeps_current_first_and_persists(self) -> None:
        random.seed(7)
        self.app.shuffle_queue()
        order = self.app.queue_order
        self.assertEqual(order[0], (1, None))
        self.assertEqual(sorted(order, key=str), sorted(self.keys(), key=str))
        self.assertTrue(self.app.shuffled)
        self.assertEqual(self.srv.sets("keep-open"), ["always"])
        saved = json.loads(yt.ACTIVE_QUEUE_PATH.read_text())
        self.assertEqual(saved["sig"], [[1, A], [2, B], [3, C]])
        self.assertTrue(saved["shuffled"])

        restored = self.new_app()
        restored._restore_active_queue()
        self.assertEqual(restored.queue_order, order)
        self.assertTrue(restored.shuffled)

    def test_unshuffle_restores_natural_order(self) -> None:
        self.app.shuffle_queue()
        self.app.unshuffle_queue()
        self.assertIsNone(self.app.queue_order)
        self.assertFalse(self.app.shuffled)
        self.assertEqual(self.srv.sets("keep-open")[-1], "no")
        self.assertEqual(self.keys(), [(1, None), (2, 0), (2, 1), (2, 2), (3, None)])

    def test_restore_ignores_different_playlist(self) -> None:
        yt.ACTIVE_QUEUE_PATH.write_text(json.dumps(
            {"sig": [[9, "zzzzzzzzzzz"]], "shuffled": True, "queue_order": [[9, None]], "removed_items": []}))
        self.app._restore_active_queue()
        self.assertIsNone(self.app.queue_order)
        self.assertFalse(self.app.shuffled)

    def test_shuffle_waits_for_unprobed_tracklists(self) -> None:
        self.app.probed_urls.discard(C)
        self.app.url_meta.pop(C, None)
        self.app._resolve_queue_async = mock.Mock()
        self.app.shuffle_queue()
        self.assertTrue(self.app.pending_shuffle)
        self.assertIsNone(self.app.queue_order)
        self.assertEqual(self.app._resolve_queue_async.call_args.args[0], [yurl(C)])


class RemoveTest(QueueCase):
    def test_remove_single_chapter(self) -> None:
        self.app.remove_queue(2)
        self.assertEqual(self.app.removed_items, {(2, 1)})
        self.assertEqual(self.keys(), [(1, None), (2, 0), (2, 2), (3, None)])
        self.assertEqual(self.srv.sets("keep-open"), ["always"])
        self.assertEqual(json.loads(yt.ACTIVE_QUEUE_PATH.read_text())["removed_items"], [[2, 1]])

    def test_remove_whole_track(self) -> None:
        self.app.remove_queue(4)
        self.assertEqual(self.srv.cmds("playlist-remove"), [["playlist-remove", 2]])
        self.assertEqual(len(self.srv.items), 2)

    def test_removing_last_item_stops(self) -> None:
        self.srv.items = self.srv.items[:1]
        self.app.remove_queue(0)
        self.assertEqual(self.srv.cmds("quit"), [["quit"]])


class ProbeTargetsTest(QueueCase):
    def test_split_deep_and_quick(self) -> None:
        self.app.probed_urls.clear()
        self.app.url_chapters.clear()
        vq = [
            {"ch": None, "filename": yurl(A), "duration": "", "title": yurl(A)},
            {"ch": None, "filename": yurl(C), "duration": "3:00", "title": "watch?v=ccc"},
            {"ch": None, "filename": yurl(C), "duration": "3:00", "title": "dup"},
            {"ch": 0, "filename": yurl(B), "duration": "", "title": "chapter"},
            {"ch": None, "filename": "/local/file.mp3", "duration": "", "title": "local"},
        ]
        deep, quick = self.app._queue_probe_targets(vq)
        self.assertEqual(deep, [yurl(A)])
        self.assertEqual(quick, [yurl(C)])

    def test_apply_probe_data(self) -> None:
        n = self.app._apply_probe_data(yurl("ddddddddddd"), {
            "title": "Album D", "duration": 900, "uploader": "Band",
            "chapters": [{"start_time": 0, "end_time": 300, "title": "One"},
                         {"start_time": 300, "end_time": 900, "title": "Two"}]})
        self.assertEqual(n, 2)
        self.assertEqual(self.app.url_chapters["ddddddddddd"]["items"][1],
                         {"time": 300.0, "title": "Two", "duration": "10:00"})
        self.assertEqual(self.app.url_meta["ddddddddddd"], {"title": "Album D", "duration": "15:00", "author": "Band"})
        n = self.app._apply_probe_data(yurl("eeeeeeeeeee"), {
            "duration": 1200, "description": "0:00 First\n10:00 Second"})
        self.assertEqual(n, 2)
        self.assertTrue(self.app.url_chapters["eeeeeeeeeee"]["virtual"])
        self.assertEqual(self.app._apply_probe_data(yurl("fffffffffff"), {"duration": 200}), 0)
        self.assertIn("fffffffffff", self.app.probed_urls)


class StatusLineChaptersTest(QueueCase):
    def test_status_line_shows_native_chapter_song_name_without_chapter_list(self) -> None:
        self.srv._set_pos(1)
        self.srv._set("chapter", 1)
        self.app.show_status()
        self.assertIn("Album B · ch 2/3 Track 2 · 1:40/6:40", self.output())
        self.assertEqual(self.app.card_key(self.app.mpv.props())[0], f"yt_{B}_ch1")

    def test_status_line_shows_virtual_description_chapter_song_name(self) -> None:
        self.srv.items[1]["chapters"] = []
        self.srv.chapter = None
        self.srv._set_pos(1)
        self.srv.props["time-pos"] = 120.0
        self.app.url_chapters[B]["virtual"] = True
        self.app.show_status()
        self.assertIn("Album B · ch 2/3 Track 2 · 2:00/6:40", self.output())


if __name__ == "__main__":
    unittest.main()
