"""Input side: readline setup, history, Tab completion, tips and context help."""

from __future__ import annotations

import re

from .. import paths
from ..commands import CMD_ALIASES, CMD_NEEDS_ARG, CMD_SPEC, HELP_SECTIONS
from ..config import atomic_write_text
from ..paths import APP_DIR
from ..term import bold, cyan, dim, emit, readline
from ..text import short


class ReplMixin:
    """Startup tips, readline history and Tab completion, context help."""

    @staticmethod
    def _build_tips() -> list[str]:
        """Auto-generate startup tips from README.md Commands/Notes, falling back to HELP."""
        tips: list[str] = []
        readme = APP_DIR / "README.md"
        if readme.is_file():
            try:
                section = ""
                group = ""
                for raw in readme.read_text(encoding="utf-8").splitlines():
                    s = raw.strip()
                    if s.startswith("## "):
                        section = s[3:].strip()
                        group = ""
                        continue
                    if section == "Commands" and s.startswith("|"):
                        cells = [c.strip() for c in re.split(r"(?<!\\)\|", s.strip("|"))]
                        if len(cells) >= 2:
                            left = cells[0].replace("\\|", "|").replace("`", "").strip()
                            right = cells[1].replace("\\|", "|").replace("`", "").strip()
                            if not left or set(left) <= {"-", ":"}:
                                continue
                            if not right:
                                group = "0-tok" if "0 tokens" in left else ("DJ" if "agy" in left else left)
                                continue
                            tag = f"[{group}] " if group else ""
                            tips.append(f"{tag}{left} — {right}")
                    elif section in ("Run", "Commands") and s and not s.startswith(("#", "|", "```", "ytm-term")):
                        tips.append(s.replace("`", ""))
            except OSError:
                pass
        if not tips:
            for _, title, _, rows in HELP_SECTIONS:
                tips.extend(f"[{title}] {usage} — {desc}" for usage, desc in rows)
        return tips or ["Type 'help' for all playback and DJ commands."]

    @classmethod
    def _next_tip(cls) -> str:
        tips = cls._build_tips()
        idx = 0
        try:
            idx = (int(paths.TIP_INDEX_PATH.read_text(encoding="utf-8").strip()) + 1) % len(tips)
        except (OSError, ValueError):
            pass
        try:
            atomic_write_text(paths.TIP_INDEX_PATH, str(idx))
        except OSError:
            pass
        return tips[idx]

    def _load_history(self) -> None:
        if readline is None:
            return
        try:
            readline.read_history_file(paths.HISTORY_PATH)
        except OSError:
            pass
        readline.set_history_length(500)

    def _save_history(self) -> None:
        if readline is None:
            return
        try:
            paths.HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
            readline.write_history_file(paths.HISTORY_PATH)
        except OSError:
            pass

    def _setup_readline(self) -> None:
        """Enable Tab autocompletion (libedit on macOS or GNU readline)."""
        if readline is None:
            return
        readline.set_completer_delims(" \t\n")
        if "libedit" in (readline.__doc__ or ""):
            readline.parse_and_bind("bind ^I rl_complete")
        else:
            readline.parse_and_bind("tab: complete")

        def completer(text: str, state: int) -> str | None:
            if state == 0:
                try:
                    buf = readline.get_line_buffer()
                except Exception:
                    buf = text
                self._comp_matches = self._complete_candidates(buf, text)
            return self._comp_matches[state] if state < len(self._comp_matches) else None

        readline.set_completer(completer)

    def _complete_candidates(self, buf: str, text: str) -> list[str]:
        """Compute context-aware Tab completion candidates without touching mpv IPC."""
        s = buf.lstrip()
        if " " not in s and "\t" not in s:
            matches = [c for c in CMD_SPEC if c.startswith(text)]
            if len(matches) == 1 and matches[0] in CMD_NEEDS_ARG:
                return [matches[0] + " "]
            return matches

        parts = s.split()
        trailing_ws = buf.endswith((" ", "\t"))
        arg_idx = len(parts) if trailing_ws else max(0, len(parts) - 1)
        cmd = CMD_ALIASES.get(parts[0].lower(), parts[0].lower())
        cands: list[str] = []

        if arg_idx == 1:
            if cmd in CMD_SPEC and CMD_SPEC[cmd][2]:
                cands.extend(CMD_SPEC[cmd][2])
            if cmd == "pl":
                for pl_rec in self._read_playlists():
                    stem = pl_rec["_path"].stem
                    if stem not in cands:
                        cands.append(stem)
            elif cmd in ("save", "load"):
                cands = [pl_rec["_path"].stem for pl_rec in self._read_playlists()]
            elif cmd in ("jump", "rm"):
                cands = [str(i) for i, _ in self._comp_queue]
            elif cmd == "ch":
                cands = ["list"] + [str(i) for i, _ in self._comp_chapters]
            elif cmd == "add":
                cands = [str(i) for i in range(1, len(self.results) + 1)]
            elif cmd == "opt":
                cands = [str(i) for i in range(1, len(self.options) + 1)]
            elif cmd == "model":
                cands = ["list"] + [m[0] for m in (self.available_models or [])]
                if self.cfg.get("model") and self.cfg["model"] not in cands:
                    cands.append(str(self.cfg["model"]))
        elif arg_idx == 2:
            sub = parts[1].lower()
            if cmd == "pl" and sub in ("load", "l", "play", "add", "a", "append", "rm", "del", "delete", "remove", "save", "s",
                                       "show", "cat", "rename", "mv", "export"):
                cands = [pl_rec["_path"].stem for pl_rec in self._read_playlists()]
            elif cmd == "radio" and sub == "mode":
                cands = ["yt", "dj"]
            elif cmd == "dedupe" and sub == "mode":
                cands = ["local", "dj"]

        matches = [c for c in cands if c.startswith(text)]
        if len(matches) == 1 and arg_idx == 1:
            if cmd == "pl" and matches[0] in ("save", "load", "add", "rm", "show", "rename", "import", "export"):
                return [matches[0] + " "]
            if cmd in ("radio", "dedupe") and matches[0] == "mode":
                return ["mode "]
        return matches

    def _current_setting_note(self, cmd: str) -> str:
        if cmd == "loop" and self.mpv.ensure():
            p = self.mpv.props(("loop-file", "loop-playlist"))
            lf, lp = p.get("loop-file"), p.get("loop-playlist")
            cur = "file" if lf not in (None, False, "no") else ("all" if lp not in (None, False, "no") else "off")
            return f"current: {cur}"
        if cmd == "radio":
            return f"default: {self._radio_mode()}"
        if cmd == "dedupe":
            return f"default: {self._dedupe_mode()}"
        if cmd == "session":
            return f"current: {'on' if self.cfg.get('session') else 'off'}"
        if cmd == "continue":
            return f"current: {self._continue_mode() or 'off'}"
        if cmd == "web":
            return f"current: {'on' if self.cfg.get('web') else 'off'}"
        if cmd == "autoclean":
            return f"current: {'on' if self.cfg.get('autoclean') else 'off'}"
        if cmd == "model":
            return f"current: {self.cfg.get('model')}"
        return ""

    def show_context_help(self, prefix: str) -> bool:
        """Display available commands or sub-options for '?' / '<cmd> ?' (0 tokens)."""
        s = prefix.strip()
        if not s:
            pls = self._read_playlists()
            pl_note = f" ({len(pls)} saved)" if pls else ""
            lines = [
                bold("Commands") + dim("  (Tab to autocomplete · '<cmd> ?' for command options · '?<text>' asks the DJ)"),
                f"  {cyan('Playback')}   play  album  radio [yt|dj|mode]  add  search  t|pause|resume  stop  n|b  ch  .|,|seek  =|-|v  m  speed  loop",
                f"  {cyan('Queue/PL')}   q|ls  jump  rm  shuffle|unshuffle  dedupe  hist  pl [list|save|load|add|rm|show|rename|import|export]{pl_note}  save  load",
                f"  {cyan('DJ & App')}   info|info!  session  continue  opt  web  autoclean  models|model  log  tokens  s  help  quit|quit!",
            ]
            emit("\n".join(lines))
            return True

        parts = s.split()
        raw = parts[0].lower()
        cmd = CMD_ALIASES.get(raw, raw)
        if cmd not in CMD_SPEC:
            return False

        usage, desc, subopts = CMD_SPEC[cmd]
        note = self._current_setting_note(cmd)
        head = f"{bold(usage)}  {desc}" + (dim(f"  ({note})") if note else "")
        lines = [head]
        sub = parts[1].lower() if len(parts) > 1 else ""

        if cmd == "pl" or cmd in ("save", "load"):
            if cmd == "pl" and not sub:
                lines.append("  subcommands: list | save <name> | load <name|N> | add <name|N> | rm <name|N> | show <name|N>\n"
                             "               rename <name|N> <new> | import <file|YouTube playlist URL> [name] | export <name|N> [file]")
            pls = self._read_playlists()
            if pls:
                preview = ", ".join(f"{i}:{p.get('name', p['_path'].stem)}" for i, p in enumerate(pls[:12], 1))
                more = f" … +{len(pls) - 12}" if len(pls) > 12 else ""
                lines.append("  playlists:   " + preview + more)
            else:
                lines.append(dim("  playlists:   (none saved yet — use 'pl save <name>')"))
        elif cmd == "radio" and sub == "mode":
            lines.append("  options:     yt (YouTube Mix, 0 tokens) | dj (AI-curated)")
        elif cmd == "dedupe" and sub == "mode":
            lines.append("  options:     local (0 tokens, default) | dj (AI full-queue duplicate scan)")
        elif cmd in ("jump", "rm"):
            if not self._comp_queue and self.mpv.ensure():
                self._sync_queue()
            if self._comp_queue:
                for i, t in self._comp_queue[:12]:
                    lines.append(f"  {i:>2}  {short(t, 66)}")
                if len(self._comp_queue) > 12:
                    lines.append(dim(f"  … +{len(self._comp_queue) - 12} more (run 'q' for full queue)"))
            else:
                lines.append(dim("  queue empty"))
        elif cmd == "ch":
            lines.append("  options:     list | <idx> | +N | -N")
            if not self._comp_chapters and self.mpv.ensure():
                self._sync_queue()
            if self._comp_chapters:
                for i, t in self._comp_chapters[:10]:
                    lines.append(f"  {i:>2}  {short(t, 66)}")
                if len(self._comp_chapters) > 10:
                    lines.append(dim(f"  … +{len(self._comp_chapters) - 10} more (run 'ch list')"))
        elif cmd == "add" and self.results:
            for i, r in enumerate(self.results, 1):
                lines.append(f"  {i}. {short(r['title'], 66)}")
        elif cmd == "opt" and self.options:
            for i, (q_txt, why) in enumerate(self.options, 1):
                lines.append(f"  {i}. {short(q_txt, 50)}" + (dim(f" — {short(why, 30)}") if why else ""))
        elif cmd == "model":
            if self.available_models:
                for i, (mid, label) in enumerate(self.available_models[:12], 1):
                    lines.append(f"  {i:>2}. {mid}" + (dim(f" ({label})") if label and label != mid else ""))
            else:
                lines.append(dim("  options:     list | <N> | <model-id> (run 'models' to fetch list)"))
        elif subopts:
            lines.append("  options:     " + " | ".join(subopts))

        emit("\n".join(lines))
        return True
