"""Command reference: HELP text, CMD_SPEC, aliases (also drives Tab completion and tips)."""

from __future__ import annotations

import shutil
import textwrap

from .term import bold, cyan, dim


# (section key, title, note, [(usage, description), ...]); rendered by `render_help`
HELP_SECTIONS: list[tuple[str, str, str, list[tuple[str, str]]]] = [
    ("playback", "Playback", "local, 0 tokens", [
        ("play <query|url>", "search YouTube and queue the top 5"),
        ("album <query>", "play one chaptered full-album video"),
        ("search <query>", "list 5 results, then type 1-5 to play"),
        ("add <query|N>", "append to the queue"),
        ("radio [yt|dj] [N] [q]", "build an N-track radio (default 18) from the queue or a seed/prompt"),
        ("t · pause · resume", "toggle / pause / resume"),
        ("n · b", "next / previous queue item"),
        ("] · [ · ch N", "next / previous / jump to chapter"),
        ("ch list", "list chapters"),
        (". · , · > · < [N]", "seek ±15 s (or ±N s)"),
        ("seek X", "seek to a position (e.g. 'seek 1:30')"),
        ("= · - [N] · v [X]", "volume ±5 per char ('===', '---') / set 0-130"),
        ("m · mute", "toggle mute"),
        ("speed X", "playback speed"),
        ("loop file|all|off", "repeat the current item / whole queue"),
        ("stop", "stop playback"),
        ("s · <enter>", "status line"),
    ]),
    ("queue", "Queue, history & playlists", "local, 0 tokens", [
        ("q · ls", "show the queue (then type N to play it)"),
        ("jump N", "play queue item N"),
        ("rm N", "remove queue item N"),
        ("shuffle · unshuffle", "shuffle all tracks / restore natural order"),
        ("dedupe [local|dj]", "remove repeated songs (local = 0 tok default; dj = AI full-queue scan)"),
        ("hist [N|clear]", "recently played (type N to replay); long items resume where you left off"),
        ("pl · playlists", "list saved playlists"),
        ("pl save <name>", "save the current queue"),
        ("pl load|add <name|N>", "replace the queue with / append a playlist"),
        ("pl show <name|N>", "list a playlist's tracks without loading it"),
        ("pl rename <name|N> <new>", "rename a playlist"),
        ("pl rm <name|N>", "delete a playlist"),
        ("pl import <file|url> [name]", "import M3U / URL list / YouTube playlist"),
        ("pl export <name|N> [file]", "export as M3U"),
    ]),
    ("dj", "DJ", "agy, costs tokens", [
        ("<anything else>", 'talk to the DJ (ideas, questions, "play something like …")'),
        ("?<text>", "force a DJ request even if it looks like a command"),
        ("info · info!", "liner-notes card for the current track (cached / refresh)"),
        ("session on|off", "a card on every track/chapter change"),
        ("continue yt|dj|off", "end-of-queue up-next; auto-plays option 1 (yt = 0-token Mix)"),
        ("opt [N]", "show or choose up-next option N"),
        ("web on|off", "let the DJ verify facts with web search"),
        ("autoclean on|off", "delete agy conversations after saving the transcript locally"),
        ("models · model [N|id]", "list models / switch model"),
        ("tokens [budget N|off]", "token usage / session budget (e.g. 'tokens budget 50k')"),
        ("log [N|all|list|hist|clean|id]", "DJ call log and transcripts"),
    ]),
    ("app", "App", "", [
        ("?  ·  <cmd> ?", "available commands / options for a command"),
        ("Tab", "autocomplete commands and arguments"),
        ("help [playback|queue|dj|app]", "this help, or one section"),
        ("quit · quit!", "quit (music keeps playing) / stop music and quit"),
        ("Ctrl-C", "cancel a running DJ call"),
    ]),
]

USAGE_COL = (30, 22)  # usage column on wide (>= 90 cols) / narrow terminals; longer usages wrap below


def render_help(section: str = "", width: int | None = None) -> str | None:
    """Render HELP_SECTIONS (or one section) as aligned, wrapped rows; None if `section` is unknown."""
    if width is None:
        width = shutil.get_terminal_size((100, 24)).columns
    width = max(50, min(width, 110))
    key = section.strip().lower()
    picked = [sec for sec in HELP_SECTIONS if not key or sec[0] == key or sec[1].lower().startswith(key)]
    if not picked:
        return None
    col = USAGE_COL[0] if width >= 90 else USAGE_COL[1]
    pad = 2 + col + 2
    out: list[str] = []
    for _, title, note, rows in picked:
        if out:
            out.append("")
        out.append(bold(title) + (dim(f"  ({note})") if note else ""))
        for usage, desc in rows:
            lines = textwrap.wrap(desc, max(20, width - pad)) or [""]
            if len(usage) > col:
                out.append("  " + cyan(usage))
                out.extend(" " * pad + ln for ln in lines)
            else:
                out.append("  " + cyan(usage.ljust(col)) + "  " + lines[0])
                out.extend(" " * pad + ln for ln in lines[1:])
    if not key:
        out.append("")
        out.append(dim("'help <section>': one section · '<cmd> ?': options"))
    return "\n".join(out)


