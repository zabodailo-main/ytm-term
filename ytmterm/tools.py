"""External tools: running them, locating binaries, Flatpak mpv, socket and argv building."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import paths
from .paths import DEFAULT_SOCKET, HOME


def run_tool(argv: list[str], timeout: float) -> tuple[str, str | None]:
    """Run a helper binary; return (stdout, error). `error` names the failure class, else None.

    A non-zero exit that still produced stdout counts as success (yt-dlp --ignore-errors does this).
    """
    name = os.path.basename(argv[0]) if argv else "?"
    try:
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              errors="replace", timeout=timeout)
    except FileNotFoundError:
        return "", f"{name} not found (install it or set its path in {paths.CONFIG_PATH})"
    except PermissionError:
        return "", f"{name} is not executable"
    except subprocess.TimeoutExpired:
        return "", f"{name} timed out after {timeout:g}s"
    except OSError as exc:
        return "", f"{name} failed to start: {exc}"
    if proc.returncode != 0 and not proc.stdout.strip():
        tail = (proc.stderr or "").strip().splitlines()
        return proc.stdout, f"{name} exited {proc.returncode}" + (f": {tail[-1][:160]}" if tail else "")
    return proc.stdout, None


BIN_DIRS: tuple[Path, ...] = (
    HOME / ".local" / "bin",
    Path("/home/linuxbrew/.linuxbrew/bin"),
    Path("/opt/homebrew/bin"),
    Path("/usr/local/bin"),
    Path("/usr/bin"),
)
FLATPAK_MPV = "io.mpv.Mpv"


def _is_exe(path: str) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


def find_bin(name: str, configured: str = "") -> str | None:
    """Locate `name`: an explicit configured path/command wins, then PATH, then BIN_DIRS."""
    if configured:
        cand = os.path.expanduser(configured)
        if os.sep in cand:
            if _is_exe(cand):
                return cand
        elif shutil.which(cand):
            return shutil.which(cand)
    found = shutil.which(name)
    if found:
        return found
    for d in BIN_DIRS:
        cand = str(d / name)
        if _is_exe(cand):
            return cand
    return None


def flatpak_mpv_available() -> bool:
    flatpak = shutil.which("flatpak")
    if not flatpak:
        return False
    try:
        return subprocess.run([flatpak, "info", FLATPAK_MPV], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def resolve_mpv(configured: str = "") -> str | None:
    """Return a native mpv path, "flatpak" (Linux io.mpv.Mpv), or None."""
    if configured.strip().lower() == "flatpak":
        return "flatpak"
    native = find_bin("mpv", configured)
    if native:
        return native
    if sys.platform.startswith("linux") and flatpak_mpv_available():
        return "flatpak"
    return None


def xdg_runtime_dir() -> str:
    return os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"


def resolve_socket(configured: str, mpv_spec: str | None, current: str | None = None) -> str:
    """$YTM_MPV_SOCKET > config "socket" > $XDG_RUNTIME_DIR/ytm-mpv/sock for Flatpak mpv > current default."""
    current = paths.SOCKET_PATH if current is None else current
    if os.environ.get("YTM_MPV_SOCKET"):
        return os.environ["YTM_MPV_SOCKET"]
    if configured:
        return os.path.expanduser(configured)
    if mpv_spec == "flatpak" and current == DEFAULT_SOCKET:
        return os.path.join(xdg_runtime_dir(), "ytm-mpv", "sock")  # Flatpak has a private /tmp
    return current


def sidecar_path(sock: str, suffix: str) -> str:
    """pid/log file next to the socket; /tmp/ytm-mpv.sock -> /tmp/ytm-mpv.pid (same as ytm-ctl)."""
    p = Path(sock)
    return str(p.with_suffix(suffix)) if p.suffix else str(p) + suffix


def mpv_argv(mpv_spec: str, sock: str, ytdlp: str | None, urls: list[str]) -> list[str]:
    """Command line that starts a detached, audio-only mpv listening on `sock`."""
    common = ["--no-video", "--really-quiet", "--volume=50", f"--input-ipc-server={sock}",
              f"--log-file={sidecar_path(sock, '.log')}", "--ytdl=yes", "--ytdl-format=bestaudio/best"]
    if mpv_spec == "flatpak":
        sock_dir = os.path.dirname(sock)
        rt = xdg_runtime_dir().rstrip("/")
        share = ("xdg-run/" + os.path.relpath(sock_dir, rt) if sock_dir.startswith(rt + "/") else sock_dir) + ":create"
        # host yt-dlp paths are invisible inside the sandbox: let io.mpv.Mpv use its bundled yt-dlp
        return [shutil.which("flatpak") or "flatpak", "run", f"--filesystem={share}", FLATPAK_MPV, *common, *urls]
    hook = [f"--script-opts=ytdl_hook-ytdl_path={ytdlp}"] if ytdlp else []
    return [mpv_spec, *common, *hook, *urls]


def install_hint(tool: str) -> str:
    if sys.platform == "darwin":
        return f"install with: brew install {tool}"
    if tool == "mpv":
        return "install mpv via your package manager, Linuxbrew (brew install mpv) or Flatpak (io.mpv.Mpv)"
    if tool == "yt-dlp":
        return "install yt-dlp via pipx, Linuxbrew, or the standalone binary in ~/.local/bin"
    return f"install {tool} and make sure it is on PATH"
