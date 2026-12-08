"""Search/play/add, playback controls and the search/play helper argv."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from typing import Any
from urllib.parse import quote
import urllib.request

from .. import jobs, paths
from ..paths import SCRIPT_PATH
from ..term import bold, dim, emit, green, red, yellow
from ..text import fmt_time, is_urlish, parse_json, short, video_id
from ..tools import find_bin, install_hint, resolve_mpv
from ..youtube import search_outcome


class PlaybackMixin:
    """Search/play/add, volume, seek and chapter controls, track metadata."""

    # ── playback helpers ─────────────────────────────────────────────────────
    def _legacy_ctl(self) -> str | None:
        """Configured ytm-ctl path, or None to use the built-in helper (warns once if it is missing)."""
        conf = str(self.cfg.get("ytm_ctl") or "")
        if not conf:
            return None
        path = os.path.expanduser(conf)
        if os.path.isfile(path):
            return path
        if not self.ytm_ctl_warned:
            self.ytm_ctl_warned = True
            emit(yellow(f"⚠ ytm-ctl not found at {path} — using the built-in helper"))
        return None

    def search_argv(self, query: str, count: int, chapters: bool = False) -> list[str]:
        flags = ["-n", str(count)] + (["-c"] if chapters else [])
        ctl = self._legacy_ctl()
        if ctl:
            return [sys.executable, ctl, "search", *flags, query]
        return [sys.executable, str(SCRIPT_PATH), "--helper", "search", *flags,
                "--ytdlp", self._ytdlp_bin(), "--", query]

    def play_argv(self, url: str, chapters: bool = False) -> list[str]:
        """argv that replaces the running player with `url`; raises RuntimeError if mpv is missing."""
        ctl = self._legacy_ctl()
        if ctl:
            return [sys.executable, ctl, "play"] + (["-c"] if chapters else []) + [url]
        if self.mpv_bin is None:
            self.mpv_bin = resolve_mpv(str(self.cfg["mpv"]))  # installed since startup?
        if self.mpv_bin is None:
            raise RuntimeError(f"mpv not found — {install_hint('mpv')} (or set 'mpv' in {paths.CONFIG_PATH})")
        ytdlp = find_bin("yt-dlp", str(self.cfg["ytdlp"])) or ""
        return [sys.executable, str(SCRIPT_PATH), "--helper", "play", "--mpv", self.mpv_bin,
                "--socket", self.socket_path, "--ytdlp", ytdlp, "--", url]

    @staticmethod
    def _meta_key(url: str) -> str:
        return video_id(url) or url.strip()

    def _remember_meta(self, url: str, *, title: str | None = None,
                       duration: str | None = None, author: str | None = None) -> None:
        if not url:
            return
        k = self._meta_key(url)
        rec = self.url_meta.setdefault(k, {})
        if title and not is_urlish(title):
            rec["title"] = title
        if duration and duration not in ("--:--", "NA"):
            rec["duration"] = duration
        if author:
            rec["author"] = author
        self.url_ts[k] = time.time()

    def _remember_results(self, results: list[dict[str, Any]]) -> None:
        for r in results:
            if isinstance(r, dict) and r.get("url"):
                self._remember_meta(r["url"], title=r.get("title"), duration=r.get("duration"))

    @staticmethod
    def _is_natural_query(arg: str) -> bool:
        """Detect conversational requests like 'play me an old ...' that belong to the DJ."""
        s = arg.strip()
        if not s or s.startswith(("http://", "https://", '"', "'")):
            return False
        low = s.lower()
        first = low.split(None, 1)[0]
        if first in ("me", "us", "some", "something", "anything", "someone", "music", "songs", "tracks"):
            return True
        if "?" in low:
            return True
        if re.search(r"\b(something like|similar to|the one with|that one|for me|loop it|and loop|shuffle it|and shuffle|please|recommend|suggest)\b", low):
            return True
        return bool(re.search(r"^(an?|the)\s+(old|new|good|best|chill|dark|ambient|random)\b", low))

    def start_play(self, target: str, chapters: bool = False, label: str | None = None,
                   allow_dj_fallback: bool = False, extra_urls: list[str] | None = None) -> None:
        for j in [j for j in self.jobs if j.kind == "play"]:
            j.kill()
            self.jobs.remove(j)
        self.after_play.clear()
        self.after_play_fn = None
        if self.mpv.sock is not None:
            self._save_resume_point()
        route = "youtube url" if target.startswith(("http://", "https://")) else (
            "youtube album search" if chapters else "youtube search")
        emit(dim(f"… {route} → {short(label or target, 70)}"))
        self.loading = True
        self.user_stopped = False
        self.pick_mode = None
        self._reset_queue_state()
        self._clear_active_queue()
        self.reset_continuation()

        def launch_urls(urls: list[str]) -> None:
            try:
                argv = self.play_argv(urls[0], chapters)
            except RuntimeError as exc:
                self.loading = False
                self.after_play.clear()
                self.after_play_fn = None
                emit(red(str(exc)))
                return

            def done(rc: int, out: str) -> None:
                self.loading = False
                if rc != 0:
                    self.after_play.clear()
                    self.after_play_fn = None
                    emit(red(out.strip().splitlines()[-1] if out.strip() else f"play failed ({rc})"))
                    return
                self.init_seen.clear()
                self.last_vals.clear()
                self.last_key = None
                if self.mpv.connect():
                    for extra in urls[1:]:
                        self.mpv.cmd("loadfile", extra, "append")
                    post_fn = self.after_play_fn
                    self.after_play_fn = None
                    if post_fn is not None:
                        post_fn()
                    pending_cmds = list(self.after_play)
                    self.after_play.clear()
                    for post_cmd in pending_cmds:
                        self.dispatch(post_cmd, from_dj=True)
                    props = self.mpv.props()
                    if is_urlish(props.get("media-title")):
                        self.pending.add("title")  # announce when the real title arrives
                    else:
                        self.announce(props=props, force=True)
                    if len(urls) > 1:
                        self._bg_probe_queue()
                    self._save_active_queue()

            self.jobs.append(jobs.Job("play", argv, done))

        if target.startswith(("http://", "https://", "file://", "/")) or os.path.exists(target):
            launch_urls([target] + (extra_urls or []))
            return

        count = "1" if chapters else "5"
        s_argv = self.search_argv(target, int(count), chapters)

        def search_done(rc: int, out: str) -> None:
            res, err = search_outcome(rc, out)
            if err:
                self.loading = False
                self.after_play.clear()
                emit(red(f"search failed: {err}"))
                return
            if not res:
                self.loading = False
                self.after_play.clear()
                if allow_dj_fallback and len(target.split()) >= 4:
                    emit(dim(f"… no YouTube match → routing to dj ({self.cfg['model']})"))
                    self.ask(f"{'album' if chapters else 'play'} {target}")
                    return
                emit(red(f"no results for {target}"))
                return
            self._remember_results(res)
            launch_urls([r["url"] for r in res if r.get("url")])

        self.jobs.append(jobs.Job("play", s_argv, search_done))

    def add_to_queue(self, target: str) -> None:
        if target.isdigit() and self.results and 0 < int(target) <= len(self.results):
            r = self.results[int(target) - 1]
            if self.mpv.ensure() and self.mpv.cmd("loadfile", r["url"], "append"):
                emit(green("+ queued ") + short(r["title"], 70))
                self._bg_probe_queue()
            return
        if target.startswith(("http://", "https://")):
            if self.mpv.ensure() and self.mpv.cmd("loadfile", target, "append"):
                emit(green("+ queued ") + target)
                self._bg_probe_queue()
            return
        emit(dim(f"… youtube add search → {short(target, 60)}"))

        def done(rc: int, out: str) -> None:
            res, err = search_outcome(rc, out)
            if err:
                emit(red(f"search failed: {err}"))
                return
            if not res:
                emit(red(f"no result for {target}"))
                return
            self._remember_results(res)
            if not self.mpv.ensure():
                self.start_play(res[0]["url"], label=res[0]["title"])
                return
            if self.mpv.cmd("loadfile", res[0]["url"], "append"):
                emit(green("+ queued ") + short(res[0]["title"], 70) + dim(f" ({res[0].get('duration')})"))
                self._bg_probe_queue()

        self.jobs.append(jobs.Job("search", self.search_argv(target, 1), done))

    def search(self, query: str) -> None:
        emit(dim(f"… youtube search → {short(query, 60)}"))

        def done(rc: int, out: str) -> None:
            res, err = search_outcome(rc, out)
            if err:
                emit(red(f"search failed: {err}"))
                return
            if not res:
                emit(red(f"no results for {query}"))
                return
            self.results = res
            self.pick_mode = "search"
            self._remember_results(res)
            lines = [f"  {bold(str(i))}. {short(r['title'], 72)} {dim(r.get('duration') or '')}" for i, r in enumerate(res, 1)]
            emit("\n".join(lines) + "\n" + dim("  type a number to play it, or 'add N' to queue it"))

        self.jobs.append(jobs.Job("search", self.search_argv(query, 5), done))

    _parse_json = staticmethod(parse_json)

    def stop_playback(self) -> None:
        self.user_stopped = True
        for j in [j for j in self.jobs if j.kind in ("shortlist", "queue_opt")]:
            j.kill()
            self.jobs.remove(j)
        self._reset_queue_state()
        self._clear_active_queue()
        self.reset_continuation()
        if self.mpv.ensure():
            self._save_resume_point()
            self.mpv.cmd("quit")
        else:
            emit(dim("nothing playing"))

    def set_volume(self, spec: str) -> None:
        if not self.mpv.ensure():
            emit(dim("nothing playing"))
            return
        if spec.startswith(("+", "-")):
            cur = self.mpv.get("volume") or 0
            new = float(cur) + float(spec)
        else:
            new = float(spec)
        self.mpv.cmd("set_property", "volume", max(0.0, min(130.0, new)))
        self.show_status()

    def chapter(self, spec: str) -> None:
        if not self.mpv.ensure():
            emit(dim("nothing playing"))
            return
        p = self.mpv.props(("chapter-list", "chapter", "chapters", "time-pos", "duration", "path", "playlist"))
        cur_ch, ch_cnt, _, ch_items, is_virt = self._active_chapters(p)
        if spec == "list":
            if not ch_items:
                emit(dim("no chapters"))
                return
            emit("\n".join(
                (green("▶") if i == cur_ch else " ") + f" {i:>2}  {dim(fmt_time(ch.get('time')))}  {short(ch.get('title'), 70)}"
                for i, ch in enumerate(ch_items)))
            return
        if not ch_items:
            emit(dim("no chapters"))
            return
        if spec.startswith(("+", "-")):
            if cur_ch is None:
                emit(dim("no chapters"))
                return
            target = max(0, min(len(ch_items) - 1, cur_ch + int(spec)))
        else:
            target = max(0, min(len(ch_items) - 1, int(spec)))
        pl = p.get("playlist") or []
        cur_it = next((it for it in pl if it.get("current")), None)
        if cur_it and cur_it.get("id") is not None:
            key = (int(cur_it["id"]), target)
            self.nav_target = key
            self.active_vitem = key
        if is_virt:
            self.mpv.cmd("set_property", "time-pos", float(ch_items[target]["time"]))
            self.mpv.cmd("set_property", "pause", False)
            self.announce(force=True)
        else:
            self.mpv.cmd("set_property", "chapter", target)
            self.mpv.cmd("set_property", "pause", False)

    def _item_meta(self, item: dict[str, Any]) -> tuple[str, str, str]:
        fn = str(item.get("filename") or "")
        raw_title = item.get("title")
        meta = self.url_meta.get(self._meta_key(fn)) or {}
        title = raw_title if (isinstance(raw_title, str) and not is_urlish(raw_title)) else (meta.get("title") or fn)
        return str(title), meta.get("duration", ""), meta.get("author", "")

    @staticmethod
    def _fetch_oembed(url: str) -> tuple[str, str | None, str | None]:
        try:
            api = f"https://www.youtube.com/oembed?url={quote(url, safe='')}&format=json"
            with urllib.request.urlopen(api, timeout=2.5) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            return url, data.get("title"), data.get("author_name")
        except Exception:
            return url, None, None

    @staticmethod
    def _loop_flag(props: dict[str, Any]) -> str | None:
        lf, lp = props.get("loop-file"), props.get("loop-playlist")
        if lf not in (None, False, "no"):
            return "↻ file" if lf in (True, "inf") else f"↻ file×{lf}"
        if lp not in (None, False, "no"):
            return "↻ all" if lp in (True, "inf") else f"↻ all×{lp}"
        return None

    def _ytdlp_bin(self) -> str:
        return find_bin("yt-dlp", str(self.cfg["ytdlp"])) or "yt-dlp"  # bare name -> run_tool reports "not found"
