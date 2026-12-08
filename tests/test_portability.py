"""Stage 2 portability: binary discovery, Flatpak mpv, socket resolution, built-in helpers, no-agy mode, doctor."""

from __future__ import annotations

import contextlib
import io
import json
import os
import socket
import subprocess
import sys
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from helpers import ROOT, IsolatedCase, yt, yurl
from test_robustness import FakeJob, write_tool

# A tiny stand-in for mpv: serves JSON-IPC on --input-ipc-server, answers pid/media-title, exits on quit.
FAKE_MPV = r'''
import json, os, socket
sock = next(a.split("=", 1)[1] for a in sys.argv if a.startswith("--input-ipc-server="))
srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
srv.bind(sock)
srv.listen(4)
while True:
    conn, _ = srv.accept()
    buf = b""
    while True:
        chunk = conn.recv(4096)
        if not chunk:
            break
        buf += chunk
        while b"\n" in buf:
            raw, buf = buf.split(b"\n", 1)
            req = json.loads(raw)
            cmd = req["command"]
            if cmd[0] == "quit":
                os.unlink(sock)
                sys.exit(0)
            data = {"pid": os.getpid(), "media-title": "Song"}.get(cmd[1]) if cmd[0] == "get_property" else None
            conn.sendall((json.dumps({"error": "success", "data": data, "request_id": req.get("request_id", 0)}) + "\n").encode())
    conn.close()
'''


class FindBinTest(IsolatedCase):
    def test_lookup_order(self) -> None:
        self.assertIsNone(yt.find_bin("mpv"))
        extra = self.tmp / "extra"
        extra.mkdir()
        in_dir = write_tool(extra / "mpv", "")
        yt.BIN_DIRS = (extra,)
        self.assertEqual(yt.find_bin("mpv"), in_dir)
        on_path = write_tool(self.bin / "mpv", "")
        self.assertEqual(yt.find_bin("mpv"), on_path)  # PATH beats BIN_DIRS
        custom = write_tool(self.tmp / "my-mpv", "")
        self.assertEqual(yt.find_bin("mpv", custom), custom)  # explicit config beats PATH

    def test_missing_configured_path_falls_back(self) -> None:
        on_path = write_tool(self.bin / "yt-dlp", "")
        self.assertEqual(yt.find_bin("yt-dlp", "/opt/homebrew/bin/nope-yt-dlp"), on_path)

    def test_non_executable_is_skipped(self) -> None:
        (self.bin / "agy").write_text("x")
        self.assertIsNone(yt.find_bin("agy"))

    def test_configured_bare_command_uses_path(self) -> None:
        tool = write_tool(self.bin / "mpv-git", "")
        self.assertEqual(yt.find_bin("mpv", "mpv-git"), tool)


class FlatpakMpvTest(IsolatedCase):
    def test_flatpak_detection(self) -> None:
        self.assertFalse(yt.flatpak_mpv_available())  # no flatpak binary at all
        write_tool(self.bin / "flatpak", "sys.exit(0 if sys.argv[1:] == ['info', 'io.mpv.Mpv'] else 1)")
        self.assertTrue(yt.flatpak_mpv_available())
        write_tool(self.bin / "flatpak", "sys.exit(1)")
        self.assertFalse(yt.flatpak_mpv_available())

    def test_resolve_mpv(self) -> None:
        self.assertEqual(yt.resolve_mpv("flatpak"), "flatpak")
        with mock.patch.object(yt, "flatpak_mpv_available", return_value=True):
            with mock.patch.object(yt.sys, "platform", "linux"):
                self.assertEqual(yt.resolve_mpv(), "flatpak")
            with mock.patch.object(yt.sys, "platform", "darwin"):
                self.assertIsNone(yt.resolve_mpv())
            native = write_tool(self.bin / "mpv", "")
            with mock.patch.object(yt.sys, "platform", "linux"):
                self.assertEqual(yt.resolve_mpv(), native)  # native mpv preferred over Flatpak

    def test_mpv_argv_native_vs_flatpak(self) -> None:
        native = yt.mpv_argv("/usr/bin/mpv", "/tmp/ytm-mpv.sock", "/x/yt-dlp", ["U"])
        self.assertEqual(native[0], "/usr/bin/mpv")
        self.assertIn("--input-ipc-server=/tmp/ytm-mpv.sock", native)
        self.assertIn("--log-file=/tmp/ytm-mpv.log", native)
        self.assertIn("--script-opts=ytdl_hook-ytdl_path=/x/yt-dlp", native)
        self.assertEqual(native[-1], "U")
        os.environ["XDG_RUNTIME_DIR"] = "/run/user/1000"
        fp = yt.mpv_argv("flatpak", "/run/user/1000/ytm-mpv/sock", "/x/yt-dlp", ["U"])
        self.assertEqual(fp[1:4], ["run", "--filesystem=xdg-run/ytm-mpv:create", "io.mpv.Mpv"])
        self.assertFalse(any("ytdl_path" in a for a in fp))  # sandbox uses its bundled yt-dlp
        self.assertIn("--log-file=/run/user/1000/ytm-mpv/sock.log", fp)
        custom = yt.mpv_argv("flatpak", "/home/deck/run/ytm.sock", None, ["U"])
        self.assertIn("--filesystem=/home/deck/run:create", custom)


