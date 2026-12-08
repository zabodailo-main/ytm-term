# Portability & Steam Deck (SteamOS) Guide

Setup suggestions, known SteamOS pitfalls, and an agent-ready implementation checklist for running `ytm-term` on Steam Deck (immutable SteamOS / Arch Linux) and general Linux hosts.

---

## 1. Quick-Start Suggestions (Current Build on SteamOS)

1. **Clone/unpack & install (`~/.local/bin` is on default Linux `PATH`):**
   ```sh
   cd ~/Projects/ytm-term && ./install.sh    # symlink + ytm-term --doctor
   ```
2. **Install `mpv` and `yt-dlp` via Linuxbrew (avoids `steamos-readonly` & Flatpak `/tmp` isolation):**
   ```sh
   brew install mpv yt-dlp
   ```
   - Linuxbrew installs into `/home/linuxbrew/.linuxbrew/bin`, survives SteamOS OS updates, and shares `/tmp/ytm-mpv.sock` directly like macOS.
   - `ytm-term` also looks in `/home/linuxbrew/.linuxbrew/bin` (and `~/.local/bin`, `/usr/local/bin`, `/usr/bin`) itself, so GUI/non-login shells work without config.
   - Alternatively install `io.mpv.Mpv` from Discover; `ytm-term` uses it automatically when no native `mpv` exists (see §2).
3. **`ytm-ctl` is not needed.** Search and playback are built in. Set `"ytm_ctl"` only to force the legacy script.
4. **Optional `agy`, Gaming Mode, SSH & sleep prevention:**
   - **0-token operation without `agy`:** `play`, `album`, `radio` (default `yt` mode), `q`, `shuffle`, `pl save|load`, `continue yt`, `Tab`, and `?` work with no `agy` installed/logged in.
   - **Gaming Mode / remote control:** Run inside `tmux` over SSH (`ssh deck@steamdeck`) or add `konsole -e ~/.local/bin/ytm-term` as a Non-Steam App in Desktop Mode.
   - **Prevent idle suspend while listening:** On Desktop Mode when plugged in, launch with `systemd-inhibit --what=idle ytm-term` (`quit` leaves `mpv` playing in the background).
   - **Linux GNU `readline`:** Verify `emit()` async status redraws (`LAST_SUBMITTED` + `readline.get_line_buffer()`) and `tab: complete` over Konsole and SSH.

---

## 2. Flatpak Isolation on Steam Deck (`io.mpv.Mpv`)

On SteamOS, `mpv` installed from Discover runs as a Flatpak (`io.mpv.Mpv`). Two sandbox behaviors affect `ytm-term` and `ytm-ctl`:

1. **Private `/tmp` namespace:**
   Flatpak mounts a private `tmpfs` at `/tmp`. Spawning `flatpak run io.mpv.Mpv --input-ipc-server=/tmp/ytm-mpv.sock` creates the socket inside the container's `/tmp`, invisible to `ytm-term` on the host.
   - **Recommended fix (no global `flatpak override`, no `--filesystem=/tmp`):**
     Use a scoped runtime subdir under `$XDG_RUNTIME_DIR`:
     ```sh
     flatpak run --filesystem=xdg-run/ytm-mpv:create io.mpv.Mpv \
       --input-ipc-server="$XDG_RUNTIME_DIR/ytm-mpv/sock" ...
     ```
     Both Flatpak `mpv` and host `ytm-term` see `/run/user/$UID/ytm-mpv/sock`.
2. **`ytdl_hook-ytdl_path` visibility trap:**
   `ytm-ctl` currently passes `--script-opts=ytdl_hook-ytdl_path=<host_ytdlp>`. Host paths (like `~/.local/bin/yt-dlp` or `/home/linuxbrew/.linuxbrew/bin/yt-dlp`) are not accessible inside Flatpak `mpv`.
   - **Fix:** When spawning Flatpak `mpv`, omit `ytdl_hook-ytdl_path` so `io.mpv.Mpv` uses its bundled `/app/bin/yt-dlp`, while host `ytm-term` uses a standalone host `yt-dlp` binary (`~/.local/bin/yt-dlp`) for search and YouTube Mix (`list=RD<vid>`).

### Alternative: Avoiding Flatpak altogether on SteamOS
Without disabling `steamos-readonly`, native binaries can be installed via **Linuxbrew**:
```sh
brew install mpv yt-dlp
```
Linuxbrew binaries live in `/home/linuxbrew/.linuxbrew/bin`, survive SteamOS updates, and share `/tmp/ytm-mpv.sock` identically to macOS (zero Flatpak handling needed).

---

## 3. Current Portability Gaps in `ytm-term`

> **Status (Stage 2):** the gaps below are addressed in code and covered by `tests/test_portability.py`
> (steps 1–4 of §4). Remaining: on-device verification (step 5) — GNU readline redraws/Tab completion,
> Flatpak audio, and running the test suite on Linux. `--doctor` does not probe the audio sink.

