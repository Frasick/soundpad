#!/usr/bin/env bash
# Launch the GTK4 app and its tray helper together.
set -u

DIR="$(cd "$(dirname "$0")" && pwd)"

# Virtual mic must exist before Discord/OBS/games look for it.
sh "$DIR/pipewire-mic.sh" >/dev/null 2>&1 || true

python3 "$DIR/soundpad.py" &
APP=$!

# Give the app a moment to grab its D-Bus name before the tray connects.
sleep 1
python3 "$DIR/tray.py" &
TRAY=$!

cleanup() {
  kill "$TRAY" "$APP" 2>/dev/null || true
  wait "$TRAY" "$APP" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

wait "$APP"