HELP = render_help(width=100) or ""

CMD_SPEC: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "play": ("play <query|url>", "search YouTube and queue top 5", ()),
    "album": ("album <query>", "one chaptered full-album video", ()),
    "radio": ("radio [yt|dj] [N] [query]", "build an N-track radio (default 18) from current queue or prompt", ("yt", "dj", "mode")),
    "search": ("search <query>", "list 5 results (type 1-5 to play)", ()),
    "add": ("add <query|url|N>", "append track or search result N to queue", ()),
    "pl": ("pl [list|save|load|add|rm|show|rename|import|export] <name|N>", "manage local saved playlists (0 tokens)",
           ("list", "save", "load", "add", "rm", "show", "rename", "import", "export")),
    "playlists": ("playlists", "list saved local playlists (pick by number)", ()),
    "save": ("save <name>", "save current queue locally (0 tokens)", ()),
    "load": ("load <name|N>", "load saved playlist locally (0 tokens)", ()),
    "q": ("q | ls", "show flattened queue (chapters & loop/shuffle flags)", ()),
    "ls": ("ls", "show flattened queue (alias for q)", ()),
    "jump": ("jump <N>", "jump to flattened queue index N", ()),
    "rm": ("rm <N>", "remove queue item or individual chapter N", ()),
    "shuffle": ("shuffle [off]", "shuffle across all tracks and chapters", ("off",)),
    "unshuffle": ("unshuffle", "restore natural queue order", ()),
    "dedupe": ("dedupe [local|dj|mode]", "remove repeated songs (local 0-tok default, or 'dj' via agy)", ("dj", "local", "mode")),
    "hist": ("hist [N|clear]", "recently played tracks (type N to replay)", ("clear",)),
    "n": ("n | next", "next track or chapter in queue", ()),
    "b": ("b | prev", "previous track or chapter in queue", ()),
    "ch": ("ch list|<idx|+N|-N>", "list or jump chapters", ("list",)),
    "t": ("t", "toggle pause / resume", ()),
    "pause": ("pause", "pause playback", ()),
    "resume": ("resume", "resume playback", ()),
    "stop": ("stop", "stop playback", ()),
    "seek": ("seek <+N|-N|mm:ss>", "seek relative seconds or timestamp", ("+15", "-15", "+30", "-30", "0:00")),
    "v": ("v [0-130|+N|-N]", "show or set volume", ("50", "70", "100", "+10", "-10")),
    "m": ("m | mute", "toggle mute", ()),
    "speed": ("speed [0.25-4.0]", "show or set playback speed", ("0.75", "1.0", "1.25", "1.5", "2.0")),
    "loop": ("loop file|all|off", "repeat track/chapter, queue, or off", ("file", "all", "off")),
    "s": ("s", "show playback status line", ()),
    "info": ("info", "liner-notes card for current track", ()),
    "info!": ("info!", "regenerate liner-notes card (ignore cache)", ()),
    "session": ("session on|off", "auto liner-notes card on transitions", ("on", "off")),
    "continue": ("continue yt|dj|off", "end-of-queue shortlist mode", ("yt", "dj", "off")),
    "opt": ("opt [N]", "show or pick continuation option N", ()),
    "web": ("web on|off", "allow search_web fact checks for DJ", ("on", "off")),
    "autoclean": ("autoclean on|off", "delete temp agy sessions after saving locally", ("on", "off")),
    "models": ("models", "list available agy models", ()),
    "model": ("model [<N|id>|list]", "show or switch agy model", ("list",)),
    "log": ("log [N|all|list|hist|clean|id]", "inspect saved DJ transcripts", ("list", "all", "hist", "clean")),
    "help": ("help [playback|queue|dj|app]", "show all commands, or one section", ("playback", "queue", "dj", "app")),
    "tokens": ("tokens [budget <N|Nk|off>]", "show session DJ token usage / set a session budget", ("budget",)),
    "quit": ("quit", "exit ytm-term (music keeps playing)", ()),
    "quit!": ("quit!", "exit ytm-term and stop music", ()),
}
CMD_ALIASES: dict[str, str] = {
    "playlist": "pl", "vol": "v", "volume": "v", "mute": "m",
    "next": "n", "prev": "b", "chapter": "ch", "queue": "q",
    "logs": "log", "toggle": "t", "p": "t", "h": "help", "history": "hist",
    "exit": "quit", "exit!": "quit!",
}
CMD_NEEDS_ARG: set[str] = {
    "play", "album", "radio", "search", "add", "pl", "save", "load",
    "jump", "rm", "ch", "seek", "v", "speed", "loop", "session",
    "continue", "opt", "web", "autoclean", "model", "log",
}
