"""Play log (`plays.jsonl`) and resume points (`resume.json`): small, bounded, local-only state."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from .config import atomic_write_text


MAX_PLAYS = 2000  # plays.jsonl keeps the newest N lines
MAX_RESUME = 100  # resume.json keeps the newest N entries
RESUME_MIN_POS = 30.0  # don't bother remembering the first 30 s
RESUME_END_GAP = 60.0  # within the last minute counts as finished


def load_plays(path: Path, limit: int = MAX_PLAYS) -> list[dict[str, Any]]:
    """Return the newest `limit` play records (oldest first); bad lines are skipped."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for ln in lines[-limit:]:
        try:
            rec = json.loads(ln)
        except ValueError:
            continue
        if isinstance(rec, dict) and isinstance(rec.get("url"), str) and rec["url"]:
            out.append(rec)
    return out


def append_play(path: Path, plays: list[dict[str, Any]], rec: dict[str, Any], limit: int = MAX_PLAYS) -> None:
    """Append `rec` to the log and to `plays`; compact the file once it grows 25% past `limit`."""
    plays.append(rec)
    try:
        if len(plays) > limit + limit // 4:
            del plays[:-limit]
            atomic_write_text(path, "".join(json.dumps(r) + "\n" for r in plays))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")
    except OSError:
        pass


def is_repeat(plays: list[dict[str, Any]], url: str, ch: int | None) -> bool:
    """True if the newest record is the same item (e.g. re-attaching to what is already playing)."""
    return bool(plays) and plays[-1].get("url") == url and plays[-1].get("ch") == ch


def ago(ts: Any, now: float | None = None) -> str:
    if not isinstance(ts, (int, float)):
        return ""
    sec = max(0, int((now if now is not None else time.time()) - ts))
    if sec < 60:
        return "just now"
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if sec >= size:
            return f"{sec // size}{unit} ago"
    return ""


def load_resume(path: Path) -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items()
            if isinstance(k, str) and isinstance(v, dict) and isinstance(v.get("pos"), (int, float))}


def save_resume(path: Path, store: dict[str, dict[str, Any]]) -> None:
    keep = sorted(store.items(), key=lambda kv: float(kv[1].get("ts") or 0), reverse=True)[:MAX_RESUME]
    try:
        atomic_write_text(path, json.dumps(dict(keep)))
    except OSError:
        pass


def update_resume(store: dict[str, dict[str, Any]], key: str, pos: Any, dur: Any, min_dur: float,
                  title: str | None = None) -> bool:
    """Record or clear the resume point for `key`; return True if `store` changed.

    Only media of at least `min_dur` seconds is tracked. A position in the first 30 s is ignored and
    one within the last minute clears the entry (the item was effectively finished).
    """
    if min_dur <= 0 or not isinstance(pos, (int, float)) or not isinstance(dur, (int, float)) or dur < min_dur:
        return False
    if pos >= dur - RESUME_END_GAP:
        return store.pop(key, None) is not None
    if pos < RESUME_MIN_POS:
        return False
    store[key] = {"pos": round(float(pos), 1), "ts": int(time.time()), **({"title": title} if title else {})}
    return True
