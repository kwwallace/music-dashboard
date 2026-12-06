# Music Dashboard

A Raspberry Pi AirPlay dashboard showing track metadata, album artwork, synchronized lyrics, playback progress, and incoming AirPlay audio format. A LAN-accessible `/config` page manages themes and display preferences.

## Requirements

- Python 3.10 or newer
- Shairport Sync configured to provide metadata through `/tmp/shairport-sync-metadata`
- The `shairport-sync-metadata-reader` executable at `~/shairport-sync-metadata-reader/shairport-sync-metadata-reader`
- Network access for optional lyrics, album metadata, and animated-artwork lookups

## Run locally

Clone this repository into `~/music-dashboard` because the application stores its settings and artwork under that directory:

```sh
git clone https://github.com/kwwallace/music-dashboard.git ~/music-dashboard
cd ~/music-dashboard
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
uvicorn app:app --host 0.0.0.0 --port 8000
```

Open `http://localhost:8000/` for the dashboard and `http://localhost:8000/config` for settings. Run the service as the same user that owns the Shairport metadata reader and FIFO access.

The files in `deploy/systemd/` provide the optional port-80 socket proxy. Review and adjust the service user and paths for the target computer before installing them. The dashboard itself listens on port 8000.

## Settings and generated data

User settings and uploaded backgrounds are stored outside the repository in `~/music-dashboard/settings.json` and `~/music-dashboard/backgrounds/`. Artwork and animated-artwork caches are stored in `~/music-dashboard/artwork/`. These machine-specific and generated files are intentionally excluded from Git. Configure the new computer through `/config` after installation; copy `settings.json` separately only if you want to migrate preferences and themes.

## Network access

The configuration page has no PIN or authentication. Only run this dashboard on a trusted local network; do not expose it directly to the internet.
