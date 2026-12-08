"""Shared test helpers: module loader, isolated App fixture, and a fake mpv JSON-IPC server."""

from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"


sys.path.insert(0, str(ROOT))

from ytmterm import (cli, commands, config, doctor, ipc, jobs, notes, paths, player,  # noqa: E402
                     term, text, tools, youtube)
from ytmterm import app as app_pkg  # noqa: E402

term.USE_COLOR = False


class ModuleView:
    """Read-only view over the ytmterm modules, so tests can write `yt.find_bin`, `yt.App`, `yt.paths`.

    Patch state on the module that owns it (`yt.paths.CONFIG_PATH`, `yt.tools.BIN_DIRS`, `yt.jobs.Job`,
    `yt.term.SINK`); setting through the view raises so a patch can never silently miss.
    """

    def __init__(self, **modules: Any) -> None:
        object.__setattr__(self, "_modules", modules)

    def __getattr__(self, name: str) -> Any:
        mods = object.__getattribute__(self, "_modules")
        if name in mods:
            return mods[name]
        for mod in mods.values():
            if hasattr(mod, name):
                return getattr(mod, name)
        raise AttributeError(name)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError(f"patch {name!r} on its owning module (e.g. yt.paths / yt.tools / yt.jobs)")


yt = ModuleView(paths=paths, config=config, tools=tools, term=term, text=text, notes=notes, ipc=ipc, jobs=jobs,
                commands=commands, youtube=youtube, player=player, doctor_mod=doctor, cli=cli, app=app_pkg)


def yurl(vid: str) -> str:
    return f"https://www.youtube.com/watch?v={vid}"


# ───────────────────────────── fake mpv server ──────────────────────────────

class FakeMpvServer:
    """Minimal mpv JSON-IPC emulation over a Unix socket.

    Items: dicts with filename, optional title, duration, chapters [(time, title), ...].
    Every received command is appended to `self.log` for assertions.
    """

    def __init__(self, path: str, items: list[dict[str, Any]] | None = None) -> None:
        self.path = path
        self.lock = threading.RLock()
        self.log: list[list[Any]] = []
        self.items: list[dict[str, Any]] = []
        self.next_id = 1
        self.pos: int | None = None
        self.chapter: int | None = None
        self.quit = False
        self.closed = False
        self.delay = 0.0  # seconds to stall before each reply (simulates a slow/busy mpv)
        self.props: dict[str, Any] = {
            "pause": False, "volume": 50.0, "mute": False, "speed": 1.0,
            "loop-file": "no", "loop-playlist": "no", "keep-open": "no",
            "time-pos": 0.0, "eof-reached": False, "metadata": {},
        }
        self.conns: list[socket.socket] = []
        for it in items or []:
            self.add_item(**it)
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(path)
        self.srv.listen(4)
        threading.Thread(target=self._accept, daemon=True).start()

    # state ------------------------------------------------------------------
    @property
    def cur(self) -> dict[str, Any] | None:
        return self.items[self.pos] if self.pos is not None and 0 <= self.pos < len(self.items) else None

    def add_item(self, filename: str, title: str | None = None, duration: float | None = None,
                 chapters: list[tuple[float, str]] | None = None) -> None:
        with self.lock:
            self.items.append({"id": self.next_id, "filename": filename, "title": title,
                               "duration": duration, "chapters": list(chapters or [])})
            self.next_id += 1
            if self.pos is None:
                self._set_pos(0)

    def _set_pos(self, i: int | None) -> None:
        self.pos = i
        self.props["time-pos"] = 0.0
        cur = self.cur
        self.chapter = 0 if cur and cur["chapters"] else None

    def _get(self, name: str) -> Any:
        cur = self.cur
        if name == "playlist":
            out = []
            for i, it in enumerate(self.items):
                e: dict[str, Any] = {"filename": it["filename"], "id": it["id"]}
                if it["title"]:
                    e["title"] = it["title"]
                if i == self.pos:
                    e.update(current=True, playing=True)
                out.append(e)
            return out
        if name == "playlist-pos":
            return self.pos if self.pos is not None else -1
        if name == "playlist-count":
            return len(self.items)
        if cur is None and name in ("path", "media-title", "duration", "chapter-list", "chapters", "chapter"):
            return None
        if name == "path":
            return cur["filename"]
        if name == "media-title":
            return cur["title"] or cur["filename"]
        if name == "duration":
            return cur["duration"]
        if name == "chapter-list":
            return [{"time": t, "title": ti} for t, ti in cur["chapters"]]
        if name == "chapters":
            return len(cur["chapters"])
        if name == "chapter":
            return self.chapter
        if name == "chapter-metadata/title":
            if cur and self.chapter is not None and cur["chapters"]:
                return cur["chapters"][self.chapter][1]
            return None
        return self.props.get(name)

    def _set(self, name: str, val: Any) -> None:
        if name == "playlist-pos":
            self._set_pos(int(val))
        elif name == "chapter":
            cur = self.cur
            if cur and cur["chapters"]:
                self.chapter = int(val)
                self.props["time-pos"] = float(cur["chapters"][self.chapter][0])
        else:
            self.props[name] = val

    def handle(self, req: dict[str, Any]) -> dict[str, Any]:
        cmd = req.get("command") or []
        with self.lock:
            self.log.append(list(cmd))
            name = cmd[0] if cmd else None
            ok: dict[str, Any] = {"error": "success"}
            if name == "get_property":
                v = self._get(cmd[1])
                return {"error": "property unavailable"} if v is None else {"error": "success", "data": v}
            if name == "set_property":
                self._set(cmd[1], cmd[2])
                return ok
            if name == "observe_property":
                return ok
            if name == "loadfile":
                mode = cmd[2] if len(cmd) > 2 else "replace"
                if mode == "replace":
                    self.items, self.pos = [], None
                self.add_item(cmd[1])
                return ok
            if name == "playlist-remove":
                idx = int(cmd[1])
                if 0 <= idx < len(self.items):
                    self.items.pop(idx)
                    if self.pos is not None:
                        if idx < self.pos:
                            self.pos -= 1
                        elif idx == self.pos:
                            self._set_pos(min(self.pos, len(self.items) - 1) if self.items else None)
                    return ok
                return {"error": "invalid parameter"}
            if name == "cycle":
                self.props[cmd[1]] = not self.props.get(cmd[1])
                return ok
            if name == "seek":
                amt, mode = float(cmd[1]), (cmd[2] if len(cmd) > 2 else "relative")
                base = float(self.props.get("time-pos") or 0) if mode == "relative" else 0.0
                self.props["time-pos"] = max(0.0, base + amt)
                return ok
            if name == "quit":
                self.quit = True
                return ok
            return {"error": "invalid parameter"}

    # transport --------------------------------------------------------------
    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            if self.closed:
                conn.close()
                return
            self.conns.append(conn)
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        buf = b""
        while True:
            try:
                chunk = conn.recv(65536)
            except OSError:
                return
            if not chunk:
                return
            buf += chunk
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                try:
                    req = json.loads(raw)
                except ValueError:
                    continue
                if self.delay:
                    time.sleep(self.delay)
                resp = self.handle(req)
                resp["request_id"] = req.get("request_id", 0)
                try:
                    conn.sendall((json.dumps(resp) + "\n").encode())
                except OSError:
                    return
                if self.quit:
                    self.drop_clients()
                    return

    def push_event(self, event: dict[str, Any]) -> None:
        data = (json.dumps(event) + "\n").encode()
        for conn in list(self.conns):
            try:
                conn.sendall(data)
            except OSError:
                pass

    def drop_clients(self) -> None:
        for conn in list(self.conns):
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            conn.close()
        self.conns.clear()

    def close(self) -> None:
        self.closed = True
        try:
            self.srv.close()
        except OSError:
            pass
        self.drop_clients()

    def cmds(self, name: str) -> list[list[Any]]:
        with self.lock:
            return [c for c in self.log if c and c[0] == name]

    def sets(self, prop: str) -> list[Any]:
        return [c[2] for c in self.cmds("set_property") if c[1] == prop]


