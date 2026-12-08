"""Stage 3 package layout: launcher via symlink, each module imports on its own, mixins don't shadow each other."""

from __future__ import annotations

import os
import pkgutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import ROOT, yt

import ytmterm


def _modules() -> list:
    names = []
    for info in pkgutil.walk_packages(ytmterm.__path__, "ytmterm."):
        names.append(info.name)
    return names


class LayoutTest(unittest.TestCase):
    def test_launcher_works_through_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            link = Path(tmp) / "ytm-term"
            os.symlink(ROOT / "ytm-term", link)
            r = subprocess.run([sys.executable, str(link), "--help"], capture_output=True, text=True,
                               cwd=tmp, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ytm-term", r.stdout)

    def test_each_module_imports_standalone(self) -> None:
        # A fresh interpreter per module catches import cycles hidden by import order in the suite.
        mods = _modules()
        self.assertIn("ytmterm.app.playqueue", mods)
        for name in mods:
            r = subprocess.run([sys.executable, "-c", f"import {name}"], capture_output=True, text=True,
                               cwd=str(ROOT), timeout=30)
            self.assertEqual(r.returncode, 0, f"{name}: {r.stderr}")

    def test_mixins_do_not_define_the_same_method(self) -> None:
        seen: dict = {}
        for base in yt.App.__mro__:
            if base is object:
                continue
            for attr in vars(base):
                if attr.startswith("__"):
                    continue
                if attr in seen:
                    self.fail(f"{attr} defined in both {seen[attr]} and {base.__name__}")
                seen[attr] = base.__name__

    def test_app_package_keeps_stdlib_queue(self) -> None:
        # Regression: a submodule named `queue` once replaced the stdlib module in ytmterm.app's namespace.
        import queue
        self.assertIs(vars(yt.app).get("queue"), queue)

    def test_module_view_rejects_assignment(self) -> None:
        with self.assertRaises(AttributeError):
            yt.CONFIG_PATH = Path("/nope")


if __name__ == "__main__":
    unittest.main()
