"""Play history, resume points for long media, and queue dedupe (local 0-token & AI DJ)."""

from __future__ import annotations

import time
from collections import Counter
from typing import Any

from .. import paths
from ..plays import ago, append_play, is_repeat, save_resume, update_resume
from ..similar import SEP, find_lookalikes, parse_dj_drops
from ..term import bold, cyan, dim, emit, green, yellow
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
    def _dedupe_mode(self) -> str:
        return "dj" if str(self.cfg.get("dedupe", "local")).lower() == "dj" else "local"

    def handle_dedupe(self, arg: str = "") -> None:
        s = arg.strip().lower()
        if s == "mode":
            emit(dim(f"dedupe default: {self._dedupe_mode()} (use 'dedupe mode local|dj')"))
            return
        if s in ("mode local", "mode dj"):
            self.cfg["dedupe"] = s.split()[1]
            emit(dim(f"dedupe default → {self.cfg['dedupe']}"))
            return
        mode = "dj" if s == "dj" else ("local" if s == "local" else self._dedupe_mode())
        if mode == "dj":
            self.dedupe_queue_dj()
        else:
            self.dedupe_queue()

    def dedupe_queue(self) -> None:
        """Remove every repeated song from the queue, whether it is the same video queued twice or the same
        track/album from a different upload. The playing item always stays, else the earliest copy.
        """
        if not self.mpv.ensure():
            emit(dim("nothing playing"))
            return
        exact = self._drop_repeated_sources()
        vq, _ = self._sync_queue()
        twins = find_lookalikes(vq)
        if not twins and not exact:
            emit(dim("no duplicates in queue"))
            return
        lines = []
        if twins:
            index = {x["key"]: i for i, x in enumerate(vq)}
            by_src: dict[int, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
            for dropped, kept in twins:
                by_src.setdefault(dropped["id"], []).append((dropped, kept))
            for pairs in by_src.values():
                first = pairs[0][0]["title"]
                label = first.partition(SEP)[0] if SEP in first else first
                lines.append(green("− ") + f"{short(label, 44)}: removed {len(pairs)} repeated track(s) "
                             + dim(f"({_ranges([index[d['key']] for d, _ in pairs])}, same as {_ranges(sorted({index[k['key']] for _, k in pairs}))})"))
            self._drop_items([dropped for dropped, _ in twins])
        if exact:
            lines.append(green("− ") + f"removed {exact} repeated item(s)")
        emit("\n".join(lines))

    def dedupe_queue_dj(self) -> None:
        """Send the full flattened queue to agy to detect duplicate recordings and remove them."""
        if not self.mpv.ensure():
            emit(dim("nothing playing"))
            return
        exact = self._drop_repeated_sources()
        vq, _ = self._sync_queue()
        if len(vq) <= 1:
            emit(green(f"− removed {exact} repeated item(s)") if exact else dim("no duplicates in queue"))
            return
        if exact:
            emit(green(f"− removed {exact} exact repeated source(s)"))
        if self._agy_bin() is None:
            self._no_agy()
            return
        snapshot = [
            {
                "key": it["key"],
                "title": it["title"],
                "duration": it.get("duration") or "",
                "author": it.get("author") or "",
                "current": bool(it.get("current")),
            }
            for it in vq
        ]
        q_lines = []
        for i, rec in enumerate(snapshot):
            mark = "*" if rec["current"] else ""
            bits = [f"{i}{mark}", short(rec["title"], 90)]
            if rec["duration"]:
                bits.append(rec["duration"])
            if rec["author"]:
                bits.append(short(rec["author"], 35))
            q_lines.append(" | ".join(bits))
        prompt = (
            "[QUEUE]\n" + "\n".join(q_lines) + "\n\n[TASK]\n"
            "Identify ONLY duplicate songs/recordings in [QUEUE] (the same song or album tracks appearing more than once "
            "across different uploads, formatting, track numbering, transliterations, or full-album chapters vs single uploads).\n"
            "Rules:\n"
            "- Do NOT flag different songs, unrelated tracks/podcasts (even if they share a title word), distinct remixes/live versions "
            "with clearly different durations, or unique bonus tracks.\n"
            "- For each duplicate group, KEEP the currently playing item (marked with *) if one is in the group; "
            "otherwise KEEP the earliest index and drop ONLY the redundant copy/copies.\n"
            "- Never drop every copy of a song, and never drop the item marked with *.\n"
            "Output ONLY lines in this exact format (group contiguous index ranges when they belong to the same duplicate upload):\n"
            ">> drop <indices> -- <kept indices>: <short reason>\n"
            "Examples:\n"
            ">> drop 13-24 -- 0-11: second upload of Skee Mask - Compro\n"
            ">> drop 9 -- 2: same recording as #2\n"
            "If there are NO duplicate songs in [QUEUE], output ONLY:\n"
            ">> nodupes\n"
            "No other prose, no search_web."
        )

        def on_resp(resp: str) -> None:
            recognized, groups = parse_dj_drops(resp, len(snapshot))
            if not recognized:
                emit(yellow("dj dedupe: could not parse DJ response (queue unchanged)"))
                return
            if not groups or not self.mpv.ensure():
                emit(dim("no duplicates in queue"))
                return
            live_vq, _ = self._sync_queue()
            by_key = {x["key"]: x for x in live_vq}
            all_kept_idxs = {i for _, kept, _ in groups for i in kept}
            chosen_keys: list[tuple[int, int | None]] = []
            seen_keys: set[tuple[int, int | None]] = set()
            notes: list[str] = []
            for drops, kept, reason in groups:
                valid = [
                    i for i in drops
                    if i not in all_kept_idxs
                    and not snapshot[i]["current"]
                    and snapshot[i]["key"] in by_key
                    and not by_key[snapshot[i]["key"]].get("current")
                    and snapshot[i]["key"] not in seen_keys
                ]
                if not valid:
                    continue
                for i in valid:
                    k = snapshot[i]["key"]
                    seen_keys.add(k)
                    chosen_keys.append(k)
                kept_note = f", kept {_ranges(kept)}" if kept else ""
                why = f" — {short(reason, 64)}" if reason else ""
                notes.append(f"  {_ranges(valid)}{why}" + dim(f" ({len(valid)} track(s){kept_note})"))
            if len(chosen_keys) >= len(live_vq) and chosen_keys:
                chosen_keys = chosen_keys[:-1]
            if not chosen_keys:
                emit(dim("no duplicates in queue"))
                return
            self._drop_items([by_key[k] for k in chosen_keys if k in by_key])
            emit(green(f"− dj dedupe removed {len(chosen_keys)} duplicate track(s):\n") + "\n".join(notes))

        self.run_agy("dedupe", prompt, on_resp, f"dj dedupe ({self.cfg['model']}) · scanning {len(snapshot)} queue items", web=False)

    def _drop_repeated_sources(self) -> int:
        """Remove playlist entries whose source repeats an earlier one (keeps the playing entry)."""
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
            return 0
        dropped_ids = {int(pl[pos]["id"]) for pos in drop if pl[pos].get("id") is not None}
        for pos in reversed(drop):
            self.mpv.cmd("playlist-remove", pos)
        self._forget_ids(dropped_ids)
        self._sync_queue()
        self._save_active_queue()
        return len(drop)

    def _forget_ids(self, ids: set[int]) -> None:
        self.removed_items = {k for k in self.removed_items if k[0] not in ids}
        if self.queue_order is not None:
            self.queue_order = [k for k in self.queue_order if k[0] not in ids]

    def _drop_items(self, items: list[dict[str, Any]]) -> None:
        """Remove flattened queue items: whole playlist entries when every item of a source goes, else chapters."""
        vq, _ = self._sync_queue()
        total = Counter(x["id"] for x in vq)
        gone = Counter(x["id"] for x in items)
        whole = {eid for eid, n in gone.items() if n >= total[eid]}
        for pos in sorted({x["pos"] for x in items if x["id"] in whole}, reverse=True):
            self.mpv.cmd("playlist-remove", pos)
        self._forget_ids(whole)
        part = {x["key"] for x in items if x["id"] not in whole}
        if part:
            self.removed_items |= part
            if self.queue_order is not None:
                self.queue_order = [k for k in self.queue_order if k not in part]
            self.mpv.cmd("set_property", "keep-open", "always")
        self._sync_queue()
        self._arm_vtrack_timer()
        self._save_active_queue()


def _ranges(idxs: list[int]) -> str:
    """[13, 14, 15, 17] -> '13-15, 17'."""
    out: list[list[int]] = []
    for i in sorted(idxs):
        if out and i == out[-1][1] + 1:
            out[-1][1] = i
        else:
            out.append([i, i])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in out)