# ───────────────────────────── isolated app case ────────────────────────────

class IsolatedCase(unittest.TestCase):
    """Redirects all ytm-term state paths into a temp dir and captures emit() output."""

    PATH_ATTRS = {
        "CONFIG_PATH": "config.json", "HISTORY_PATH": "history", "TIP_INDEX_PATH": "tip_index",
        "SESSIONS_LOG_PATH": "agy-sessions.jsonl", "TRANSCRIPTS_DIR": "transcripts",
        "URL_CACHE_PATH": "url_cache.json", "PLAYLISTS_DIR": "playlists",
        "NOTES_DIR": "notes", "ACTIVE_QUEUE_PATH": "active_queue.json", "AGY_ERR_DIR": "agyerr",
        "BRAIN_DIR": "brain", "PLAYS_PATH": "plays.jsonl", "RESUME_PATH": "resume.json",
    }

    def setUp(self) -> None:
        # short dir: macOS limits Unix socket paths to ~104 bytes
        self.tmp = Path(tempfile.mkdtemp(prefix="ytmt", dir="/tmp" if os.path.isdir("/tmp") else None))
        self._saved = [(paths, a, getattr(paths, a)) for a in (*self.PATH_ATTRS, "SOCKET_PATH")]
        self._saved += [(tools, "BIN_DIRS", tools.BIN_DIRS), (term, "SINK", term.SINK)]
        for attr, rel in self.PATH_ATTRS.items():
            setattr(paths, attr, self.tmp / rel)
        paths.AGY_ERR_DIR.mkdir()
        # hermetic binary lookup: only tools a test puts in self.bin are found (same on macOS and Linux)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        tools.BIN_DIRS = ()
        self._saved_env = {k: os.environ.get(k) for k in ("PATH", "YTM_MPV_SOCKET", "XDG_RUNTIME_DIR")}
        os.environ["PATH"] = str(self.bin)
        os.environ.pop("YTM_MPV_SOCKET", None)
        self.sock_path = str(self.tmp / "mpv.sock")
        paths.SOCKET_PATH = self.sock_path
        self.out: list[str] = []
        term.SINK = self.out.append
        self.server: FakeMpvServer | None = None
        self.apps: list[Any] = []

    def tearDown(self) -> None:
        for app in self.apps:
            app.mpv.close()
            for fd in (app.wake_r, app.wake_w):
                try:
                    os.close(fd)
                except OSError:
                    pass
        if self.server:
            self.server.close()
        for mod, attr, val in self._saved:
            setattr(mod, attr, val)
        for key, val in self._saved_env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        shutil.rmtree(self.tmp, ignore_errors=True)

    def start_server(self, items: list[dict[str, Any]] | None = None) -> FakeMpvServer:
        self.server = FakeMpvServer(self.sock_path, items)
        return self.server

    def make_app(self, config: dict[str, Any] | None = None) -> Any:
        if config is not None:
            yt.CONFIG_PATH.write_text(json.dumps(config))
        app = yt.App()
        self.apps.append(app)
        return app

    def output(self) -> str:
        return "\n".join(self.out)
