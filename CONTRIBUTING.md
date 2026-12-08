# Contributing to ytm-term

## Ground rules

1. **Every change is documented.**
   - Add an entry under `## [Unreleased]` in [`CHANGELOG.md`](CHANGELOG.md) (Added / Changed / Fixed / Removed / Tests / Docs).
   - Update `README.md` for any user-visible change: commands, config keys, files, and behavior.
     The startup tips are generated from the README `Commands` table, so keep that table accurate.
   - Update `HELP_SECTIONS` / `CMD_SPEC` in `ytmterm/commands.py` when adding or changing commands
     (`HelpRenderTest` fails if a `CMD_SPEC` command is missing from the help).
2. **Every feature or fix extends the test suite.**
   - New behavior requires tests that fail without the change.
   - Bug fixes require a regression test that reproduces the bug.
   - Coverage may not decrease: do not delete or weaken a test unless the documented behavior intentionally changes. When it does, record the change in `CHANGELOG.md`.
3. **On-disk formats stay compatible.** `url_cache.json`, `active_queue.json`, `playlists/*.json`,
   and `~/.cache/ytm-ctl/notes/*.json` must keep loading. If a format changes, keep the
   `tests/fixtures/*_v1.json` fixtures passing and add a `*_v2.json` fixture with a migration test.
4. **Keep the idle guarantee:** no polling, no timers while idle, and no tokens spent without user action.
5. **Use only the Python standard library** in both the app and its tests.
6. **Stay cross-platform (macOS and Linux).** The app and its tests must run on both.
   - Don't hard-code macOS paths such as `/opt/homebrew` or `/Users`, or Linux-only ones, without a fallback.
   - Use `tempfile`, `pathlib`, `os.replace` and `shutil.which` instead of shell tools or platform-specific calls.
   - Keep Unix-socket paths short; macOS limits them to about 104 bytes.
   - Fake tools in tests use a `#!{sys.executable}` shebang rather than `/bin/bash` features.
   - Shell scripts (`install.sh`) are POSIX `sh`, not bash.
   - Minimum Python is 3.9 (`from __future__ import annotations`; no `match`, no 3.10+ stdlib APIs).

## Code layout

`ytm-term` is a thin launcher; the code lives in the `ytmterm/` package (stdlib only, no install step).

| Module | Contents |
|---|---|
| `ytmterm/paths.py` | State/config paths, socket path, `active_queue_path`, size limits |
| `ytmterm/config.py` | `DEFAULTS`, config schema and validation, `load_config`, `atomic_write_text` |
| `ytmterm/tools.py` | `run_tool`, `find_bin`/`BIN_DIRS`, Flatpak mpv, `resolve_mpv`/`resolve_socket`, `mpv_argv` |
| `ytmterm/term.py` | Colors, prompts, `emit` (with the `SINK` test hook), readline import |
| `ytmterm/text.py` | Pure parsing/formatting helpers (`parse_seek`, `parse_desc_tracks`, `video_id`, `parse_json`, ...) |
| `ytmterm/plays.py`, `playlist_io.py` | Play log and resume store (`plays.jsonl`, `resume.json`); M3U/URL-list import/export |
| `ytmterm/notes.py`, `ipc.py`, `jobs.py` | Notes cache, `Mpv` JSON-IPC client, background `Job` |
| `ytmterm/commands.py` | `HELP_SECTIONS`/`render_help`, `CMD_SPEC`, command aliases (help text and Tab completion) |
| `ytmterm/youtube.py`, `player.py` | yt-dlp search and ranking; mpv launch/replace |
| `ytmterm/doctor.py`, `cli.py` | `--doctor`; argument parsing, `--helper`, `main()` |
| `ytmterm/app/__init__.py` | `App`: event loop, input, status, `dispatch` |
| `ytmterm/app/{repl,playback,playqueue,playlists,dj,radio,listening}.py` | `App` mixins, one area each (`listening`: history, resume, dedupe, DJ `[RECENT]` context; `dj`: DJ calls and token budget) |

Rules for the package:

- Put new pure logic in a small module (`text.py`, `youtube.py`, ...) and test it directly; put `App`
  behavior in the mixin for that area. A method name must be defined only once across `App` and its mixins
  (`test_layout.py` checks).
- State that tests patch or the app rebinds is read **module-qualified** outside its home module:
  `paths.CONFIG_PATH`, `paths.SOCKET_PATH`, `paths.ACTIVE_QUEUE_PATH`, `paths.MAX_URL_CACHE`,
  `tools.BIN_DIRS`, `jobs.Job(...)`. A `from .paths import CONFIG_PATH` copy would not see the patch.
