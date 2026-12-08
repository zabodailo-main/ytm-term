#!/bin/sh
# Install ytm-term for the current user (macOS / Linux / SteamOS): symlink into ~/.local/bin and run --doctor.
#   ./install.sh              link + doctor
#   ./install.sh --no-doctor  link only
#   BIN_DIR=~/bin ./install.sh
set -eu

here=$(cd "$(dirname "$0")" && pwd)
bindir=${BIN_DIR:-"$HOME/.local/bin"}

mkdir -p "$bindir"
chmod +x "$here/ytm-term"
ln -sf "$here/ytm-term" "$bindir/ytm-term"
echo "linked $bindir/ytm-term -> $here/ytm-term"

case ":$PATH:" in
  *":$bindir:"*) ;;
  *) echo "note: $bindir is not on PATH; add to your shell profile:  export PATH=\"$bindir:\$PATH\"" ;;
esac

if [ "${1:-}" = "--no-doctor" ]; then
  exit 0
fi
exec "$here/ytm-term" --doctor
