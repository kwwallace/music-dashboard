# Music Dashboard

A Raspberry Pi AirPlay dashboard showing track metadata, album artwork, synchronized lyrics, playback progress, and incoming AirPlay audio format. A LAN-accessible `/config` page manages themes and display preferences.

**Stack:** Python 3.10+ · FastAPI · asyncio · vanilla HTML/CSS/JS frontend (no build step) · systemd service management

<!-- Add a screenshot or GIF of the dashboard here, e.g.: ![Dashboard screenshot](docs/screenshot.png) -->

## Features

- **Live playback visualization** — track title, artist, album, playback progress, and incoming AirPlay audio format, sourced from Shairport Sync's metadata FIFO.
- **Synchronized lyrics** — looked up via LRCLIB with user-adjustable highlight timing (−5 to +5 seconds).
- **Album artwork and animated wallpapers** — album-glow backgrounds tinted from artwork colors; built-in generative wallpapers (aurora, dots, waves, starfield, bubbles, clouds, geometric) that can follow the album palette; upload your own MP4/WebM loop.
- **Album metadata lookup** — genre and release year from the iTunes Search API, matched on artist and album.
- **Settings page** (`/config`) — themes (built-in and custom), wallpapers, and lyrics timing organized in tabs; selections are drafts until saved.
- **Defensive I/O** — every external response is size-capped, URL-validated, and timeout-bounded; lyrics lookups are rate-limited with retry/backoff on transient failures; the metadata reader restarts automatically if it exits.
- **Tested** — standard-library `unittest` suite covering lyrics fetching/parsing and settings validation.

## How it works

```
AirPlay audio ──► Shairport Sync ──► metadata FIFO (/tmp/shairport-sync-metadata)
                                              │
                                reader subprocess (asyncio)
                                              │
                                     FastAPI application
                                     ├── in-memory playback state
                                     ├── background tasks: lyrics (LRCLIB),
                                     │   album metadata (iTunes), artwork
                                     ├── JSON API: /api/state, /api/settings
                                     └── settings persistence (settings.json)
                                              │
                                polling vanilla-JS frontend
                             (index.html dashboard, config.html)
```

1. A subprocess reads Shairport Sync's metadata FIFO; an asyncio task parses each line and updates in-memory state (track, progress, pause detection via heartbeat timeout).
2. Track changes spawn background lookups (lyrics, album metadata, animated artwork). Generation counters discard stale responses when the track changes mid-flight.
3. The frontend polls `/api/state` on an interval; the `/config` page reads and writes settings through the API.

## Project layout

| Path | Purpose |
| --- | --- |
| `app.py` | FastAPI backend: metadata reader, external lookups, settings API, static hosting |
| `static/` | Dashboard and settings UI — vanilla HTML/CSS/JS, no build step |
| `tests/` | unittest suite (lyrics fetching/parsing, settings validation) |
| `deploy/` | systemd units, port-80 socket proxy, desktop shortcut installer |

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

### Run the tests

The application uses `fcntl` (Unix-only), so run the tests on Linux or WSL. From the repository root:

```sh
python3 -m unittest discover -s tests -v
```

### Ubuntu desktop shortcut

After setting up the project and its Python environment above, install a shortcut from the project directory:

```sh
./deploy/linux/install-desktop-shortcut.sh
```

This adds **Music Dashboard** and **Stop Music Dashboard** to the Applications menu and the Desktop. Run the installer from a terminal; it uses `sudo` to add a narrowly scoped PolicyKit rule allowing your account to start or stop only `shairport-sync.service`, and disables Shairport Sync's boot-time start. Selecting **Music Dashboard** starts Shairport Sync and the dashboard, then opens the dashboard in your browser. Selecting **Stop Music Dashboard** stops both services. Neither service is configured to start automatically at login or boot.

The dashboard service listens on port 8000 on all network interfaces; use it only on a trusted LAN.

The files in `deploy/systemd/` provide the optional port-80 socket proxy. Review and adjust the service user and paths for the target computer before installing them. The dashboard itself listens on port 8000.

## Settings and generated data

User settings and uploaded backgrounds are stored outside the repository in `~/music-dashboard/settings.json` and `~/music-dashboard/backgrounds/`. Artwork and animated-artwork caches are stored in `~/music-dashboard/artwork/`. These machine-specific and generated files are intentionally excluded from Git. Configure the new computer through `/config` after installation; copy `settings.json` separately only if you want to migrate preferences and themes.

The `/config` page groups settings into Appearance, Wallpapers, Lyrics, and Custom themes tabs. **Save changes** saves preferences across all tabs; uploads and custom-theme actions take effect immediately.

On the Lyrics tab, adjust highlight timing from -5 to +5 seconds. Negative values highlight lines earlier; positive values delay them.

When explicit pause events are unavailable, playback is marked paused after two seconds without a receiver heartbeat. Late heartbeats can briefly make playback appear paused until they resume.

On the Wallpapers tab, filter the gallery by static, animated, or uploaded wallpapers. Hover or focus an animated tile to preview its motion. Choose a built-in animation (aurora, dots, waves, starfield, bubbles, clouds, or geometric patterns), or upload an MP4 or WebM video to use as a looping, muted wallpaper (up to 50 MB). Selections are drafts until **Save changes**; uploads are stored immediately but do not change the dashboard until saved. Deleting the active upload immediately switches the dashboard to album-art glow after confirmation. Built-in animations can follow the current album's artwork colors. Otherwise, they use theme colors by default; uncheck **Use theme colors for live wallpapers** to choose two shared colors. These theme or custom colors are also the fallback when album artwork is unavailable. The settings preview shows the fallback colors. Video playback depends on the browser's supported codecs. Live wallpapers can animate continuously or only while music is playing; the browser's reduced-motion preference pauses them and gallery previews. Image uploads remain limited to 8 MB and 16 megapixels, and the combined limit is 20 backgrounds. Copy the `backgrounds/` directory as well as `settings.json` when migrating uploaded wallpapers.

## Design decisions

- **Single-module backend** — the service lives in one `app.py` for simple deployment on a Pi; a package split is planned as the backend grows.
- **Flat-file storage** — settings and uploads live outside the repository as JSON and files rather than in a database; the right trade-off for a single-user LAN appliance.
- **No authentication** — LAN-only by design; see Network access below.
- **Defensive by default** — size caps, URL-scheme validation, and timeouts on every external boundary.

## Network access

The configuration page has no PIN or authentication. Only run this dashboard on a trusted local network; do not expose it directly to the internet.
