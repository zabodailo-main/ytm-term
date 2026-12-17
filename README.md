# ytm-term

A light terminal music companion. It gives the experience of the `ytm-music` agent skill without running a full agent:

- **Playback** through `mpv` + `yt-dlp`, launched and searched by `ytm-term` itself (no `ytm-ctl` needed). It uses the same socket as the agent skill, `/tmp/ytm-mpv.sock`, so `ytm-term` and the skill can control the same player.
- **Talk about music** through `agy -p` and a small custom agent (`ytm-dj`) on a cheap model (`gemini-4-hydrogen-low` by default).
- **No idle cost:** while music plays and you're not typing, the app sits in `select()` with no timeout. That means **0 tokens and ~0 % CPU**; only `mpv` decodes audio. Activity happens only on a track or chapter change, or when you type.

## Requirements

- `python3` ≥ 3.9 (standard library only)
- `mpv` (native, or the Flatpak `io.mpv.Mpv` on Linux/SteamOS)
- `yt-dlp`
- `agy` (logged in) — **optional**. Without it the DJ/companion commands print a hint, and everything
  else (play, album, search, queue, shuffle, playlists, `radio yt`, `continue yt`) works at 0 tokens.

Binaries are found on `PATH`, then in `~/.local/bin`, `/home/linuxbrew/.linuxbrew/bin`, `/opt/homebrew/bin`,
`/usr/local/bin` and `/usr/bin`, so launching from a GUI or non-login shell works too.
Works on macOS and Linux. Platform details, Steam Deck and Flatpak notes: [`PORTABILITY.md`](PORTABILITY.md).

## Install & check

```sh
./install.sh             # symlinks ~/.local/bin/ytm-term (or $BIN_DIR) and runs the doctor
ytm-term --doctor        # checks python, config, mpv/Flatpak, yt-dlp, agy, socket, state dir, readline
```

`--doctor` exits non-zero if a required tool is missing and prints an install hint for each one.

## Run

```sh
ytm-term
```

If something is already playing (for example, started by the agent skill), `ytm-term` attaches to it.
`quit` leaves the music playing. `quit!` stops it.

## Commands

| Local (0 tokens) | |
|---|---|
| `play <query\|url>` | search YouTube and queue top 5 (0 tok; `play me/some/...` or `"..."` vs DJ) |
| `album <query>` | one chaptered full-album video |
| `radio [yt\|dj] [N] [query]` | build an N-track radio (default `radio_size` 18; 5–100) from current queue or seed (`yt` = 0 tok default, `dj` = AI-curated; `radio mode yt\|dj`). A leading number in 5–100 is the size, so `radio 50 cent` means 50 tracks seeded by "cent"; write `radio 18 50 cent` to seed with "50 cent" |
| `search <query>` → `1`..`5` | pick a result to play (`add N` queues it) |
| `add <query\|url\|N>` | append to the queue |
| `t` `pause` `resume` | toggle / pause / resume |
| `n` `b` | next / previous queue item (works across chapters and tracks) |
| `]` `[` `ch N` `ch list` | chapters |
| `.` `,` `>` `<` `[N]` · `seek +30\|1:30` | seek ±15s (or ±Ns, unshifted `.` / `,`) |
| `=` `-` `[N]` · `v`/`vol N` · `m`/`mute` · `speed X` · `loop file\|all\|off` | volume (unshifted `=` / `-`, repeatable e.g. `===` / `---` for ±5% per char, or `v 70`), mute, speed, loop track/chapter or queue |
| `q` (`N` / `jump N`) `rm N` `shuffle` `unshuffle` `dedupe [local\|dj]` `stop` | queue (chapters shown as items; type `N` or `jump N` to play), shuffle all, remove repeated songs (`local` = 0-tok default, `dj` = full-queue AI duplicate scan; `dedupe mode local\|dj`), stop |
| `pl` · `save <name>` · `load\|pl add\|pl rm\|pl show <name\|N>` · `pl rename <name\|N> <new>` | local saved playlists with cached chapter splits & shuffle order (0 tokens) |
| `pl import <file\|playlist URL> [name]` · `pl export <name\|N> [file\|dir]` | import M3U / URL lists / YouTube or YT Music playlists (saved, not played); export as M3U (default `./<name>.m3u`) |
| `hist [N\|clear]` | recently played tracks, newest first (type `N` to replay); long items resume where you left off |
| `help [playback\|queue\|dj\|app]` | grouped command reference (or one section) |
| `?` · `<cmd> ?` · `Tab` | show available commands or options for `<cmd>` · autocomplete commands, subcommands & saved playlists |
| `s` / Enter | status line |

| Companion (`agy -p`) | |
|---|---|
| any other text | talk to the DJ: recommendations, questions, "play something like…" |
| `?text` | force a DJ request |
| `info` / `info!` | liner-notes card for the current track (cached / refresh) |
| `session on\|off` | a card on every track/chapter change |
| `continue yt\|dj\|off` | end-of-queue shortlist & auto-play option 1 (`yt` = YouTube Mix at 0 tokens, default; `dj` = AI DJ; paused while `loop file\|all` is active) |
| `dedupe dj` | full-queue AI duplicate scan (catches messy titles, transliterations, medley/single overlaps; playing item always protected) |
| `opt [N]` | show or choose continuation option N (1 is the default) |
| `web on\|off` | allow `search_web` fact checks (agent `ytm-dj` vs `ytm-dj-noweb`) |
| `autoclean on\|off` | auto-delete temporary `agy -p` conversations after saving transcript locally (default `on`) |
| `models` · `model` | list numbered `agy` models (lightest first), then type a number or `model <N\|id>` |
| `tokens [budget N\|Nk\|off]` | show session token usage; set a session budget (warns at 80%/100%, then pauses automatic DJ calls) |
| `log [N\|all\|list\|hist\|clean\|id]` | show full `agy` session transcript (or clean leftover `agy` IDs) |

