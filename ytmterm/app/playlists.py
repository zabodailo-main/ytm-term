"""Local saved playlists (0 tokens)."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from .. import paths
from ..config import atomic_write_text
from ..term import bold, cyan, dim, emit, green, red


class PlaylistsMixin:
    """Local saved playlists (`pl save|load|add|rm`)."""

    @staticmethod
    def _playlist_slug(name: str) -> str:
        slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", name.strip()).strip("._-").lower()
        return slug or "playlist"

    def _read_playlists(self) -> list[dict[str, Any]]:
        if not paths.PLAYLISTS_DIR.is_dir():
            return []
        entries: list[dict[str, Any]] = []
        for path in sorted(paths.PLAYLISTS_DIR.glob("*.json")):
            try:
                data = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and isinstance(data.get("sources"), list):
                data["_path"] = path
                entries.append(data)
        entries.sort(key=lambda d: str(d.get("updated_at") or ""), reverse=True)
        return entries

    def _resolve_playlist(self, spec: str) -> dict[str, Any] | None:
        s = spec.strip()
        items = self._read_playlists()
        if s.isdigit():
            pool = self.saved_playlists or items
            idx = int(s) - 1
            if 0 <= idx < len(pool):
                return pool[idx]
            return None
        slug = self._playlist_slug(s)
        low = s.lower()
        for it in items:
            if str(it.get("name") or "").lower() == low or it["_path"].stem.lower() == slug:
                return it
        return None

    def handle_playlist(self, arg: str) -> None:
        """Dispatch local 0-token playlist management commands."""
        s = arg.strip()
        if not s or s.lower() == "list":
            self.list_playlists()
            return
        parts = s.split(None, 1)
        sub = parts[0].lower()
        rest = parts[1].strip() if len(parts) > 1 else ""
        if sub in ("save", "s"):
            if rest:
                self.save_playlist(rest)
            else:
                emit(dim("usage: pl save <name>"))
        elif sub in ("load", "l", "play"):
            if rest:
                self.load_playlist(rest)
            else:
                emit(dim("usage: pl load <name|N>"))
        elif sub in ("add", "a", "append"):
            if rest:
                self.add_playlist(rest)
            else:
                emit(dim("usage: pl add <name|N>"))
        elif sub in ("rm", "del", "delete", "remove"):
            if rest:
                self.remove_playlist(rest)
            else:
                emit(dim("usage: pl rm <name|N>"))
        elif self._resolve_playlist(s) is not None:
            self.load_playlist(s)
        else:
            emit(dim("usage: pl [list] | pl save <name> | pl load|add|rm <name|N>"))

    def list_playlists(self) -> None:
        """List locally saved playlists (0 tokens); type a number afterward to load."""
        items = self._read_playlists()
        self.saved_playlists = items
        if not items:
            emit(dim("no saved playlists yet — use 'pl save <name>' (or 'save <name>')"))
            return
        self.pick_mode = "playlists"
        lines = []
        for i, it in enumerate(items, 1):
            cnt = it.get("tracks_count") or len(it.get("sources") or [])
            sh = cyan(" ⇄") if it.get("shuffled") else ""
            stamp = str(it.get("updated_at") or "")[:10]
            num = bold(f"{i:>2}")
            lines.append(f"  {num}. {it.get('name', it['_path'].stem)}{sh}  {dim(f'({cnt} tracks · {stamp})')}")
        lines.append(dim("  type a number to load, or 'pl save|load|add|rm <name|N>'"))
        emit("\n".join(lines))

    def save_playlist(self, name: str) -> None:
        """Save current queue + cached chapters/split state locally (0 tokens)."""
        if not self.mpv.ensure():
            emit(dim("nothing playing — start playback first before saving"))
            return
        vq, p = self._sync_queue()
        pl = p.get("playlist") or []
        if not pl:
            emit(dim("queue empty"))
            return
        sources: list[dict[str, Any]] = []
        id_to_src: dict[int, int] = {}
        for pos, it in enumerate(pl):
            eid = it.get("id")
            fn = str(it.get("filename") or "")
            if eid is None or not fn:
                continue
            eid = int(eid)
            k = self._meta_key(fn)
            title, dur, author = self._item_meta(it)
            id_to_src[eid] = len(sources)
            sources.append({
                "url": fn,
                "meta_key": k,
                "title": title,
                "duration": dur,
                "author": author,
                "chapters": self.url_chapters.get(k),
                "probed": k in self.probed_urls or k in self.url_chapters,
            })
        if not sources:
            emit(red("nothing saveable in queue"))
            return
        removed = [
            [id_to_src[eid], ch]
            for eid, ch in sorted(self.removed_items, key=lambda x: (x[0], -1 if x[1] is None else x[1]))
            if eid in id_to_src
        ]
        order = (
            [[id_to_src[eid], ch] for eid, ch in self.queue_order if eid in id_to_src]
            if self.queue_order is not None else None
        )
        slug = self._playlist_slug(name)
        payload = {
            "name": name.strip(),
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "shuffled": self.shuffled,
            "tracks_count": len(vq),
            "sources": sources,
            "removed_items": removed,
            "queue_order": order,
        }
        try:
            atomic_write_text(paths.PLAYLISTS_DIR / f"{slug}.json", json.dumps(payload, indent=2))
            self._save_url_cache()
        except OSError as exc:
            emit(red(f"could not save playlist: {exc}"))
            return
        self.saved_playlists = self._read_playlists()
        emit(green(f"+ saved playlist '{payload['name']}' ") + dim(f"({len(vq)} track(s) across {len(sources)} source(s))"))

    def _preload_playlist_sources(self, sources: list[dict[str, Any]]) -> list[str]:
        urls: list[str] = []
        for src in sources:
            if not isinstance(src, dict) or not src.get("url"):
                continue
            url = str(src["url"])
            urls.append(url)
            k = self._meta_key(url)
            self._remember_meta(url, title=src.get("title"), duration=src.get("duration"), author=src.get("author"))
            ch = src.get("chapters")
            if isinstance(ch, dict) and isinstance(ch.get("items"), list):
                self.url_chapters[k] = {"virtual": bool(ch.get("virtual")), "items": ch["items"]}
                self.probed_urls.add(k)
            elif src.get("probed"):
                self.probed_urls.add(k)
        self._save_url_cache()
        return urls

    def load_playlist(self, spec: str) -> None:
        """Load a saved local playlist with cached splits and order (0 tokens)."""
        data = self._resolve_playlist(spec)
        if not data:
            emit(red(f"playlist '{spec}' not found (run 'pl' to list)"))
            return
        sources = [s for s in (data.get("sources") or []) if isinstance(s, dict) and s.get("url")]
        urls = self._preload_playlist_sources(sources)
        if not urls:
            emit(red(f"playlist '{data.get('name', spec)}' is empty"))
            return
        self.pick_mode = None

        def apply_saved() -> None:
            pl = self.mpv.get("playlist") or []
            src_to_id = {i: int(pl[i]["id"]) for i in range(min(len(sources), len(pl))) if pl[i].get("id") is not None}
            self.removed_items = {
                (src_to_id[int(r[0])], None if r[1] is None else int(r[1]))
                for r in (data.get("removed_items") or [])
                if isinstance(r, list) and len(r) == 2 and int(r[0]) in src_to_id
            }
            qo = data.get("queue_order")
            self.queue_order = (
                [(src_to_id[int(x[0])], None if x[1] is None else int(x[1]))
                 for x in qo if isinstance(x, list) and len(x) == 2 and int(x[0]) in src_to_id]
                if isinstance(qo, list) else None
            )
            self.shuffled = bool(data.get("shuffled")) and self.queue_order is not None
            if self.queue_order is not None or self.removed_items:
                self.mpv.cmd("set_property", "keep-open", "always")
            vq, p = self._sync_queue()
            if vq and (self.queue_order is not None or self.removed_items):
                first = vq[0]
                if first["pos"] != 0 or first["ch"] not in (None, 0):
                    self._jump_to_vitem(first)
            self._arm_vtrack_timer(p)
            self._save_active_queue()

        self.start_play(urls[0], label=f"playlist '{data.get('name', spec)}'", extra_urls=urls[1:])
        self.after_play_fn = apply_saved

    def add_playlist(self, spec: str) -> None:
        """Append all tracks from a saved local playlist to the current queue (0 tokens)."""
        data = self._resolve_playlist(spec)
        if not data:
            emit(red(f"playlist '{spec}' not found (run 'pl' to list)"))
            return
        if not self.mpv.ensure():
            self.load_playlist(spec)
            return
        sources = [s for s in (data.get("sources") or []) if isinstance(s, dict) and s.get("url")]
        urls = self._preload_playlist_sources(sources)
        if not urls:
            emit(red(f"playlist '{data.get('name', spec)}' is empty"))
            return
        before_len = len(self.mpv.get("playlist") or [])
        added = 0
        for u in urls:
            if self.mpv.cmd("loadfile", u, "append"):
                added += 1
        pl = self.mpv.get("playlist") or []
        tail = pl[before_len:]
        src_to_id = {i: int(tail[i]["id"]) for i in range(min(len(sources), len(tail))) if tail[i].get("id") is not None}
        for r in (data.get("removed_items") or []):
            if isinstance(r, list) and len(r) == 2 and int(r[0]) in src_to_id:
                self.removed_items.add((src_to_id[int(r[0])], None if r[1] is None else int(r[1])))
        if self.removed_items:
            self.mpv.cmd("set_property", "keep-open", "always")
        self._sync_queue()
        self._save_active_queue()
        emit(green(f"+ added playlist '{data.get('name', spec)}' ") + dim(f"({added} source(s), cached metadata ready)"))

    def remove_playlist(self, spec: str) -> None:
        """Delete a locally saved playlist file."""
        data = self._resolve_playlist(spec)
        if not data:
            emit(red(f"playlist '{spec}' not found"))
            return
        try:
            data["_path"].unlink()
        except OSError as exc:
            emit(red(f"could not remove playlist: {exc}"))
            return
        self.saved_playlists = self._read_playlists()
        emit(dim(f"deleted playlist '{data.get('name', spec)}'"))
