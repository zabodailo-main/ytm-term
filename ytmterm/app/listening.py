"""Play history, resume points for long media, and queue dedupe (all local, 0 tokens)."""

from __future__ import annotations

import time
from typing import Any

from .. import paths
from ..plays import ago, append_play, is_repeat, save_resume, update_resume
from ..term import bold, cyan, dim, emit, green
from ..text import fmt_time, is_urlish, short, video_id

SKIP_SEC = 30  # a track left within this many seconds counts as skipped


class ListeningMixin:
    """Play history (`hist`), resume points for long media, and `dedupe`."""

    # ── history ───────────────────────────────────────────────────────────────
    def _record_play(self, cur: dict[str, Any] | None, props: dict[str, Any]) -> None:
        """Log the item that just started (a chapter counts as a track); skip immediate repeats."""
        url = str((cur or {}).get("filename") or props.get("path") or "")
        if not url:
            return
        title = str((cur or {}).get("title") or "")
        if not title or is_urlish(title):
            title = str(props.get("media-title") or "")
        if not title or is_urlish(title):
            return
        ch = cur.get("ch") if cur else None
        if is_repeat(self.plays, url, ch):
            return
        rec: dict[str, Any] = {"ts": int(time.time()), "url": url, "title": title}
        if ch is not None:
            rec["ch"] = ch
            rec["t"] = cur.get("time") if cur else None
        dur = (cur or {}).get("duration") or (fmt_time(props["duration"]) if isinstance(props.get("duration"), (int, float)) else "")
        if dur:
            rec["dur"] = dur
        append_play(paths.PLAYS_PATH, self.plays, rec)

    def _recent_vids(self) -> set[str]:
        """Video IDs to skip when building radio/up-next: this session plus the last `radio_skip_recent` plays."""
        n = int(self.cfg.get("radio_skip_recent", 100))
        recent = {video_id(r.get("url")) for r in self.plays[-n:]} if n > 0 else set()
        return {v for v in set(self.played_vids) | recent if v}

    def _note_skip(self) -> None:
        """Called before `n`: if the current track started < 30 s ago, remember it as skipped (session only)."""
        if not self.plays:
            return
        last = self.plays[-1]
        if time.time() - float(last.get("ts") or 0) < SKIP_SEC:
            self.skipped.add((last.get("url"), last.get("ch")))

    def _recent_block(self) -> str:
        """`[RECENT]` prompt section: the last `dj_recent` distinct plays, newest first ('' when off/empty)."""
        n = int(self.cfg.get("dj_recent", 10))
        if n <= 0:
            return ""
        lines: list[str] = []
        seen: set[str] = set()
        for r in reversed(self.plays):
            title = str(r.get("title") or "")
            if not title or title in seen:
                continue
            seen.add(title)
            mark = " (skipped)" if (r.get("url"), r.get("ch")) in self.skipped else ""
            lines.append(f"- {short(title, 70)}{mark}")
            if len(lines) >= n:
                break
        if not lines:
            return ""
        return ("\n[RECENT] last plays, newest first; avoid repeating them unless asked; "
                "(skipped) = user skipped it within 30 s, steer away from that style\n" + "\n".join(lines))

    def show_history(self, arg: str = "") -> None:
        s = arg.strip().lower()
        if s == "clear":
            self.plays.clear()
            self.hist_view = []
            try:
                paths.PLAYS_PATH.unlink(missing_ok=True)
            except OSError:
                pass
            emit(dim("play history cleared"))
            return
        if s and not s.isdigit():
            emit(dim("usage: hist [N] | hist clear"))
            return
        n = max(1, min(200, int(s))) if s else 20
        self.hist_view = list(reversed(self.plays[-n:]))
        if not self.hist_view:
            emit(dim("no plays yet — history fills as tracks start"))
            return
        self.pick_mode = "history"
        now = time.time()
        lines = []
        for i, r in enumerate(self.hist_view, 1):
            extra = " · ".join(x for x in (r.get("dur") or "", ago(r.get("ts"), now)) if x)
            lines.append(f"  {bold(f'{i:>2}')}. {short(r.get('title'), 70)}" + (dim(f"  {extra}") if extra else ""))
        lines.append(dim("  type a number to play it again · 'hist N' for more · 'hist clear'"))
        emit("\n".join(lines))

    def replay_history(self, idx: int) -> None:
        if not (0 <= idx < len(self.hist_view)):
            emit(dim("no such history entry (run 'hist')"))
            return
        rec = self.hist_view[idx]
        url = str(rec["url"])
        self.start_play(url, label=str(rec.get("title") or url))
        ch, t = rec.get("ch"), rec.get("t")
        if isinstance(ch, int) and isinstance(t, (int, float)):
            def to_chapter() -> None:
                pl = self.mpv.get("playlist") or []
                if pl and pl[0].get("id") is not None:
                    self.pending_chapter = (int(pl[0]["id"]), ch, float(t))
                    self.resume_skip = self._meta_key(url)

            self.after_play_fn = to_chapter

    # ── resume points ─────────────────────────────────────────────────────────
    def _resume_min_sec(self) -> float:
        return float(self.cfg.get("resume_min", 20)) * 60

    def _save_resume_point(self, p: dict[str, Any] | None = None, *, leaving: bool = True) -> None:
        """Remember where a long item is (on quit/stop/skip/pause); `leaving` marks a user-initiated exit."""
        if self._resume_min_sec() <= 0 or self.mpv.sock is None:
            return
        if p is None or "time-pos" not in p or "duration" not in p:
            p = self.mpv.props(("path", "time-pos", "duration", "media-title"))
        path = p.get("path")
        if not path:
            return
        k = self._meta_key(str(path))
        title = p.get("media-title")
        if update_resume(self.resume, k, p.get("time-pos"), p.get("duration"), self._resume_min_sec(),
                         None if is_urlish(title) else title):
            save_resume(paths.RESUME_PATH, self.resume)
        if leaving:
            self.resume_left = k

    def _resume_finished(self, path: Any) -> None:
        """`path` stopped without the user leaving it (played to the end): drop its resume point."""
        k = self._meta_key(str(path)) if path else None
        left, self.resume_left = self.resume_left, None
        if k and k != left and self.resume.pop(k, None) is not None:
            save_resume(paths.RESUME_PATH, self.resume)

    def _maybe_resume(self, props: dict[str, Any]) -> float | None:
        """Seek a freshly started long item to its saved position; return that position."""
        path = props.get("path")
        k = self._meta_key(str(path)) if path else None
        skip, self.resume_skip = self.resume_skip, None
        ent = self.resume.get(k) if k else None
        if not ent or k == skip or self.pending_chapter is not None or self._resume_min_sec() <= 0:
            return None
        pos, dur, target = props.get("time-pos"), props.get("duration"), float(ent["pos"])
        if not isinstance(pos, (int, float)) or pos > 10:
            return None
        if isinstance(dur, (int, float)) and target >= dur - 60:
            return None
        if not self.mpv.cmd("seek", target, "absolute"):
            return None
        emit(cyan("↻ ") + dim(f"resumed at {fmt_time(target)} (seek 0 to restart)"))
        return target

    # ── dedupe ────────────────────────────────────────────────────────────────
    def dedupe_queue(self) -> None:
        """Remove repeated sources from the mpv playlist (keeps the playing one, else the first)."""
        if not self.mpv.ensure():
            emit(dim("nothing playing"))
            return
        pl = self.mpv.get("playlist") or []
        keys = [self._meta_key(str(it.get("filename") or "")) for it in pl]
        keep: dict[str, int] = {}
        for pos, it in enumerate(pl):
            if it.get("current"):
                keep[keys[pos]] = pos
        for pos, k in enumerate(keys):
            keep.setdefault(k, pos)
        drop = [pos for pos, k in enumerate(keys) if keep[k] != pos]
        if not drop:
            emit(dim("no duplicates in queue"))
            return
        dropped_ids = {int(pl[pos]["id"]) for pos in drop if pl[pos].get("id") is not None}
        for pos in reversed(drop):
            self.mpv.cmd("playlist-remove", pos)
        self.removed_items = {k for k in self.removed_items if k[0] not in dropped_ids}
        if self.queue_order is not None:
            self.queue_order = [k for k in self.queue_order if k[0] not in dropped_ids]
        self._sync_queue()
        self._save_active_queue()
        emit(green(f"− removed {len(drop)} duplicate(s)"))