Ctrl-C cancels a DJ call in progress. Ctrl-D quits.

## How the low token cost works

| Technique | Effect |
|---|---|
| Custom agent `.agents/agents/ytm-dj*.md` with no or minimal tools | ~3.5k input tokens per call instead of ~10k with the default agent |
| The DJ answers in plain text plus `>> <command>` lines (no `--json-schema`) | 1 turn instead of 4 |
| Stateless calls with a compact `[PLAYER]` block and the last 4 exchanges | cost stays flat instead of growing like `--conversation` |
| Cards cached in `~/.cache/ytm-ctl/notes` (shared with the skill) | replays cost 0 tokens |
| At most one bundled `search_web` call, and only for facts | verified lore without tool loops |

## Config

`~/.config/ytm-term/config.json` (all keys optional):

```json
{ "model": "gemini-4-hydrogen-low", "web": true, "session": false, "auto_continue": "yt", "radio": "yt", "dedupe": "local", "auto_clean": true,
  "history_turns": 4, "debounce": 1.2, "print_timeout": "120s", "ipc_timeout": 1.0,
  "mpv": "", "ytdlp": "", "agy": "", "socket": "", "ytm_ctl": "",
  "radio_size": 18, "radio_skip_recent": 100, "resume_min": 20, "dj_recent": 10, "token_budget": 0 }
```

Listening keys:
- `radio_size`: default number of radio tracks (5–100); `radio N` overrides it once.
- `radio_skip_recent`: radio and up-next skip videos from this many recent plays (`0` = this session only).
- `resume_min`: media at least this many minutes long resumes where you left it (`0` = off).

DJ keys:
- `dj_recent`: how many recent plays (0–50) the DJ sees in chat, DJ up-next and `radio dj` prompts, so it
  avoids repeats; tracks you skipped with `n` within 30 s are marked as skipped. About 15 tokens per line;
  `0` turns it off. Session Mode cards don't include it.
- `token_budget`: per-session DJ token budget (`0` = off; `tokens budget 50k` sets it until you quit). You get a
  warning at 80% and 100%. Over budget, automatic calls (Session Mode cards, DJ up-next) are skipped and
  requests you type still run.

Tool and socket keys are empty (auto-detect) by default:
- `mpv`, `ytdlp`, `agy`: a path or command name. If the configured path does not exist, the normal search is used.
  `"mpv": "flatpak"` forces the Flatpak `io.mpv.Mpv`.
- `socket`: mpv IPC socket. Precedence: `YTM_MPV_SOCKET` env > `socket` > `$XDG_RUNTIME_DIR/ytm-mpv/sock`
  (only when using Flatpak mpv, whose `/tmp` is private) > `/tmp/ytm-mpv.sock`. The pid/log files sit next to it.
- `ytm_ctl`: optional legacy mode. When set to an existing `ytm-ctl` script, search and play go through it
  instead of the built-in helpers. A missing path prints one warning and uses the built-in helpers.

At startup, `ytm-term` prints a `⚠ config:` warning and falls back to the default for:
- invalid JSON,
- unknown keys (with a "did you mean" hint),
- values of the wrong type (for example `"web": "yes"`).

`ipc_timeout` is how many seconds to wait for an mpv reply. If mpv is slow, the command gives up and the connection stays open.

## Notes

- By default (`auto_clean: true`), `ytm-term` saves a local copy of each `agy -p` transcript (last 50 calls, in `~/.config/ytm-term/transcripts/`) and immediately deletes the temporary conversation from `agy` so your `agy` conversation list stays uncluttered. Use `log` (`log all`, `log hist`, `log <id>`) to inspect them, or `autoclean off` to keep them in `agy`.
- Chaptered albums (and long uploads with timestamped descriptions) expand into individual items in `q` while keeping `mpv` on a single gapless stream. `shuffle` mixes across tracks, chapters, and timestamped tracks (`ytm-term` handles transitions over IPC at 0% idle CPU); `unshuffle` restores natural order.
- Parsed URL titles, chapter/tracklist splits, and active queue state are persisted locally (`~/.config/ytm-term/url_cache.json` and `active_queue.json`), so restarting `ytm-term` restores your flattened and shuffled queue immediately without re-probing. Use `pl` (`save <name>`, `load <name|N>`, `pl add|rm <name|N>`) to save and reload playlists locally at 0 tokens.
- Play history is kept in `~/.config/ytm-term/plays.jsonl` (newest 2,000 entries) and resume points in
  `resume.json` (newest 100). Both stay local; `hist clear` wipes the history. Playing a long item to the end
  clears its resume point; `seek 0` restarts from the beginning after a resume.
- If another tool restarts `mpv`, `ytm-term` reattaches on your next command. There is no polling.

## Development

```sh
python3 -m unittest discover -s tests
```

The suite is offline, uses only the standard library, and runs in about 10 s (most of it is starting tiny fake `mpv`/`yt-dlp` processes). It runs against a fake mpv IPC server and a sandboxed state directory.
`ytm-term` is a small launcher for the `ytmterm/` package next to it (see the code layout in CONTRIBUTING); keep the directory together, or use `install.sh` to symlink the launcher.
Every change must update [`CHANGELOG.md`](CHANGELOG.md) and add or extend tests. See [`CONTRIBUTING.md`](CONTRIBUTING.md).
