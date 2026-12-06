#!/bin/sh
set -eu

URL="http://127.0.0.1:8000/"
PROJECT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)"

show_error() {
    if command -v zenity >/dev/null 2>&1; then
        zenity --error --text="$1"
    fi
    printf '%s\n' "$1" >&2
}

if ! systemctl start shairport-sync.service; then
    show_error "Could not start Shairport Sync. Check its status with: systemctl status shairport-sync.service"
    exit 1
fi

if ! systemctl --user start music-dashboard.service; then
    systemctl stop shairport-sync.service || show_error "Could not stop Shairport Sync after the dashboard failed to start."
    show_error "Could not start Music Dashboard. Check its log with: journalctl --user -u music-dashboard.service"
    exit 1
fi

if ! "$PROJECT_DIR/.venv/bin/python" - "$URL" <<'PY'
import sys
import time
import urllib.request

deadline = time.monotonic() + 15
while time.monotonic() < deadline:
    try:
        with urllib.request.urlopen(sys.argv[1], timeout=1) as response:
            if response.status < 400:
                sys.exit(0)
    except OSError:
        pass
    time.sleep(0.25)
sys.exit(1)
PY
then
    show_error "The services started, but the dashboard did not respond. Check its log with: journalctl --user -u music-dashboard.service"
    exit 1
fi

if ! xdg-open "$URL"; then
    show_error "The services are running, but the browser could not be opened. Visit $URL"
    exit 1
fi
