# Changelog

All notable changes to ytm-term are documented here. Each change also updates README and tests
where applicable (see [CONTRIBUTING.md](CONTRIBUTING.md)).

## [Unreleased]

### Added
- **History-aware DJ (Stage 5):** DJ chat, DJ up-next and `radio dj` prompts include a short `[RECENT]`
  section with your last `dj_recent` distinct plays (default 10, `0` = off; ~15 tokens per line). Tracks
  you skip with `n` within 30 s are marked `(skipped)` (this session only) so the DJ steers away from them.
  The DJ is asked not to repeat recent plays.
- **Token budget (Stage 5):** config `token_budget` (default `0` = off) or `tokens budget <N|Nk|off>` at
  runtime. A warning prints once at 80% and once at 100%. Over budget, automatic DJ calls (Session Mode
  cards on track change, DJ up-next shortlists) are skipped; requests you type still run, with a warning.
  `tokens` shows usage against the budget.
- **Play history (Stage 4):** every track that starts (a chapter of an album counts as a track) is logged to
  `~/.config/ytm-term/plays.jsonl` (newest 2,000 kept). `hist [N]` lists the last N (default 20), newest
  first; type a number to play it again (chapters jump back to the right track). `hist clear` wipes it.
  Alias: `history`.
- **Recently played skip (Stage 4):** radio and up-next skip videos from the last `radio_skip_recent` plays
  (default 100, `0` = this session only), not just the current session.
- **Resume points (Stage 4):** media at least `resume_min` minutes long (default 20, `0` = off) remembers
  its position when you skip away, replace it, stop, pause or quit, and resumes there the next time it
  starts (`↻ resumed at mm:ss`; `seek 0` restarts). Playing it to the end clears the point; an explicit
  chapter jump or `hist` replay does not resume. Stored in `resume.json` (newest 100).
- **`dedupe` (Stage 4):** removes repeated sources from the queue, keeping the playing one (else the first).
- **`dedupe [local|dj]` removes repeated songs (local 0-token & AI DJ):**
  - `dedupe` / `dedupe local` (0 tokens, default): removes the same video queued twice, a second upload of the same
    album (`Skee Mask - Compro · Cerroverb` vs `Skee Mask : Compro · 01. Cerroverb`), or a standalone single duplicating
    an album chapter (durations within 8 s or 3%).
  - `dedupe dj` (`dedupe mode local|dj` or `"dedupe": "dj"` in `config.json`): sends the entire flattened queue to
    `agy -p` (`ytm-dj-noweb`) to spot fuzzy duplicate recordings across messy titles/transliterations/uploads and returns
    `>> drop <ranges> -- <kept>: <reason>` pointers that Python maps by stable `(id, ch)` keys, protecting the playing
    item and deleting the redundant tracks/uploads immediately.
  - Both DJ agent definitions document `>> dedupe [local|dj]` and remind the DJ that `[PLAYER]` only shows a 12-item
    queue window.
- **Playlist commands (Stage 4):** `pl show <name|N>` (sources, durations, chapter counts, without loading),
  `pl rename <name|N> <new>` (refuses to overwrite another playlist), `pl export <name|N> [file|dir]`
  (extended M3U, default `./<name>.m3u`), `pl import <file|YouTube playlist URL> [name]` (M3U/M3U8, plain URL
  lists, local media paths; YouTube/YT Music playlists up to 500 entries via `yt-dlp --flat-playlist`).
  Imports are saved, not played; an existing name is never overwritten.
- **Radio size (Stage 4):** `radio [yt|dj] [N] [query]` builds an N-track radio (5–100); new config key
  `radio_size` (default 18). A leading number in that range is read as the size.
- **Self-contained playback and search (Stage 2):** `ytm-term` no longer needs `ytm-ctl`. Built-in helpers
  (`ytm-term --helper search|play`, run as background jobs so the UI never blocks) search with `yt-dlp`
  (chaptered albums ranked first for `album`) and launch a detached `mpv` with the same socket, pid and log
  files as `ytm-ctl`, so the agent skill and `ytm-term` still share one player.
