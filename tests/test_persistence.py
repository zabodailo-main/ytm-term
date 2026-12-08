"""Persistence: URL cache, saved playlists, active queue — including on-disk format compatibility.

Fixtures in tests/fixtures/*_v1.json mirror the formats written by existing installs; they must
keep loading unchanged (playlists/caches copied between machines depend on it).
"""

from __future__ import annotations

import json
import shutil
import unittest
from unittest import mock

from helpers import FIXTURES, IsolatedCase, yt, yurl

A, B = "aaaaaaaaaaa", "bbbbbbbbbbb"
B_CHAPTERS = [(0.0, "Track 1"), (100.0, "Track 2"), (250.0, "Track 3")]


class UrlCacheTest(IsolatedCase):
    def test_v1_fixture_loads(self) -> None:
        shutil.copy(FIXTURES / "url_cache_v1.json", yt.URL_CACHE_PATH)
        app = self.make_app()
        self.assertEqual(app.url_meta[A], {"title": "Song A", "duration": "3:20", "author": "Artist A"})
        self.assertEqual(len(app.url_chapters[B]["items"]), 3)
        self.assertFalse(app.url_chapters[B]["virtual"])
        self.assertTrue(app.url_chapters["eeeeeeeeeee"]["virtual"])
        self.assertEqual(app.probed_urls, {A, B})
        self.assertEqual(app.url_ts["/music/local.mp3"], 0.0)

    def test_roundtrip_is_bounded_to_most_recent(self) -> None:
        app = self.make_app()
        for i, k in enumerate(("k1", "k2", "k3")):
            app._remember_meta(k, title=f"T{i}")
            app.url_ts[k] = 100.0 + i
        with mock.patch.object(yt.paths, "MAX_URL_CACHE", 2):
            app._save_url_cache()
        reloaded = self.make_app()
        self.assertEqual(set(reloaded.url_meta), {"k2", "k3"})
        self.assertEqual(reloaded.url_meta["k3"], {"title": "T2"})

    def test_corrupt_or_odd_cache_is_ignored(self) -> None:
        yt.URL_CACHE_PATH.write_text("{truncated")
        self.assertEqual(self.make_app().url_meta, {})
        yt.URL_CACHE_PATH.write_text(json.dumps({"ok": {"meta": {"title": "x", "n": 1}}, "bad": [1]}))
        app = self.make_app()
        self.assertEqual(app.url_meta, {"ok": {"title": "x"}})

    def test_remember_meta_skips_placeholders(self) -> None:
        app = self.make_app()
        app._remember_meta(yurl(A), title="watch?v=x", duration="--:--")
        self.assertEqual(app.url_meta[A], {})
        app._remember_meta(yurl(A), title="Real", duration="NA", author="Me")
        self.assertEqual(app.url_meta[A], {"title": "Real", "author": "Me"})


class ActiveQueueTest(IsolatedCase):
    def test_v1_fixture_restores_on_matching_playlist(self) -> None:
        self.start_server([
            {"filename": yurl(A), "title": "Song A", "duration": 200.0},
            {"filename": yurl(B), "title": "Album B", "duration": 400.0, "chapters": B_CHAPTERS},
        ])
        shutil.copy(FIXTURES / "url_cache_v1.json", yt.URL_CACHE_PATH)
        shutil.copy(FIXTURES / "active_queue_v1.json", yt.ACTIVE_QUEUE_PATH)
        app = self.make_app()
        app.mpv.connect()
        app._restore_active_queue()
        self.assertTrue(app.shuffled)
        self.assertEqual(app.removed_items, {(2, 1)})
        vq, _ = app._sync_queue()
        self.assertEqual([x["key"] for x in vq], [(2, 2), (1, None), (2, 0)])
        self.assertEqual(self.server.sets("keep-open"), ["always"])

    def test_empty_playlist_clears_file(self) -> None:
        self.start_server()
        yt.ACTIVE_QUEUE_PATH.write_text("{}")
        app = self.make_app()
        app.mpv.connect()
        app._save_active_queue()
        self.assertFalse(yt.ACTIVE_QUEUE_PATH.exists())


