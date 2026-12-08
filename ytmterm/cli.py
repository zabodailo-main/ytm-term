"""ytm-term — a lightweight terminal music companion.

Plays YouTube / YouTube Music through mpv + yt-dlp (self-contained; the ytm-music
skill's `ytm-ctl` is optional), and talks about music through `agy -p` with a small custom agent on a cheap model.

Idle guarantee: the main loop blocks in select() with no timeout and the input
thread blocks in readline, so steady playback costs 0 tokens and ~0 CPU (only
mpv decoding audio). Activity happens only on track/chapter changes or user input.
"""

from __future__ import annotations

import json
import sys

from .app import App
from .commands import HELP
from .doctor import doctor
from .player import launch_player
from .tools import find_bin, install_hint
from .youtube import search_youtube


def _helper_die(msg: str) -> None:
    print(f"Error: {msg}", file=sys.stderr)
    sys.exit(1)


def helper_main(argv: list[str]) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="ytm-term --helper")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("search")
    sp.add_argument("-n", "--count", type=int, default=5)
    sp.add_argument("-c", "--prefer-chapters", action="store_true")
    sp.add_argument("--ytdlp", default="")
    sp.add_argument("query", nargs="+")
    pp = sub.add_parser("play")
    pp.add_argument("--mpv", required=True)
    pp.add_argument("--socket", required=True)
    pp.add_argument("--ytdlp", default="")
    pp.add_argument("urls", nargs="+")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "search":
            ytdlp = find_bin("yt-dlp", args.ytdlp)
            if not ytdlp:
                _helper_die(f"yt-dlp not found ({install_hint('yt-dlp')})")
            print(json.dumps(search_youtube(ytdlp, " ".join(args.query), max(1, args.count), args.prefer_chapters)))
        else:
            launch_player(args.mpv, args.socket, args.ytdlp or None, args.urls)
            print("ok")
    except RuntimeError as exc:
        _helper_die(str(exc))
    return 0


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help"):
        print(__doc__.strip() + "\n\n" + HELP + "\n\n  ytm-term --doctor    check mpv / yt-dlp / agy / socket setup")
        return
    if len(sys.argv) > 1 and sys.argv[1] == "--doctor":
        sys.exit(doctor())
    if len(sys.argv) > 1 and sys.argv[1] == "--helper":
        sys.exit(helper_main(sys.argv[2:]))
    App().run()
