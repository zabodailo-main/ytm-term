"""The agy-backed DJ: models, requests, transcripts/log, liner-notes cards."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .. import jobs, paths
from ..config import atomic_write_text
from ..notes import notes_key, notes_read, notes_write
from ..paths import APP_DIR
from ..term import bold, cyan, dim, emit, green, magenta, md_inline, red, yellow
from ..text import clean_description, short
from ..tools import find_bin


class DjMixin:
    """agy companion: model choice, DJ calls, transcripts and log, recommendation cards."""

    def _agy_bin(self) -> str | None:
        return find_bin("agy", str(self.cfg["agy"]))

    def _no_agy(self) -> None:
        emit(yellow(f"DJ unavailable: agy not found (install it or set 'agy' in {paths.CONFIG_PATH}). ")
             + dim("0-token commands still work: play, album, search, add, radio yt, continue yt, q, pl."))

    def agy_argv(self, prompt: str, *, web: bool | None = None) -> list[str]:
        use_web = self.cfg["web"] if web is None else web
        agent = "ytm-dj" if use_web else "ytm-dj-noweb"
        return [self._agy_bin() or os.path.expanduser(str(self.cfg["agy"]) or "agy"), "--agent", agent, "--model", self.cfg["model"],
                "--disable-slash-commands", "--output-format", "json",
                "--print-timeout", str(self.cfg["print_timeout"]), "-p", prompt]

    @staticmethod
    def _model_sort_key(item: tuple[str, str]) -> tuple[int, int, str]:
        mid = item[0].lower()
        tiers = (
            ("gemini-3.8-flash", 0),
            ("gemini-4-hydrogen", 1),
            ("gpt-oss", 2),
            ("gemini-4-neon", 3),
            ("gemini-pro-orchestrator-neon", 4),
            ("gemini-pro-orchestrator-argon", 5),
            ("gemini-pro-orchestrator", 6),
            ("gemini-4-argon", 7),
            ("gemini-4-carbon", 8),
            ("claude-sonnet", 9),
            ("claude-opus", 10),
        )
        tier = next((rank for prefix, rank in tiers if mid.startswith(prefix)), 50)
        efforts = {"low": 0, "medium": 1, "high": 2, "xhigh": 3}
        effort = next((val for key, val in efforts.items() if mid.endswith(f"-{key}")), 1)
        return (tier, effort, mid)

    def _fetch_models(self, on_ready: Callable[[list[tuple[str, str]]], None]) -> None:
        if self.available_models is not None:
            on_ready(self.available_models)
            return
        for j in [j for j in self.jobs if j.kind == "models"]:
            j.kill()
            self.jobs.remove(j)
        emit(dim("… fetching available agy models"))

        def done(rc: int, out: str) -> None:
            cleaned = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", out).replace("\r", "\n")
            models: list[tuple[str, str]] = []
            for ln in cleaned.splitlines():
                m = re.match(r"^\s*([A-Za-z0-9._-]+)(?:\t|\s{2,})(.+?)\s*$", ln)
                if m and not m.group(1).startswith("Fetching"):
                    models.append((m.group(1), m.group(2)))
            if rc != 0 or not models:
                emit(red(f"failed to list agy models (rc {rc})"))
                return
            models.sort(key=self._model_sort_key)
            self.available_models = models
            on_ready(models)

        agy = self._agy_bin()
        if agy is None:
            self._no_agy()
            return
        self.jobs.append(jobs.Job("models", [agy, "models"], done, merge_stderr=True))

    def list_models(self) -> None:
        def show(models: list[tuple[str, str]]) -> None:
            cur = self.cfg["model"]
            self.pick_mode = "models"
            avg_tok: dict[str, list[int]] = {}
            for e in self._read_session_history(200) + self.dj_log:
                m, t = e.get("model"), e.get("tokens")
                if m and isinstance(t, int) and t > 0:
                    avg_tok.setdefault(m, []).append(t)
            lines = [cyan("Available agy models") + dim(f" (lightest → heaviest · current: {cur}):")]
            for idx, (mid, label) in enumerate(models, 1):
                mark = green("●") if mid == cur else " "
                hist = avg_tok.get(mid)
                extra = dim(f"  avg {sum(hist) // len(hist) / 1000:.1f}k tok") if hist else ""
                lines.append(f" {mark} {bold(f'{idx:>2}')}. {bold(f'{mid:<32}')} {dim(label)}{extra}")
            lines.append(dim("  type a number (or 'model <N|id>') to switch"))
            emit("\n".join(lines))

        self._fetch_models(show)

    def set_model(self, spec: str) -> None:
        def apply(models: list[tuple[str, str]]) -> None:
            s = spec.strip()
            if s.isdigit():
                idx = int(s) - 1
                if 0 <= idx < len(models):
                    mid, lbl = models[idx]
                    self.cfg["model"] = mid
                    emit(green("✓ model → ") + f"{mid} " + dim(f"({lbl})"))
                else:
                    emit(red(f"no model #{s} (1–{len(models)})"))
                return
            q = s.lower()
            exact = [(mid, lbl) for mid, lbl in models if mid.lower() == q or lbl.lower() == q]
            if exact:
                mid, lbl = exact[0]
                self.cfg["model"] = mid
                emit(green("✓ model → ") + f"{mid} " + dim(f"({lbl})"))
                return
            partial = [(mid, lbl) for mid, lbl in models if q in mid.lower() or q in lbl.lower()]
            if len(partial) == 1:
                mid, lbl = partial[0]
                self.cfg["model"] = mid
                emit(green("✓ model → ") + f"{mid} " + dim(f"({lbl})"))
                return
            emit(red(f"unknown model '{spec}' (current: {self.cfg['model']})"))
            candidates = partial or models
            emit(dim("  matches: " if partial else "  run 'models' to pick by number; available: ")
                 + ", ".join(m[0] for m in candidates[:12])
                 + (f" … (+{len(candidates) - 12})" if len(candidates) > 12 else ""))

        self._fetch_models(apply)

    # ── token budget ──────────────────────────────────────────────────────────
    def _budget(self) -> int:
        return int(self.cfg.get("token_budget") or 0)

    def handle_tokens(self, arg: str = "") -> None:
        """`tokens` shows usage; `tokens budget N|off` sets the session budget (not saved to config)."""
        words = arg.lower().split()
        if words and words[0] == "budget" and len(words) == 2:
            val = words[1].replace(",", "").replace("_", "")
            mult = 1000 if val.endswith("k") else 1
            val = val[:-1] if val.endswith("k") else val
            if val in ("off", "0"):
                self.cfg["token_budget"] = 0
            elif val.isdigit():
                self.cfg["token_budget"] = int(val) * mult
            else:
                emit(dim("usage: tokens [budget <N|Nk|off>]"))
                return
            self.tok_warned = 0
            self._budget_check(announce_ok=False)
        elif words:
            emit(dim("usage: tokens [budget <N|Nk|off>]"))
            return
        budget = self._budget()
        line = f"{self.tok_calls} DJ calls · {self.tok_total:,} tokens this session"
        if budget:
            line += f" · budget {budget:,} ({self.tok_total * 100 // budget}%)"
            if self.tok_total >= budget:
                line += " — automatic DJ calls paused"
        emit(dim(line))

    def _budget_check(self, announce_ok: bool = True) -> None:
        """Warn once when the session crosses 80% and 100% of `token_budget`."""
        budget = self._budget()
        if not budget:
            return
        pct = self.tok_total * 100 // budget
        level = 100 if pct >= 100 else (80 if pct >= 80 else 0)
        if level > self.tok_warned:
            self.tok_warned = level
            if level == 100:
                emit(yellow(f"⚠ token budget reached: {self.tok_total:,}/{budget:,} — automatic DJ calls "
                            "(session cards, DJ up-next) paused; explicit requests still run "
                            "('tokens budget <N|off>' to change)"))
            else:
                emit(yellow(f"⚠ {pct}% of token budget used ({self.tok_total:,}/{budget:,})"))

    def _over_budget(self) -> bool:
        budget = self._budget()
        return bool(budget) and self.tok_total >= budget

    def run_agy(self, kind: str, prompt: str, on_text: Callable[[str], None], note: str,
                _retried_model: bool = False, auto: bool = False, web: bool | None = None) -> None:
        """Run one DJ request; `auto` marks calls the user didn't ask for (skipped once over budget)."""
        if self._agy_bin() is None:
            self._no_agy()
            return
        if auto and self._over_budget():
            emit(dim(f"(token budget reached — skipped automatic {kind}; 'tokens' for details)"))
            return
        if not auto and self._over_budget():
            emit(yellow(f"⚠ over token budget ({self.tok_total:,}/{self._budget():,}) — running anyway"))
        for j in [j for j in self.jobs if j.kind == kind]:  # latest request of a kind wins
            j.kill()
            self.jobs.remove(j)
        emit(dim(f"… {note}"))

        job: jobs.Job | None = None

        def done(rc: int, out: str) -> None:
            err = job.read_err() if job is not None else ""
            if job is not None:
                job.discard_err()
            res = self._parse_json(out)
            if not isinstance(res, dict):
                emit(red(f"DJ call failed (rc {rc}): {err or out.strip()[-300:] or 'no output'}"))
                return
            usage = res.get("usage") or {}
            tok = int(usage.get("total_tokens") or 0)
            cid = str(res.get("conversation_id") or "")
            dur = float(res.get("duration_seconds") or 0)
            self.tok_total += tok
            self.tok_calls += 1
            self._budget_check()
            steps = self._snapshot_transcript(cid)
            if res.get("status") != "SUCCESS":
                if self.cfg.get("auto_clean") and cid:
                    self._clean_cids([cid], quiet=True)
                err_msg = str(res.get("error") or "")
                if not _retried_model and "invalid model selection" in err_msg.lower():
                    old_m = self.cfg["model"]

                    def fallback(models: list[tuple[str, str]]) -> None:
                        self.cfg["model"] = models[0][0]
                        emit(yellow(f"model '{old_m}' unavailable — switched to {models[0][0]}"))
                        self.run_agy(kind, prompt, on_text, note, _retried_model=True, auto=auto, web=web)

                    self._fetch_models(fallback)
                    return
                emit(red(f"DJ error: {short(err_msg, 300)}"))
                return
            raw_resp = str(res.get("response") or "").strip()
            self._record_dj_call(kind=kind, cid=cid, tokens=tok, duration=dur, prompt=prompt, response=raw_resp,
                                 steps=steps, web=web)
            if self.cfg.get("auto_clean") and cid:
                self._clean_cids([cid], quiet=True)
            on_text(raw_resp)
            cid_tag = f" · id {cid[:8]}" if cid else ""
            emit(dim(f"   · {tok / 1000:.1f}k tok · {dur:.1f}s · session {self.tok_total / 1000:.1f}k{cid_tag}"))

        try:
            job = jobs.Job(kind, self.agy_argv(prompt, web=web), done, cwd=str(APP_DIR), merge_stderr=False)
        except FileNotFoundError:
            self._no_agy()
            return
        self.jobs.append(job)

    @staticmethod
    def _prompt_summary(prompt: str) -> str:
        for tag in ("[USER]", "[TASK]"):
            if tag in prompt:
                part = prompt.split(tag, 1)[1].strip().splitlines()[0]
                return short(part, 60)
        return short(prompt.strip().splitlines()[0] if prompt.strip() else "", 60)

    def _record_dj_call(self, *, kind: str, cid: str, tokens: int, duration: float, prompt: str, response: str,
                        steps: list[dict[str, Any]] | None = None, web: bool | None = None) -> None:
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "kind": kind,
            "conversation_id": cid,
            "model": self.cfg["model"],
            "web": bool(self.cfg["web"] if web is None else web),
            "tokens": tokens,
            "duration": round(duration, 2),
            "summary": self._prompt_summary(prompt),
            "prompt": prompt,
            "response": response,
            "steps": steps or [],
        }
        self.dj_log.append(entry)
        try:
            paths.SESSIONS_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            disk_entry = {k: v for k, v in entry.items() if k not in ("prompt", "response", "steps")}
            with paths.SESSIONS_LOG_PATH.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(disk_entry) + "\n")
        except OSError:
            pass

    @staticmethod
    def _transcript_src(cid: str) -> Path | None:
        if not cid or not re.fullmatch(r"[A-Za-z0-9-]+", cid):
            return None
        logs_dir = paths.BRAIN_DIR / cid / ".system_generated" / "logs"
        for p in (logs_dir / "transcript_full.jsonl", logs_dir / "transcript.jsonl", paths.TRANSCRIPTS_DIR / f"{cid}.jsonl"):
            if p.is_file():
                return p
        return None

    def _snapshot_transcript(self, cid: str) -> list[dict[str, Any]]:
        """Copy agy's transcript locally before auto-cleaning the agy conversation."""
        steps = self._read_transcript(cid)
        src = self._transcript_src(cid)
        if src is not None and src.parent != paths.TRANSCRIPTS_DIR:
            try:
                atomic_write_text(paths.TRANSCRIPTS_DIR / f"{cid}.jsonl", src.read_text(encoding="utf-8", errors="replace"))
                files = sorted(paths.TRANSCRIPTS_DIR.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
                for old in files[paths.MAX_TRANSCRIPTS:]:
                    old.unlink(missing_ok=True)
            except OSError:
                pass
        return steps

    def _clean_cids(self, cids: list[str], quiet: bool = False) -> None:
        clean_ids = [c for c in dict.fromkeys(cids) if c and re.fullmatch(r"[A-Za-z0-9-]+", c)]
        if not clean_ids:
            if not quiet:
                emit(dim("nothing to clean"))
            return
        agy = self._agy_bin()
        if agy is None:
            return
        argv = [agy, "conversations", "clean", "--yes", *clean_ids]

        def done(rc: int, out: str) -> None:
            if not quiet:
                emit(dim(out.strip().splitlines()[-1] if out.strip() else f"clean exited ({rc})"))

        self.jobs.append(jobs.Job("clean", argv, done))

    @staticmethod
    def _read_session_history(limit: int = 20) -> list[dict[str, Any]]:
        try:
            lines = paths.SESSIONS_LOG_PATH.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out: list[dict[str, Any]] = []
        for ln in lines[-limit:]:
            try:
                rec = json.loads(ln)
                if isinstance(rec, dict):
                    out.append(rec)
            except ValueError:
                continue
        return out

    @classmethod
    def _read_transcript(cls, cid: str) -> list[dict[str, Any]]:
        path = cls._transcript_src(cid)
        if path is None:
            return []
        steps: list[dict[str, Any]] = []
        try:
            for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if ln.strip():
                    try:
                        steps.append(json.loads(ln))
                    except ValueError:
                        continue
            return steps
        except OSError:
            return []

    @staticmethod
    def _strip_request_tags(raw: str) -> str:
        m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", raw, re.S)
        return m.group(1).strip() if m else raw.strip()

    def _resolve_cid_prefix(self, prefix: str) -> str | None:
        p = prefix.lower()
        for entry in reversed(self.dj_log):
            cid = entry.get("conversation_id") or ""
            if cid.lower().startswith(p):
                return cid
        for entry in reversed(self._read_session_history(200)):
            cid = entry.get("conversation_id") or ""
            if cid.lower().startswith(p):
                return cid
        for d, suf in ((paths.TRANSCRIPTS_DIR, ".jsonl"), (paths.BRAIN_DIR, "")):
            try:
                for p_item in d.iterdir():
                    stem = p_item.stem if suf else p_item.name
                    if stem.lower().startswith(p) and (p_item.is_file() if suf else p_item.is_dir()):
                        return stem
            except OSError:
                pass
        return None

    def _format_log_entry(self, entry: dict[str, Any], index: int | None = None) -> str:
        cid = entry.get("conversation_id") or ""
        steps = entry.get("steps") or self._read_transcript(cid)
        model = entry.get("model") or next((s.get("model") for s in steps if s.get("model")), "")
        tokens = entry.get("tokens")
        if tokens is None and steps:
            tokens = sum(int(s.get("input_tokens") or 0) + int(s.get("output_tokens") or 0)
                         for s in steps if s.get("type") == "PLANNER_RESPONSE")
        hdr_bits = [f"#{index}" if index is not None else "call", entry.get("kind") or "agy",
                    model, f"{tokens:,} tok" if isinstance(tokens, int) else ""]
        if entry.get("duration"):
            hdr_bits.append(f"{entry['duration']}s")
        if entry.get("ts"):
            hdr_bits.append(entry["ts"])
        if cid:
            hdr_bits.append(cid)
        out = [cyan("┌─ " + " · ".join(str(b) for b in hdr_bits if b))]
        if steps:
            for st in steps:
                stype = st.get("type")
                if stype == "USER_INPUT":
                    body = self._strip_request_tags(str(st.get("content") or ""))
                    out.append(dim("│ ") + yellow("[USER_INPUT]"))
                    for ln in body.splitlines():
                        out.append(dim("│   ") + ln)
                elif stype == "PLANNER_RESPONSE":
                    toks = f"in={st.get('input_tokens', 0)} cache={st.get('cache_read_tokens', 0)} out={st.get('output_tokens', 0)}"
                    out.append(dim("│ ") + magenta(f"[MODEL {st.get('model', '')}]") + dim(f" ({toks})"))
                    if st.get("thinking"):
                        out.append(dim("│   [thinking] ") + dim(str(st["thinking"]).strip()))
                    for tc in st.get("tool_calls") or []:
                        args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                        arg_str = ", ".join(f"{k}={v}" for k, v in args.items())
                        out.append(dim("│   ") + green(f"⚙ {tc.get('name')}({arg_str})"))
                    if st.get("content"):
                        for ln in str(st["content"]).splitlines():
                            out.append(dim("│   ") + ln)
                elif stype == "GENERIC":
                    out.append(dim("│ ") + green("[TOOL_OUTPUT]"))
                    for ln in str(st.get("content") or "").splitlines():
                        out.append(dim("│   ") + ln)
        else:
            if entry.get("prompt"):
                out.append(dim("│ ") + yellow("[PROMPT]"))
                for ln in str(entry["prompt"]).splitlines():
                    out.append(dim("│   ") + ln)
            if entry.get("response"):
                out.append(dim("│ ") + magenta("[RESPONSE]"))
                for ln in str(entry["response"]).splitlines():
                    out.append(dim("│   ") + ln)
            if not entry.get("prompt") and not entry.get("response"):
                out.append(dim("│   (transcript not found on disk)"))
        out.append(cyan("└─"))
        return "\n".join(out)

    def show_log(self, spec: str = "") -> None:
        arg = spec.strip()
        if arg in ("list", "ls"):
            if not self.dj_log:
                emit(dim("no DJ calls yet this session (use 'log hist' for past sessions)"))
                return
            lines = [cyan("DJ calls this session") + dim(" ('log N' or 'log all' for full transcript):")]
            for i, e in enumerate(self.dj_log, 1):
                cid = (e.get("conversation_id") or "")[:8]
                lines.append(f"  {bold(str(i))}. {e['kind']:<9} {e['tokens']:>5,} tok  {e['duration']:>4.1f}s  {dim(cid)}  {e['summary']}")
            emit("\n".join(lines))
            return
        if arg == "hist":
            hist = self._read_session_history(20)
            if not hist:
                emit(dim("no recorded DJ history yet"))
                return
            lines = [cyan("Recent DJ calls") + dim(" ('log <id>' for full transcript):")]
            for e in hist:
                cid = (e.get("conversation_id") or "")[:8]
                lines.append(f"  {dim(e.get('ts', '')[5:16])}  {e.get('kind', ''):<9} {e.get('tokens', 0):>5,} tok  {cyan(cid)}  {e.get('summary', '')}")
            emit("\n".join(lines))
            return
        if arg == "clean":
            cids = [e.get("conversation_id") or "" for e in self.dj_log + self._read_session_history(200)]
            existing = [c for c in dict.fromkeys(cids) if c and (paths.BRAIN_DIR / c).exists()]
            self._clean_cids(existing)
            return
        if arg == "all":
            if not self.dj_log:
                emit(dim("no DJ calls yet this session"))
                return
            emit("\n".join(self._format_log_entry(e, i) for i, e in enumerate(self.dj_log, 1)))
            return
        if not arg:
            if not self.dj_log:
                emit(dim("no DJ calls yet this session (use 'log hist' for past sessions)"))
                return
            emit(self._format_log_entry(self.dj_log[-1], len(self.dj_log)))
            return
        if arg.isdigit():
            idx = int(arg) - 1
            if not (0 <= idx < len(self.dj_log)):
                emit(dim(f"no call #{arg} (have {len(self.dj_log)} this session)"))
                return
            emit(self._format_log_entry(self.dj_log[idx], idx + 1))
            return
        cid = self._resolve_cid_prefix(arg)
        if cid:
            matched = next((e for e in reversed(self.dj_log) if e.get("conversation_id") == cid), None)
            if not matched:
                matched = next((e for e in reversed(self._read_session_history(200)) if e.get("conversation_id") == cid), None)
            emit(self._format_log_entry(matched or {"conversation_id": cid}))
            return
        emit(dim(f"no conversation matching '{arg}'"))

    def ask(self, text: str) -> None:
        if not text:
            return
        hist = "\n".join(f"user: {short(u, 300)}\ndj: {short(d, 300)}" for u, d in self.history)
        prompt = (self.player_block(include_chapters=True) + self._recent_block()
                  + (f"\n[HISTORY]\n{hist}" if hist else "") + f"\n[USER]\n{text}")

        def on_text(resp: str) -> None:
            said, ran = self.render_dj(resp)
            self.history.append((text, said + (f" [ran: {'; '.join(ran)}]" if ran else "")))

        self.run_agy("chat", prompt, on_text, f"dj ({self.cfg['model']}) ← {short(text, 55)}")

    def render_dj(self, resp: str) -> tuple[str, list[str]]:
        said, cmds = [], []
        for ln in resp.splitlines():
            s = ln.strip()
            if s.startswith(">>"):
                cmds.append(s[2:].strip())
            elif s:
                said.append(s)
        if said:
            emit(magenta("dj ›") + " " + ("\n     ".join(md_inline(s) for s in said)))
        had_opts = False
        defer_after_play = False
        for cmd in cmds:
            low = cmd.lower()
            if low.startswith("option "):
                if not had_opts:
                    self.options, self.opt_choice, had_opts = [], 0, True
                self.dispatch(cmd, from_dj=True)
                continue
            emit(dim("     ▶ " + cmd))
            if defer_after_play:
                self.after_play.append(cmd)
                continue
            if not self.dispatch(cmd, from_dj=True):
                emit(dim("       (ignored: unknown command)"))
                continue
            if low.startswith(("play ", "album ")):
                defer_after_play = True
        if had_opts:
            self.opt_for = self.mpv.get("path") if self.mpv.ensure() else None
            self.show_options()
        return " ".join(said), cmds

    # ── Session Mode: liner-notes cards ───────────────────────────────────────
    def card_key(self, p: dict[str, Any]) -> tuple[str, str] | None:
        url = p.get("path")
        if not url:
            return None
        base = notes_key(url)
        ch, chs, _, _, _ = self._active_chapters(p)
        if isinstance(ch, int) and chs > 1:
            return f"{base}_ch{ch}", f"{url}#chapter={ch}"
        return f"{base}_card", f"{url}#card"

    def request_card(self, p: dict[str, Any], force: bool = False, refresh: bool = False, auto: bool = False) -> None:
        keys = self.card_key(p)
        if not keys:
            return
        key, label = keys
        cached = None if refresh else notes_read(key)
        if cached:
            self.print_card(cached, cached_hit=True)
            return
        title = p.get("media-title")
        ch, chs, ch_title, _, _ = self._active_chapters(p)
        chaptered = isinstance(ch, int) and chs > 1
        subject = f"chapter {ch + 1}/{chs} '{ch_title}' of '{title}'" if chaptered else f"'{title}'"
        meta = self.mpv.get("metadata") or {}
        desc = clean_description(meta.get("ytdl_description")) if isinstance(meta, dict) else None
        album_notes = notes_read(notes_key(p["path"]))
        prompt = self.player_block(p)
        if desc:
            prompt += f"\n[META]\n{desc}"
        if album_notes:
            prompt += f"\n[NOTES]\n{short(album_notes, 1500)}"
        album_line = "Album: <one-line album overview>\n" if chaptered and ch == 0 else ""
        prompt += (
            f"\n[TASK]\nWrite a liner-notes card for {subject}. Exact plain-text format, no `>>` lines:\n"
            f"{album_line}Name & Artist: <official title (+alt names)> by <artist>\n"
            "Release: <original release date, label, album/edition>\n"
            "Description: <2-3 sentences: sound, instrumentation, mood, role in album>\n"
            "Fun facts:\n- <Label>: <fact>\n- <Label>: <fact>\n"
            "Lore:\n- <Label>: <myth, rumor, disputed detail or story>\n- <Label>: <...>"
        )

        def on_text(resp: str) -> None:
            resp = "\n".join(l for l in resp.splitlines() if not l.strip().startswith(">>")).strip()
            if resp:
                notes_write(key, resp, label)
                self.print_card(resp)

        self.run_agy("card", prompt, on_text, f"liner notes for {short(ch_title or title, 50)}", auto=auto)

    def print_card(self, text: str, cached_hit: bool = False) -> None:
        out = [dim("┌─ liner notes" + (" (cached)" if cached_hit else ""))]
        for ln in text.splitlines():
            s = ln.rstrip()
            m = re.match(r"^\s*(Album|Name & Artist|Release|Description|Fun facts|Lore)\s*:\s*(.*)$", s, re.I)
            if m:
                out.append(dim("│ ") + yellow(m.group(1) + ":") + " " + md_inline(m.group(2)))
            elif s.lstrip().startswith(("-", "•", "*")):
                body = s.lstrip()[1:].strip()
                bm = re.match(r"^(\*\*)?([^:]{1,40}?)(\*\*)?:\s*(.*)$", body)
                body = (bold(bm.group(2)) + ": " + md_inline(bm.group(4))) if bm else md_inline(body)
                out.append(dim("│   • ") + body)
            elif s:
                out.append(dim("│ ") + md_inline(s))
        out.append(dim("└─"))
        emit("\n".join(out))
