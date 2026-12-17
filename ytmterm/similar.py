"""Fuzzy "same track, different upload" matching for queue items (pure helpers, no I/O)."""

from __future__ import annotations

import re
from typing import Any

from .text import parse_dur_sec

# Brackets that only describe the upload ("(Official Video)", "[HD]"), never the music itself.
_NOISE = re.compile(
    r"[(\[][^)\]]*\b(?:official|audio|video|lyrics?|visuali[sz]er|hd|hq|4k|remaster(?:ed)?|full album)\b[^)\]]*[)\]]",
    re.I)
_TRACK_NO = re.compile(r"^\s*(?:track\s*)?\d{1,3}\s*[.):\-]\s*", re.I)  # "01. ", "7) ", "03 - "
SEP = " · "  # joins the album prefix and the chapter title in the flattened queue


def _words(s: str) -> list[str]:
    return re.sub(r"[\W_]+", " ", _NOISE.sub(" ", s).casefold()).split()


def split_item(title: str) -> tuple[frozenset[str], str]:
    """(album words, track words) for a queue title; plain items have no album part."""
    album, sep, track = str(title).partition(SEP)
    if not sep:
        return frozenset(), " ".join(_words(album))
    return frozenset(_words(album)), " ".join(_words(_TRACK_NO.sub("", track)))


def _same_album(a: frozenset[str], b: frozenset[str]) -> bool:
    return a <= b or b <= a or len(a & b) / len(a | b) >= 0.5


def _prefix_in_album(full: str, short_trk: str, alb: frozenset[str]) -> bool:
    """True when `full` is '<artist/album words> <short_trk>' and those leading words come from `alb`."""
    if not short_trk or not full.endswith(" " + short_trk):
        return False
    prefix = frozenset(full[: -len(short_trk)].split())
    return bool(prefix) and prefix <= alb


def _same_track(alb_a: frozenset[str], trk_a: str, alb_b: frozenset[str], trk_b: str) -> bool:
    if not trk_a or not trk_b:
        return False
    if alb_a and alb_b:
        if not _same_album(alb_a, alb_b):
            return False
        pool = alb_a | alb_b
        return trk_a == trk_b or _prefix_in_album(trk_a, trk_b, pool) or _prefix_in_album(trk_b, trk_a, pool)
    if not alb_a and not alb_b:
        return trk_a == trk_b
    return _prefix_in_album(trk_b, trk_a, alb_a) if alb_a else _prefix_in_album(trk_a, trk_b, alb_b)


def _close_duration(a: Any, b: Any) -> bool:
    da, db = parse_dur_sec(a), parse_dur_sec(b)
    if da is None or db is None:
        return False
    return abs(da - db) <= max(8.0, 0.03 * max(da, db))


def is_lookalike(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """True when two queue items from different sources look like the same recording."""
    if a["id"] == b["id"]:
        return False
    (alb_a, trk_a), (alb_b, trk_b) = split_item(a["title"]), split_item(b["title"])
    return _same_track(alb_a, trk_a, alb_b, trk_b) and _close_duration(a.get("duration"), b.get("duration"))


def find_lookalikes(vq: list[dict[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """(dropped, kept) pairs: the playing item is always kept, else the earliest in queue order."""
    order = sorted(vq, key=lambda x: not x.get("current"))  # stable: current first, then queue order
    kept: list[dict[str, Any]] = []
    out: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for it in order:
        twin = next((k for k in kept if is_lookalike(it, k)), None)
        if twin is None:
            kept.append(it)
        else:
            out.append((it, twin))
    out.sort(key=lambda pair: vq.index(pair[0]))
    return out


_SPAN_RE = re.compile(r"#?(\d+)\s*(?:(?:-|\.\.|–)\s*#?(\d+))?")


def parse_index_spec(spec: str, max_len: int) -> list[int]:
    """Parse '13-24', '3, 5, 7-9', '#4' into unique in-range 0-based indices."""
    if max_len <= 0:
        return []
    seen: set[int] = set()
    out: list[int] = []
    for tok in re.split(r"[,\s]+", spec.strip()):
        if not tok:
            continue
        m = _SPAN_RE.fullmatch(tok)
        if not m:
            continue
        a = int(m.group(1))
        b = int(m.group(2)) if m.group(2) is not None else a
        lo, hi = (a, b) if a <= b else (b, a)
        for idx in range(lo, hi + 1):
            if 0 <= idx < max_len and idx not in seen:
                seen.add(idx)
                out.append(idx)
    return out


def parse_dj_drops(resp: str, max_len: int) -> tuple[bool, list[tuple[list[int], list[int], str]]]:
    """Parse `>> drop <idxs> [-- <kept>: <reason>]` / `>> nodupes` lines from agy.

    Returns `(recognized, groups)` where each group is `(drop_idxs, kept_idxs, reason)`.
    """
    recognized = False
    groups: list[tuple[list[int], list[int], str]] = []
    for raw in resp.splitlines():
        s = raw.strip()
        if s.startswith(">>"):
            s = s[2:].strip()
        low = s.lower()
        if low in ("nodupes", "no_dupes", "no duplicates", "none"):
            recognized = True
            continue
        if not low.startswith("drop "):
            continue
        body = s[5:].strip()
        if "--" in body:
            idx_part, _, tail = body.partition("--")
        elif "—" in body:
            idx_part, _, tail = body.partition("—")
        elif ":" in body:
            idx_part, _, tail = body.partition(":")
        else:
            idx_part, tail = body, ""
        drops = parse_index_spec(idx_part, max_len)
        if not drops:
            continue
        recognized = True
        tail = tail.strip()
        kept: list[int] = []
        reason = tail
        if ":" in tail:
            maybe_kept, _, rest = tail.partition(":")
            cand = re.sub(r"^(?:kept|keeps?|same as|dup(?:licate)? of)\s+", "", maybe_kept.strip(), flags=re.I)
            parsed_kept = parse_index_spec(cand, max_len)
            if parsed_kept and re.fullmatch(r"[#\d,\s.\-–]+", cand):
                kept, reason = parsed_kept, rest.strip()
        drops = [i for i in drops if i not in set(kept)]
        if drops:
            groups.append((drops, kept, reason))
    return recognized, groups

