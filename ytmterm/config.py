"""config.json defaults, schema validation and atomic writes."""

from __future__ import annotations

import difflib
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Callable


DEFAULTS: dict[str, Any] = {
    "model": "gemini-4-hydrogen-low",
    "web": True,  # agent may use search_web for liner-notes facts
    "session": False,  # Session Mode: liner-notes card on every transition
    "auto_continue": "yt",  # "yt" (YouTube Mix, 0 tokens) | "dj" (agy shortlist) | False
    "radio": "yt",  # default radio builder: "yt" (0 tokens) | "dj" (AI-curated)
    "dedupe": "local",  # default dedupe mode: "local" (0 tokens) | "dj" (AI full-queue scan)
    "radio_size": 18,  # tracks per radio build (5-100); `radio N ...` overrides once
    "radio_skip_recent": 100,  # radio/up-next skip tracks among the last N plays (0 = this session only)
    "resume_min": 20,  # remember the position in items at least this many minutes long (0 = off)
    "dj_recent": 10,  # recent plays listed in DJ chat/up-next/radio prompts (0 = off; ~15 tokens each)
    "token_budget": 0,  # per-session DJ token budget: warn at 80%/100%, then pause automatic calls (0 = off)
    "auto_clean": True,  # delete temporary agy conversation after saving transcript locally
    "ytm_ctl": "",  # optional legacy helper path; "" = built-in search/play
    "mpv": "",  # "" = auto (PATH, common dirs, then Flatpak io.mpv.Mpv on Linux) | path | "flatpak"
    "ytdlp": "",  # "" = auto-detect
    "agy": "",  # "" = auto-detect; DJ features are disabled when agy is missing
    "socket": "",  # mpv IPC socket; "" = $YTM_MPV_SOCKET or /tmp/ytm-mpv.sock ($XDG_RUNTIME_DIR for Flatpak)
    "history_turns": 4,
    "debounce": 1.2,
    "print_timeout": "120s",
    "ipc_timeout": 1.0,  # seconds to wait for mpv replies before giving up (connection is kept)
}

# Accepted values per config key: a tuple of types, or a predicate for enum-like keys.
CONFIG_SCHEMA: dict[str, tuple[str, Callable[[Any], bool]]] = {
    "model": ("a string", lambda v: isinstance(v, str) and bool(v.strip())),
    "web": ("true or false", lambda v: isinstance(v, bool)),
    "session": ("true or false", lambda v: isinstance(v, bool)),
    "auto_continue": ('"yt", "dj" or false',
                      lambda v: v is False or v is True or (isinstance(v, str) and v.lower() in ("yt", "dj", "off"))),
    "radio": ('"yt" or "dj"', lambda v: isinstance(v, str) and v.lower() in ("yt", "dj")),
    "dedupe": ('"local" or "dj"', lambda v: isinstance(v, str) and v.lower() in ("local", "dj")),
    "radio_size": ("an integer 5-100", lambda v: isinstance(v, int) and not isinstance(v, bool) and 5 <= v <= 100),
    "radio_skip_recent": ("an integer >= 0", lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 0),
    "resume_min": ("a number of minutes >= 0", lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0),
    "dj_recent": ("an integer 0-50", lambda v: isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 50),
    "token_budget": ("an integer >= 0", lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 0),
    "auto_clean": ("true or false", lambda v: isinstance(v, bool)),
    "ytm_ctl": ("a path string", lambda v: isinstance(v, str)),
    "mpv": ('a path string or "flatpak"', lambda v: isinstance(v, str)),
    "socket": ("a path string", lambda v: isinstance(v, str)),
    "ytdlp": ("a path string", lambda v: isinstance(v, str)),
    "agy": ("a path string", lambda v: isinstance(v, str)),
    "history_turns": ("an integer >= 0", lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 0),
    "debounce": ("a number >= 0", lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0),
    "print_timeout": ('a duration string like "120s"', lambda v: isinstance(v, str) and bool(v.strip())),
    "ipc_timeout": ("a number > 0", lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0),
}


def load_config(path: Path) -> tuple[dict[str, Any], list[str]]:
    """Merge the user config over DEFAULTS; return (config, warnings). Bad values keep their default."""
    cfg = dict(DEFAULTS)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return cfg, []
    except OSError as exc:
        return cfg, [f"config: cannot read {path}: {exc.strerror or exc} — using defaults"]
    try:
        raw = json.loads(text)
    except ValueError as exc:
        where = f" (line {exc.lineno}, col {exc.colno})" if isinstance(exc, json.JSONDecodeError) else ""
        msg = exc.msg if isinstance(exc, json.JSONDecodeError) else str(exc)
        return cfg, [f"config: invalid JSON in {path}{where}: {msg} — using defaults"]
    if not isinstance(raw, dict):
        return cfg, [f"config: {path} must contain a JSON object — using defaults"]
    warnings: list[str] = []
    for key, val in raw.items():
        if key not in CONFIG_SCHEMA:
            close = difflib.get_close_matches(str(key), list(CONFIG_SCHEMA), n=1)
            hint = f" (did you mean '{close[0]}'?)" if close else ""
            warnings.append(f"config: unknown key '{key}'{hint} — ignored")
            continue
        expected, ok = CONFIG_SCHEMA[key]
        if not ok(val):
            warnings.append(f"config: '{key}' should be {expected}, got {json.dumps(val)} — using default "
                            f"{json.dumps(DEFAULTS[key])}")
            continue
        cfg[key] = val
    return cfg, warnings


def atomic_write_text(path: Path, text: str) -> None:
    """Write `text` to `path` via a temp file + os.replace so readers never see a partial file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
