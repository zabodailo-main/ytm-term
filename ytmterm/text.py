"""Pure text helpers: time/seek parsing, description tracklists, URL ids, JSON extraction."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qs, urlparse


def fmt_time(sec: Any) -> str:
    if not isinstance(sec, (int, float)):
        return "--:--"
    t = max(0, int(sec))
    h, r = divmod(t, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def parse_dur_sec(s: Any) -> float | None:
    if isinstance(s, (int, float)):
        return float(s)
    if not isinstance(s, str) or ":" not in s:
        return None
    try:
        total = 0.0
        for part in s.strip().split(":"):
            total = total * 60 + float(part)
        return total
    except ValueError:
        return None


_TS_RE = re.compile(r"(?<!\d)(\d{1,2}:[0-5]\d(?::[0-5]\d)?)(?!\d)")


def parse_desc_tracks(desc: Any, duration: float | None = None) -> list[dict[str, Any]]:
    """Extract timestamped tracklists (e.g. '1) 0:00 - Track') from a YouTube description."""
    if not isinstance(desc, str) or not desc.strip():
        return []
    raw_rows: list[tuple[float, str]] = []
    for line in desc.splitlines():
        s = line.strip()
        if not s:
            continue
        m = _TS_RE.search(s)
        if not m:
            continue
        t = parse_dur_sec(m.group(1))
        if t is None or t < 0 or (isinstance(duration, (int, float)) and duration > 0 and t >= duration):
            continue
        if raw_rows and t <= raw_rows[-1][0]:
            continue
        before = s[:m.start()].strip()
        after = s[m.end():].strip()
        # Strip range end timestamp like "0:00 - 4:46 Title"
        after = re.sub(r"^[-–—~to\s]*\d{1,2}:[0-5]\d(?::[0-5]\d)?\b", "", after).strip()
        # Strip closing bracket only when the timestamp itself was wrapped, e.g. "[02:30] Track"
        if before.endswith(("[", "(")) and after.startswith(("]", ")")):
            before = before[:-1]
            after = after[1:]
        # Clean track number prefixes (e.g. "1)", "01.", "#1") and separator punctuation
        before_clean = re.sub(r"^[\[(]?#?\d{1,3}[).:\]-]*\s*", "", before).strip(" -–—:|•")
        after_clean = after.strip(" -–—:|•")
        if after_clean and (not before_clean or before_clean.isdigit()):
            title = after_clean
        elif before_clean and not after_clean:
            title = before_clean
        else:
            title = f"{before_clean} {after_clean}".strip() if (before_clean and after_clean) else (after_clean or before_clean)
        title = re.sub(r"^[\[(]?#?\d{1,3}[).:\]-]+\s*", "", title).strip(" -–—:|•")
        if not title:
            continue
        raw_rows.append((t, title))
    if len(raw_rows) < 2 or raw_rows[0][0] > 120:
        return []
    out: list[dict[str, Any]] = []
    for idx, (t, title) in enumerate(raw_rows):
        t_next = raw_rows[idx + 1][0] if idx + 1 < len(raw_rows) else duration
        dur_str = fmt_time(t_next - t) if isinstance(t_next, (int, float)) and t_next >= t else ""
        out.append({"time": t, "title": title, "duration": dur_str or ""})
    return out


def parse_seek(spec: str) -> tuple[float, str]:
    s = spec.strip()
    if s.startswith(("+", "-")):
        return float(s), "relative"
    if ":" in s:
        parts = [float(p) for p in s.split(":")]
        total = 0.0
        for p in parts:
            total = total * 60 + p
        return total, "absolute"
    return float(s), "absolute"


def is_urlish(title: Any) -> bool:
    return not isinstance(title, str) or not title or title.startswith(("watch?", "http://", "https://"))


def short(s: Any, n: int) -> str:
    s = str(s or "")
    return s if len(s) <= n else s[: n - 1] + "…"


def video_id(url: str | None) -> str | None:
    if not url:
        return None
    p = urlparse(url)
    vid = parse_qs(p.query).get("v", [None])[0]
    if not vid and p.netloc.endswith("youtu.be"):
        vid = p.path.lstrip("/").split("/")[0] or None
    return vid if vid and re.fullmatch(r"[A-Za-z0-9_-]{6,32}", vid) else None


def clean_description(raw: Any, max_chars: int = 700) -> str | None:
    if not isinstance(raw, str):
        return None
    lines = []
    for ln in raw.splitlines():
        s = ln.strip()
        if not s or re.match(r"^(https?://|www\.)", s) or re.search(r"(instagram|facebook|twitter|patreon|discord|spotify|merch|subscribe)", s, re.I):
            continue
        lines.append(s)
    text = "\n".join(lines).strip()
    return (text[:max_chars] + " …") if len(text) > max_chars else (text or None)


def parse_json(out: str) -> Any:
    """Parse the first JSON array/object in `out`, skipping any log preamble; None if absent/invalid."""
    start = min([i for i in (out.find("["), out.find("{")) if i >= 0], default=-1)
    if start < 0:
        return None
    try:
        return json.loads(out[start:])
    except ValueError:
        return None