- **Hard dependency on `ytm-ctl`:** `ytm-term` currently calls `~/.gemini/config/skills/ytm-music/scripts/ytm-ctl` for `play` (spawning `mpv`) and `search` (`yt-dlp`), even though IPC, event watching, oEmbed, YouTube Mix, and notes caching already live inside `ytm-term`.
- **macOS-biased defaults (`DEFAULTS` in `ytm-term`):**
  - `"ytdlp"` falls back to `"/opt/homebrew/bin/yt-dlp"`.
  - Cross-platform `_find_bin()` is needed for `mpv`, `yt-dlp`, and `agy` across `~/.local/bin`, `/home/linuxbrew/.linuxbrew/bin`, `/opt/homebrew/bin`, `/usr/local/bin`, and `/usr/bin` (plus `flatpak info io.mpv.Mpv` fallback for `mpv`).
- **Fixed `/tmp/ytm-mpv.sock`:** Socket/PID/log paths should be configurable (`socket` in `~/.config/ytm-term/config.json` / `YTM_MPV_SOCKET`) and automatically use `$XDG_RUNTIME_DIR/ytm-mpv/sock` when running Flatpak `mpv`.
- **Launcher `PATH`:** Install symlink to `~/.local/bin/ytm-term` (standard on Linux/SteamOS `PATH`) as well as `~/bin/ytm-term`.
- **GNU Readline vs macOS `libedit`:** Verify `emit()` prompt redraws (`LAST_SUBMITTED` + `readline.get_line_buffer()`) under Linux GNU Readline over Konsole and SSH.
- **Optional `agy`:** Local playback, `q`, `ch`, and 0-token YouTube Mix `continue yt` should continue working cleanly even if `agy` is not yet installed or logged in on a new device.

---

## 4. Agent Implementation Checklist (for SteamOS / Linux Enablement)

Feed this repo and checklist to `agy` on the Steam Deck to make `ytm-term` natively portable on SteamOS (both Linuxbrew and stock Discover Flatpak `io.mpv.Mpv`):

| Step | Scope | Target Files / Behavior | Done Criteria |
| :--- | :--- | :--- | :--- |
| **1. Self-contained `ytm-term`** ✅ | Inline `mpv` spawn (detached session, `--no-video`, `--idle=yes`, `--input-ipc-server=...`) and `yt-dlp` JSON search (`ytsearchN:` + chapter scoring for `album`) inside `ytm-term`; keep `ytm-ctl` optional when present and preserve `~/.cache/ytm-ctl/notes` compatibility | `ytm-term`: replace required `self.ytm_ctl()` calls in `start_play`, `add_to_queue`, `search`, `queue_option`, `_start_radio_yt` | `play`, `album`, `search`, `add`, `radio` work with no `ytm-ctl` file on disk |
| **2. Cross-platform `_find_bin()` & socket config** ✅ | Search `PATH`, `~/.local/bin`, `/home/linuxbrew/.linuxbrew/bin`, `/opt/homebrew/bin`, `/usr/local/bin`, `/usr/bin` for `mpv`, `yt-dlp`, `agy`; honor `"socket"` in `config.json` alongside `YTM_MPV_SOCKET` | `ytm-term`: `DEFAULTS`, `_ytdlp_bin()`, `SOCKET_PATH`, `ACTIVE_QUEUE_PATH` | Works cleanly on SteamOS without manual `config.json` overrides |
| **3. Flatpak `mpv` (`io.mpv.Mpv`) fallback** ✅ (untested on device) | If native `mpv` is absent and `flatpak info io.mpv.Mpv` succeeds, spawn `flatpak run --filesystem=xdg-run/ytm-mpv:create io.mpv.Mpv --input-ipc-server=$XDG_RUNTIME_DIR/ytm-mpv/sock ...` and omit `ytdl_hook-ytdl_path` | `ytm-term`: player launch & socket discovery | `ytm-term` connects and plays audio using Discover's Flatpak `mpv` |
| **4. `--doctor` & `install.sh`** ✅ (no audio-sink check) | Add `ytm-term --doctor` checking `python3`, `mpv`/Flatpak, `yt-dlp`, `agy` (optional), socket reachability, and audio sink; add `install.sh` symlinking `~/.local/bin/ytm-term` | `ytm-term`, `install.sh`, `README.md` | `./install.sh && ytm-term --doctor` succeeds cleanly |
| **5. SteamOS runtime verification** ⏳ manual | Test GNU `readline` Tab completion, `emit()` redraws, `?`/`<cmd> ?`, `pl save`/`load`, background `quit`, and `radio yt` in Konsole & over SSH (`--ao=null` fallback for headless tests) | Local verification on Deck | All local commands pass at `0` tokens on SteamOS |

*(Note: Keep `~/.config/ytm-term/url_cache.json`, `active_queue.json`, and `playlists/` formats unchanged so playlists/caches copied from macOS continue loading immediately.)*
