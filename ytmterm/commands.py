"""Command reference: HELP text, CMD_SPEC, aliases (also drives Tab completion and tips)."""

from __future__ import annotations


from .term import bold


HELP = f"""{bold('Playback (local, 0 tokens)')}
  play <query|url>   search + queue top 5        album <query>   one chaptered full-album video
  radio [yt|dj] [N] [q]  build an N-track radio (default 18; from current queue or seed/prompt)
  add <query|N>      append to queue             search <query>  list 5 results, then type 1-5
  t | pause | resume toggle / pause / resume     n | b           next / previous queue item
  ] | [  | ch N      next / prev / jump chapter  ch list         list chapters
  . | ,  | > | < [N] seek ±15s (or ±Ns) · seek X  = | - [N] | v [X]  vol ±5/char (===, ---) / set 0-130
  q | ls  | jump N   show queue (then type N or 'jump N' to play)  rm N | shuffle | unshuffle | dedupe
  pl [save|load|add|rm|show|rename]  local saved playlists ('save <name>' / 'load <name|N>', 0 tok)
  pl import <file|url> [name] · pl export <name|N> [file]   M3U / URL list / YouTube playlist
  hist [N|clear]     recently played (type N to replay); long items resume where you left off
  m | mute | speed X | loop file|all|off         stop            stop playback
  s | <enter>        status line
{bold('Companion (agy, costs tokens)')}
  <anything else>    talk to the DJ (recommendations, questions, "play something like …")
  ?<text>            force a DJ request even if it looks like a command
  info | info!       liner-notes card for current track (cached / refresh)
  session on|off     cards on every track/chapter change
  continue yt|dj|off end-of-queue up-next & auto-play option 1 (yt = 0-tok Mix, default)
  opt [N]            show or choose continuation option N (1 = default)
  web on|off         allow the DJ to verify facts with search_web
  autoclean on|off   auto-delete agy -p conversations after saving transcript locally
  models | model [N|id]  list numbered models to pick from, or switch directly
  tokens [budget N|off]  show token usage / set a session budget (e.g. 'tokens budget 50k')
  log [N|all|list|hist|clean|id]  full agy session log (Ctrl+O style) or clean leftover IDs
  {bold('App')}
  ? | <cmd> ? | Tab  show available commands/options | autocomplete commands & args
  help | quit (music keeps playing) | quit! (stop music and quit) | Ctrl-C cancels a DJ call"""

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
    "dedupe": ("dedupe", "remove repeated sources from the queue", ()),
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
    "tokens": ("tokens [budget <N|Nk|off>]", "show session DJ token usage / set a session budget", ("budget",)),
    "help": ("help", "show full command reference", ()),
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
