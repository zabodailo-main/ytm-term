"""Detached mpv player lifecycle (launch / stop) shared with ytm-ctl's socket/pid/log layout."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import socket
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from .text import is_urlish
from .tools import mpv_argv, sidecar_path


# Run as `ytm-term --helper play ...` in a subprocess so slow mpv startup never blocks the select loop.
# Output contract matches `ytm-ctl play` ("ok" / "Error: ..." on stderr).


def _ipc_get(sock: str, prop: str, timeout: float = 1.0) -> Any:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(sock)
            s.sendall((json.dumps({"command": ["get_property", prop], "request_id": 1}) + "\n").encode())
            buf = b""
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                chunk = s.recv(65536)
                if not chunk:
                    return None
                buf += chunk
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    try:
                        msg = json.loads(raw)
                    except ValueError:
                        continue
                    if msg.get("request_id") == 1:
                        return msg.get("data") if msg.get("error") == "success" else None
    except OSError:
        return None
    return None


def _wait_until(cond: Callable[[], bool], timeout: float, step: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() >= deadline:
            return False
        time.sleep(step)
    return True


def _pid_alive(pid: int) -> bool:
    try:  # reap it if it's our own exited child (a zombie still answers kill 0)
        if os.waitpid(pid, os.WNOHANG)[0] == pid:
            return False
    except ChildProcessError:
        pass
    except OSError:
        pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True  # exists but not ours
    return True


def stop_existing_player(sock: str) -> None:
    """Quit the mpv on `sock` (IPC, then pid file) and remove stale socket/pid files."""
    pid_path = Path(sidecar_path(sock, ".pid"))
    try:
        pid: int | None = int(pid_path.read_text().strip())
    except (OSError, ValueError):
        pid = None
    if os.path.exists(sock):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(1.0)
                s.connect(sock)
                s.sendall(b'{"command":["quit"]}\n')
            # mpv removes its socket on exit; don't wait longer than needed
            _wait_until(lambda: not os.path.exists(sock) and (pid is None or not _pid_alive(pid)), 1.0)
        except OSError:
            pass
    if pid is not None and _pid_alive(pid):
        try:
            os.kill(pid, signal.SIGTERM)
            _wait_until(lambda: not _pid_alive(pid), 1.0)
        except OSError:
            pass
    for leftover in (pid_path, Path(sock)):
        try:
            leftover.unlink(missing_ok=True)
        except OSError:
            pass


def launch_player(mpv_spec: str, sock: str, ytdlp: str | None, urls: list[str],
                  ready_timeout: float = 8.0, title_timeout: float = 8.0) -> None:
    """Replace any running player with a detached mpv on `sock`; raise RuntimeError on failure."""
    stop_existing_player(sock)
    os.makedirs(os.path.dirname(sock) or ".", exist_ok=True)
    argv = mpv_argv(mpv_spec, sock, ytdlp, urls)
    try:
        with open(os.devnull, "r+b") as devnull:
            proc = subprocess.Popen(argv, stdin=devnull, stdout=devnull, stderr=devnull, start_new_session=True)
    except OSError as exc:
        raise RuntimeError(f"cannot start {argv[0]}: {exc}") from exc
    try:
        Path(sidecar_path(sock, ".pid")).write_text(f"{proc.pid}\n")
    except OSError:
        pass
    log = sidecar_path(sock, ".log")

    def fail(msg: str) -> None:
        if proc.poll() is None:  # never leave a half-started player behind
            proc.kill()
        proc.wait()
        with contextlib.suppress(OSError):
            os.unlink(sidecar_path(sock, ".pid"))
        raise RuntimeError(msg)

    deadline = time.monotonic() + ready_timeout
    while True:
        if proc.poll() is not None:
            fail(f"mpv exited early (code {proc.returncode}); see {log}")
        if os.path.exists(sock) and _ipc_get(sock, "pid") is not None:
            break
        if time.monotonic() >= deadline:
            fail(f"mpv did not open {sock} within {ready_timeout:g}s; see {log}")
        time.sleep(0.1)
    deadline = time.monotonic() + title_timeout  # let ytdl_hook resolve the real title (best effort)
    while time.monotonic() < deadline and proc.poll() is None:
        title = _ipc_get(sock, "media-title")
        if isinstance(title, str) and title and not is_urlish(title) and not title.startswith("watch?"):
            break
        time.sleep(0.2)
    if proc.poll() is not None:
        fail(f"mpv exited early (code {proc.returncode}); see {log}")
    proc.returncode = 0  # detached on purpose: outlives this helper, so don't warn about not waiting on it
