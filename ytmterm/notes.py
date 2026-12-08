"""Liner-notes cache shared with the ytm-music skill (~/.cache/ytm-ctl/notes)."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from . import paths
from .config import atomic_write_text
from .text import video_id


def notes_key(url: str) -> str:
    """Same key scheme as ytm-ctl so album notes written by the skill are reused."""
    vid = video_id(url)
    return f"yt_{vid}" if vid else f"h_{hashlib.sha256(url.strip().encode()).hexdigest()[:16]}"


def notes_read(key: str) -> str | None:
    path = paths.NOTES_DIR / f"{key}.json"
    try:
        notes = json.loads(path.read_text(encoding="utf-8")).get("notes")
        return notes if isinstance(notes, str) and notes.strip() else None
    except (OSError, ValueError):
        return None


def notes_write(key: str, notes: str, label: str) -> None:
    try:
        paths.NOTES_DIR.mkdir(parents=True, exist_ok=True)
        payload = {"key": label, "updated_at": datetime.now(timezone.utc).isoformat(), "notes": notes.strip()}
        atomic_write_text(paths.NOTES_DIR / f"{key}.json", json.dumps(payload, indent=2))
    except OSError:
        pass