- Don't name a submodule after a name its package `__init__` imports (a `ytmterm/app/queue.py` once
  replaced the stdlib `queue` there; hence `playqueue.py`).
- Keep the repo directory together (`ytm-term` + `ytmterm/`); `install.sh` symlinks the launcher.

## Running tests

```sh
python3 -m unittest discover -s tests          # whole suite (~10 s)
python3 -W error::ResourceWarning -m unittest discover -s tests   # also fail on leaked fds/sockets
python3 -m unittest discover -s tests -v       # verbose
python3 -m unittest discover -s tests -p 'test_queue.py'   # one file
```

The tests never touch your real `~/.config/ytm-term`, `~/.cache/ytm-ctl`, or `/tmp/ytm-mpv.sock`.
They do not need `mpv`, `yt-dlp`, `agy`, or network access. `IsolatedCase` also sets `PATH` to an empty
per-test `bin/` dir and clears `BIN_DIRS`, so only fake tools a test creates there are found, the same on
macOS and Linux regardless of what is installed.

## Test layout

| File | Covers |
|---|---|
| `tests/helpers.py` | Package imports + read-only `yt` view, `IsolatedCase` (temp state dir + captured `emit`), `FakeMpvServer` |
| `tests/test_parsing.py` | Time/seek parsing, description tracklists, URL/notes keys, text helpers, notes cache |
| `tests/test_mpv_ipc.py` | `Mpv` JSON-IPC client: connect/observe, requests, events, disconnect/reconnect |
| `tests/test_commands.py` | `dispatch`/`handle_line` routing, natural-query detection, DJ command rendering, Tab completion, config |
| `tests/test_queue.py` | Flattened queue (chapters as items), next/prev/jump, shuffle/unshuffle, remove, probe targeting |
| `tests/test_persistence.py` | URL cache, active queue restore, saved playlists, v1 format fixtures |
| `tests/test_robustness.py` | Atomic writes, corrupt state files, config validation, tool error classes (`run_tool`, `search_outcome`), IPC timeouts, deferred status after seek, per-run `agy` stderr |
| `tests/test_portability.py` | `find_bin`, Flatpak mpv, socket precedence, `mpv_argv`, built-in `--helper search\|play` (fake yt-dlp / fake mpv IPC), `ytm-ctl` legacy mode, no-`agy` mode, `--doctor`, `install.sh` |
| `tests/test_layout.py` | Launcher via symlink, per-module standalone import, no duplicate `App`/mixin methods, read-only `yt` view |
| `tests/test_listening.py` | Play history, resume points, `dedupe`, `pl show\|rename\|import\|export`, M3U, radio size, new config keys |
| `tests/test_companion.py` | History-aware DJ prompts (`[RECENT]`, skips), token budget, `tokens` command |
| `tests/fixtures/*_v1.json` | Synthetic examples of current on-disk formats |

### Writing tests

- `from helpers import yt` gives one read-only view over the package: `yt.find_bin`, `yt.App`, and modules
  as `yt.paths`, `yt.tools`, `yt.jobs`, `yt.term`, ... Patch on the owning module
  (`mock.patch.object(yt.jobs, "Job", FakeJob)`, `mock.patch.object(yt.paths, "MAX_URL_CACHE", 3)`);
  assigning through `yt` raises so a patch never silently misses.
- Subclass `IsolatedCase`. It redirects every state path (`paths.CONFIG_PATH`, `URL_CACHE_PATH`,
  `PLAYLISTS_DIR`, `NOTES_DIR`, `ACTIVE_QUEUE_PATH`, ...) to a temporary directory and collects
  `emit()` output in `self.out` (via `term.SINK`). Use `self.output()` to read that output.
- Use `self.start_server([...items...])` to start a `FakeMpvServer`. Use `self.make_app(config)` to create an `App`.
  Then assert on mpv traffic with `srv.cmds("seek")`, `srv.sets("pause")`, or `srv.log`.
- Mock functions that launch subprocesses or reach the network, such as `start_play` search jobs, `run_agy`,
  `_resolve_queue_async`, and `yt-dlp` probes. Tests must stay offline and finish within a few seconds.
- To exercise real subprocess handling, create a tiny fake tool with `write_tool(self.bin / "yt-dlp", body)`
  (found via `PATH`), or point a config key (`mpv`, `ytdlp`, `agy`, `ytm_ctl`) at one (see
  `tests/test_robustness.py`, `tests/test_portability.py`). Patch `yt.jobs.Job` with a fake to feed canned
  `(rc, output)` pairs into job callbacks.
- To simulate a slow mpv, set `FakeMpvServer.delay`.
- If the app needs an mpv command that `FakeMpvServer` does not support, extend the fake in `helpers.py`.
