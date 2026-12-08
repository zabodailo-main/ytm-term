"""End-of-queue continuation, shortlists and radio (YouTube Mix / DJ)."""

from __future__ import annotations

import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from .. import jobs
from ..term import bold, cyan, dim, emit, green, red
from ..text import short, video_id
from ..tools import run_tool
from ..youtube import search_outcome


class RadioMixin:
    """Radio (yt mix / DJ) and end-of-queue continuation."""

    # ── Session Mode: end-of-queue continuation ───────────────────────────────
    def _continue_mode(self) -> str | None:
        v = self.cfg.get("auto_continue", "yt")
        if v in (False, None, "off", "false", "0"):
            return None
        return "dj" if str(v).lower() == "dj" else "yt"

    def reset_continuation(self) -> None:
        self.options, self.opt_urls, self.opt_choice = [], {}, 0
        self.opt_for = self.opt_queued_idx = self.opt_queued_choice = None

    def _is_looped(self, props: dict[str, Any] | None = None) -> bool:
        """Return True when either loop-file or loop-playlist is active in mpv."""
        p = props if (props and "loop-file" in props and "loop-playlist" in props) else (
            self.mpv.props(("loop-file", "loop-playlist")) if self.mpv.ensure() else {}
        )
        return self._loop_flag(p) is not None

    def _cancel_continuation(self) -> None:
        """Abort in-flight continuation jobs and remove any unplayed auto-queued track."""
        for j in [j for j in self.jobs if j.kind in ("shortlist", "queue_opt")]:
            j.kill()
            self.jobs.remove(j)
        if self.opt_queued_idx is not None and self.opt_queued_idx >= 0 and self.mpv.ensure():
            if self.mpv.get("playlist-pos") != self.opt_queued_idx:
                self.mpv.cmd("playlist-remove", self.opt_queued_idx)
        self.reset_continuation()

    def _finale_state(self, p: dict[str, Any], vq: list[dict[str, Any]] | None = None) -> tuple[bool, bool]:
        if vq:
            cur_i = next((i for i, x in enumerate(vq) if x["current"]), None)
            if cur_i is not None:
                return cur_i >= len(vq) - 2, cur_i >= len(vq) - 1
        pos, cnt = p.get("playlist-pos"), p.get("playlist-count")
        if not (isinstance(pos, int) and isinstance(cnt, int)) or pos + 1 < cnt:
            return False, False
        ch, chs = p.get("chapter"), p.get("chapters")
        if isinstance(ch, int) and isinstance(chs, int) and chs > 1:
            return ch >= chs - 2, ch >= chs - 1
        return True, True  # unchaptered last item: prepare and queue right away

    def check_continuation(self, p: dict[str, Any], vq: list[dict[str, Any]] | None = None) -> None:
        if not self._continue_mode() or self._is_looped(p):
            return
        near, final = self._finale_state(p, vq=vq)
        if not near:
            return
        path = p.get("path")
        if self.opt_for != path and not any(j.kind == "shortlist" for j in self.jobs):
            self.opt_for = path
            self.request_shortlist(p)
            return
        if final and self.options and self.opt_queued_idx is None:
            self.queue_option()

    def request_shortlist(self, p: dict[str, Any]) -> None:
        chs = p.get("chapters") or 0
        dur = p.get("duration") or 0
        cnt = p.get("playlist-count") or 0
        self.opt_chapters = (isinstance(chs, int) and chs > 1) or (cnt <= 1 and isinstance(dur, (int, float)) and dur > 1200)
        vid = video_id(p.get("path"))
        if self._continue_mode() == "yt" and vid:
            self._request_shortlist_yt(p, vid)
        else:
            self._request_shortlist_dj(p)

    def _finish_shortlist(self, source: str) -> None:
        if self.user_stopped or self._is_looped():
            return
        self.opt_source = source
        self.show_options()
        if self.mpv.ensure():
            self.check_continuation(self.mpv.props())
        elif self._continue_mode():
            url = self.opt_urls.get(self.opt_choice) or self.options[self.opt_choice][0]
            self.start_play(url, chapters=self.opt_chapters, label=self.options[self.opt_choice][0])

    def _request_shortlist_yt(self, p: dict[str, Any], vid: str) -> None:
        emit(dim("… fetching YouTube Mix up-next options"))
        mix_url = f"https://www.youtube.com/watch?v={vid}&list=RD{vid}"
        argv = [self._ytdlp_bin(), "--flat-playlist", "--no-warnings", "--ignore-errors",
                "--playlist-items", "2:14", "--print", "%(title)s\t%(duration_string)s\t%(url)s", mix_url]

        def done(rc: int, out: str) -> None:
            if self.user_stopped or self._is_looped():
                return
            pl = self.mpv.get("playlist") or [] if self.mpv.ensure() else []
            seen = self._recent_vids() | {self._meta_key(str(it.get("filename") or "")) for it in pl if it.get("filename")}
            opts: list[tuple[str, str]] = []
            urls: dict[int, str] = {}
            for ln in out.splitlines():
                parts = ln.split("\t", 2)
                if len(parts) < 3:
                    continue
                title, dur, url = parts[0].strip(), parts[1].strip(), parts[2].strip()
                if not url or "/watch?" not in url:
                    continue
                k = self._meta_key(url)
                if k in seen:
                    continue
                seen.add(k)
                self._remember_meta(url, title=title, duration=dur)
                urls[len(opts)] = url
                opts.append((title, f"{dur} · YouTube Mix" if dur and dur != "NA" else "YouTube Mix"))
                if len(opts) >= 4:
                    break
            if not opts:
                if rc != 0 and not out.strip():
                    emit(dim(f"… YouTube Mix lookup failed (yt-dlp exit {rc}) — asking the DJ instead"))
                elif rc != 0:
                    emit(dim(f"… YouTube Mix lookup failed ({short(out.strip().splitlines()[-1], 80)}) — asking the DJ instead"))
                self._request_shortlist_dj(p)
                return
            self.options, self.opt_urls, self.opt_choice = opts, urls, 0
            self._finish_shortlist("yt")

        self.jobs.append(jobs.Job("shortlist", argv, done))

    def _request_shortlist_dj(self, p: dict[str, Any]) -> None:
        if self.opt_chapters:
            hint = ("Prefer full albums/mixes ('Artist - Album full album'). "
                    "Option 1 = most natural continuation (artist's next album chronologically, or closest companion). "
                    "Options 2-4 = distinct alternatives (same artist, peer artist, mood shift).")
        else:
            hint = ("The queue is a playlist of tracks; suggest individual tracks matching its vibe/era ('Artist - Track Title'). "
                    "Option 1 = strongest, most natural next track. "
                    "Options 2-4 = distinct alternatives (same artist, peer artist from the queue's scene, complementary shift).")
        prompt = self.player_block(p) + self._recent_block() + (
            "\n[TASK]\nPlayback is nearing the end of the queue. Suggest what to play next: exactly 4 lines of\n"
            ">> option <precise YouTube query> -- <short reason>\n"
            f"{hint} Do NOT repeat songs already in queue or in [RECENT]. No other text, no search_web.")

        def on_text(resp: str) -> None:
            self.options, self.opt_urls, self.opt_choice = [], {}, 0
            for ln in resp.splitlines():
                s = ln.strip()
                if s.startswith(">>") and s[2:].strip().lower().startswith("option "):
                    q, _, why = s[2:].strip()[7:].partition(" -- ")
                    self.options.append((q.strip(), why.strip()))
            if not self.options:
                emit(dim("(no continuation options returned)"))
                return
            self._finish_shortlist("dj")

        self.run_agy("shortlist", prompt, on_text, "preparing up-next options", auto=True)

    def show_options(self) -> None:
        self.pick_mode = "options"
        tag = "YouTube Mix · 0 tokens · " if self.opt_source == "yt" else ""
        lines = [cyan("Up next options") + dim(f" ({tag}opt N or N to choose; 1 is the default):")]
        for i, (q, why) in enumerate(self.options, 1):
            mark = green("●") if i - 1 == self.opt_choice else " "
            lines.append(f" {mark} {bold(str(i))}. {q}" + (dim(f" — {why}") if why else ""))
        emit("\n".join(lines))

    def choose_option(self, idx: int) -> None:
        if not (0 <= idx < len(self.options)):
            emit(dim("no such option"))
            return
        self.user_stopped = False
        self.opt_choice = idx
        emit(green(f"✓ option {idx + 1}: ") + self.options[idx][0])
        for j in [j for j in self.jobs if j.kind == "queue_opt"]:
            j.kill()
            self.jobs.remove(j)
        if self.opt_queued_idx is not None and self.opt_queued_choice != idx:
            if self.opt_queued_idx >= 0:
                self.mpv.cmd("playlist-remove", self.opt_queued_idx)
            self.opt_queued_idx = None
            self.queue_option()
        elif not self.mpv.ensure():
            url = self.opt_urls.get(idx) or self.options[idx][0]
            self.start_play(url, chapters=self.opt_chapters, label=self.options[idx][0])

    def queue_option(self) -> None:
        if not self.options or self.user_stopped or self._is_looped():
            return
        idx = self.opt_choice
        query = self.options[idx][0]
        direct_url = self.opt_urls.get(idx)
        if direct_url:
            if not self.mpv.ensure():
                if self._continue_mode() and not self.user_stopped:
                    self.start_play(direct_url, chapters=self.opt_chapters, label=query)
                return
            pl = self.mpv.get("playlist") or []
            if self.mpv.cmd("loadfile", direct_url, "append"):
                self.opt_queued_idx = len(pl)
                self.opt_queued_choice = idx
                emit(green("+ auto-queued next: ") + short(query, 70))
            return
        self.opt_queued_idx = -1  # in flight
        self.opt_queued_choice = idx

        def done(rc: int, out: str) -> None:
            if self.opt_queued_choice != idx or self.user_stopped or self._is_looped():
                self.opt_queued_idx = None
                return
            res = self._parse_json(out)
            if rc != 0 or not res:
                emit(red(f"could not resolve option: {query}"))
                self.opt_queued_idx = None
                return
            self._remember_results(res)
            if not self.mpv.ensure():
                if self._continue_mode() and not self.user_stopped:
                    self.start_play(res[0]["url"], chapters=self.opt_chapters, label=res[0]["title"])
                else:
                    self.opt_queued_idx = None
                return
            pl = self.mpv.get("playlist") or []
            seen = self._recent_vids() | {self._meta_key(str(it.get("filename") or "")) for it in pl if it.get("filename")}
            pick = next((r for r in res if r.get("url") and self._meta_key(r["url"]) not in seen), res[0])
            if self.mpv.cmd("loadfile", pick["url"], "append"):
                self.opt_queued_idx = len(pl)
                emit(green("+ auto-queued next: ") + short(pick["title"], 70))

        argv = self.search_argv(query, 5, self.opt_chapters)
        self.jobs.append(jobs.Job("queue_opt", argv, done))

    # ── Radio Mode (long playlist from current queue or seed/prompt) ──────────
    def _radio_mode(self) -> str:
        return "dj" if str(self.cfg.get("radio", "yt")).lower() == "dj" else "yt"

    def handle_radio(self, arg: str, *, from_dj: bool = False) -> None:
        s = arg.strip()
        low = s.lower()
        if low == "mode":
            emit(dim(f"radio default: {self._radio_mode()} (use 'radio mode yt|dj')"))
            return
        if low in ("mode yt", "mode dj"):
            self.cfg["radio"] = low.split()[1]
            emit(dim(f"radio default → {self.cfg['radio']}"))
            return
        mode = self._radio_mode()
        if low == "yt" or low.startswith("yt "):
            mode, s = "yt", s[2:].strip()
        elif low == "dj" or low.startswith("dj "):
            mode, s = "dj", s[2:].strip()
        elif not from_dj and re.search(r"\b(ai|dj)\b", low):
            mode = "dj"
        size = None
        m = re.match(r"(\d+)(?:\s+|$)", s)
        if m and 5 <= int(m.group(1)) <= 100:
            size, s = int(m.group(1)), s[m.end():].strip()
        # Phrases like "radio based on current playlist" seed from active playback
        if not s or re.fullmatch(r"(?:ai\s+|dj\s+|yt\s+)?(?:based on|from)\s+(?:the\s+)?(?:current|this|my)\s+(?:playlist|queue|track|song|album|music).*?", s, re.I):
            self.start_radio(mode=mode, query=None, target_count=size)
            return
        self.start_radio(mode=mode, query=s, target_count=size)

    def _enqueue_radio_tracks(self, tracks: list[dict[str, str]], *, replace: bool, label: str) -> None:
        if not tracks:
            emit(red("radio: no tracks found"))
            return
        for t in tracks:
            self._remember_meta(t["url"], title=t["title"], duration=t.get("duration") or None)
        preview = "\n".join(
            f"  {dim(f'{i:>2}.')} {short(t['title'], 70)}" + (dim(f"  {t['duration']}") if t.get("duration") else "")
            for i, t in enumerate(tracks[:6], 1)
        )
        more = f"\n  {dim(f'… +{len(tracks) - 6} more (run q to inspect, shuffle to mix)')}" if len(tracks) > 6 else ""
        if replace or not self.mpv.ensure():
            emit(green(f"+ radio ({label}) · {len(tracks)} tracks:\n") + preview + more)
            self.start_play(tracks[0]["url"], label=tracks[0]["title"], extra_urls=[t["url"] for t in tracks[1:]])
            return
        added = 0
        for t in tracks:
            if self.mpv.cmd("loadfile", t["url"], "append"):
                added += 1
        emit(green(f"+ radio queued {added} tracks ({label}):\n") + preview + more)
        self._bg_probe_queue()
        self._save_url_cache()
        self._save_active_queue()

    def start_radio(self, *, mode: str = "yt", query: str | None = None, target_count: int | None = None) -> None:
        if target_count is None:
            target_count = int(self.cfg.get("radio_size", 18))
        if query is None and not self.mpv.ensure():
            emit(dim("nothing playing — try 'radio <artist or mood>'"))
            return
        if mode == "dj":
            self._start_radio_dj(query=query, target_count=target_count)
            return
        self._start_radio_yt(query=query, target_count=target_count)

    def _fetch_rd_mix(self, vid: str, count: int = 25) -> tuple[list[dict[str, str]], str | None]:
        """Return (tracks, error) for the YouTube Mix of `vid`; error is None on success."""
        mix_url = f"https://www.youtube.com/watch?v={vid}&list=RD{vid}"
        out, err = run_tool(
            [self._ytdlp_bin(), "--flat-playlist", "--no-warnings", "--ignore-errors",
             "--playlist-items", f"1:{count}", "--print", "%(title)s\t%(duration_string)s\t%(url)s", mix_url], 20)
        if err:
            return [], err
        rows: list[dict[str, str]] = []
        for ln in out.splitlines():
            parts = ln.split("\t", 2)
            if len(parts) < 3:
                continue
            title, dur, url = parts[0].strip(), parts[1].strip(), parts[2].strip()
            if url and "/watch?" in url:
                rows.append({"title": title, "duration": "" if dur in ("", "NA") else dur, "url": url})
        return rows, None

    def _start_radio_yt(self, *, query: str | None, target_count: int) -> None:
        replace = query is not None
        mix_len = min(100, max(25, target_count + 10))  # extra rows absorb skipped repeats
        emit(dim(f"… youtube radio (0 tok) ← {short(query, 55) if query else 'current playlist'}"))

        def build_from_seeds(seeds: list[str], seen: set[str], label: str) -> None:
            def worker() -> None:
                with ThreadPoolExecutor(max_workers=3) as pool:
                    fetched = list(pool.map(lambda v: self._fetch_rd_mix(v, mix_len), seeds[:3]))
                batches = [rows for rows, _ in fetched]
                errors = [err for _, err in fetched if err]

                def apply() -> None:
                    picked: list[dict[str, str]] = []
                    # Round-robin across seed mixes for variety when seeded from multiple queue items
                    max_len = max((len(b) for b in batches), default=0)
                    for idx in range(max_len):
                        for b in batches:
                            if idx >= len(b):
                                continue
                            rec = b[idx]
                            k = self._meta_key(rec["url"])
                            if k in seen:
                                continue
                            seen.add(k)
                            picked.append(rec)
                            if len(picked) >= target_count:
                                break
                        if len(picked) >= target_count:
                            break
                    if not picked and errors and len(errors) == len(fetched):
                        emit(red(f"radio: YouTube mix fetch failed: {errors[0]}"))
                        return
                    if not picked and query and len(query.split()) >= 3:
                        emit(dim(f"… no YouTube mix for '{short(query, 40)}' — switching to AI radio"))
                        self._start_radio_dj(query=query, target_count=target_count)
                        return
                    self._enqueue_radio_tracks(picked, replace=replace, label=label)

                self.cbq.put(apply)
                try:
                    os.write(self.wake_w, b"x")
                except OSError:
                    pass

            threading.Thread(target=worker, daemon=True).start()

        if query:
            def seed_done(rc: int, out: str) -> None:
                res, err = search_outcome(rc, out)
                if err:
                    emit(red(f"radio: search failed: {err}"))
                    return
                if not res:
                    if len(query.split()) >= 3:
                        emit(dim(f"… no YouTube seed for '{short(query, 40)}' — switching to AI radio"))
                        self._start_radio_dj(query=query, target_count=target_count)
                    else:
                        emit(red(f"radio: no YouTube results for '{query}'"))
                    return
                vid = video_id(res[0].get("url"))
                if not vid:
                    emit(red(f"radio: could not extract seed video for '{query}'"))
                    return
                # the seed itself always leads; only other recent plays are skipped
                build_from_seeds([vid], self._recent_vids() - {vid}, f"yt: {short(res[0].get('title') or query, 35)}")

            self.jobs.append(jobs.Job("radio", self.search_argv(query, 1), seed_done))
            return

        pl = self.mpv.get("playlist") or []
        cur = next((it for it in pl if it.get("current")), None)
        ordered = ([cur] + [it for it in pl if it is not cur]) if cur else list(pl)
        seeds: list[str] = []
        seen: set[str] = self._recent_vids()
        for it in ordered:
            fn = str(it.get("filename") or "")
            v = video_id(fn)
            if v:
                seen.add(v)
                if len(seeds) < 3 and v not in seeds:
                    seeds.append(v)
        if not seeds:
            emit(red("radio: current queue has no YouTube video IDs to seed from"))
            return
        cur_name = self._item_meta(cur)[0] if cur else "current queue"
        build_from_seeds(seeds, seen, f"yt: {short(cur_name, 35)}")

    def _start_radio_dj(self, *, query: str | None, target_count: int) -> None:
        replace = query is not None
        p_block = self.player_block() if self.mpv.ensure() else "[PLAYER]\nstate: stopped"
        topic = f"user request: {query}" if query else "based on the current track and queue vibe/era"
        prompt = p_block + self._recent_block() + (
            f"\n[TASK]\nBuild a radio playlist of {target_count} tracks ({topic}). "
            f"Output ONLY {target_count} lines of:\n"
            ">> radio_track <Artist - Track Title>\n"
            "Mix closely related artists, deep cuts, and natural transitions; avoid repeating anything already in [PLAYER] queue or [RECENT]. "
            "No other text, no search_web.")

        def on_resp(resp: str) -> None:
            queries: list[str] = []
            for ln in resp.splitlines():
                s = ln.strip()
                if s.startswith(">>") and s[2:].strip().lower().startswith("radio_track "):
                    q = s[2:].strip()[12:].strip()
                    if q:
                        queries.append(q)
            if not queries:
                emit(red("radio: DJ returned no tracks"))
                return
            emit(dim(f"… resolving {len(queries)} AI radio tracks on YouTube"))
            pl = self.mpv.get("playlist") or [] if (not replace and self.mpv.ensure()) else []
            seen = {self._meta_key(str(it.get("filename") or "")) for it in pl if it.get("filename")} | self._recent_vids()

            resolve_errors: list[str] = []

            def resolve_one(q: str) -> dict[str, str] | None:
                out, err = run_tool(
                    [self._ytdlp_bin(), "--flat-playlist", "--no-warnings", "--ignore-errors",
                     "--print", "%(title)s\t%(duration_string)s\t%(url)s", f"ytsearch1:{q}"], 12)
                if err:
                    resolve_errors.append(err)
                    return None
                for ln in out.splitlines():
                    parts = ln.split("\t", 2)
                    if len(parts) >= 3 and "/watch?" in parts[2]:
                        dur = parts[1].strip()
                        return {"title": parts[0].strip(), "duration": "" if dur in ("", "NA") else dur, "url": parts[2].strip()}
                return None

            def worker() -> None:
                with ThreadPoolExecutor(max_workers=5) as pool:
                    resolved = list(pool.map(resolve_one, queries[:target_count]))

                def apply() -> None:
                    if not any(resolved) and resolve_errors:
                        emit(red(f"radio: could not resolve DJ picks on YouTube: {resolve_errors[0]}"))
                        return
                    picked: list[dict[str, str]] = []
                    for rec in resolved:
                        if not rec:
                            continue
                        k = self._meta_key(rec["url"])
                        if k in seen:
                            continue
                        seen.add(k)
                        picked.append(rec)
                    label = f"dj: {short(query, 35)}" if query else "dj: current playlist"
                    self._enqueue_radio_tracks(picked, replace=replace, label=label)

                self.cbq.put(apply)
                try:
                    os.write(self.wake_w, b"x")
                except OSError:
                    pass

            threading.Thread(target=worker, daemon=True).start()

        self.run_agy("chat", prompt, on_resp, f"dj radio ({self.cfg['model']}) ← {short(query or 'current playlist', 45)}")