- **Binary discovery (Stage 2):** `mpv`, `yt-dlp` and `agy` are found via config, `PATH`, then `~/.local/bin`,
  `/home/linuxbrew/.linuxbrew/bin`, `/opt/homebrew/bin`, `/usr/local/bin`, `/usr/bin`.
- **Flatpak mpv (Stage 2):** on Linux, if no native `mpv` exists and `io.mpv.Mpv` is installed (or
  `"mpv": "flatpak"`), it is launched with `--filesystem=xdg-run/ytm-mpv:create`, the socket moves to
  `$XDG_RUNTIME_DIR/ytm-mpv/sock`, and the host `yt-dlp` path is not passed into the sandbox.
- New config keys `mpv` and `socket` (precedence: `YTM_MPV_SOCKET` > `socket` > Flatpak runtime dir >
  `/tmp/ytm-mpv.sock`). A non-default socket gets its own `active_queue_<name>.json`.
- **`ytm-term --doctor` (Stage 2):** checks python, config warnings, mpv/Flatpak, yt-dlp, agy, ytm-ctl,
  socket state, state dir and readline flavor; exits 1 with install hints when a required tool is missing.
- **`install.sh` (Stage 2):** POSIX `sh`; symlinks `${BIN_DIR:-~/.local/bin}/ytm-term`, warns if that dir is
  not on `PATH`, then runs `--doctor` (`--no-doctor` to skip).
- **Config validation (Stage 1):** `config.json` is checked against a schema (`CONFIG_SCHEMA`). Invalid JSON
  (with line/column), non-object files, unknown keys (with a "did you mean" hint) and wrong value types now
  print a `⚠ config:` warning at startup instead of being silently ignored. Bad values keep their default.
- New config key `ipc_timeout` (default `1.0` s) for mpv IPC requests.

### Changed
- **Help output:** `help` is rebuilt from structured `HELP_SECTIONS`: one command per line, aligned usage
  column, descriptions wrapped to the terminal width (long usages put the description below), grouped
  sections. New `help playback|queue|dj|app` shows a single section.
- **Package layout (Stage 3):** the ~4,200-line `ytm-term` script is split into the `ytmterm/` package;
  `ytm-term` is now a 12-line launcher (works through symlinks, so `install.sh` is unchanged). No behavior,
  command, config or file-format change. Modules: `paths`, `config`, `tools` (binary discovery), `term`
  (colors/prompt/`emit`), `text` (parsing), `notes`, `ipc` (`Mpv`), `jobs`, `commands` (help/spec), `youtube`
  (yt-dlp search), `player` (mpv launch), `doctor`, `cli`; and `ytmterm/app/` with `App` composed of mixins
  `repl`, `playback`, `playqueue`, `playlists`, `dj`, `radio`. Largest file is now ~720 lines.
- **`ytm-ctl` is optional / legacy (Stage 2):** default `ytm_ctl`, `ytdlp` and `agy` config values are now
  empty (auto-detect) instead of macOS paths. Set `ytm_ctl` to keep using the script; a configured path that
  is missing warns once and uses the built-in helpers. Its "No playable video results" exit is treated as
  "no results", not as an error.
- **No-`agy` mode (Stage 2):** without `agy`, the banner shows `DJ off (agy not found)` and DJ commands
  print an install hint instead of an error; all 0-token commands keep working.
- `play` without `mpv` prints `mpv not found` with an install hint and does not leave the app in a
  "loading" state.
- Replacing a running player waits for mpv to actually exit (up to 1 s) instead of fixed sleeps.
- **Atomic writes (Stage 1):** `url_cache.json`, `active_queue.json`, `playlists/*.json`, notes,
  `tip_index` and local transcript copies are written to a temp file and moved into place with `os.replace`.
  A crash or full disk can no longer leave a truncated file.
