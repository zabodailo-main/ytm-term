# Changelog

All notable changes to ytm-term are documented here. Each change also updates README and tests
where applicable (see [CONTRIBUTING.md](CONTRIBUTING.md)).

## [Unreleased]

### Added
- **Config validation (Stage 1):** `config.json` is checked against a schema (`CONFIG_SCHEMA`). Invalid JSON
  (with line/column), non-object files, unknown keys (with a "did you mean" hint) and wrong value types now
  print a `⚠ config:` warning at startup instead of being silently ignored. Bad values keep their default.
- New config key `ipc_timeout` (default `1.0` s) for mpv IPC requests.

### Changed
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
- A slow mpv reply (IPC timeout) was treated as a dead connection and the player was reported as stopped.
  It now yields a partial result and keeps the connection. Late replies are discarded by `request_id`.
- `Mpv.connect()` leaked a socket file descriptor when the socket file existed but mpv was gone.

### Tests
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
- CONTRIBUTING: cross-platform rule (macOS + Linux), test-layout entry for `test_robustness.py`,
  and guidance on fake tools and a slow fake mpv.
- README: documented config warnings and `ipc_timeout`.
- Added `CONTRIBUTING.md` (documentation and test requirements, test layout, how to write tests).
- Added this changelog.
- README: new "Development" section.

## [0.1.0] - 2026-12-07

- Initial version: mpv + yt-dlp playback, chapter/tracklist-aware queue, shuffle, local playlists,
  YouTube Mix and AI radio, `agy` DJ companion with cached liner notes, loop-aware auto-continue.
