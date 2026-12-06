#!/bin/sh
set -eu

PROJECT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)"
EXPECTED_DIR="$HOME/music-dashboard"

if [ "$PROJECT_DIR" != "$EXPECTED_DIR" ]; then
    printf 'Install the project at %s before creating the desktop shortcut.\n' "$EXPECTED_DIR" >&2
    exit 1
fi

if [ ! -x "$PROJECT_DIR/.venv/bin/uvicorn" ]; then
    printf 'Set up the Python environment first; see the Run locally section in README.md.\n' >&2
    exit 1
fi

chmod +x "$PROJECT_DIR/deploy/linux/launch-dashboard.sh"

USER_SERVICE_DIR="$HOME/.config/systemd/user"
APPLICATIONS_DIR="$HOME/.local/share/applications"
mkdir -p "$USER_SERVICE_DIR" "$APPLICATIONS_DIR"
install -m 644 "$PROJECT_DIR/deploy/linux/music-dashboard.service" \
    "$USER_SERVICE_DIR/music-dashboard.service"
systemctl --user daemon-reload

DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || printf '%s/Desktop' "$HOME")"
mkdir -p "$DESKTOP_DIR"

python3 - "$PROJECT_DIR/deploy/linux/launch-dashboard.sh" \
    "$APPLICATIONS_DIR/music-dashboard.desktop" \
    "$DESKTOP_DIR/music-dashboard.desktop" <<'PY'
import sys
from pathlib import Path


def desktop_quote(value):
    escaped = value.replace("\\", "\\\\")
    for character in ('"', "`", "$"):
        escaped = escaped.replace(character, "\\" + character)
    return f'"{escaped}"'


launcher, *destinations = sys.argv[1:]
entry = f"""[Desktop Entry]
Version=1.0
Type=Application
Name=Music Dashboard
Comment=Start the dashboard and open it in a browser
Exec={desktop_quote(launcher)}
Icon=audio-x-generic
Terminal=false
Categories=AudioVideo;Audio;
"""

for destination in destinations:
    path = Path(destination)
    path.write_text(entry, encoding="utf-8")
    path.chmod(0o755)
PY

printf 'Installed Music Dashboard in the Applications menu and on the desktop.\n'
printf 'If Ubuntu asks, choose “Allow Launching” for the desktop shortcut.\n'
