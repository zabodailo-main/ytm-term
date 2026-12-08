"""Terminal output: colors, prompt, and emit() that prints above the prompt."""

from __future__ import annotations

import os
import re
import sys
import threading
from typing import Callable


try:
    import readline  # noqa: F401  (line editing + history for input())
except ImportError:  # pragma: no cover
    readline = None  # type: ignore[assignment]


USE_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if USE_COLOR else text


def dim(t: str) -> str: return c("2", t)
def bold(t: str) -> str: return c("1", t)
def cyan(t: str) -> str: return c("36", t)
def green(t: str) -> str: return c("32", t)
def yellow(t: str) -> str: return c("33", t)
def red(t: str) -> str: return c("31", t)
def magenta(t: str) -> str: return c("35", t)


PROMPT_PLAIN = "ytm› "
PROMPT_RL = ("\001\033[36m\002ytm›\001\033[0m\002 " if USE_COLOR else PROMPT_PLAIN)
PROMPT_RAW = (c("36", "ytm›") + " ") if USE_COLOR else PROMPT_PLAIN
_out_lock = threading.Lock()
READING = threading.Event()  # set while the input thread sits in readline
LAST_SUBMITTED = [""]  # libedit keeps the previous line in its buffer until editing starts


SINK: Callable[[str], None] | None = None  # when set (tests), emit() hands lines here instead of the terminal


def emit(text: str = "") -> None:
    """Print above the prompt without destroying what the user is typing."""
    if SINK is not None:
        SINK(str(text))
        return
    with _out_lock:
        if not READING.is_set():
            sys.stdout.write("\r\033[2K" + text + "\n")
        else:
            buf = ""
            if readline is not None:
                try:
                    buf = readline.get_line_buffer()
                except Exception:
                    buf = ""
            buf = buf.rstrip("\r\n")
            if buf == LAST_SUBMITTED[0].rstrip("\r\n"):
                buf = ""
            sys.stdout.write("\r\033[2K" + text + "\n" + PROMPT_RAW + buf)
        sys.stdout.flush()


def md_inline(s: str) -> str:
    """Render **bold** markdown spans as terminal bold; drop stray backticks."""
    s = re.sub(r"\*\*(.+?)\*\*", lambda m: bold(m.group(1)), s)
    s = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", lambda m: c("3", m.group(1)), s)
    return s.replace("`", "")
