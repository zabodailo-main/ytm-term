"""Flattened queue: chapters as items, navigation, probing, shuffle, URL cache, active-queue state."""

from __future__ import annotations

import json
import os
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from .. import paths
from ..config import atomic_write_text
from ..term import cyan, dim, emit, green, yellow
from ..text import fmt_time, is_urlish, parse_desc_tracks, parse_dur_sec, short
from ..tools import run_tool


class QueueMixin:
    """Flattened queue (chapters as items), shuffle, probing, URL cache and active-queue persistence."""

    def _probe_url(self, url: str) -> tuple[str, dict[str, Any], str | None]:
        """Fetch title/duration/chapters/description for a queued YouTube URL via yt-dlp -J.

        Returns (url, data, error); `error` is None on success.
        """
        out, err = run_tool([self._ytdlp_bin(), "--no-warnings", "--ignore-errors", "--skip-download", "-J", url], 15)
        if err:
            return url, {}, err
        try:
            data = json.loads(out)
        except ValueError:
            return url, {}, "yt-dlp returned invalid JSON" if out.strip() else "yt-dlp returned no data"
        if not isinstance(data, dict):
            return url, {}, "yt-dlp returned unexpected JSON"
        return url, data, None

    def _active_chapters(self, p: dict[str, Any]) -> tuple[int | None, int, str | None, list[dict[str, Any]], bool]:
        """Return (cur_idx, count, cur_title, items, is_virtual) for native or description chapters."""
        chl = p.get("chapter-list") or []
        chs = p.get("chapters")
        path = p.get("path")
        entry = self.url_chapters.get(self._meta_key(str(path))) if path else None
        items = (entry or {}).get("items") or []
        has_chl = isinstance(chl, list) and len(chl) > 1
        if has_chl or (isinstance(chs, int) and chs > 1):
            src_items = chl if has_chl else (items if (entry and not entry.get("virtual")) else [])
            count = len(chl) if has_chl else int(chs)
            cur_ch = p.get("chapter")
            cur_title = p.get("chapter-metadata/title")
            if not cur_title and isinstance(cur_ch, int) and 0 <= cur_ch < len(src_items):
                cur_title = src_items[cur_ch].get("title")
            return cur_ch if isinstance(cur_ch, int) else None, count, cur_title, src_items, False
        if len(items) > 1:
            pos = p.get("time-pos")
            cur_idx = 0
            if isinstance(pos, (int, float)):
                for i, ch in enumerate(items):
                    if pos + 0.5 >= float(ch["time"]):
                        cur_idx = i
                    else:
                        break
            return cur_idx, len(items), items[cur_idx]["title"], items, True
        return None, 0, None, [], False

    def _arm_vtrack_timer(self, p: dict[str, Any] | None = None) -> None:
        """Schedule a zero-CPU wakeup at the end of a virtual-chapter track when needed."""
        self.vtrack_deadline = None
        if not self.mpv.ensure():
            return
        if p is None or p.get("time-pos") is None or p.get("pause") is None:
            p = self.mpv.props(("playlist", "playlist-pos", "chapter", "chapters", "chapter-list",
                                "duration", "time-pos", "path", "pause", "speed", "loop-file"))
        if p.get("pause"):
            return
        cur_ch, ch_cnt, _, items, is_virt = self._active_chapters(p)
        if not is_virt or cur_ch is None or ch_cnt <= 1:
            return
        lf = p.get("loop-file") not in (None, False, "no")
        if self.queue_order is None and not lf and not self.cfg.get("session"):
            return
        pos = p.get("time-pos")
        if not isinstance(pos, (int, float)):
            return
        t_end = float(items[cur_ch + 1]["time"]) if cur_ch + 1 < ch_cnt else p.get("duration")
        if not isinstance(t_end, (int, float)) or t_end <= pos:
            return
        speed = p.get("speed") if isinstance(p.get("speed"), (int, float)) and p.get("speed") > 0 else 1.0
        self.vtrack_deadline = time.monotonic() + max(0.2, (t_end - float(pos)) / float(speed))

    def _on_vtrack_boundary(self) -> None:
        if not self.mpv.ensure():
            return
        p = self.mpv.props(("playlist", "playlist-pos", "chapter", "chapters", "chapter-list",
                            "duration", "time-pos", "path", "media-title", "pause", "speed", "loop-file", "loop-playlist"))
        vq, p = self._sync_queue(p)
        cur_ch, _, _, items, is_virt = self._active_chapters(p)
        if not is_virt or cur_ch is None:
            return
        lf = p.get("loop-file") not in (None, False, "no")
        if lf and self.active_vitem and self.active_vitem[1] is not None:
            same = next((x for x in vq if x["key"] == self.active_vitem), None)
            if same:
                self._jump_to_vitem(same)
                return
        if self.queue_order is not None:
            prev_idx = next((i for i, x in enumerate(vq) if x["key"] == self.active_vitem), -1)
            next_idx = prev_idx + 1
            lp = p.get("loop-playlist") not in (None, False, "no")
            if next_idx >= len(vq):
                if lp:
                    next_idx = 0
                else:
                    return
            self._jump_to_vitem(vq[next_idx])
            self.pending.add("chapter")
            self.deadline = time.monotonic() + float(self.cfg["debounce"])
            return
        self.announce(props=p, force=True)

    def _reset_queue_state(self) -> None:
        self.queue_order = None
        self.removed_items.clear()
        self.shuffled = False
        self.nav_target = None
        self.pending_chapter = None
        self.active_vitem = None
        self.vtrack_deadline = None
        self._comp_queue = []
        self._comp_chapters = []

    def _sync_queue(self, p: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Build flattened logical queue (treating native & description chapters as separate items)."""
        if p is None:
            p = self.mpv.props(("playlist", "playlist-pos", "chapter", "chapters", "chapter-list",
                                "duration", "time-pos", "path", "media-title", "loop-file", "loop-playlist"))
        pl = p.get("playlist") or []
        cur_pos = p.get("playlist-pos")
        cur_ch = p.get("chapter")
        cur_path = p.get("path")
        chl = p.get("chapter-list") or []
        dur = p.get("duration")
        cache_dirty = False
        if cur_path and isinstance(chl, list) and len(chl) > 1:
            k = self._meta_key(str(cur_path))
            ch_entries: list[dict[str, Any]] = []
            for idx, ch in enumerate(chl):
                t0 = ch.get("time")
                t1 = chl[idx + 1].get("time") if idx + 1 < len(chl) else dur
                ch_dur = fmt_time(t1 - t0) if isinstance(t0, (int, float)) and isinstance(t1, (int, float)) and t1 >= t0 else ""
                ch_entries.append({"time": float(t0 or 0), "title": str(ch.get("title") or f"Chapter {idx + 1}"), "duration": ch_dur})
            new_entry = {"virtual": False, "items": ch_entries}
            if self.url_chapters.get(k) != new_entry:
                self.url_chapters[k] = new_entry
                self.probed_urls.add(k)
                self._remember_meta(str(cur_path), title=p.get("media-title"),
                                    duration=fmt_time(dur) if isinstance(dur, (int, float)) else None)
                cache_dirty = True
        elif cur_path and isinstance(dur, (int, float)) and dur >= 600:
            k = self._meta_key(str(cur_path))
            if k not in self.url_chapters and k not in self.probed_urls:
                self.probed_urls.add(k)
                meta = self.mpv.get("metadata") or {}
                desc = meta.get("ytdl_description") if isinstance(meta, dict) else None
                parsed = parse_desc_tracks(desc, float(dur))
                if parsed:
                    self.url_chapters[k] = {"virtual": True, "items": parsed}
                self._remember_meta(str(cur_path), title=p.get("media-title"),
                                    duration=fmt_time(dur) if isinstance(dur, (int, float)) else None)
                cache_dirty = True
        if cache_dirty:
            self._save_url_cache()

        virt_cur_ch = self._active_chapters(p)[0] if cur_path else None
        natural: list[dict[str, Any]] = []
        for pos, it in enumerate(pl):
            eid = it.get("id")
            if eid is None:
                continue
            eid = int(eid)
            fn = str(it.get("filename") or "")
            entry = self.url_chapters.get(self._meta_key(fn))
            chaps = (entry or {}).get("items") or []
            is_virt = bool((entry or {}).get("virtual"))
            is_cur_item = bool(it.get("current")) or pos == cur_pos
            active_ch = virt_cur_ch if is_virt else cur_ch
            if chaps and len(chaps) > 1:
                album_title = self._item_meta(it)[0]
                prefix = short(album_title, 32)
                for ci, ch in enumerate(chaps):
                    key = (eid, ci)
                    if key in self.removed_items:
                        continue
                    natural.append({
                        "key": key, "id": eid, "pos": pos, "ch": ci,
                        "time": float(ch["time"]), "virtual": is_virt,
                        "title": f"{prefix} · {ch['title']}", "duration": ch["duration"],
                        "author": "", "current": is_cur_item and active_ch == ci, "filename": fn,
                    })
            else:
                key = (eid, None)
                if key in self.removed_items:
                    continue
                title, item_dur, author = self._item_meta(it)
                natural.append({
                    "key": key, "id": eid, "pos": pos, "ch": None,
                    "time": None, "virtual": False,
                    "title": title, "duration": item_dur, "author": author,
                    "current": is_cur_item, "filename": fn,
                })

        cur_entry = self.url_chapters.get(self._meta_key(str(cur_path))) if cur_path else None
        self._comp_chapters = [
            (ci, str(c.get("title") or f"Chapter {ci + 1}"))
            for ci, c in enumerate((cur_entry or {}).get("items") or [])
        ]
        if self.queue_order is None:
            self._comp_queue = [(i, it["title"]) for i, it in enumerate(natural)]
            return natural, p
        by_key = {item["key"]: item for item in natural}
        ordered = [by_key[k] for k in self.queue_order if k in by_key]
        in_order = {item["key"] for item in ordered}
        for item in natural:
            if item["key"] not in in_order:
                ordered.append(item)
        self.queue_order = [item["key"] for item in ordered]
        self._comp_queue = [(i, it["title"]) for i, it in enumerate(ordered)]
        return ordered, p

    def _jump_to_vitem(self, item: dict[str, Any]) -> None:
        cur_pos = self.mpv.get("playlist-pos")
        if item["ch"] is not None:
            self.resume_skip = self._meta_key(str(item.get("filename") or ""))
        self.nav_target = item["key"]
        self.active_vitem = item["key"]
        if item["pos"] != cur_pos:
            if item["ch"] is not None:
                self.pending_chapter = (item["id"], item["ch"], item["time"] if item.get("virtual") else None)
            else:
                self.pending_chapter = None
            self.mpv.cmd("set_property", "playlist-pos", item["pos"])
            self.mpv.cmd("set_property", "pause", False)
        elif item["ch"] is not None:
            self.pending_chapter = None
            if item.get("virtual") and item.get("time") is not None:
                self.mpv.cmd("set_property", "time-pos", float(item["time"]))
                self.mpv.cmd("set_property", "pause", False)
                self._arm_vtrack_timer()
                self.pending.add("chapter")
                self.deadline = time.monotonic() + 0.15
            else:
                self.mpv.cmd("set_property", "chapter", item["ch"])
                self.mpv.cmd("set_property", "pause", False)
        else:
            self.mpv.cmd("set_property", "time-pos", 0)
            self.mpv.cmd("set_property", "pause", False)

    def _after_mpv_events(self) -> None:
        if not self.mpv.ensure():
            return
        p = self.mpv.props(("playlist", "playlist-pos", "chapter", "chapters", "chapter-list",
                            "duration", "time-pos", "path", "media-title", "pause", "speed",
                            "loop-file", "loop-playlist", "eof-reached"))
        pl = p.get("playlist") or []
        cur_pos = p.get("playlist-pos")
        cur_it = pl[cur_pos] if isinstance(cur_pos, int) and 0 <= cur_pos < len(pl) else None
        cur_eid = int(cur_it["id"]) if cur_it and cur_it.get("id") is not None else None

        if self.pending_chapter and cur_eid == self.pending_chapter[0] and not is_urlish(p.get("media-title")):
            _, target_ch, seek_time = self.pending_chapter
            if seek_time is not None:
                if isinstance(p.get("time-pos"), (int, float)):
                    self.pending_chapter = None
                    self.mpv.cmd("set_property", "time-pos", float(seek_time))
                    self.mpv.cmd("set_property", "pause", False)
                    self._arm_vtrack_timer()
                    return
            else:
                chs = p.get("chapters") or 0
                if isinstance(chs, int) and chs > target_ch:
                    self.pending_chapter = None
                    self.mpv.cmd("set_property", "chapter", target_ch)
                    self.mpv.cmd("set_property", "pause", False)
                    return

        if cur_eid is None:
            return
        cur_ch, _, _, _, _ = self._active_chapters(p)
        cur_key: tuple[int, int | None] = (cur_eid, cur_ch)

        if self.nav_target is not None:
            if cur_key == self.nav_target:
                self.nav_target = None
                self.active_vitem = cur_key
                self._arm_vtrack_timer(p)
            return

        eof = bool(p.get("eof-reached"))
        lf = p.get("loop-file") not in (None, False, "no")
        if not eof and cur_key == self.active_vitem:
            return

        vq, p = self._sync_queue(p)
        if lf and self.active_vitem and self.active_vitem[1] is not None and (eof or cur_key != self.active_vitem):
            same = next((x for x in vq if x["key"] == self.active_vitem), None)
            if same:
                self._jump_to_vitem(same)
                self.pending.discard("chapter")
                return

        if self.queue_order is None and not eof:
            self.active_vitem = cur_key
            self._arm_vtrack_timer(p)
            return

        if not vq:
            return
        prev_idx = next((i for i, x in enumerate(vq) if x["key"] == self.active_vitem), -1)
        if prev_idx < 0 and not eof:
            self.active_vitem = cur_key
            return

        next_idx = prev_idx + 1
        lp = p.get("loop-playlist") not in (None, False, "no")
        if next_idx >= len(vq):
            if lp:
                next_idx = 0
            elif eof:
                self.mpv.cmd("set_property", "keep-open", "no")
                self.mpv.cmd("quit")
                return
            else:
                return
        nxt = vq[next_idx]
        if not eof and nxt["key"] == cur_key:
            self.active_vitem = cur_key
            self._arm_vtrack_timer(p)
            return
        self._jump_to_vitem(nxt)
        self.pending.add("chapter" if nxt["ch"] is not None else "track")
        self.deadline = time.monotonic() + float(self.cfg["debounce"])

    def _queue_probe_targets(self, vq: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
        """Split unprobed queued URLs into full yt-dlp probes (>=10m or unknown) vs quick oEmbed."""
        deep: list[str] = []
        quick: list[str] = []
        seen_k: set[str] = set()
        for it in vq:
            fn = it.get("filename")
            if it.get("ch") is not None or not isinstance(fn, str) or not fn.startswith(("http://", "https://")):
                continue
            k = self._meta_key(fn)
            if k in seen_k:
                continue
            seen_k.add(k)
            dur_s = parse_dur_sec(it.get("duration"))
            if k not in self.probed_urls and k not in self.probing_urls and k not in self.url_chapters and (dur_s is None or dur_s >= 600):
                deep.append(fn)
            elif is_urlish(it.get("title")) and k not in self.probing_urls:
                quick.append(fn)
        return deep, quick

    def _apply_probe_data(self, url: str, data: dict[str, Any]) -> int:
        k = self._meta_key(url)
        self.probed_urls.add(k)
        self.url_ts[k] = time.time()
        dur = data.get("duration")
        self._remember_meta(url, title=data.get("title"),
                            duration=fmt_time(dur) if isinstance(dur, (int, float)) else None,
                            author=data.get("uploader"))
        chaps = data.get("chapters")
        if isinstance(chaps, list) and len(chaps) > 1:
            items = []
            for idx, ch in enumerate(chaps):
                t0 = ch.get("start_time") if "start_time" in ch else ch.get("time")
                t1 = ch.get("end_time") if "end_time" in ch else (chaps[idx + 1].get("start_time") if idx + 1 < len(chaps) else dur)
                ch_dur = fmt_time(t1 - t0) if isinstance(t0, (int, float)) and isinstance(t1, (int, float)) and t1 >= t0 else ""
                items.append({"time": float(t0 or 0), "title": str(ch.get("title") or f"Chapter {idx + 1}"), "duration": ch_dur})
            self.url_chapters[k] = {"virtual": False, "items": items}
            return len(items)
        if isinstance(dur, (int, float)) and dur >= 600:
            parsed = parse_desc_tracks(data.get("description"), float(dur))
            if parsed:
                self.url_chapters[k] = {"virtual": True, "items": parsed}
                return len(parsed)
        return 0

    def _resolve_queue_async(self, deep: list[str], quick: list[str], on_done: Callable[[], None] | None = None,
                             *, verbose: bool = True, announce_splits: bool = False) -> None:
        if not deep and not quick:
            if on_done:
                on_done()
            return
        keys_in_flight = [self._meta_key(u) for u in deep + quick]
        self.probing_urls.update(keys_in_flight)
        if verbose:
            msg_bits = []
            if deep:
                msg_bits.append(f"extracting chapters/tracklists for {len(deep)} item(s)")
            if quick:
                msg_bits.append(f"resolving {len(quick)} title(s)")
            emit(dim("… " + ", ".join(msg_bits)))

        def worker() -> None:
            deep_res: list[tuple[str, dict[str, Any], str | None]] = []
            quick_res: list[tuple[str, str | None, str | None]] = []
            with ThreadPoolExecutor(max_workers=4) as pool:
                if deep:
                    deep_res = list(pool.map(self._probe_url, deep[:10]))
                if quick:
                    quick_res = list(pool.map(self._fetch_oembed, quick[:20]))

            def apply() -> None:
                for k in keys_in_flight:
                    self.probing_urls.discard(k)
                failures = [(url, err) for url, _, err in deep_res if err]
                for url, err in failures:
                    self.probe_failed.add(self._meta_key(url))
                if failures:
                    emit(yellow(f"⚠ could not inspect {len(failures)} queued item(s): {failures[0][1]}"))
                for url, data, err in deep_res:
                    if err:
                        self.probed_urls.add(self._meta_key(url))  # no retry loop this session
                        continue
                    self.probe_failed.discard(self._meta_key(url))
                    cnt = self._apply_probe_data(url, data)
                    if announce_splits and cnt > 1:
                        t = data.get("title") or (self.url_meta.get(self._meta_key(url)) or {}).get("title") or url
                        emit(dim(f"  ✓ split '{short(t, 45)}' into {cnt} tracks"))
                for url, title, author in quick_res:
                    if title or author:
                        self._remember_meta(url, title=title, author=author)
                if deep_res or quick_res:
                    self._save_url_cache()
                if on_done:
                    on_done()
                if self.pending_shuffle and not self.probing_urls:
                    self.pending_shuffle = False
                    self.shuffle_queue()

            self.cbq.put(apply)
            try:
                os.write(self.wake_w, b"x")
            except OSError:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _bg_probe_queue(self) -> None:
        if not self.mpv.ensure():
            return
        vq, _ = self._sync_queue()
        deep, quick = self._queue_probe_targets(vq)
        if deep or quick:
            self._resolve_queue_async(deep, quick, verbose=False, announce_splits=True)

    def shuffle_queue(self) -> None:
        if not self.mpv.ensure():
            emit(dim("nothing playing"))
            return
        vq, _ = self._sync_queue()
        deep, _ = self._queue_probe_targets(vq)
        if deep or self.probing_urls:
            self.pending_shuffle = True
            if deep:
                self._resolve_queue_async(deep, [], verbose=True, announce_splits=True)
            else:
                emit(dim("… waiting for background tracklist split before shuffling"))
            return
        if len(vq) <= 1:
            emit(dim("need at least 2 tracks/chapters to shuffle"))
            return
        cur = next((x for x in vq if x["current"]), None)
        rest = [x["key"] for x in vq if x is not cur]
        random.shuffle(rest)
        self.queue_order = ([cur["key"]] + rest) if cur else rest
        self.shuffled = True
        self.mpv.cmd("set_property", "keep-open", "always")
        self._arm_vtrack_timer()
        self._save_active_queue()
        self.show_queue()

    def unshuffle_queue(self) -> None:
        if not self.mpv.ensure():
            emit(dim("nothing playing"))
            return
        self.queue_order = None
        self.shuffled = False
        if not self.removed_items:
            self.mpv.cmd("set_property", "keep-open", "no")
        self._arm_vtrack_timer()
        self._save_active_queue()
        self.show_queue()

    def step_queue(self, delta: int) -> None:
        """Advance or rewind one item/chapter in the flattened logical queue."""
        if not self.mpv.ensure():
            emit(dim("nothing playing"))
            return
        vq, p = self._sync_queue()
        if not vq:
            emit(dim("queue empty"))
            return
        cur_idx = next((i for i, x in enumerate(vq) if x["current"]), 0)
        target_idx = cur_idx + delta
        lp = p.get("loop-playlist") not in (None, False, "no")
        if not (0 <= target_idx < len(vq)):
            if lp:
                target_idx %= len(vq)
            else:
                emit(dim("at end of queue" if delta > 0 else "at start of queue"))
                return
        if delta > 0:
            self._note_skip()
        if vq[target_idx]["pos"] != p.get("playlist-pos"):
            self._save_resume_point(p)
        self._jump_to_vitem(vq[target_idx])

    def jump_queue(self, idx: int) -> None:
        """Jump directly to a flattened logical queue index (track or chapter)."""
        if not self.mpv.ensure():
            emit(dim("nothing playing"))
            return
        vq, p = self._sync_queue()
        if not (0 <= idx < len(vq)):
            emit(dim(f"invalid queue index (0-{max(0, len(vq) - 1)})"))
            return
        if vq[idx]["pos"] != p.get("playlist-pos"):
            self._save_resume_point(p)
        self._jump_to_vitem(vq[idx])

    def remove_queue(self, idx: int) -> None:
        """Remove a track or individual chapter from the logical queue."""
        if not self.mpv.ensure():
            emit(dim("nothing playing"))
            return
        vq, _ = self._sync_queue()
        if not (0 <= idx < len(vq)):
            emit(dim(f"invalid queue index (0-{max(0, len(vq) - 1)})"))
            return
        it = vq[idx]
        if len(vq) <= 1:
            emit(dim(f"removed [{idx}] {short(it['title'], 60)}"))
            self.stop_playback()
            return
        nxt = vq[idx + 1] if idx + 1 < len(vq) else vq[idx - 1]
        same_eid = [x for x in vq if x["id"] == it["id"]]
        if it["ch"] is None or len(same_eid) <= 1:
            if it.get("current") and nxt["id"] != it["id"]:
                self._jump_to_vitem(nxt)
            self.removed_items = {k for k in self.removed_items if k[0] != it["id"]}
            if self.queue_order is not None:
                self.queue_order = [k for k in self.queue_order if k[0] != it["id"]]
            self.mpv.cmd("playlist-remove", it["pos"])
        else:
            self.removed_items.add(it["key"])
            if self.queue_order is not None:
                self.queue_order = [k for k in self.queue_order if k != it["key"]]
            self.mpv.cmd("set_property", "keep-open", "always")
            if it.get("current"):
                self._jump_to_vitem(nxt)
        self._arm_vtrack_timer()
        self._save_active_queue()
        emit(dim(f"removed [{idx}] {short(it['title'], 60)}"))

    # ── persistence & saved local playlists (0 tokens) ────────────────────────
    def _load_url_cache(self) -> None:
        """Restore cached YouTube metadata and chapter tracklists from disk."""
        try:
            raw = json.loads(paths.URL_CACHE_PATH.read_text())
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        for k, rec in raw.items():
            if not isinstance(k, str) or not isinstance(rec, dict):
                continue
            meta = rec.get("meta")
            if isinstance(meta, dict):
                self.url_meta[k] = {str(mk): str(mv) for mk, mv in meta.items() if isinstance(mv, str)}
            ch = rec.get("chapters")
            if isinstance(ch, dict) and isinstance(ch.get("items"), list):
                self.url_chapters[k] = {"virtual": bool(ch.get("virtual")), "items": ch["items"]}
            if rec.get("probed"):
                self.probed_urls.add(k)
            ts = rec.get("ts")
            self.url_ts[k] = float(ts) if isinstance(ts, (int, float)) else 0.0

    def _save_url_cache(self) -> None:
        """Persist cached URL metadata and parsed chapters (bounded to paths.MAX_URL_CACHE)."""
        keys = set(self.url_meta) | set(self.url_chapters) | set(self.probed_urls)
        if not keys:
            return
        now = time.time()
        ordered = sorted(keys, key=lambda k: self.url_ts.get(k, now), reverse=True)[:paths.MAX_URL_CACHE]
        out: dict[str, Any] = {}
        for k in ordered:
            rec: dict[str, Any] = {"ts": self.url_ts.get(k, now)}
            if k in self.url_meta:
                rec["meta"] = self.url_meta[k]
            if k in self.url_chapters:
                rec["chapters"] = self.url_chapters[k]
            if k in self.probed_urls and k not in self.probe_failed:
                rec["probed"] = True
            out[k] = rec
        try:
            atomic_write_text(paths.URL_CACHE_PATH, json.dumps(out))
        except OSError:
            pass

    def _queue_signature(self, pl: list[dict[str, Any]]) -> list[list[Any]]:
        return [[int(it["id"]), self._meta_key(str(it.get("filename") or ""))]
                for it in pl if it.get("id") is not None]

    def _clear_active_queue(self) -> None:
        try:
            paths.ACTIVE_QUEUE_PATH.unlink(missing_ok=True)
        except OSError:
            pass

    def _save_active_queue(self) -> None:
        """Persist current logical queue order, removed items, and shuffle state."""
        if self.mpv.sock is None:
            return
        pl = self.mpv.get("playlist")
        if not isinstance(pl, list) or not pl:
            self._clear_active_queue()
            return
        data = {
            "sig": self._queue_signature(pl),
            "shuffled": self.shuffled,
            "queue_order": [[k[0], k[1]] for k in self.queue_order] if self.queue_order is not None else None,
            "removed_items": [[k[0], k[1]] for k in sorted(self.removed_items, key=lambda x: (x[0], -1 if x[1] is None else x[1]))],
        }
        try:
            atomic_write_text(paths.ACTIVE_QUEUE_PATH, json.dumps(data))
        except OSError:
            pass

    def _restore_active_queue(self) -> None:
        """Restore logical queue order/shuffle/removals if attached to matching mpv playlist."""
        try:
            data = json.loads(paths.ACTIVE_QUEUE_PATH.read_text())
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        p = self.mpv.props(("playlist", "playlist-pos", "chapter", "chapters", "chapter-list",
                            "duration", "time-pos", "path", "media-title", "loop-file", "loop-playlist"))
        pl = p.get("playlist") or []
        if not pl or self._queue_signature(pl) != data.get("sig"):
            return
        self.shuffled = bool(data.get("shuffled"))
        self.removed_items = {
            (int(r[0]), None if r[1] is None else int(r[1]))
            for r in (data.get("removed_items") or [])
            if isinstance(r, list) and len(r) == 2
        }
        qo = data.get("queue_order")
        self.queue_order = (
            [(int(x[0]), None if x[1] is None else int(x[1]))
             for x in qo if isinstance(x, list) and len(x) == 2]
            if isinstance(qo, list) else None
        )
        vq, p = self._sync_queue(p)
        cur = next((x for x in vq if x["current"]), None)
        if cur:
            self.active_vitem = cur["key"]
        if self.queue_order is not None or self.removed_items:
            self.mpv.cmd("set_property", "keep-open", "always")
        self._arm_vtrack_timer(p)

    def _render_queue(self, vq: list[dict[str, Any]], loop_flag: str | None = None) -> str:
        lines = []
        for i, it in enumerate(vq):
            extra = " ".join(bit for bit in (it["duration"], f"· {it['author']}" if it.get("author") else "") if bit)
            mark = green("▶") if it.get("current") else " "
            lines.append(f"{mark} {i:>2}  {short(it['title'], 74)}" + (dim(f"  {extra}") if extra else ""))
        if not lines:
            return dim("queue empty")
        notes: list[str] = []
        if self.shuffled:
            notes.append(cyan("⇄ shuffled"))
        if loop_flag:
            notes.append(yellow(loop_flag))
        if notes:
            lines.append("  " + "  ".join(notes))
        lines.append(dim("  type a number or 'jump N' to play · 'rm N' to remove"))
        return "\n".join(lines)

    def show_queue(self) -> None:
        if not self.mpv.ensure():
            emit(dim("nothing playing"))
            return
        vq, p = self._sync_queue()
        self.pick_mode = "queue"
        emit(self._render_queue(vq, self._loop_flag(p)))
        deep, quick = self._queue_probe_targets(vq)
        if deep or quick or self.probing_urls:
            emit(dim("  … splitting long items / resolving titles in background (re-run 'q')"))
        if deep or quick:
            self._resolve_queue_async(deep, quick, verbose=False, announce_splits=True)

    # ── DJ (agy -p) ───────────────────────────────────────────────────────────
    def player_block(self, props: dict[str, Any] | None = None, include_chapters: bool = False) -> str:
        if not self.mpv.ensure():
            return "[PLAYER]\nstate: stopped"
        p = props or self.mpv.props()
        want = ("playlist", "metadata", "chapter-list") if include_chapters else ("playlist", "metadata")
        p2 = self.mpv.props(want)
        lines = ["[PLAYER]", f"state: {'paused' if p.get('pause') else 'playing'}",
                 f"title: {p.get('media-title')}"]
        meta = p2.get("metadata") if isinstance(p2.get("metadata"), dict) else {}
        if meta.get("uploader") or meta.get("date"):
            lines.append(f"uploader: {meta.get('uploader')} · upload date: {meta.get('date')}")
        ch, chs, ch_title, chl, _ = self._active_chapters(p)
        if isinstance(ch, int) and chs > 0:
            lines.append(f"chapter (0-indexed): {ch}/{chs - 1} (display {ch + 1}/{chs}) '{ch_title}'")
        lines.append(f"time: {fmt_time(p.get('time-pos'))}/{fmt_time(p.get('duration'))} · vol {p.get('volume')}")
        if include_chapters and chl:
            lines.append("chapters: " + " | ".join(
                f"{i}:{short(c.get('title'), 30)}" for i, c in enumerate(chl[:40])))
        vq, _ = self._sync_queue()
        if len(vq) > 1:
            cur_i = next((i for i, x in enumerate(vq) if x["current"]), 0)
            start = max(0, cur_i - 2)
            q = " | ".join(("*" if it["current"] else "") + f"{i}:{short(it['title'], 45)}"
                           for i, it in enumerate(vq[start:start + 12], start))
            lines.append(f"queue: {q}")
        return "\n".join(lines)
