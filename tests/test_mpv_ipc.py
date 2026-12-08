"""mpv JSON-IPC client (`Mpv`) against the fake mpv server."""

from __future__ import annotations

import time
import unittest

from helpers import IsolatedCase, yt, yurl


class MpvIpcTest(IsolatedCase):
    def test_connect_fails_without_socket(self) -> None:
        m = yt.Mpv(self.sock_path)
        self.assertFalse(m.connect())
        self.assertFalse(m.ensure())
        self.assertEqual(m.props(("volume",)), {"volume": None})

    def test_connect_observes_properties(self) -> None:
        srv = self.start_server([{"filename": yurl("aaaaaaaaaaa"), "title": "Song"}])
        m = yt.Mpv(self.sock_path)
        self.assertTrue(m.connect())
        m.props(("volume",))  # round-trip guarantees observe requests were processed
        observed = [c[2] for c in srv.cmds("observe_property")]
        self.assertEqual(tuple(observed), yt.Mpv.OBSERVED)
        m.close()

    def test_props_cmd_and_errors(self) -> None:
        self.start_server([{"filename": yurl("aaaaaaaaaaa"), "title": "Song", "duration": 200.0}])
        m = yt.Mpv(self.sock_path)
        p = m.props(("media-title", "duration", "volume", "chapter"))
        self.assertEqual(p, {"media-title": "Song", "duration": 200.0, "volume": 50.0, "chapter": None})
        self.assertTrue(m.cmd("set_property", "volume", 70))
        self.assertEqual(m.get("volume"), 70)
        self.assertFalse(m.cmd("no-such-command"))
        m.close()

    def test_events_are_queued_by_pump_and_requests(self) -> None:
        srv = self.start_server([{"filename": yurl("aaaaaaaaaaa")}])
        m = yt.Mpv(self.sock_path)
        m.connect()
        m.props(("volume",))
        srv.push_event({"event": "property-change", "name": "pause", "data": True})
        # request_many must keep interleaved events instead of dropping them
        m.props(("volume",))
        deadline = time.monotonic() + 1
        while not m.events and time.monotonic() < deadline:
            m.pump()
        self.assertEqual(m.events[0]["name"], "pause")
        m.close()

    def test_server_disconnect_emits_shutdown(self) -> None:
        srv = self.start_server([{"filename": yurl("aaaaaaaaaaa")}])
        m = yt.Mpv(self.sock_path)
        m.connect()
        m.props(("volume",))
        srv.drop_clients()
        m.pump()
        self.assertIsNone(m.sock)
        self.assertEqual(m.events[-1], {"event": "shutdown"})

    def test_reconnects_after_restart(self) -> None:
        srv = self.start_server([{"filename": yurl("aaaaaaaaaaa")}])
        m = yt.Mpv(self.sock_path)
        m.connect()
        m.props(("volume",))
        srv.drop_clients()
        m.pump()
        self.assertIsNone(m.sock)
        self.assertTrue(m.ensure())
        self.assertEqual(m.get("playlist-count"), 1)
        m.close()


if __name__ == "__main__":
    unittest.main()