class SocketResolutionTest(IsolatedCase):
    def test_precedence(self) -> None:
        d = yt.DEFAULT_SOCKET
        os.environ["XDG_RUNTIME_DIR"] = "/run/user/1000"
        self.assertEqual(yt.resolve_socket("", "/usr/bin/mpv", d), d)
        self.assertEqual(yt.resolve_socket("", "flatpak", d), "/run/user/1000/ytm-mpv/sock")
        self.assertEqual(yt.resolve_socket("~/s.sock", "flatpak", d), str(Path.home() / "s.sock"))
        os.environ["YTM_MPV_SOCKET"] = "/tmp/env.sock"
        self.assertEqual(yt.resolve_socket("~/s.sock", "flatpak", d), "/tmp/env.sock")

    def test_sidecar_paths_match_ytm_ctl(self) -> None:
        self.assertEqual(yt.sidecar_path("/tmp/ytm-mpv.sock", ".pid"), "/tmp/ytm-mpv.pid")
        self.assertEqual(yt.sidecar_path("/run/user/1/ytm-mpv/sock", ".pid"), "/run/user/1/ytm-mpv/sock.pid")

    def test_config_socket_moves_active_queue(self) -> None:
        sock = str(self.tmp / "alt.sock")
        app = self.make_app({"socket": sock})
        self.assertEqual((app.socket_path, app.mpv.path, yt.SOCKET_PATH), (sock, sock, sock))
        self.assertEqual(yt.ACTIVE_QUEUE_PATH.name, "active_queue_alt.json")

    def test_default_socket_keeps_legacy_active_queue_name(self) -> None:
        self.assertEqual(yt.active_queue_path(yt.DEFAULT_SOCKET).name, "active_queue.json")


class HelperArgvTest(IsolatedCase):
    def test_builtin_by_default(self) -> None:
        write_tool(self.bin / "mpv", "")
        app = self.make_app()
        argv = app.search_argv("-weird query", 3, chapters=True)
        self.assertEqual(argv[:4], [sys.executable, str(yt.SCRIPT_PATH), "--helper", "search"])
        self.assertEqual(argv[-2:], ["--", "-weird query"])
        self.assertIn("-c", argv)
        play = app.play_argv(yurl("aaaaaaaaaaa"))
        self.assertEqual(play[play.index("--mpv") + 1], str(self.bin / "mpv"))
        self.assertEqual(play[play.index("--socket") + 1], self.sock_path)

    def test_legacy_ytm_ctl_when_configured(self) -> None:
        ctl = self.tmp / "ytm-ctl"
        ctl.write_text("")
        app = self.make_app({"ytm_ctl": str(ctl)})
        self.assertEqual(app.search_argv("q", 5), [sys.executable, str(ctl), "search", "-n", "5", "q"])
        self.assertEqual(app.play_argv("U", True), [sys.executable, str(ctl), "play", "-c", "U"])

    def test_missing_ytm_ctl_warns_once_and_uses_builtin(self) -> None:
        app = self.make_app({"ytm_ctl": str(self.tmp / "gone")})
        self.assertIn("--helper", app.search_argv("q", 5))
        app.search_argv("q", 5)
        self.assertEqual(self.output().count("ytm-ctl not found"), 1)

    def test_play_without_mpv_reports_hint(self) -> None:
        app = self.make_app()
        app.start_play(yurl("aaaaaaaaaaa"))
        self.assertIn("mpv not found", self.output())
        self.assertFalse(app.loading)
        self.assertEqual(app.jobs, [])

    def test_legacy_no_results_error_is_no_results(self) -> None:
        self.assertEqual(yt.search_outcome(1, "Error: No playable video results found for: zzz\n"), ([], None))


