#!/usr/bin/env bash
# Installs the AIOS Ear LaunchAgents with your paths filled in, then loads them.
# Usage: AIOS_HOME=/path/to/aios/ear ./install-launchd.sh   (defaults to this repo's ear/ folder)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
AIOS_HOME="${AIOS_HOME:-$(cd "$HERE/.." && pwd)}"
DEST="$HOME/Library/LaunchAgents"
mkdir -p "$DEST" "$HOME/ai/autostart/logs"
for f in "$HERE"/launchd/*.plist; do
  name="$(basename "$f")"
  sed -e "s#\$AIOS_HOME#$AIOS_HOME#g" -e "s#\$HOME#$HOME#g" "$f" > "$DEST/$name"
  launchctl bootout "gui/$(id -u)" "$DEST/$name" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$DEST/$name"
  echo "loaded ${name%.plist}"
done
