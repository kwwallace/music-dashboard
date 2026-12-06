#!/bin/sh
set -eu

URL="http://127.0.0.1:8000/"

if ! systemctl --user start music-dashboard.service; then
    if command -v zenity >/dev/null 2>&1; then
        zenity --error --text="Could not start Music Dashboard. Check its user service with: journalctl --user -u music-dashboard.service"
    fi
    exit 1
fi

if ! xdg-open "$URL"; then
    if command -v zenity >/dev/null 2>&1; then
        zenity --error --text="Music Dashboard is running, but the browser could not be opened. Visit $URL"
    fi
    exit 1
fi