class HelperSearchTest(IsolatedCase):
    """`ytm-term --helper search` end-to-end against a fake yt-dlp."""

    FAKE_YTDLP = r'''
open(sys.argv[0] + ".args", "a").write(" ".join(sys.argv[1:]) + "\n")
if "--flat-playlist" in sys.argv:
    print("Flat\t3:00\thttps://www.youtube.com/watch?v=fffffffffff")
else:
    print("Single\t4:00\thttps://www.youtube.com/watch?v=sssssssssss\tNA")
    print("Album\t45:00\thttps://www.youtube.com/watch?v=aaaaaaaaaaa\tIntro")
    print("not a video line")
'''

    def run_helper(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, str(ROOT / "ytm-term"), "--helper", "search", *args],
                              capture_output=True, text=True, timeout=30, env=os.environ.copy())

    def test_chapter_ranking_and_prefix(self) -> None:
        ytdlp = write_tool(self.bin / "yt-dlp", self.FAKE_YTDLP)
        r = self.run_helper("-n", "2", "-c", "--ytdlp", ytdlp, "--", "ytsearch:pink floyd")
        self.assertEqual(r.returncode, 0, r.stderr)
        res = json.loads(r.stdout)
        self.assertEqual([x["title"] for x in res], ["Album", "Single"])
        self.assertTrue(res[0]["has_chapters"])
        self.assertIn("ytsearch4:pink floyd", Path(ytdlp + ".args").read_text())
        self.assertEqual(yt.search_outcome(r.returncode, r.stdout)[1], None)

    def test_flat_search_found_via_path(self) -> None:
        write_tool(self.bin / "yt-dlp", self.FAKE_YTDLP)
        r = self.run_helper("-n", "5", "--", "q")
        self.assertEqual(json.loads(r.stdout), [{"title": "Flat", "duration": "3:00", "url": yurl("fffffffffff")}])

    def test_missing_and_failing_yt_dlp(self) -> None:
        err = io.StringIO()  # in-process: BIN_DIRS is only hermetic here, not in a child process
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            yt.helper_main(["search", "q"])
        self.assertEqual(cm.exception.code, 1)
        self.assertIn("Error: yt-dlp not found", err.getvalue())
        write_tool(self.bin / "yt-dlp", "sys.stderr.write('ERROR: HTTP 429\\n'); sys.exit(1)")
        r = self.run_helper("q")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(yt.search_outcome(1, r.stdout + r.stderr)[1], "Error: yt-dlp exited 1: ERROR: HTTP 429")


class LaunchPlayerTest(IsolatedCase):
    def tearDown(self) -> None:
        yt.stop_existing_player(self.sock_path)
        super().tearDown()

    def test_launch_writes_pid_and_stop_cleans_up(self) -> None:
        mpv = write_tool(self.bin / "mpv", FAKE_MPV)
        yt.launch_player(mpv, self.sock_path, None, [yurl("aaaaaaaaaaa")], ready_timeout=10, title_timeout=2)
        pid_file = Path(yt.sidecar_path(self.sock_path, ".pid"))
        pid = int(pid_file.read_text())
        self.assertEqual(yt._ipc_get(self.sock_path, "pid"), pid)
        yt.stop_existing_player(self.sock_path)
        self.assertFalse(os.path.exists(self.sock_path) or pid_file.exists())

    def test_replaces_running_player(self) -> None:
        mpv = write_tool(self.bin / "mpv", FAKE_MPV)
        yt.launch_player(mpv, self.sock_path, None, ["A"], ready_timeout=10, title_timeout=1)
        first = yt._ipc_get(self.sock_path, "pid")
        yt.launch_player(mpv, self.sock_path, None, ["B"], ready_timeout=10, title_timeout=1)
        self.assertNotEqual(yt._ipc_get(self.sock_path, "pid"), first)

    def test_early_exit_and_no_socket(self) -> None:
        mpv = write_tool(self.bin / "mpv", "sys.exit(3)")
        with self.assertRaisesRegex(RuntimeError, r"mpv exited early \(code 3\)"):
            yt.launch_player(mpv, self.sock_path, None, ["A"])
        mpv = write_tool(self.bin / "mpv", "import os; open(sys.argv[0] + '.started', 'w').write(str(os.getpid())); time.sleep(30)")
        t0 = time.monotonic()
        with self.assertRaisesRegex(RuntimeError, "did not open"):
            yt.launch_player(mpv, self.sock_path, None, ["A"], ready_timeout=1.5)
        self.assertLess(time.monotonic() - t0, 10)  # killed, not waited out
        hung = int(Path(mpv + ".started").read_text())
        self.assertFalse(yt._pid_alive(hung))  # a player that never came up is not left behind
        self.assertFalse(Path(yt.sidecar_path(self.sock_path, ".pid")).exists())

    def test_helper_play_end_to_end(self) -> None:
        mpv = write_tool(self.bin / "mpv", FAKE_MPV)
        r = subprocess.run([sys.executable, str(ROOT / "ytm-term"), "--helper", "play", "--mpv", mpv,
                            "--socket", self.sock_path, "--", "U"], capture_output=True, text=True, timeout=30)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "ok"), r.stderr)
        m = yt.Mpv(self.sock_path)
        self.assertEqual(m.get("media-title"), "Song")
        m.close()


