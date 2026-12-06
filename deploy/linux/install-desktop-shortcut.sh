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

if ! command -v sudo >/dev/null 2>&1; then
    printf 'Install sudo before configuring Shairport Sync controls.\n' >&2
    exit 1
fi

USERNAME="$(id -un)"
case "$USERNAME" in
    ''|*[!A-Za-z0-9._-]*)
        printf 'Cannot safely configure the Shairport Sync permission for user %s.\n' "$USERNAME" >&2
        exit 1
        ;;
esac

RULE_TMP="$(mktemp)"
trap 'rm -f -- "$RULE_TMP"' EXIT
trap 'exit 1' HUP INT TERM
sed "s/@USERNAME@/$USERNAME/g" \
    "$PROJECT_DIR/deploy/linux/shairport-sync.rules.in" > "$RULE_TMP"

sudo /usr/bin/install -m 644 "$RULE_TMP" \
    /etc/polkit-1/rules.d/60-music-dashboard-shairport.rules
sudo /usr/bin/systemctl disable --now shairport-sync.service

chmod +x "$PROJECT_DIR/deploy/linux/launch-dashboard.sh" \
    "$PROJECT_DIR/deploy/linux/stop-dashboard.sh"

USER_SERVICE_DIR="$HOME/.config/systemd/user"
APPLICATIONS_DIR="$HOME/.local/share/applications"
mkdir -p "$USER_SERVICE_DIR" "$APPLICATIONS_DIR"
install -m 644 "$PROJECT_DIR/deploy/linux/music-dashboard.service" \
    "$USER_SERVICE_DIR/music-dashboard.service"
systemctl --user daemon-reload
systemctl --user stop music-dashboard.service

DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || printf '%s/Desktop' "$HOME")"
mkdir -p "$DESKTOP_DIR"

python3 - "$PROJECT_DIR/deploy/linux/launch-dashboard.sh" \
    "$PROJECT_DIR/deploy/linux/stop-dashboard.sh" \
    "$APPLICATIONS_DIR" "$DESKTOP_DIR" <<'PY'
import sys
from pathlib import Path


def desktop_quote(value):
    escaped = value.replace("\\", "\\\\")
    for character in ('"', "`", "$"):
        escaped = escaped.replace(character, "\\" + character)
    return f'"{escaped}"'


launcher, stopper, *directories = sys.argv[1:]
entries = {
    "music-dashboard.desktop": f"""[Desktop Entry]
Version=1.0
Type=Application
Name=Music Dashboard
Comment=Start Shairport Sync and the dashboard
Exec={desktop_quote(launcher)}
Icon=audio-x-generic
Terminal=false
Categories=AudioVideo;Audio;
""",
    "stop-music-dashboard.desktop": f"""[Desktop Entry]
Version=1.0
Type=Application
Name=Stop Music Dashboard
Comment=Stop the dashboard and Shairport Sync
Exec={desktop_quote(stopper)}
Icon=media-playback-stop
Terminal=false
Categories=AudioVideo;Audio;
""",
}

for directory in directories:
    for filename, entry in entries.items():
        path = Path(directory) / filename
        path.write_text(entry, encoding="utf-8")
        path.chmod(0o755)
PY

printf 'Installed start and stop shortcuts in the Applications menu and on the desktop.\n'
printf 'Shairport Sync is disabled at boot; the start shortcut launches both services.\n'
printf 'If Ubuntu asks, choose “Allow Launching” for each desktop shortcut.\n'
