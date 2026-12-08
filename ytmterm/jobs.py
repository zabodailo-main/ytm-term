"""Background subprocess jobs multiplexed into the select() loop."""

from __future__ import annotations

import os
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from . import paths


class Job:
    """A subprocess whose stdout is multiplexed into the main select() loop."""

    def __init__(self, kind: str, argv: list[str], on_done: Callable[[int, str], None],
                 cwd: str | None = None, merge_stderr: bool = True) -> None:
        self.kind = kind
        self.on_done = on_done
        self.out = bytearray()
        self.started = time.monotonic()
        self.err_path: Path | None = None  # per-run stderr file when not merged (concurrent runs never collide)
        stderr: Any = subprocess.STDOUT
        if not merge_stderr:
            fd, err_name = tempfile.mkstemp(prefix=f"ytm-term-{kind}-", suffix=".err", dir=str(paths.AGY_ERR_DIR))
            self.err_path = Path(err_name)
            stderr = os.fdopen(fd, "wb")
        try:
            self.proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=stderr,
                                         cwd=cwd, start_new_session=True)
        except BaseException:
            self.discard_err()
            raise
        finally:
            if not merge_stderr:
                stderr.close()
        assert self.proc.stdout is not None
        self.fd = self.proc.stdout.fileno()

    def read(self) -> bool:
        """Read available output; return True when the process has finished."""
        try:
            chunk = os.read(self.fd, 65536)
        except OSError:
            chunk = b""
        if chunk:
            self.out += chunk
            return False
        self.close_pipe()
        self.proc.wait()
        return True

    def close_pipe(self) -> None:
        if self.proc.stdout is not None and not self.proc.stdout.closed:
            try:
                self.proc.stdout.close()
            except OSError:
                pass

    def read_err(self, limit: int = 300) -> str:
        """Tail of this run's stderr file (empty if merged or unreadable)."""
        if self.err_path is None:
            return ""
        try:
            return self.err_path.read_text(errors="replace").strip()[-limit:]
        except OSError:
            return ""

    def discard_err(self) -> None:
        if self.err_path is not None:
            try:
                self.err_path.unlink(missing_ok=True)
            except OSError:
                pass
            self.err_path = None

    def kill(self) -> None:
        self.discard_err()
        try:
            os.killpg(self.proc.pid, signal.SIGTERM)
        except OSError:
            pass
        self.close_pipe()
        try:
            self.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
