"""YouTube via yt-dlp: search (album ranking) and search-output classification."""

from __future__ import annotations

from typing import Any

from .text import parse_json
from .tools import run_tool


def search_outcome(rc: int, out: str) -> tuple[list[dict[str, Any]], str | None]:
    """Classify search helper output (built-in or ytm-ctl): (results, error). Empty results + no error means "no results"."""
    lines = [ln.strip() for ln in out.strip().splitlines() if ln.strip()]
    if rc != 0:
        if lines and "No playable video results" in lines[-1]:  # legacy ytm-ctl reports "no results" as an error
            return [], None
        return [], (lines[-1][:200] if lines else f"search exited {rc}")
    res = parse_json(out)
    if res is None:
        return [], (f"unexpected search output: {lines[-1][:120]}" if lines else None)
    if not isinstance(res, list):
        return [], "unexpected search output (not a result list)"
    return [r for r in res if isinstance(r, dict) and r.get("url")], None


def normalize_search_query(target: str, count: int) -> tuple[str, int]:
    """Strip ytsearch/ytmsearch[N]: prefixes; return (query, count)."""
    query = target.strip()
    for prefix in ("ytmsearch", "ytsearch"):
        if query.startswith(prefix):
            num, sep, rest = query[len(prefix):].partition(":")
            if sep and (num == "" or num.isdigit()):
                count = max(1, int(num)) if num.isdigit() else count
                query = rest.strip()
                break
    return query, count


def search_youtube(ytdlp: str, query: str, count: int, prefer_chapters: bool = False) -> list[dict[str, Any]]:
    """yt-dlp search -> [{title, duration, url[, has_chapters]}]; raises RuntimeError on tool failure."""
    query, count = normalize_search_query(query, count)
    if not query:
        raise RuntimeError("empty search query")
    if prefer_chapters:  # full extraction so chaptered (album) uploads can be ranked first
        out, err = run_tool([ytdlp, "--no-warnings", "--ignore-errors", "--print",
                             "%(title)s\t%(duration_string)s\t%(webpage_url)s\t%(chapters.0.title)s",
                             f"ytsearch{max(count + 2, 4)}:{query}"], 60)
        if err:
            raise RuntimeError(err)
        chaptered: list[dict[str, Any]] = []
        plain: list[dict[str, Any]] = []
        seen: set[str] = set()
        for ln in out.splitlines():
            parts = ln.split("\t", 3)
            if len(parts) < 3 or "/watch?" not in parts[2] or parts[2].strip() in seen:
                continue
            url = parts[2].strip()
            seen.add(url)
            has_ch = len(parts) > 3 and parts[3].strip() not in ("", "NA")
            rec = {"title": parts[0].strip(), "duration": parts[1].strip(), "url": url, "has_chapters": has_ch}
            (chaptered if has_ch else plain).append(rec)
        if chaptered or plain:
            return (chaptered + plain)[:count]
    out, err = run_tool([ytdlp, "--flat-playlist", "--no-warnings", "--print",
                         "%(title)s\t%(duration_string)s\t%(url)s", f"ytsearch{max(count + 3, 5)}:{query}"], 30)
    if err:
        raise RuntimeError(err)
    results = []
    for ln in out.splitlines():
        parts = ln.split("\t", 2)
        if len(parts) == 3 and "/watch?" in parts[2]:
            results.append({"title": parts[0].strip(), "duration": parts[1].strip(), "url": parts[2].strip()})
    return results[:count]