- **Error classification (Stage 1):** search, add, play and radio-seed lookups now separate tool failures
  (`search failed: …`) from genuinely empty results (`no results for …`). The `yt-dlp` probe, YouTube Mix and
  AI-radio resolve steps report a missing binary, timeout, non-zero exit (with the last stderr line) or
  invalid JSON instead of silently returning nothing (new helpers `run_tool` and `search_outcome`).
  Failed probes print one `⚠ could not inspect N queued item(s)` line. They are not stored as "probed"
  in `url_cache.json`, so they are retried in the next session.
- A failed search no longer silently falls back to a token-spending DJ request. The DJ fallback is used only
  when YouTube returns no results.
- **Non-blocking controls (Stage 1):** removed the fixed `time.sleep(0.12)` after every playback control.
  Pause, volume, speed and loop show status right away, because mpv applies them before it replies. After a
  seek, status is printed on mpv's `playback-restart` event, or after 0.4 s at the latest, scheduled through
  the select loop.
- mpv IPC request timeout is now 1 s (was 2 s) and configurable.
- **Per-run `agy` stderr (Stage 1):** each DJ call writes stderr to its own
  `$TMPDIR/ytm-term-<kind>-*.err` file, which is read on failure and deleted afterwards. Concurrent or
  overlapping runs no longer share `/tmp/ytm-term-agy.err`. A missing `agy` binary shows
  `DJ unavailable: agy not found …`.

### Fixed
- The status line (`s` / `<Enter>` / transition announcements) and `info` liner-notes `card_key` omitted the
  active track/chapter name on albums with native YouTube chapters (`STATUS_PROPS` queries `chapter`, `chapters` and
  `chapter-metadata/title` without `chapter-list`, which `_active_chapters` previously ignored).
- A slow mpv reply (IPC timeout) was treated as a dead connection and the player was reported as stopped.
  It now yields a partial result and keeps the connection. Late replies are discarded by `request_id`.
- `Mpv.connect()` leaked a socket file descriptor when the socket file existed but mpv was gone.

### Tests
- **Help:** `HelpRenderTest` in `tests/test_commands.py` (suite total 190): every `CMD_SPEC` command is
  documented, rows align and fit the width, long usages wrap, `help <section>` dispatch.
- **Stage 5 companion:** `tests/test_companion.py` (16 tests; suite total 186): `[RECENT]` order, dedupe,
  limit, off/empty, skip marks, presence in chat/up-next/radio prompts; skip detection (`n` within 30 s,
  not after, never `b`); budget warnings at 80%/100% once, automatic calls paused, explicit calls warned,
  cards/up-next marked automatic, `tokens budget` parsing, lowering the budget, no budget; config
  validation. 10/10 mutations caught.
- **Stage 4 listening:** `tests/test_listening.py` (28 tests; suite total 170): play-log append/compaction/
  corrupt lines, `ago`, resume rules (min length, first 30 s, last minute), resume store bounds, M3U
  round-trip and plain lists, history logging/listing/replay/clear, recent-play radio skip, resume
  save-on-skip/pause and restore, cleared on natural finish, not restored on chapter jump/near end/
  mid-play re-attach, `dedupe`, `pl show|rename|export|import` (file and YouTube via fake job, missing
  yt-dlp), radio size parsing, new config keys. 9/9 mutations caught. Test state paths now also isolate
  `plays.jsonl` and `resume.json`.
- **Stage 3 layout:** `tests/test_layout.py` (5 tests; suite total 142): launcher via a symlink, each module
  imports on its own in a fresh interpreter (no import cycles), no method defined twice across `App` and
  its mixins, stdlib `queue` not shadowed by a submodule, and the read-only test facade. Tests now import the
  package (`tests/helpers.py` `yt` view) instead of loading the script with importlib, and patch state on the
  owning module (`yt.paths`, `yt.tools`, `yt.jobs`, `yt.term.SINK`). Passes on Python 3.9, 3.12 and 3.15.
