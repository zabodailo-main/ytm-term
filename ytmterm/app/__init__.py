"""The interactive application: App composes the feature mixins."""

from __future__ import annotations

import os
import queue
import re
import select
import shutil
import subprocess
import sys
import termios
import textwrap
import threading
import time
from collections import deque
from typing import Any, Callable

from .. import jobs, paths
from ..commands import CMD_ALIASES, CMD_SPEC, render_help
from ..config import load_config
from ..ipc import Mpv
from ..plays import load_plays, load_resume
from ..term import LAST_SUBMITTED, PROMPT_RL, READING, bold, cyan, dim, emit, magenta, red, yellow
from ..text import fmt_time, is_urlish, parse_seek, short, video_id
from ..tools import resolve_mpv, resolve_socket

from .repl import ReplMixin
from .playback import PlaybackMixin
from .playqueue import QueueMixin
from .playlists import PlaylistsMixin
from .dj import DjMixin
from .listening import ListeningMixin
from .radio import RadioMixin


class App(ReplMixin, PlaybackMixin, QueueMixin, PlaylistsMixin, DjMixin, RadioMixin, ListeningMixin):
    """Interactive REPL: owns state, the select loop and command dispatch; behavior lives in the mixins."""

    STATUS_FALLBACK = 0.4  # seconds to wait for playback-restart before printing status after a seek

    def __init__(self) -> None:
        self.cfg, self.cfg_warnings = load_config(paths.CONFIG_PATH)
        self.mpv_bin = resolve_mpv(str(self.cfg["mpv"]))
        sock = resolve_socket(str(self.cfg["socket"]), self.mpv_bin)
        if sock != paths.SOCKET_PATH:
            paths.SOCKET_PATH, paths.ACTIVE_QUEUE_PATH = sock, paths.active_queue_path(sock)
        self.socket_path = sock
        self.mpv = Mpv(sock, timeout=float(self.cfg["ipc_timeout"]))
        self.ytm_ctl_warned = False
        self.jobs: list[jobs.Job] = []
        self.inq: queue.Queue[str | None] = queue.Queue()
        self.cbq: queue.Queue[Callable[[], None]] = queue.Queue()
        self.wake_r, self.wake_w = os.pipe()
        self.handled = threading.Event()
        self.handled.set()
        self.quitting = False
        self.stopped_by_user = False
        self.user_stopped = False
        # event / transition state
        self.init_seen: set[str] = set()
        self.last_vals: dict[str, Any] = {}
        self.pending: set[str] = set()
        self.deadline: float | None = None
        self.last_key: tuple[Any, ...] | None = None
        self.loading = False  # a `play` job is replacing mpv; suppress stop noise
        # companion state
        self.history: deque[tuple[str, str]] = deque(maxlen=int(self.cfg["history_turns"]))
        self.results: list[dict[str, Any]] = []
        self.options: list[tuple[str, str]] = []
        self.opt_urls: dict[int, str] = {}
        self.opt_choice = 0
        self.opt_chapters = True
        self.opt_source = "yt"
        self.opt_for: str | None = None  # path the shortlist was built for
        self.opt_queued_idx: int | None = None
        self.opt_queued_choice: int | None = None
        self.played_vids: set[str] = set()
        self.tok_total = 0
        self.tok_calls = 0
        self.tok_warned = 0  # highest budget threshold (%) already announced
        self.skipped: set[tuple[str, Any]] = set()  # (url, chapter) skipped within 30 s this session
        self.dj_log: list[dict[str, Any]] = []
        self.url_meta: dict[str, dict[str, str]] = {}
        self.url_chapters: dict[str, dict[str, Any]] = {}
        self.probed_urls: set[str] = set()
        self.probing_urls: set[str] = set()
        self.pending_shuffle = False
        self.queue_order: list[tuple[int, int | None]] | None = None
        self.removed_items: set[tuple[int, int | None]] = set()
        self.shuffled = False
        self.nav_target: tuple[int, int | None] | None = None
        self.pending_chapter: tuple[int, int, float | None] | None = None
        self.active_vitem: tuple[int, int | None] | None = None
        self.vtrack_deadline: float | None = None
        self.available_models: list[tuple[str, str]] | None = None
        self.pick_mode: str | None = None
        self.after_play: list[str] = []
        self.after_play_fn: Callable[[], None] | None = None
        self.url_ts: dict[str, float] = {}
        self.status_due: float | None = None  # deferred status line after a seek
        self.probe_failed: set[str] = set()  # probed this session but failed; not persisted as probed
        self.saved_playlists: list[dict[str, Any]] = []
        self._comp_queue: list[tuple[int, str]] = []
        self._comp_chapters: list[tuple[int, str]] = []
        self._comp_matches: list[str] = []
        # listening state (play history, resume points)
        self.plays: list[dict[str, Any]] = load_plays(paths.PLAYS_PATH)
        self.hist_view: list[dict[str, Any]] = []
        self.resume: dict[str, dict[str, Any]] = load_resume(paths.RESUME_PATH)
        self.resume_left: str | None = None  # item the user just left (keep its resume point)
        self.resume_skip: str | None = None  # item started at an explicit chapter (don't resume)
        self._load_url_cache()

    # ── loop ────────────────────────────────────────────────────────────────
    def run(self) -> None:
        tty_state = termios.tcgetattr(sys.stdin) if sys.stdin.isatty() else None
        self._load_history()
        self._setup_readline()
        dj_state = f"model {self.cfg['model']}" if self._agy_bin() else "DJ off (agy not found)"
        print(bold("ytm-term") + dim(f"  · {dj_state} · web {'on' if self.cfg['web'] else 'off'}"
                                     f" · session {'on' if self.cfg['session'] else 'off'} · 'help' for commands"))
        width = min(76, max(44, shutil.get_terminal_size((76, 24)).columns))
        ruler = dim("#" * width)
        tip_body = textwrap.fill(self._next_tip(), width=width, initial_indent="  Tip: ", subsequent_indent="       ")
        print(ruler)
        print(dim(tip_body))
        print(ruler)
        for warning in self.cfg_warnings:
            print(yellow(f"⚠ {warning}"))
        if self.mpv.connect():
            self._restore_active_queue()
            self._sync_queue()
            self.announce(force=True)
        threading.Thread(target=self._input_loop, daemon=True).start()
        try:
            while not self.quitting:
                fds: list[Any] = [self.wake_r] + [j.fd for j in self.jobs]
                if self.mpv.sock is not None:
                    fds.append(self.mpv.sock)
                deadlines = [d for d in (self.deadline, self.vtrack_deadline, self.status_due) if d is not None]
                timeout = None if not deadlines else max(0.0, min(deadlines) - time.monotonic())
                try:
                    ready, _, _ = select.select(fds, [], [], timeout)
                except KeyboardInterrupt:
                    self.on_ctrl_c()
                    continue
                for fd in ready:
                    if fd == self.wake_r:
                        os.read(self.wake_r, 4096)
                        while not self.cbq.empty():
                            self.safe(self.cbq.get())
                        while not self.inq.empty():
                            line = self.inq.get()
                            if line is None:
                                self.quitting = True
                                break
                            self.safe(self.handle_line, line)
                            self.handled.set()
                    elif self.mpv.sock is not None and fd is self.mpv.sock:
                        self.mpv.pump()
                    else:
                        for job in list(self.jobs):
                            if job.fd == fd and job.read():
                                self.jobs.remove(job)
                                self.safe(job.on_done, job.proc.returncode, job.out.decode("utf-8", "replace"))
                self.process_events()
                if self.deadline is not None and time.monotonic() >= self.deadline:
                    self.deadline = None
                    self.safe(self.fire_transition)
                if self.vtrack_deadline is not None and time.monotonic() >= self.vtrack_deadline:
                    self.vtrack_deadline = None
                    self.safe(self._on_vtrack_boundary)
                if self.status_due is not None and time.monotonic() >= self.status_due:
                    self.status_due = None
                    self.safe(self.show_status)
        finally:
            for job in self.jobs:
                if job.kind == "clean":
                    try:
                        job.proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        job.kill()
                else:
                    job.kill()
            mpv_connected = self.mpv.sock is not None
            if mpv_connected:
                self.safe(lambda: self._save_resume_point(leaving=False))
            self._save_active_queue()
            self._save_url_cache()
            self.mpv.close()
            for fd in (self.wake_r, self.wake_w):
                try:
                    os.close(fd)
                except OSError:
                    pass
            self._save_history()
            if tty_state is not None:
                termios.tcsetattr(sys.stdin, termios.TCSADRAIN, tty_state)
            sys.stdout.write("\r\033[2K" + dim(
                "bye — playback stopped\n" if self.stopped_by_user else
                ("bye — music keeps playing (use 'quit!' to stop it)\n" if mpv_connected else "bye\n")))
            sys.stdout.flush()

    def safe(self, fn: Callable[..., Any], *a: Any) -> None:
        try:
            fn(*a)
        except KeyboardInterrupt:
            self.on_ctrl_c()
        except Exception as exc:  # keep the player alive no matter what
            emit(red(f"error: {exc}"))

    def _input_loop(self) -> None:
        while True:
            # wait until the main loop finished handling the previous line, so its
            # synchronous output lands before our prompt is drawn
            self.handled.wait()
            self.handled.clear()
            READING.set()
            try:
                line = input(PROMPT_RL)
            except EOFError:
                READING.clear()
                self.inq.put(None)
                os.write(self.wake_w, b"x")
                return
            except KeyboardInterrupt:
                READING.clear()
                self.handled.set()
                continue
            READING.clear()
            LAST_SUBMITTED[0] = line
            self.inq.put(line)
            os.write(self.wake_w, b"x")

    def on_ctrl_c(self) -> None:
        agy_jobs = [j for j in self.jobs if j.kind in ("chat", "card", "shortlist", "dedupe")]
        if agy_jobs:
            for j in agy_jobs:
                j.kill()
                self.jobs.remove(j)
            emit(yellow("✗ DJ request cancelled"))
        else:
            emit(dim("(Ctrl-D or 'quit' to exit)"))

    # ── mpv events → transitions ──────────────────────────────────────────────
    def process_events(self) -> None:
        while self.mpv.events:
            msg = self.mpv.events.popleft()
            ev = msg.get("event")
            if ev == "shutdown":
                self.mpv.close()
                self.init_seen.clear()
                self.last_vals.clear()
                self.pending.clear()
                self.deadline = None
                if not self.loading:
                    if not self.user_stopped and self.last_key:
                        self._resume_finished(self.last_key[0])
                    self.last_key = None
                    self._reset_queue_state()
                    pending_cont = (
                        not self.user_stopped
                        and self.cfg.get("auto_continue", True)
                        and (any(j.kind in ("shortlist", "queue_opt") for j in self.jobs) or self.options)
                    )
                    if not pending_cont:
                        self.reset_continuation()
                        emit(dim("■ playback stopped"))
                    elif self.options and not any(j.kind in ("shortlist", "queue_opt") for j in self.jobs):
                        emit(dim("■ queue ended — starting up-next option"))
                        self.start_play(self.options[self.opt_choice][0], chapters=self.opt_chapters)
                    else:
                        emit(dim("■ queue ended — finishing up-next lookup"))
            elif ev == "seek":
                self._arm_vtrack_timer()
                continue
            elif ev == "playback-restart":
                if self.status_due is not None:
                    self.status_due = None
                    self.show_status()
                continue
            elif ev == "property-change":
                name, val = msg.get("name"), msg.get("data")
                if name not in self.init_seen:  # initial snapshot after observe_property
                    self.init_seen.add(name)
                    self.last_vals[name] = val
                    continue
                if val == self.last_vals.get(name):
                    continue
                self.last_vals[name] = val
                if val is None:
                    continue
                if name in ("pause", "speed"):
                    if name == "pause" and val is True:
                        self._save_resume_point(leaving=False)
                    self._arm_vtrack_timer()
                    continue
                if name == "playlist-pos":
                    self.pending.add("track")
                elif name == "media-title" and not is_urlish(val):
                    self.pending.add("title")
                elif name == "chapter":
                    self.pending.add("chapter")
                elif name == "eof-reached" and val is True:
                    pass
                else:
                    continue
                # rolling debounce coalesces rapid skips into one wakeup
                self.deadline = time.monotonic() + float(self.cfg["debounce"])
        if self.mpv.sock is not None:
            self._after_mpv_events()

    def fire_transition(self) -> None:
        if not self.pending:
            return
        props = self.mpv.props()
        if is_urlish(props.get("media-title")):
            return  # still resolving; the media-title change will re-arm us
        self.pending.clear()
        self.announce(props=props)

    def announce(self, props: dict[str, Any] | None = None, force: bool = False) -> None:
        props = props or self.mpv.props()
        if props.get("media-title") is None and props.get("path") is None:
            return
        key = (props.get("path"), props.get("playlist-pos"), props.get("chapter"))
        if key == self.last_key and not force:
            return
        new_track = self.last_key is None or key[:2] != self.last_key[:2]
        prev_path = self.last_key[0] if self.last_key else None
        self.last_key = key
        self.user_stopped = False
        resumed = None
        if new_track:
            if prev_path and prev_path != props.get("path"):
                self._resume_finished(prev_path)
            self.resume_left = None
            resumed = self._maybe_resume(props)
            if resumed is not None:
                props = dict(props, **{"time-pos": resumed})
        if props.get("path"):
            vid = video_id(props["path"])
            if vid:
                self.played_vids.add(vid)
            if not is_urlish(props.get("media-title")):
                self._remember_meta(props["path"], title=str(props["media-title"]),
                                    duration=fmt_time(props.get("duration")) if props.get("duration") else None)
        vq, p = self._sync_queue()
        cur = next((x for x in vq if x["current"]), None)
        if cur:
            self.active_vitem = cur["key"]
        # after a resume seek the chapter isn't settled yet: log the whole item
        self._record_play(cur if resumed is None else None, props)
        self._arm_vtrack_timer(p)
        emit(self.status_line(props))
        if new_track and self.opt_queued_idx is not None and props.get("playlist-pos") == self.opt_queued_idx:
            self.reset_continuation()  # we just rolled into the continuation item
        if self.cfg["session"]:
            self.request_card(props, auto=True)
        if self._continue_mode():
            self.check_continuation(props, vq=vq)

    def status_line(self, p: dict[str, Any]) -> str:
        parts = [cyan("♪ ") + bold(short(p.get("media-title") or p.get("path"), 70))]
        ch, chs, ch_title, _, _ = self._active_chapters(p)
        if isinstance(ch, int) and isinstance(chs, int) and chs > 0:
            parts.append(magenta(f"ch {ch + 1}/{chs}") + (" " + bold(short(ch_title, 45)) if ch_title else ""))
        parts.append(f"{fmt_time(p.get('time-pos'))}/{fmt_time(p.get('duration'))}")
        pos, cnt = p.get("playlist-pos"), p.get("playlist-count")
        if isinstance(pos, int) and isinstance(cnt, int) and cnt > 1:
            parts.append(f"{pos + 1}/{cnt}")
        vol = p.get("volume")
        parts.append(f"vol {round(vol)}" if isinstance(vol, (int, float)) else "vol ?")
        flags = []
        if p.get("pause"):
            flags.append(yellow("⏸ paused"))
        if p.get("mute"):
            flags.append(yellow("muted"))
        if isinstance(p.get("speed"), (int, float)) and abs(p["speed"] - 1.0) > 1e-3:
            flags.append(f"×{p['speed']:g}")
        lf, lp = p.get("loop-file"), p.get("loop-playlist")
        if lf not in (None, False, "no"):
            flags.append(yellow("↻ file" if lf in (True, "inf") else f"↻ file×{lf}"))
        elif lp not in (None, False, "no"):
            flags.append(yellow("↻ all" if lp in (True, "inf") else f"↻ all×{lp}"))
        return dim(" · ").join(parts + flags)

    def show_status(self) -> None:
        if not self.mpv.ensure():
            emit(dim("nothing playing"))
            return
        emit(self.status_line(self.mpv.props()))

    # ── command dispatch ──────────────────────────────────────────────────────
    def handle_line(self, line: str) -> None:
        line = line.strip()
        if not line:
            self.show_status()
            return
        if line == "?":
            self.show_context_help("")
            return
        if line.endswith(" ?") and not line.startswith("?"):
            if self.show_context_help(line[:-2].strip()):
                return
        if " " not in line and line.endswith("?") and not line.startswith("?"):
            cand = line[:-1].lower()
            if (cand in CMD_SPEC or cand in CMD_ALIASES) and self.show_context_help(cand):
                return
        if line.startswith("?"):
            self.ask(line[1:].strip())
            return
        if not self.dispatch(line):
            if not any(ch.isalnum() for ch in line):
                emit(dim("ignored (prefix with '?' to send punctuation to the DJ)"))
                return
            self.ask(line)

    def dispatch(self, line: str, from_dj: bool = False) -> bool:
        """Execute a player command. Returns False if the line isn't a command."""
        head, _, rest = line.partition(" ")
        cmd, arg = head.lower(), rest.strip()
        mpv = self.mpv

        def need() -> bool:
            if mpv.ensure():
                return True
            emit(dim("nothing playing"))
            return False

        def ctl(*a: Any, status: bool = True) -> None:
            if need() and mpv.cmd(*a) and status:
                if a and a[0] == "seek":
                    # time-pos settles only after mpv's playback-restart event; don't block the loop
                    self.status_due = time.monotonic() + self.STATUS_FALLBACK
                else:
                    self.show_status()  # set/cycle are applied before mpv replies

        if cmd.isdigit() and not arg and not from_dj:
            i = int(cmd) - 1
            if self.pick_mode == "models" and self.available_models and 0 <= i < len(self.available_models):
                self.set_model(cmd)
                return True
            if self.pick_mode == "options" and self.options and 0 <= i < len(self.options):
                self.choose_option(i)
                return True
            if self.pick_mode == "playlists" and self.saved_playlists and 0 <= i < len(self.saved_playlists):
                self.load_playlist(cmd)
                return True
            if self.pick_mode == "history" and 0 <= i < len(self.hist_view):
                self.replay_history(i)
                return True
            if self.pick_mode == "queue":
                self.jump_queue(int(cmd))
                return True
            if self.results and 0 <= i < len(self.results):
                self.start_play(self.results[i]["url"], label=self.results[i]["title"])
                return True
        if cmd in ("s", "status"):
            self.show_status()
        elif cmd in ("help", "h"):
            text = render_help(arg)
            emit(text if text is not None else dim(f"no help section '{arg}' — try: playback, queue, dj, app"))
        elif cmd in ("quit", "exit", "quit!", "exit!") and not from_dj:
            if cmd.endswith("!"):
                self.stopped_by_user = True
                self.stop_playback()
            self.quitting = True
        elif cmd == "play" and arg:
            if not from_dj and self._is_natural_query(arg):
                return False
            self.start_play(arg, allow_dj_fallback=not from_dj)
        elif cmd == "album" and arg:
            if not from_dj and self._is_natural_query(arg):
                return False
            self.start_play(arg, chapters=True, allow_dj_fallback=not from_dj)
        elif cmd == "radio":
            self.handle_radio(arg, from_dj=from_dj)
        elif cmd == "add" and arg:
            if not from_dj and self._is_natural_query(arg):
                return False
            self.add_to_queue(arg)
        elif cmd == "search" and arg:
            self.search(arg)
        elif cmd in ("t", "toggle", "p") and not arg:
            ctl("cycle", "pause")
        elif cmd == "pause" and not arg:
            ctl("set_property", "pause", True)
        elif cmd == "resume" and not arg:
            ctl("set_property", "pause", False)
        elif cmd in ("n", "next") and not arg:
            self.step_queue(+1)
        elif cmd in ("b", "prev") and not arg:
            self.step_queue(-1)
        elif cmd == "stop" and not arg:
            self.stop_playback()
        elif re.fullmatch(r"(=+|\++|-+)", line):
            delta = 5 * len(line)
            self.set_volume(f"{'-' if line[0] == '-' else '+'}{delta}")
        elif cmd in ("=", "+", "-") and re.fullmatch(r"\d+(?:\.\d+)?", arg):
            self.set_volume(("-" if cmd == "-" else "+") + arg)
        elif re.fullmatch(r"([=+-])\d+(?:\.\d+)?", line):
            self.set_volume(("-" if line[0] == "-" else "+") + line[1:])
        elif cmd in ("v", "vol", "volume") and not arg:
            if need():
                p = mpv.props(("volume", "mute"))
                vol = round(p["volume"]) if isinstance(p.get("volume"), (int, float)) else "?"
                m = " (muted)" if p.get("mute") else ""
                emit(dim(f"vol: {vol}{m} (use =/- for ±5 per char, e.g. === or ---, or 'v <0-130|+N|-N>')"))
        elif cmd in ("v", "vol", "volume") and re.fullmatch(r"[+-]?\d+(?:\.\d+)?", arg):
            self.set_volume(arg)
        elif cmd in (".", ">", ",", "<") and not arg:
            ctl("seek", 15 if cmd in (".", ">") else -15, "relative")
        elif cmd in (".", ">", ",", "<") and re.fullmatch(r"\d+(?:\.\d+)?", arg):
            ctl("seek", float(arg) * (1 if cmd in (".", ">") else -1), "relative")
        elif re.fullmatch(r"([.>,<])\d+(?:\.\d+)?", line):
            ctl("seek", float(line[1:]) * (1 if line[0] in (".", ">") else -1), "relative")
        elif cmd == "seek" and not arg:
            emit(dim("usage: seek <+N|-N|mm:ss> (or '.' / ',' for ±15s, '. 30' / ', 30')"))
        elif cmd == "seek" and re.fullmatch(r"[+-]?\d+(?:\.\d+)?|\d+(?::\d{1,2}){1,2}(?:\.\d+)?", arg):
            secs, mode = parse_seek(arg)
            ctl("seek", secs, mode)
        elif cmd in ("]", "[") and not arg:
            self.chapter("+1" if cmd == "]" else "-1")
        elif cmd in ("]", "[") and arg.isdigit():
            self.chapter(("+" if cmd == "]" else "-") + arg)
        elif re.fullmatch(r"[\[\]]\d+", line):
            self.chapter(("+" if line[0] == "]" else "-") + line[1:])
        elif cmd in ("ch", "chapter") and not arg:
            emit(dim("usage: ch list | ch <idx|+N|-N> (or ']' / '[')"))
        elif cmd in ("ch", "chapter") and (arg == "list" or re.fullmatch(r"[+-]?\d+", arg)):
            self.chapter(arg)
        elif cmd in ("q", "ls", "queue", "playlist") and not arg:
            self.show_queue()
        elif cmd == "jump" and not arg:
            emit(dim("usage: jump <queue idx> (see 'q')"))
        elif cmd == "jump" and arg.isdigit():
            self.jump_queue(int(arg))
        elif cmd == "rm" and not arg:
            emit(dim("usage: rm <queue idx> (see 'q')"))
        elif cmd == "rm" and arg.isdigit():
            self.remove_queue(int(arg))
        elif cmd in ("hist", "history"):
            self.show_history(arg)
        elif cmd == "dedupe":
            low_arg = arg.lower()
            if low_arg in ("", "go", "local", "dj", "mode", "mode local", "mode dj"):
                self.handle_dedupe(low_arg)
            elif not from_dj and len(arg.split()) >= 2:
                return False
            else:
                emit(dim("usage: dedupe [local|dj] | dedupe mode <local|dj>"))
        elif cmd == "shuffle" and not arg:
            self.shuffle_queue()
        elif (cmd == "unshuffle" and not arg) or (cmd == "shuffle" and arg == "off"):
            self.unshuffle_queue()
        elif cmd in ("pl", "playlists") or (cmd == "playlist" and arg):
            self.handle_playlist(arg)
        elif cmd == "save":
            if arg:
                self.save_playlist(arg)
            else:
                emit(dim("usage: save <playlist name> (or 'pl save <name>')"))
        elif cmd == "load":
            if arg:
                self.load_playlist(arg)
            else:
                emit(dim("usage: load <playlist name|N> (or 'pl' to list)"))
        elif cmd in ("m", "mute") and not arg:
            ctl("cycle", "mute")
        elif cmd == "speed" and not arg:
            if need():
                sp = mpv.get("speed")
                emit(dim(f"speed: {sp:g}x (use 'speed <0.25-4.0>')" if isinstance(sp, (int, float)) else "usage: speed <0.25-4.0>"))
        elif cmd == "speed" and re.fullmatch(r"\d+(?:\.\d+)?", arg):
            ctl("set_property", "speed", max(0.25, min(4.0, float(arg))))
        elif cmd == "loop" and not arg:
            if need():
                p = mpv.props(("loop-file", "loop-playlist"))
                lf, lp = p.get("loop-file"), p.get("loop-playlist")
                cur = "file" if lf not in (None, False, "no") else ("all" if lp not in (None, False, "no") else "off")
                emit(dim(f"loop: {cur} (use 'loop file|all|off')"))
        elif cmd == "loop" and arg in ("file", "all", "off"):
            if need():
                mpv.cmd("set_property", "loop-file", "inf" if arg == "file" else "no")
                mpv.cmd("set_property", "loop-playlist", "inf" if arg == "all" else "no")
                if arg in ("file", "all"):
                    self._cancel_continuation()
                emit(dim(f"loop: {arg}"))
                if arg == "off" and self._continue_mode():
                    vq, _ = self._sync_queue()
                    self.check_continuation(mpv.props(), vq=vq)
        elif cmd in ("play", "album", "add", "search") and not arg:
            emit(dim(f"usage: {cmd} <query>"))
        elif cmd == "opt" and not arg:
            if self.options:
                self.show_options()
            else:
                emit(dim("no continuation options right now"))
        elif cmd == "info" or cmd == "info!":
            if need():
                self.request_card(mpv.props(), force=True, refresh=cmd.endswith("!"))
        elif cmd == "session" and not arg:
            emit(dim(f"session mode {'on' if self.cfg['session'] else 'off'} (use 'session on|off')"))
        elif cmd == "session" and arg in ("on", "off"):
            self.cfg["session"] = arg == "on"
            emit(dim(f"session mode {arg}"))
            if arg == "on" and mpv.ensure():
                props = mpv.props()
                self.request_card(props)
                if self._continue_mode():
                    vq, _ = self._sync_queue()
                    self.check_continuation(props, vq=vq)
        elif cmd == "continue" and not arg:
            mode = self._continue_mode()
            label = "yt (YouTube Mix, 0 tokens)" if mode == "yt" else ("dj (agy shortlist)" if mode == "dj" else "off")
            paused = " — paused while loop is active" if mode and self._is_looped() else ""
            emit(dim(f"auto-continue: {label}{paused} (use 'continue yt|dj|off')"))
        elif cmd == "continue" and arg in ("on", "off", "yt", "dj"):
            self.cfg["auto_continue"] = False if arg == "off" else ("dj" if arg == "dj" else "yt")
            emit(dim(f"auto-continue → {self._continue_mode() or 'off'}"))
            if self._continue_mode() and mpv.ensure():
                self.opt_for = None
                vq, _ = self._sync_queue()
                self.check_continuation(mpv.props(), vq=vq)
        elif cmd == "web" and not arg:
            emit(dim(f"web verification {'on' if self.cfg['web'] else 'off'} (use 'web on|off')"))
        elif cmd == "web" and arg in ("on", "off"):
            self.cfg["web"] = arg == "on"
            emit(dim(f"web verification {arg}"))
        elif cmd == "autoclean" and not arg:
            emit(dim(f"auto-clean {'on' if self.cfg.get('auto_clean') else 'off'} (use 'autoclean on|off')"))
        elif cmd == "autoclean" and arg in ("on", "off"):
            self.cfg["auto_clean"] = arg == "on"
            emit(dim(f"auto-clean {arg}"))
        elif cmd == "models" and not arg and not from_dj:
            self.list_models()
        elif cmd == "model" and not arg and not from_dj:
            self.list_models()
        elif cmd == "model" and arg and not from_dj:
            if arg.lower() in ("list", "ls"):
                self.list_models()
            else:
                self.set_model(arg)
        elif cmd == "tokens":
            self.handle_tokens(arg)
        elif cmd in ("log", "logs"):
            self.show_log("list" if cmd == "logs" and not arg else arg)
        elif cmd == "opt" and arg.isdigit():
            self.choose_option(int(arg) - 1)
        elif cmd == "option" and arg and from_dj:
            q, _, why = arg.partition(" -- ")
            self.options.append((q.strip(), why.strip()))
        else:
            return False
        return True
