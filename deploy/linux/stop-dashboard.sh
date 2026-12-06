#!/bin/sh
set -eu

show_error() {
    if command -v zenity >/dev/null 2>&1; then
        zenity --error --text="$1"
    fi
    printf '%s\n' "$1" >&2
}

if ! systemctl --user stop music-dashboard.service; then
    show_error "Could not stop Music Dashboard. Check its log with: journalctl --user -u music-dashboard.service"
    exit 1
fi

if ! systemctl stop shairport-sync.service; then
    show_error "Could not stop Shairport Sync. Check its status with: systemctl status shairport-sync.service"
    exit 1
fi
