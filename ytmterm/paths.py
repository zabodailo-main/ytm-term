"""State/cache file locations and the mpv socket. Patchable: always use `paths.X` outside this module."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


APP_DIR = Path(__file__).resolve().parent.parent  # repo root: README, agent files
SCRIPT_PATH = APP_DIR / "ytm-term"  # the launcher; re-executed for `--helper` subprocesses
HOME = Path.home()
CONFIG_PATH = HOME / ".config" / "ytm-term" / "config.json"
HISTORY_PATH = HOME / ".config" / "ytm-term" / "history"
TIP_INDEX_PATH = HOME / ".config" / "ytm-term" / "tip_index"
SESSIONS_LOG_PATH = HOME / ".config" / "ytm-term" / "agy-sessions.jsonl"
TRANSCRIPTS_DIR = HOME / ".config" / "ytm-term" / "transcripts"
MAX_TRANSCRIPTS = 50
URL_CACHE_PATH = HOME / ".config" / "ytm-term" / "url_cache.json"
MAX_URL_CACHE = 200
PLAYLISTS_DIR = HOME / ".config" / "ytm-term" / "playlists"
PLAYS_PATH = HOME / ".config" / "ytm-term" / "plays.jsonl"  # play history (`hist`); `history` is readline's
RESUME_PATH = HOME / ".config" / "ytm-term" / "resume.json"
BRAIN_DIR = HOME / ".gemini" / "antigravity-cli" / "brain"
NOTES_DIR = HOME / ".cache" / "ytm-ctl" / "notes"  # shared with the ytm-music skill
DEFAULT_SOCKET = "/tmp/ytm-mpv.sock"  # same socket as ytm-ctl / the ytm-music skill
SOCKET_PATH = os.environ.get("YTM_MPV_SOCKET", DEFAULT_SOCKET)


def active_queue_path(sock: str) -> Path:
    return HOME / ".config" / "ytm-term" / (
        "active_queue.json" if sock == DEFAULT_SOCKET else f"active_queue_{Path(sock).stem}.json")


ACTIVE_QUEUE_PATH = active_queue_path(SOCKET_PATH)
AGY_ERR_DIR = Path(tempfile.gettempdir())  # per-run `ytm-term-agy-*.err` files live here
