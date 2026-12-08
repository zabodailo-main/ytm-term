"""`ytm-term --doctor`: environment checks."""

from __future__ import annotations

import os
import sys

from . import paths
from .config import load_config
from .paths import SCRIPT_PATH
from .player import _ipc_get
from .term import bold, dim, green, readline, red, yellow
from .tools import FLATPAK_MPV, find_bin, install_hint, resolve_mpv, resolve_socket, run_tool


def _tool_version(argv: list[str]) -> str:
    out, err = run_tool(argv, 10)
    return err or (out.strip().splitlines() or ["?"])[0][:70]


def doctor() -> int:
    """Print an environment report; return 0 when everything required for playback is present."""
    ok_mark, bad_mark, opt_mark = green("✓"), red("✗"), yellow("–")
    problems = 0

    def line(mark: str, label: str, detail: str) -> None:
        print(f"  {mark} {label:<10} {detail}")

    print(bold("ytm-term doctor") + dim(f"  ({sys.platform}, {SCRIPT_PATH})"))
    py_ok = sys.version_info >= (3, 9)
    line(ok_mark if py_ok else bad_mark, "python", sys.version.split()[0] + ("" if py_ok else " (3.9+ required)"))
    problems += not py_ok
    cfg, warnings = load_config(paths.CONFIG_PATH)
    line(ok_mark if not warnings else opt_mark, "config",
         f"{paths.CONFIG_PATH}" + ("" if paths.CONFIG_PATH.exists() else " (not present; defaults)"))
    for w in warnings:
        print(f"      {yellow(w)}")
    mpv = resolve_mpv(str(cfg["mpv"]))
    if mpv == "flatpak":
        line(ok_mark, "mpv", f"Flatpak {FLATPAK_MPV}")
    elif mpv:
        line(ok_mark, "mpv", f"{mpv}  {dim(_tool_version([mpv, '--version']))}")
    else:
        line(bad_mark, "mpv", f"not found — {install_hint('mpv')}")
        problems += 1
    ytdlp = find_bin("yt-dlp", str(cfg["ytdlp"]))
    if ytdlp:
        line(ok_mark, "yt-dlp", f"{ytdlp}  {dim(_tool_version([ytdlp, '--version']))}")
    else:
        line(bad_mark, "yt-dlp", f"not found — {install_hint('yt-dlp')}")
        problems += 1
    agy = find_bin("agy", str(cfg["agy"]))
    line(ok_mark if agy else opt_mark, "agy", agy or "not found (optional) — DJ commands disabled; 0-token playback works")
    ctl = str(cfg["ytm_ctl"])
    if ctl:
        ctl_ok = os.path.isfile(os.path.expanduser(ctl))
        line(ok_mark if ctl_ok else opt_mark, "ytm-ctl", ctl if ctl_ok else f"{ctl} missing — using built-in helper")
    else:
        line(ok_mark, "ytm-ctl", "not needed (built-in search/play)")
    sock = resolve_socket(str(cfg["socket"]), mpv)
    if os.path.exists(sock):
        pid = _ipc_get(sock, "pid")
        line(ok_mark if pid is not None else opt_mark, "socket",
             f"{sock} — " + (f"player running (pid {pid})" if pid is not None else "stale (no player answering)"))
    else:
        sock_dir = os.path.dirname(sock) or "."
        writable = os.access(sock_dir, os.W_OK) or not os.path.exists(sock_dir)
        line(ok_mark if writable else bad_mark, "socket", f"{sock} — no player running"
             + ("" if writable else f" ({sock_dir} not writable)"))
        problems += not writable
    if len(sock.encode()) > 100:
        print(f"      {yellow('socket path is long; macOS limits Unix socket paths to ~104 bytes')}")
    state = paths.CONFIG_PATH.parent
    try:
        state.mkdir(parents=True, exist_ok=True)
        state_ok = os.access(state, os.W_OK)
    except OSError:
        state_ok = False
    line(ok_mark if state_ok else bad_mark, "state", f"{state}" + ("" if state_ok else " not writable"))
    problems += not state_ok
    if readline is None:
        line(opt_mark, "readline", "unavailable (no line editing / Tab completion)")
    else:
        backend = getattr(readline, "backend", None)  # Python 3.13+
        libedit = backend == "editline" or "libedit" in (getattr(readline, "__doc__", "") or "")
        flavor = "libedit" if libedit else "GNU readline"
        line(ok_mark, "readline", flavor)
    print(green("ready") if not problems else red(f"{problems} problem(s) found"))
    return 0 if not problems else 1
