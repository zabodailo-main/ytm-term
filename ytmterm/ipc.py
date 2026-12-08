"""mpv JSON-IPC client."""

from __future__ import annotations

import json
import os
import socket
import time
from collections import deque
from typing import Any


class Mpv:
    """Persistent mpv JSON-IPC connection: synchronous requests + observed events."""

    OBSERVED = ("playlist-pos", "media-title", "chapter", "eof-reached", "pause", "speed", "seek")
    STATUS_PROPS = ("media-title", "pause", "time-pos", "duration", "volume", "mute", "speed",
                    "loop-file", "loop-playlist",
                    "playlist-pos", "playlist-count", "chapter", "chapters", "chapter-metadata/title", "path")

    def __init__(self, path: str, timeout: float = 1.0) -> None:
        self.path = path
        self.timeout = timeout  # per request batch; a slow mpv yields partial results, not a disconnect
        self.sock: socket.socket | None = None
        self.buf = b""
        self.rid = 1000
        self.events: deque[dict[str, Any]] = deque()

    # connection -------------------------------------------------------------
    def connect(self) -> bool:
        self.close()
        if not os.path.exists(self.path):
            return False
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        except OSError:
            return False
        try:
            s.settimeout(1.0)
            s.connect(self.path)
        except OSError:
            s.close()  # stale socket file (mpv gone): don't leak the fd
            return False
        self.sock, self.buf = s, b""
        try:
            for i, prop in enumerate(self.OBSERVED, 1):
                self._send({"command": ["observe_property", i, prop]})
        except OSError:
            self.close()
            return False
        return True

    def ensure(self) -> bool:
        return self.sock is not None or self.connect()

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None

    def _dead(self) -> None:
        self.close()
        self.events.append({"event": "shutdown"})

    def _send(self, obj: dict[str, Any]) -> None:
        assert self.sock is not None
        self.sock.sendall((json.dumps(obj) + "\n").encode())

    def _lines(self) -> list[dict[str, Any]]:
        out = []
        while b"\n" in self.buf:
            raw, self.buf = self.buf.split(b"\n", 1)
            try:
                out.append(json.loads(raw))
            except ValueError:
                continue
        return out

    # events -----------------------------------------------------------------
    def pump(self) -> None:
        """Called when select() says the socket is readable."""
        if self.sock is None:
            return
        try:
            self.sock.settimeout(0.5)
            chunk = self.sock.recv(65536)
        except OSError:
            chunk = b""
        if not chunk:
            self._dead()
            return
        self.buf += chunk
        for msg in self._lines():
            if "event" in msg:
                self.events.append(msg)

    # requests ---------------------------------------------------------------
    def request_many(self, cmds: list[list[Any]], timeout: float | None = None) -> list[dict[str, Any] | None]:
        if not self.ensure():
            return [None] * len(cmds)
        ids = []
        try:
            payload = ""
            for cmd in cmds:
                self.rid += 1
                ids.append(self.rid)
                payload += json.dumps({"command": cmd, "request_id": self.rid}) + "\n"
            assert self.sock is not None
            self.sock.sendall(payload.encode())
            results: dict[int, dict[str, Any]] = {}
            deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
            while len(results) < len(ids):
                for msg in self._lines():
                    rid = msg.get("request_id")
                    if rid in ids:
                        results[rid] = msg
                    elif "event" in msg:
                        self.events.append(msg)
                if len(results) >= len(ids):
                    break
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                self.sock.settimeout(rem)
                try:
                    chunk = self.sock.recv(65536)
                except socket.timeout:
                    break  # mpv is slow, not gone: late replies are dropped by request_id later
                if not chunk:
                    self._dead()
                    break
                self.buf += chunk
            return [results.get(i) for i in ids]
        except OSError:
            self._dead()
            return [None] * len(cmds)

    def cmd(self, *args: Any) -> bool:
        r = self.request_many([list(args)])[0]
        return bool(r and r.get("error") == "success")

    def props(self, names: tuple[str, ...] = STATUS_PROPS) -> dict[str, Any]:
        res = self.request_many([["get_property", n] for n in names])
        return {n: (r.get("data") if r and r.get("error") == "success" else None) for n, r in zip(names, res)}

    def get(self, name: str) -> Any:
        return self.props((name,)).get(name)