class PlaylistTest(IsolatedCase):
    def install_fixture(self) -> None:
        yt.PLAYLISTS_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy(FIXTURES / "playlist_v1.json", yt.PLAYLISTS_DIR / "fixture_mix.json")

    def test_slug(self) -> None:
        self.assertEqual(yt.App._playlist_slug("  My Chill / Mix!! "), "my_chill_mix")
        self.assertEqual(yt.App._playlist_slug("???"), "playlist")

    def test_read_and_resolve(self) -> None:
        self.install_fixture()
        (yt.PLAYLISTS_DIR / "newer.json").write_text(json.dumps(
            {"name": "Newer", "updated_at": "2026-12-05 00:00:00", "sources": []}))
        (yt.PLAYLISTS_DIR / "broken.json").write_text("{nope")
        (yt.PLAYLISTS_DIR / "other.json").write_text(json.dumps({"name": "no sources"}))
        app = self.make_app()
        self.assertEqual([p["name"] for p in app._read_playlists()], ["Newer", "Fixture Mix"])
        self.assertEqual(app._resolve_playlist("2")["name"], "Fixture Mix")
        self.assertEqual(app._resolve_playlist("fixture mix")["name"], "Fixture Mix")
        self.assertEqual(app._resolve_playlist("Fixture_Mix")["name"], "Fixture Mix")
        self.assertIsNone(app._resolve_playlist("9"))
        self.assertIsNone(app._resolve_playlist("missing"))

    def load_into_fresh_mpv(self, app, start_id: int) -> None:
        """Simulate start_play() having (re)loaded the playlist URLs with new mpv entry ids."""
        srv = self.server
        srv.items, srv.pos, srv.next_id = [], None, start_id
        srv.add_item(yurl(A), title="Song A", duration=200.0)
        srv.add_item(yurl(B), title="Album B", duration=400.0, chapters=B_CHAPTERS)
        app.after_play_fn()

    def test_v1_fixture_loads_with_order_and_removals(self) -> None:
        self.install_fixture()
        self.start_server()
        app = self.make_app()
        app.start_play = mock.Mock()
        app.load_playlist("Fixture Mix")
        args, kwargs = app.start_play.call_args
        self.assertEqual(args[0], yurl(A))
        self.assertEqual(kwargs["extra_urls"], [yurl(B)])
        self.assertIn(B, app.url_chapters)
        self.assertEqual(app.probed_urls, {A, B})
        self.load_into_fresh_mpv(app, start_id=10)
        self.assertEqual(app.removed_items, {(11, 1)})
        self.assertEqual(app.queue_order, [(11, 2), (10, None), (11, 0)])
        self.assertTrue(app.shuffled)

    def test_save_then_load_roundtrip(self) -> None:
        srv = self.start_server([
            {"filename": yurl(A), "title": "Song A", "duration": 200.0},
            {"filename": yurl(B), "title": "Album B", "duration": 400.0, "chapters": B_CHAPTERS},
        ])
        app = self.make_app()
        app.url_chapters[B] = {"virtual": False, "items": [
            {"time": t, "title": ti, "duration": ""} for t, ti in B_CHAPTERS]}
        app.mpv.connect()
        app.removed_items = {(2, 0)}
        app.queue_order = [(2, 2), (1, None), (2, 1)]
        app.shuffled = True
        app.save_playlist("Road Trip")
        data = json.loads((yt.PLAYLISTS_DIR / "road_trip.json").read_text())
        self.assertEqual(data["name"], "Road Trip")
        self.assertEqual([s["url"] for s in data["sources"]], [yurl(A), yurl(B)])
        self.assertEqual(data["removed_items"], [[1, 0]])
        self.assertEqual(data["queue_order"], [[1, 2], [0, None], [1, 1]])
        self.assertEqual(data["tracks_count"], 3)
        self.assertIn("saved playlist 'Road Trip'", self.output())

        fresh = self.make_app()
        fresh.start_play = mock.Mock()
        fresh.mpv.connect()
        fresh.load_playlist("road trip")
        self.assertIsNotNone(srv)
        self.load_into_fresh_mpv(fresh, start_id=20)
        self.assertEqual(fresh.removed_items, {(21, 0)})
        self.assertEqual(fresh.queue_order, [(21, 2), (20, None), (21, 1)])

    def test_save_requires_playback_and_remove_deletes(self) -> None:
        app = self.make_app()
        app.save_playlist("x")
        self.assertIn("nothing playing", self.output())
        self.install_fixture()
        app.remove_playlist("1")
        self.assertFalse((yt.PLAYLISTS_DIR / "fixture_mix.json").exists())
        app.remove_playlist("1")
        self.assertIn("not found", self.output())


if __name__ == "__main__":
    unittest.main()
