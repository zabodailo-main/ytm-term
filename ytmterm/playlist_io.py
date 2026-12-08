"""Playlist import/export formats: extended M3U and plain URL lists."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .text import fmt_time, parse_dur_sec


def to_m3u(sources: list[dict[str, Any]]) -> str:
    """Render saved-playlist sources as extended M3U (`#EXTINF:<seconds>,<title>` + URL)."""
    lines = ["#EXTM3U"]
    for src in sources:
        url = str(src.get("url") or "")
        if not url:
            continue
        title = re.sub(r"[\r\n]+", " ", str(src.get("title") or "")).strip()
        if title:
            secs = parse_dur_sec(src.get("duration"))
            lines.append(f"#EXTINF:{int(secs) if secs is not None else -1},{title}")
        lines.append(url)
    return "\n".join(lines) + "\n"


def parse_playlist_text(text: str, base: Path | None = None) -> list[dict[str, str]]:
    """Parse M3U / M3U8 / plain URL lists into `{url, title, duration}` entries.

    Accepts http(s) URLs and local media paths (relative paths resolve against `base` and must exist).
    `#EXTINF` titles and durations attach to the next entry; other `#` lines and junk are ignored.
    """
    out: list[dict[str, str]] = []
    title, dur = "", ""
    for raw in text.splitlines():
        ln = raw.strip().lstrip("\ufeff")
        if not ln:
            continue
        if ln.startswith("#"):
            m = re.match(r"#EXTINF:\s*(-?\d+(?:\.\d+)?)[^,]*,(.*)", ln, re.I)
            if m:
                secs = float(m.group(1))
                dur = fmt_time(secs) if secs > 0 else ""
                title = m.group(2).strip()
            continue
        if re.match(r"https?://\S+$", ln):
            url = ln
        else:
            p = Path(ln).expanduser()
            if not p.is_absolute() and base is not None:
                p = base / p
            if not p.is_file():
                title, dur = "", ""
                continue
            url = str(p.resolve())
        out.append({"url": url, "title": title, "duration": dur})
        title, dur = "", ""
    return out


def is_remote_playlist(spec: str) -> bool:
    """A YouTube (Music) playlist link that yt-dlp can flatten, e.g. `...playlist?list=PL...`."""
    return bool(re.match(r"https?://(?:www\.|m\.|music\.)?(?:youtube\.com|youtu\.be)/\S*[?&]list=[\w-]+", spec.strip()))