- **Stage 2 portability:** `tests/test_portability.py` (30 tests; suite total 137). Covers binary discovery
  order, Flatpak detection/argv, socket precedence, built-in search against a fake `yt-dlp` (chapter
  ranking, flat search, missing/failing tool), `launch_player` against a fake mpv that serves IPC (pid file,
  replace running player, early exit, hung player is killed), `--helper play` end-to-end, legacy `ytm-ctl`
  mode, no-`agy` hints, `--doctor` exit codes and `install.sh`. `IsolatedCase` now uses a hermetic `PATH`.
  Passes on Python 3.9, 3.12 and 3.15 (macOS); 11/11 injected Stage 2 regressions caught.
- **Stage 0 safety net:** added an offline `unittest` suite with 71 tests under `tests/`.
  - `FakeMpvServer`: threaded Unix-socket emulation of mpv JSON-IPC (playlist, chapters, set/get, loadfile,
    playlist-remove, seek, cycle, quit, events) so the real `Mpv` client and queue logic are tested end-to-end.
  - `IsolatedCase`: sandboxes all config/cache/playlist/notes paths and captures terminal output.
  - Coverage: parsing helpers, mpv IPC, command routing and Tab completion, flattened chapter queue,
    shuffle/restore, removal, probe targeting, URL cache, saved playlists, active queue.
  - Format-compatibility fixtures (`tests/fixtures/*_v1.json`) for `url_cache.json`, `active_queue.json`,
    and `playlists/*.json`.
  - Mutation testing confirmed that the suite catches regressions in tracklist parsing, shuffle ordering,
    active-queue signature matching, volume shorthands, playlist removals, and queue flattening.

- **Stage 1:** 36 new tests in `tests/test_robustness.py` (107 total): atomic writes and failure rollback,
  truncated state files, config validation, `run_tool`/`search_outcome` error classes, user-facing
  search/radio/probe messages, IPC timeout without disconnect, deferred status after seek, per-run `agy`
  stderr files. `FakeMpvServer` gained a `delay` knob, and the suite runs clean with `-W error::ResourceWarning`.

### Docs
- README: `help [section]`. CONTRIBUTING: new commands go in `HELP_SECTIONS` (enforced by tests).
- README: `tokens [budget …]`; `dj_recent` and `token_budget` config keys; a note on what the DJ sees.
- README: `hist`, `dedupe`, new `pl` subcommands and radio size in Commands; `radio_size`,
  `radio_skip_recent`, `resume_min` in Config; history/resume files in Notes. CONTRIBUTING: new modules and
  test file. (A blocklist was considered for Stage 4 and dropped.)
- CONTRIBUTING: `ytmterm/` code layout, where to put new code, module-qualified patchable state, how tests
  patch through the `yt` view. README: Development notes on the launcher + package.
- README: requirements (agy optional, Flatpak mpv, Python ≥ 3.9), "Install & check" (`install.sh`,
  `--doctor`), new config keys `mpv`/`socket`, auto-detect semantics, legacy `ytm_ctl`.
- PORTABILITY: steps 1–5 marked done (step 5 verified on Steam Deck); §1 quick start uses `install.sh`.
- CONTRIBUTING: POSIX `sh` and Python 3.9 rules, hermetic `PATH` in tests, `test_portability.py` layout row.
- CONTRIBUTING: cross-platform rule (macOS + Linux), test-layout entry for `test_robustness.py`,
  and guidance on fake tools and a slow fake mpv.
- README: documented config warnings and `ipc_timeout`.
- Added `CONTRIBUTING.md` (documentation and test requirements, test layout, how to write tests).
- Added this changelog.
- README: new "Development" section.

## [0.1.0] - 2026-12-07

- Initial version: mpv + yt-dlp playback, chapter/tracklist-aware queue, shuffle, local playlists,
  YouTube Mix and AI radio, `agy` DJ companion with cached liner notes, loop-aware auto-continue.