class PidAliveTest(IsolatedCase):
    def test_exited_child_is_not_alive(self) -> None:
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        time.sleep(1.0)  # exited but not reaped: a zombie still answers kill(pid, 0)
        self.assertFalse(yt._pid_alive(proc.pid))
        proc.returncode = 0  # reaped by _pid_alive
        self.assertTrue(yt._pid_alive(os.getpid()))


class NoAgyTest(IsolatedCase):
    def test_dj_commands_show_hint(self) -> None:
        app = self.make_app()
        app.run_agy("chat", "hi", lambda s: None, "note")
        app._fetch_models(lambda models: None)
        self.assertEqual(app.jobs, [])
        self.assertEqual(self.output().count("DJ unavailable: agy not found"), 2)
        self.assertIn("0-token commands still work", self.output())

    def test_agy_found_on_path(self) -> None:
        agy = write_tool(self.bin / "agy", "")
        app = self.make_app()
        self.assertEqual(app._agy_bin(), agy)
        self.assertEqual(app.agy_argv("p")[0], agy)


class DoctorTest(IsolatedCase):
    def run_doctor(self) -> tuple[int, str]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = yt.doctor()
        return rc, buf.getvalue()

    def test_ready_with_tools_and_without_agy(self) -> None:
        write_tool(self.bin / "mpv", "print('mpv 0.99 test')")
        write_tool(self.bin / "yt-dlp", "print('2099.01.01')")
        rc, out = self.run_doctor()
        self.assertEqual(rc, 0, out)
        self.assertIn("mpv 0.99 test", out)
        self.assertIn("2099.01.01", out)
        self.assertIn("not found (optional)", out)
        self.assertIn("no player running", out)
        self.assertTrue(out.rstrip().endswith("ready"))

    def test_missing_required_tools_and_config_warnings(self) -> None:
        yt.CONFIG_PATH.write_text('{"mpvv": 1}')
        rc, out = self.run_doctor()
        self.assertEqual(rc, 1)
        self.assertIn("2 problem(s) found", out)
        self.assertIn("unknown key 'mpvv' (did you mean 'mpv'?)", out)

    def test_running_player_detected(self) -> None:
        self.start_server([{"filename": yurl("aaaaaaaaaaa")}])
        self.server.props["pid"] = 4242
        write_tool(self.bin / "mpv", "print('mpv')")
        write_tool(self.bin / "yt-dlp", "print('v')")
        rc, out = self.run_doctor()
        self.assertIn("player running (pid 4242)", out)


class InstallScriptTest(IsolatedCase):
    def test_links_into_bin_dir(self) -> None:
        bindir = self.tmp / "lb"
        env = dict(os.environ, HOME=str(self.tmp), BIN_DIR=str(bindir), PATH="/usr/bin:/bin")
        r = subprocess.run(["sh", str(ROOT / "install.sh"), "--no-doctor"], capture_output=True, text=True,
                           env=env, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        link = bindir / "ytm-term"
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.resolve(), (ROOT / "ytm-term").resolve())
        self.assertIn("is not on PATH", r.stdout)


if __name__ == "__main__":
    unittest.main()
