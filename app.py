
import os
import fcntl
import asyncio
import hashlib
import json
import math
import re
import socket
import time
import tempfile
import uuid
import urllib.error
import urllib.parse
import urllib.request
from contextlib import asynccontextmanager
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles


# Paths
BASE_DIR = Path.home() / "music-dashboard"
ARTWORK_DIR = BASE_DIR / "artwork"
ARTWORK_FILE = ARTWORK_DIR / "artwork.jpg"
ANIMATED_CACHE_DIR = ARTWORK_DIR / "animated-cache"
BACKGROUND_DIR = BASE_DIR / "backgrounds"
STATIC_DIR = BASE_DIR / "static"
SETTINGS_FILE = BASE_DIR / "settings.json"
ANIMATED_API_URL = "https://artwork.boidu.dev/"
ANIMATED_CACHE_SECONDS = 3 * 24 * 60 * 60
MAX_PLAYLIST_BYTES = 1_000_000
MAX_VIDEO_BYTES = 20 * 1024 * 1024
MAX_CACHED_VIDEOS = 20
MAX_ANIMATED_CACHE_BYTES = 400 * 1024 * 1024
LRCLIB_API_URL = "https://lrclib.net/api/get"
LYRICS_USER_AGENT = "MusicDashboard/1.0 (http://127.0.0.1:8000/)"
MAX_LYRICS_RESPONSE_BYTES = 512 * 1024
MAX_LYRICS_LINES = 1000
LYRICS_LOOKUP_DELAY = 1.2
LYRICS_REQUEST_INTERVAL = 0.3
LYRICS_TRANSIENT_RETRY_DELAY = 60.0
LYRICS_MAX_RETRIES = 1
ITUNES_SEARCH_API_URL = "https://itunes.apple.com/search"
MAX_ALBUM_METADATA_BYTES = 256 * 1024
ALBUM_METADATA_LOOKUP_DELAY = 0.8
MAX_SETTINGS_REQUEST_BYTES = 16 * 1024
MAX_CUSTOM_THEMES = 20
MAX_BACKGROUND_IMAGE_BYTES = 8 * 1024 * 1024
MAX_BACKGROUND_VIDEO_BYTES = 50 * 1024 * 1024
MAX_BACKGROUND_IMAGE_DIMENSION = 8192
MAX_BACKGROUND_IMAGE_PIXELS = 16_000_000
MAX_CUSTOM_BACKGROUNDS = 20
BACKGROUND_STYLES = {
    "solid",
    "gradient",
    "album_glow",
    "blurred_art",
    "custom_image",
    "aurora",
    "floating_dots",
    "flowing_waves",
    "starfield",
    "floating_bubbles",
    "clouds",
    "geometric",
    "custom_video",
}

THEME_COLOR_KEYS = (
    "background",
    "foreground",
    "secondary",
    "muted",
    "accent",
    "surface",
    "surface_alt",
)
BUILTIN_THEMES = {
    "midnight": {
        "name": "Midnight",
        "colors": {
            "background": "#101014",
            "foreground": "#f5f5f7",
            "secondary": "#d0d0d8",
            "muted": "#858591",
            "accent": "#ffdf79",
            "surface": "#24242c",
            "surface_alt": "#35353e",
        },
    },
    "ocean": {
        "name": "Ocean",
        "colors": {
            "background": "#0b1720",
            "foreground": "#f0f8fc",
            "secondary": "#c5dce8",
            "muted": "#8ca9b9",
            "accent": "#63d5ef",
            "surface": "#1c303c",
            "surface_alt": "#2b4654",
        },
    },
    "paper": {
        "name": "Paper",
        "colors": {
            "background": "#f3f0e9",
            "foreground": "#20232a",
            "secondary": "#3e4650",
            "muted": "#68717b",
            "accent": "#6554c0",
            "surface": "#e4e0d7",
            "surface_alt": "#d4d0c7",
        },
    },
}
DEFAULT_SETTINGS = {
    "theme_id": "midnight",
    "album_color_text": False,
    "show_airplay_badge": True,
    "disable_animated_artwork": False,
    "background_style": "album_glow",
    "background_image_id": "",
    "wallpaper_motion": "always",
    "wallpaper_use_album_colors": False,
    "wallpaper_use_theme_colors": True,
    "wallpaper_primary_color": "#ffdf79",
    "wallpaper_secondary_color": "#d0d0d8",
    "lyric_delay_seconds": 1.32,
    "lyrics_auto_switch_seconds": 15,
    "custom_themes": [],
    "custom_backgrounds": [],
}

READER = (
    Path.home()
    / "shairport-sync-metadata-reader"
    / "shairport-sync-metadata-reader"
)

FIFO = "/tmp/shairport-sync-metadata"
RTP_TIMESTAMP_MODULUS = 1 << 32
RTP_CLOCK_RATE = 44_100
FRAME_HEARTBEAT_TIMEOUT = 2.0
SHAIRPORT_CONFIG_PATH = Path("/etc/shairport-sync.conf")


def default_shairport_name(hostname=None):
    hostname = hostname or socket.gethostname()
    return hostname[:1].upper() + hostname[1:]


def parse_shairport_name(config_text, hostname=None):
    hostname = hostname or socket.gethostname()
    default_name = default_shairport_name(hostname)
    general_match = re.search(
        r"(?ms)^\s*general\s*=\s*\{(.*?)^\s*\};",
        config_text,
    )
    if general_match is None:
        return default_name

    name_match = re.search(
        r'(?m)^\s*name\s*=\s*"([^"]*)"\s*;',
        general_match.group(1),
    )
    if name_match is None or not name_match.group(1).strip():
        return default_name

    return (
        name_match.group(1)
        .strip()
        .replace("%h", hostname)
        .replace("%H", default_name)
    )


def get_shairport_name():
    try:
        config_text = SHAIRPORT_CONFIG_PATH.read_text(encoding="utf-8")
    except FileNotFoundError:
        return default_shairport_name()
    except OSError as error:
        print(f"Could not read Shairport configuration: {error}")
        return default_shairport_name()

    return parse_shairport_name(config_text)


# Playback state
state = {
    "receiver_name": get_shairport_name(),
    "title": "",
    "artist": "",
    "album": "",
    "genre": "",
    "release_year": "",
    "source_format": "",
    "duration": 0.0,
    "position": 0.0,
    "playing": False,
    "artwork": False,
    "artwork_version": 0,
    "animated_artwork": False,
    "animated_artwork_version": 0,
    "lyrics_version": 0,
}

playback_rate = 0.0
last_position_update = time.monotonic()
last_rtp_start = None
last_rtp_timestamp = None
last_frame_heartbeat_at = None
last_rtp_elapsed = None
reader_process = None
animated_track_key = None
active_animated_artwork_file = None
animated_lookup_tasks = set()
animated_url_cache = {}
lyrics_payload = {
    "version": 0,
    "status": "idle",
    "synced": False,
    "lines": [],
}
lyrics_track_key = None
lyrics_generation = 0
lyrics_lookup_tasks = set()
lyrics_request_lock = asyncio.Lock()
lyrics_last_request_at = 0.0
lyrics_retry_after_at = 0.0
album_metadata_track_key = None
album_metadata_generation = 0
album_metadata_lookup_tasks = set()
dashboard_settings = {
    **DEFAULT_SETTINGS,
    "custom_themes": [],
}


def validate_custom_theme(theme, *, stored=False):
    if not isinstance(theme, dict):
        raise ValueError("Each custom theme must be an object")

    expected_keys = {"name", "colors"}
    if stored:
        expected_keys.add("id")
    if set(theme) != expected_keys:
        raise ValueError("Custom theme has unexpected or missing fields")

    name = theme["name"]
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 32:
        raise ValueError("Theme name must contain 1 to 32 characters")

    colors = theme["colors"]
    if not isinstance(colors, dict) or set(colors) != set(THEME_COLOR_KEYS):
        raise ValueError("Custom theme must define every supported color")
    if any(
        not isinstance(color, str) or re.fullmatch(r"#[0-9a-fA-F]{6}", color) is None
        for color in colors.values()
    ):
        raise ValueError("Theme colors must be six-digit hexadecimal values")

    background_luminance = theme_color_luminance(colors["background"])
    contrast_requirements = {
        "foreground": 4.5,
        "secondary": 4.5,
        "muted": 3.0,
        "accent": 3.0,
    }
    for key, minimum_contrast in contrast_requirements.items():
        if theme_color_contrast(
            colors[key],
            background_luminance,
        ) < minimum_contrast:
            raise ValueError(
                f"{key.replace('_', ' ').capitalize()} color needs more contrast "
                "with the background"
            )

    result = {
        "name": name.strip(),
        "colors": {
            key: colors[key].lower()
            for key in THEME_COLOR_KEYS
        },
    }
    if stored:
        theme_id = theme["id"]
        if (
            not isinstance(theme_id, str)
            or re.fullmatch(r"custom-[0-9a-f]{32}", theme_id) is None
        ):
            raise ValueError("Custom theme ID is invalid")
        result["id"] = theme_id
    return result


def theme_color_luminance(color):
    channels = [
        int(color[index:index + 2], 16) / 255
        for index in (1, 3, 5)
    ]
    linear_channels = [
        channel / 12.92
        if channel <= 0.04045
        else ((channel + 0.055) / 1.055) ** 2.4
        for channel in channels
    ]
    return (
        0.2126 * linear_channels[0]
        + 0.7152 * linear_channels[1]
        + 0.0722 * linear_channels[2]
    )


def theme_color_contrast(color, background_luminance):
    foreground_luminance = theme_color_luminance(color)
    lighter = max(foreground_luminance, background_luminance)
    darker = min(foreground_luminance, background_luminance)
    return (lighter + 0.05) / (darker + 0.05)


def validate_custom_background(background):
    if not isinstance(background, dict) or set(background) != {
        "id",
        "name",
        "extension",
    }:
        raise ValueError("Custom background has unexpected or missing fields")

    background_id = background["id"]
    if (
        not isinstance(background_id, str)
        or re.fullmatch(r"bg-[0-9a-f]{32}", background_id) is None
    ):
        raise ValueError("Custom background ID is invalid")

    name = background["name"]
    if (
        not isinstance(name, str)
        or not name.strip()
        or len(name.strip()) > 80
        or re.search(r"[\x00-\x1f\x7f]", name)
    ):
        raise ValueError("Background image name must contain 1 to 80 characters")

    extension = background["extension"]
    if not isinstance(extension, str) or extension not in {"jpg", "png", "mp4", "webm"}:
        raise ValueError("Background type must be JPEG, PNG, MP4, or WebM")

    return {
        "id": background_id,
        "name": name.strip(),
        "extension": extension,
    }


def validate_image_dimensions(width, height):
    if (
        width <= 0
        or height <= 0
        or width > MAX_BACKGROUND_IMAGE_DIMENSION
        or height > MAX_BACKGROUND_IMAGE_DIMENSION
        or width * height > MAX_BACKGROUND_IMAGE_PIXELS
    ):
        raise ValueError("Background image dimensions are too large")


def inspect_background_image(data):
    if (
        data.startswith(b"\x89PNG\r\n\x1a\n")
        and len(data) >= 33
        and data[12:16] == b"IHDR"
        and int.from_bytes(data[8:12], "big") == 13
        and data[-8:-4] == b"IEND"
    ):
        width = int.from_bytes(data[16:20], "big")
        height = int.from_bytes(data[20:24], "big")
        validate_image_dimensions(width, height)
        return "png", "image/png"

    if data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"):
        offset = 2
        start_of_frame_markers = {
            0xC0, 0xC1, 0xC2, 0xC3,
            0xC5, 0xC6, 0xC7,
            0xC9, 0xCA, 0xCB,
            0xCD, 0xCE, 0xCF,
        }
        while offset < len(data):
            if data[offset] != 0xFF:
                raise ValueError("Background image is not a valid JPEG")
            while offset < len(data) and data[offset] == 0xFF:
                offset += 1
            if offset >= len(data):
                break

            marker = data[offset]
            offset += 1
            if marker == 0xD9 or marker == 0xDA:
                break
            if marker == 0x01 or 0xD0 <= marker <= 0xD8:
                continue
            if offset + 2 > len(data):
                break

            segment_length = int.from_bytes(data[offset:offset + 2], "big")
            if (
                segment_length < 2
                or offset + segment_length > len(data)
            ):
                raise ValueError("Background image is not a valid JPEG")
            if marker in start_of_frame_markers:
                if segment_length < 7:
                    raise ValueError("Background image is not a valid JPEG")
                height = int.from_bytes(data[offset + 3:offset + 5], "big")
                width = int.from_bytes(data[offset + 5:offset + 7], "big")
                validate_image_dimensions(width, height)
                return "jpg", "image/jpeg"
            offset += segment_length
        raise ValueError("Background JPEG is missing its image dimensions")

    raise ValueError("Choose a PNG or JPEG background image")


def inspect_background_media(data):
    if len(data) >= 12 and data[4:8] == b"ftyp":
        return "mp4", "video/mp4"
    if data.startswith(b"\x1a\x45\xdf\xa3") and b"webm" in data[:4096].lower():
        return "webm", "video/webm"
    if len(data) > MAX_BACKGROUND_IMAGE_BYTES:
        raise ValueError("Background images must be at most 8 MB")
    return inspect_background_image(data)


def validate_settings_preferences(
    payload,
    custom_themes,
    custom_backgrounds=(),
):
    expected_keys = {
        "theme_id",
        "album_color_text",
        "show_airplay_badge",
        "disable_animated_artwork",
        "background_style",
        "background_image_id",
        "wallpaper_motion",
        "wallpaper_use_album_colors",
        "wallpaper_use_theme_colors",
        "wallpaper_primary_color",
        "wallpaper_secondary_color",
        "lyric_delay_seconds",
        "lyrics_auto_switch_seconds",
    }
    if not isinstance(payload, dict):
        raise ValueError("Settings contain unexpected or missing fields")
    payload = {
        key: DEFAULT_SETTINGS[key]
        for key in (
            "wallpaper_motion",
            "wallpaper_use_album_colors",
            "wallpaper_use_theme_colors",
            "wallpaper_primary_color",
            "wallpaper_secondary_color",
        )
    } | payload
    if set(payload) != expected_keys:
        raise ValueError("Settings contain unexpected or missing fields")

    theme_id = payload["theme_id"]
    valid_theme_ids = set(BUILTIN_THEMES) | {
        theme["id"] for theme in custom_themes
    }
    if not isinstance(theme_id, str) or theme_id not in valid_theme_ids:
        raise ValueError("Selected theme does not exist")

    album_color_text = payload["album_color_text"]
    if not isinstance(album_color_text, bool):
        raise ValueError("Album-color text must be enabled or disabled")

    show_airplay_badge = payload["show_airplay_badge"]
    if not isinstance(show_airplay_badge, bool):
        raise ValueError("AirPlay badge visibility must be enabled or disabled")

    disable_animated_artwork = payload["disable_animated_artwork"]
    if not isinstance(disable_animated_artwork, bool):
        raise ValueError("Animated artwork must be enabled or disabled")

    background_style = payload["background_style"]
    if not isinstance(background_style, str) or background_style not in BACKGROUND_STYLES:
        raise ValueError("Selected background style is not supported")

    background_image_id = payload["background_image_id"]
    backgrounds_by_id = {background["id"]: background for background in custom_backgrounds}
    background_ids = set(backgrounds_by_id)
    if (
        not isinstance(background_image_id, str)
        or (
            background_image_id
            and background_image_id not in background_ids
        )
        or (
            background_style in {"custom_image", "custom_video"}
            and background_image_id not in background_ids
        )
    ):
        raise ValueError("Selected custom background does not exist")

    if background_style in {"custom_image", "custom_video"}:
        is_video = backgrounds_by_id[background_image_id]["extension"] in {"mp4", "webm"}
        if is_video != (background_style == "custom_video"):
            raise ValueError("Selected background does not match the background style")

    wallpaper_motion = payload["wallpaper_motion"]
    if wallpaper_motion not in ("always", "playing"):
        raise ValueError("Wallpaper motion must be always or playing")

    wallpaper_use_album_colors = payload["wallpaper_use_album_colors"]
    if not isinstance(wallpaper_use_album_colors, bool):
        raise ValueError("Wallpaper album colors must be enabled or disabled")

    wallpaper_use_theme_colors = payload["wallpaper_use_theme_colors"]
    if not isinstance(wallpaper_use_theme_colors, bool):
        raise ValueError("Wallpaper theme colors must be enabled or disabled")
    wallpaper_colors = {}
    for key in ("wallpaper_primary_color", "wallpaper_secondary_color"):
        color = payload[key]
        if not isinstance(color, str) or re.fullmatch(r"#[0-9a-fA-F]{6}", color) is None:
            raise ValueError("Wallpaper colors must be six-digit hexadecimal values")
        wallpaper_colors[key] = color

    lyric_delay_seconds = payload["lyric_delay_seconds"]
    if (
        isinstance(lyric_delay_seconds, bool)
        or not isinstance(lyric_delay_seconds, (int, float))
        or not math.isfinite(lyric_delay_seconds)
        or not -5 <= lyric_delay_seconds <= 5
    ):
        raise ValueError("Lyric delay must be between -5 and 5 seconds")

    lyrics_auto_switch_seconds = payload["lyrics_auto_switch_seconds"]
    if (
        isinstance(lyrics_auto_switch_seconds, bool)
        or not isinstance(lyrics_auto_switch_seconds, (int, float))
        or not math.isfinite(lyrics_auto_switch_seconds)
        or not 0 <= lyrics_auto_switch_seconds <= 120
    ):
        raise ValueError("Lyrics switch delay must be between 0 and 120 seconds")

    return {
        "theme_id": theme_id,
        "album_color_text": album_color_text,
        "show_airplay_badge": show_airplay_badge,
        "disable_animated_artwork": disable_animated_artwork,
        "background_style": background_style,
        "background_image_id": background_image_id,
        "wallpaper_motion": wallpaper_motion,
        "wallpaper_use_album_colors": wallpaper_use_album_colors,
        "wallpaper_use_theme_colors": wallpaper_use_theme_colors,
        **wallpaper_colors,
        "lyric_delay_seconds": float(lyric_delay_seconds),
        "lyrics_auto_switch_seconds": float(lyrics_auto_switch_seconds),
    }


def load_dashboard_settings():
    try:
        with SETTINGS_FILE.open("r", encoding="utf-8") as settings_file:
            stored_settings = json.load(settings_file)
    except FileNotFoundError:
        return {
            **DEFAULT_SETTINGS,
            "custom_themes": [],
        }

    if not isinstance(stored_settings, dict):
        raise ValueError("Dashboard settings file must contain an object")

    raw_themes = stored_settings.get("custom_themes", [])
    if not isinstance(raw_themes, list):
        raise ValueError("Custom themes must be a list")
    custom_themes = [
        validate_custom_theme(theme, stored=True)
        for theme in raw_themes
    ]
    theme_ids = [theme["id"] for theme in custom_themes]
    if len(theme_ids) != len(set(theme_ids)):
        raise ValueError("Custom theme IDs must be unique")

    raw_backgrounds = stored_settings.get("custom_backgrounds", [])
    if not isinstance(raw_backgrounds, list) or len(raw_backgrounds) > MAX_CUSTOM_BACKGROUNDS:
        raise ValueError("Custom backgrounds must be a list of at most 20 images")
    custom_backgrounds = [
        validate_custom_background(background)
        for background in raw_backgrounds
    ]
    background_ids = [background["id"] for background in custom_backgrounds]
    if len(background_ids) != len(set(background_ids)):
        raise ValueError("Custom background IDs must be unique")

    preferences = {
        key: stored_settings.get(key, DEFAULT_SETTINGS[key])
        for key in (
            "theme_id",
            "album_color_text",
            "show_airplay_badge",
            "disable_animated_artwork",
            "background_style",
            "background_image_id",
            "wallpaper_motion",
            "wallpaper_use_album_colors",
            "wallpaper_use_theme_colors",
            "wallpaper_primary_color",
            "wallpaper_secondary_color",
            "lyric_delay_seconds",
            "lyrics_auto_switch_seconds",
        )
    }
    return {
        **validate_settings_preferences(
            preferences,
            custom_themes,
            custom_backgrounds,
        ),
        "custom_themes": custom_themes,
        "custom_backgrounds": custom_backgrounds,
    }


def save_dashboard_settings(new_settings):
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".settings-",
        dir=SETTINGS_FILE.parent,
        text=True,
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as settings_file:
            json.dump(new_settings, settings_file, indent=2)
            settings_file.write("\n")
            settings_file.flush()
            os.fsync(settings_file.fileno())
        os.replace(temporary_path, SETTINGS_FILE)
    except OSError:
        temporary_path.unlink(missing_ok=True)
        raise


def public_settings():
    return {
        **dashboard_settings,
        "built_in_themes": BUILTIN_THEMES,
    }


async def parse_settings_request(request):
    body = await read_limited_request_body(
        request,
        MAX_SETTINGS_REQUEST_BYTES,
    )
    try:
        return json.loads(body)
    except json.JSONDecodeError as error:
        raise HTTPException(
            status_code=400,
            detail="Settings request must contain valid JSON",
        ) from error


async def read_limited_request_body(request, max_bytes):
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail="Request body is too large",
                )
        except ValueError as error:
            raise HTTPException(
                status_code=400,
                detail="Content-Length must be an integer",
            ) from error

    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail="Request body is too large",
            )
    return bytes(body)


def save_background_image(background_id, extension, image_data):
    BACKGROUND_DIR.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".background-",
        dir=BACKGROUND_DIR,
    )
    temporary_path = Path(temporary_name)
    destination = BACKGROUND_DIR / f"{background_id}.{extension}"
    try:
        with os.fdopen(descriptor, "wb") as image_file:
            image_file.write(image_data)
            image_file.flush()
            os.fsync(image_file.fileno())
        os.replace(temporary_path, destination)
    except OSError:
        temporary_path.unlink(missing_ok=True)
        raise
    return destination


def store_dashboard_settings(new_settings):
    global dashboard_settings

    if new_settings != dashboard_settings:
        save_dashboard_settings(new_settings)
        dashboard_settings = new_settings


class RetryableArtworkError(Exception):
    pass


def validate_artwork_url(url):
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()

    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or not (
            host == "artwork.boidu.dev"
            or host == "apple.com"
            or host.endswith(".apple.com")
            or host == "mzstatic.com"
            or host.endswith(".mzstatic.com")
        )
    ):
        raise ValueError("Artwork URL is not from an allowed HTTPS host")


class SafeArtworkRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, file_pointer, code, message, headers, new_url):
        validate_artwork_url(urljoin(request.full_url, new_url))
        return super().redirect_request(
            request,
            file_pointer,
            code,
            message,
            headers,
            new_url,
        )


ARTWORK_OPENER = urllib.request.build_opener(SafeArtworkRedirectHandler())


def validate_lyrics_url(url):
    parsed = urlsplit(url)

    if (
        parsed.scheme != "https"
        or parsed.hostname != "lrclib.net"
        or parsed.username
        or parsed.password
    ):
        raise ValueError("Lyrics URL is not from the allowed HTTPS host")


class SafeLyricsRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, file_pointer, code, message, headers, new_url):
        validate_lyrics_url(urljoin(request.full_url, new_url))
        return super().redirect_request(
            request,
            file_pointer,
            code,
            message,
            headers,
            new_url,
        )


LYRICS_OPENER = urllib.request.build_opener(SafeLyricsRedirectHandler())


def validate_album_metadata_url(url):
    parsed = urlsplit(url)

    if (
        parsed.scheme != "https"
        or parsed.hostname != "itunes.apple.com"
        or parsed.username
        or parsed.password
    ):
        raise ValueError("Album metadata URL is not from the iTunes API")


class SafeAlbumMetadataRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, file_pointer, code, message, headers, new_url):
        validate_album_metadata_url(urljoin(request.full_url, new_url))
        return super().redirect_request(
            request,
            file_pointer,
            code,
            message,
            headers,
            new_url,
        )


ALBUM_METADATA_OPENER = urllib.request.build_opener(
    SafeAlbumMetadataRedirectHandler()
)


def fetch_lrclib_lyrics(track, duration):
    title, artist, album = track
    parameters = {
        "track_name": title,
        "artist_name": artist,
    }

    if album:
        parameters["album_name"] = album

    if 1 <= duration <= 3600:
        parameters["duration"] = str(round(duration))

    request = urllib.request.Request(
        f"{LRCLIB_API_URL}?{urllib.parse.urlencode(parameters)}",
        headers={
            "Accept": "application/json",
            "User-Agent": LYRICS_USER_AGENT,
        },
    )

    try:
        with LYRICS_OPENER.open(request, timeout=8) as response:
            validate_lyrics_url(response.geturl())
            content = response.read(MAX_LYRICS_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise

    if len(content) > MAX_LYRICS_RESPONSE_BYTES:
        raise ValueError("Lyrics response exceeded the size limit")

    record = json.loads(content)
    if not isinstance(record, dict):
        raise ValueError("Lyrics response was not a record")

    return record


def normalize_album_metadata_text(value):
    if not isinstance(value, str):
        return ""

    return re.sub(r"[\W_]+", "", value.casefold())


def select_itunes_album_metadata(results, track):
    if not isinstance(results, list):
        raise ValueError("iTunes album search results were invalid")

    _, artist, album = track
    expected_artist = normalize_album_metadata_text(artist)
    expected_album = normalize_album_metadata_text(album)

    for result in results:
        if not isinstance(result, dict):
            continue

        if (
            normalize_album_metadata_text(result.get("artistName"))
            != expected_artist
            or normalize_album_metadata_text(result.get("collectionName"))
            != expected_album
        ):
            continue

        release_date = result.get("releaseDate", "")
        year_match = (
            re.match(r"^(\d{4})", release_date)
            if isinstance(release_date, str)
            else None
        )
        genre = result.get("primaryGenreName", "")

        return {
            "genre": genre.strip() if isinstance(genre, str) else "",
            "release_year": year_match.group(1) if year_match else "",
        }

    return None


def fetch_itunes_album_metadata(track):
    _, artist, album = track
    parameters = {
        "term": f"{artist} {album}",
        "entity": "album",
        "limit": "10",
    }
    request = urllib.request.Request(
        f"{ITUNES_SEARCH_API_URL}?{urllib.parse.urlencode(parameters)}",
        headers={
            "Accept": "application/json",
            "User-Agent": "MusicDashboard/1.0",
        },
    )

    try:
        with ALBUM_METADATA_OPENER.open(request, timeout=8) as response:
            validate_album_metadata_url(response.geturl())
            content = response.read(MAX_ALBUM_METADATA_BYTES + 1)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise

    if len(content) > MAX_ALBUM_METADATA_BYTES:
        raise ValueError("Album metadata response exceeded the size limit")

    payload = json.loads(content)
    if not isinstance(payload, dict):
        raise ValueError("iTunes album search response was invalid")

    return select_itunes_album_metadata(payload.get("results"), track)


def parse_synced_lyrics(lyrics):
    if not isinstance(lyrics, str):
        return []

    offset_match = re.search(
        r"\[offset:([+-]?\d+)\]",
        lyrics,
        re.IGNORECASE,
    )
    offset = int(offset_match.group(1)) / 1000 if offset_match else 0.0
    timestamp_pattern = re.compile(
        r"\[(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?\]"
    )
    lines = []

    for raw_line in lyrics.splitlines():
        timestamps = list(timestamp_pattern.finditer(raw_line))
        text = timestamp_pattern.sub("", raw_line).strip()
        if not text:
            continue

        for timestamp in timestamps:
            minutes = int(timestamp.group(1))
            seconds = int(timestamp.group(2))
            fraction = (timestamp.group(3) or "").ljust(3, "0")
            milliseconds = int(fraction or "0")
            at = minutes * 60 + seconds + milliseconds / 1000 + offset

            if seconds >= 60 or at < 0:
                continue

            lines.append({
                "time": round(at, 3),
                "text": text,
            })
            if len(lines) >= MAX_LYRICS_LINES:
                return sorted(lines, key=lambda line: line["time"])

    return sorted(lines, key=lambda line: line["time"])


def parse_plain_lyrics(lyrics):
    if not isinstance(lyrics, str):
        return []

    return [
        {"time": None, "text": line.strip()}
        for line in lyrics.splitlines()
        if line.strip()
    ][:MAX_LYRICS_LINES]


def publish_lyrics(status, lines=(), synced=False):
    version = lyrics_payload["version"] + 1
    lyrics_payload.update({
        "version": version,
        "status": status,
        "synced": synced,
        "lines": list(lines),
    })
    state["lyrics_version"] = version


def retry_after_seconds(error):
    headers = error.headers
    value = headers.get("Retry-After") if headers is not None else None
    if not value:
        return 1.0

    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value).timestamp()
        except (TypeError, ValueError, OverflowError):
            return 1.0

        return max(0.0, retry_at - time.time())


def open_artwork_url(url):
    validate_artwork_url(url)
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "music-dashboard"},
    )

    try:
        response = ARTWORK_OPENER.open(request, timeout=15)
    except urllib.error.HTTPError as error:
        if error.code in (429, 502, 503):
            raise RetryableArtworkError(
                f"Artwork server returned HTTP {error.code}"
            ) from error
        raise

    validate_artwork_url(response.geturl())
    return response


def read_artwork_url(url, max_bytes):
    with open_artwork_url(url) as response:
        content = response.read(max_bytes + 1)

    if len(content) > max_bytes:
        raise ValueError("Artwork response exceeded the size limit")

    return content


def parse_hls_attributes(line):
    attributes = re.findall(
        r'([A-Z0-9-]+)=("[^"]*"|[^,]*)',
        line,
    )

    return {
        name: value[1:-1] if value.startswith('"') else value
        for name, value in attributes
    }


def select_h264_1080_playlist(master_url, master_text):
    lines = master_text.splitlines()
    candidates = []

    for index, line in enumerate(lines):
        line = line.strip()
        if not line.startswith("#EXT-X-STREAM-INF:"):
            continue

        attributes = parse_hls_attributes(line.partition(":")[2])
        codecs = attributes.get("CODECS", "").split(",")

        if (
            attributes.get("RESOLUTION") != "1080x1080"
            or not any(codec.strip().startswith("avc1") for codec in codecs)
        ):
            continue

        playlist_uri = next(
            (
                candidate.strip()
                for candidate in lines[index + 1:]
                if candidate.strip() and not candidate.strip().startswith("#")
            ),
            None,
        )

        if playlist_uri is None:
            continue

        bandwidth = int(
            attributes.get("AVERAGE-BANDWIDTH")
            or attributes.get("BANDWIDTH")
            or 0
        )
        candidates.append(
            (bandwidth, urljoin(master_url, playlist_uri))
        )

    if not candidates:
        return None

    return min(candidates, key=lambda candidate: candidate[0])[1]


def find_animated_mp4_url(animated_url):
    master_text = read_artwork_url(
        animated_url,
        MAX_PLAYLIST_BYTES,
    ).decode("utf-8")
    media_playlist_url = select_h264_1080_playlist(
        animated_url,
        master_text,
    )

    if media_playlist_url is None:
        media_playlist_url = animated_url
        media_text = master_text
    else:
        media_text = read_artwork_url(
            media_playlist_url,
            MAX_PLAYLIST_BYTES,
        ).decode("utf-8")

    match = re.search(
        r'^#EXT-X-MAP:.*?\bURI="([^"]+)"',
        media_text,
        re.MULTILINE,
    )

    if match is None:
        raise ValueError("H.264 playlist has no fragmented MP4 initialization map")

    mp4_url = urljoin(media_playlist_url, match.group(1))
    validate_artwork_url(mp4_url)
    return mp4_url


def lookup_animated_mp4_url(track, duration):
    parameters = {
        "s": track[0],
        "a": track[1],
        "al": track[2],
    }
    if duration > 0:
        parameters["d"] = str(round(duration))

    api_url = f"{ANIMATED_API_URL}?{urllib.parse.urlencode(parameters)}"
    payload = json.loads(
        read_artwork_url(api_url, MAX_PLAYLIST_BYTES)
    )

    if not isinstance(payload, dict):
        raise ValueError("Artwork API returned an invalid response")

    if payload.get("error"):
        print(f"Animated artwork lookup: {payload['error']}")
        return None

    animated_url = payload.get("animated")
    if not animated_url:
        return None

    validate_artwork_url(animated_url)
    return find_animated_mp4_url(animated_url)


def download_animated_video(url, track):
    track_digest = animated_track_digest(track)
    temporary_path = None
    download_complete = False

    try:
        with open_artwork_url(url) as response:
            with tempfile.NamedTemporaryFile(
                prefix=f".animated-{track_digest}-",
                suffix=".tmp",
                dir=ANIMATED_CACHE_DIR,
                delete=False,
            ) as output:
                temporary_path = Path(output.name)
                total_bytes = 0

                while True:
                    chunk = response.read(64 * 1024)
                    if not chunk:
                        break

                    total_bytes += len(chunk)
                    if total_bytes > MAX_VIDEO_BYTES:
                        raise ValueError("Animated artwork video exceeded the size limit")

                    output.write(chunk)

        if total_bytes == 0:
            raise ValueError("Animated artwork video was empty")

        with temporary_path.open("rb") as video_file:
            if b"ftyp" not in video_file.read(16):
                raise ValueError("Animated artwork response is not an MP4 file")

        download_complete = True
        return temporary_path

    finally:
        if temporary_path is not None and not download_complete:
            temporary_path.unlink(missing_ok=True)


def animated_track_digest(track):
    return hashlib.sha256(
        "\0".join(track).encode("utf-8")
    ).hexdigest()


def cached_animated_video(track):
    video_path = ANIMATED_CACHE_DIR / f"{animated_track_digest(track)}.mp4"

    if not video_path.is_file():
        return None

    try:
        with video_path.open("rb") as video_file:
            if b"ftyp" not in video_file.read(16):
                video_path.unlink()
                return None

        os.utime(video_path)
    except OSError as error:
        print(f"Could not read cached animated artwork: {error}")
        return None

    return video_path


def prune_animated_cache(protected_path):
    files = sorted(
        ANIMATED_CACHE_DIR.glob("*.mp4"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    kept_files = 0
    kept_bytes = 0

    for path in files:
        size = path.stat().st_size
        if (
            path == protected_path
            or (
                kept_files < MAX_CACHED_VIDEOS
                and kept_bytes + size <= MAX_ANIMATED_CACHE_BYTES
            )
        ):
            kept_files += 1
            kept_bytes += size
        else:
            path.unlink()


async def run_artwork_request(track, function, *args):
    for attempt in range(2):
        try:
            return await asyncio.to_thread(function, *args)
        except urllib.error.HTTPError:
            raise
        except (
            RetryableArtworkError,
            urllib.error.URLError,
            TimeoutError,
        ) as error:
            if attempt == 1:
                raise

            print(f"Animated artwork request failed; retrying in 60 seconds: {error}")
            await asyncio.sleep(60)

            if track != animated_track_key:
                return None


async def load_animated_artwork(track):
    global active_animated_artwork_file

    await asyncio.sleep(1.5)
    if track != animated_track_key:
        return

    video_path = cached_animated_video(track)
    if video_path is not None:
        active_animated_artwork_file = video_path
        state["animated_artwork"] = True
        state["animated_artwork_version"] += 1
        return

    cached = animated_url_cache.get(track)
    if cached is not None and cached[0] > time.monotonic():
        mp4_url = cached[1]
    else:
        try:
            mp4_url = await run_artwork_request(
                track,
                lookup_animated_mp4_url,
                track,
                state["duration"],
            )
        except (
            RetryableArtworkError,
            urllib.error.HTTPError,
            urllib.error.URLError,
            TimeoutError,
            ValueError,
            OSError,
        ) as error:
            print(f"Animated artwork lookup failed: {error}")
            return

        if track != animated_track_key:
            return

        animated_url_cache[track] = (
            time.monotonic() + ANIMATED_CACHE_SECONDS,
            mp4_url,
        )

    if not mp4_url:
        return

    try:
        temporary_path = await run_artwork_request(
            track,
            download_animated_video,
            mp4_url,
            track,
        )
    except (
        RetryableArtworkError,
        urllib.error.HTTPError,
        urllib.error.URLError,
        TimeoutError,
        ValueError,
        OSError,
    ) as error:
        print(f"Animated artwork download failed: {error}")
        return

    if temporary_path is None:
        return

    if track != animated_track_key:
        temporary_path.unlink(missing_ok=True)
        return

    video_path = ANIMATED_CACHE_DIR / f"{animated_track_digest(track)}.mp4"

    try:
        os.replace(temporary_path, video_path)
        prune_animated_cache(video_path)
    except OSError as error:
        temporary_path.unlink(missing_ok=True)
        print(f"Could not cache animated artwork: {error}")
        return

    active_animated_artwork_file = video_path
    state["animated_artwork"] = True
    state["animated_artwork_version"] += 1


def schedule_animated_artwork_lookup():
    global animated_track_key, active_animated_artwork_file

    if dashboard_settings["disable_animated_artwork"]:
        for task in tuple(animated_lookup_tasks):
            task.cancel()

        was_active = (
            animated_track_key is not None
            or active_animated_artwork_file is not None
            or state["animated_artwork"]
        )
        animated_track_key = None
        active_animated_artwork_file = None
        state["animated_artwork"] = False
        if was_active:
            state["animated_artwork_version"] += 1
        return

    track = (
        state["title"].strip(),
        state["artist"].strip(),
        state["album"].strip(),
    )

    if not all(track):
        if animated_track_key is not None:
            animated_track_key = None
            active_animated_artwork_file = None
            state["animated_artwork"] = False
            state["animated_artwork_version"] += 1
        return

    if track == animated_track_key:
        return

    animated_track_key = track
    active_animated_artwork_file = None
    state["animated_artwork"] = False
    state["animated_artwork_version"] += 1

    task = asyncio.create_task(load_animated_artwork(track))
    animated_lookup_tasks.add(task)
    task.add_done_callback(animated_lookup_tasks.discard)


async def load_track_lyrics(track, generation):
    global lyrics_last_request_at, lyrics_retry_after_at

    await asyncio.sleep(LYRICS_LOOKUP_DELAY)
    if generation != lyrics_generation:
        return

    for attempt in range(LYRICS_MAX_RETRIES + 1):
        request_failed = False
        retry_delay = None

        async with lyrics_request_lock:
            now = time.monotonic()
            delay = max(
                LYRICS_REQUEST_INTERVAL - (now - lyrics_last_request_at),
                lyrics_retry_after_at - now,
                0.0,
            )
            if delay:
                await asyncio.sleep(delay)

            if generation != lyrics_generation:
                return

            lyrics_last_request_at = time.monotonic()
            try:
                record = await asyncio.to_thread(
                    fetch_lrclib_lyrics,
                    track,
                    state["duration"],
                )
            except urllib.error.HTTPError as error:
                request_failed = True
                if error.code in (429, 503):
                    retry_delay = retry_after_seconds(error)
                    lyrics_retry_after_at = max(
                        lyrics_retry_after_at,
                        time.monotonic() + retry_delay,
                    )
                elif error.code in (500, 502, 504):
                    retry_delay = LYRICS_TRANSIENT_RETRY_DELAY
                print(f"LRCLIB lyrics lookup failed: HTTP {error.code}")
            except (
                urllib.error.URLError,
                TimeoutError,
                ValueError,
                OSError,
            ) as error:
                request_failed = True
                retry_delay = LYRICS_TRANSIENT_RETRY_DELAY
                print(f"LRCLIB lyrics lookup failed: {error}")

        if not request_failed:
            break

        if generation != lyrics_generation:
            return

        publish_lyrics("unavailable")
        if retry_delay is None or attempt >= LYRICS_MAX_RETRIES:
            return

        await asyncio.sleep(retry_delay)
        if generation != lyrics_generation:
            return
        publish_lyrics("loading")

    if generation != lyrics_generation:
        return

    if record is None:
        publish_lyrics("not_found")
        return

    if record.get("instrumental") is True:
        publish_lyrics("instrumental")
        return

    lines = parse_synced_lyrics(record.get("syncedLyrics"))
    if lines:
        publish_lyrics("synced", lines, synced=True)
        return

    lines = parse_plain_lyrics(record.get("plainLyrics"))
    if lines:
        publish_lyrics("plain", lines)
        return

    publish_lyrics("not_found")


def schedule_lyrics_lookup():
    global lyrics_track_key, lyrics_generation

    track = (
        state["title"].strip(),
        state["artist"].strip(),
        state["album"].strip(),
    )

    if not track[0] or not track[1]:
        if lyrics_track_key is not None:
            lyrics_track_key = None
            lyrics_generation += 1
            publish_lyrics("idle")
        return

    if track == lyrics_track_key:
        return

    lyrics_track_key = track
    lyrics_generation += 1
    generation = lyrics_generation
    publish_lyrics("loading")

    task = asyncio.create_task(load_track_lyrics(track, generation))
    lyrics_lookup_tasks.add(task)
    task.add_done_callback(lyrics_lookup_tasks.discard)


async def load_itunes_album_metadata(track, generation):
    await asyncio.sleep(ALBUM_METADATA_LOOKUP_DELAY)
    if generation != album_metadata_generation:
        return

    try:
        record = await asyncio.to_thread(
            fetch_itunes_album_metadata,
            track,
        )
    except (
        urllib.error.HTTPError,
        urllib.error.URLError,
        TimeoutError,
        ValueError,
        OSError,
    ) as error:
        print(f"iTunes album metadata lookup failed: {error}")
        return

    if generation != album_metadata_generation:
        return

    if record is None:
        return

    if not state["genre"].strip():
        state["genre"] = record["genre"]
    state["release_year"] = record["release_year"]


def schedule_album_metadata_lookup():
    global album_metadata_track_key, album_metadata_generation

    track = (
        state["title"].strip(),
        state["artist"].strip(),
        state["album"].strip(),
    )

    if not all(track):
        if album_metadata_track_key is not None:
            album_metadata_track_key = None
            album_metadata_generation += 1
            state["release_year"] = ""
        return

    if track == album_metadata_track_key:
        return

    album_metadata_track_key = track
    album_metadata_generation += 1
    generation = album_metadata_generation
    state["release_year"] = ""

    task = asyncio.create_task(
        load_itunes_album_metadata(track, generation)
    )
    album_metadata_lookup_tasks.add(task)
    task.add_done_callback(album_metadata_lookup_tasks.discard)


# Playback position tracking
def update_position(elapsed=None, rate=None):
    global playback_rate, last_position_update

    now = time.monotonic()

    if playback_rate > 0:
        state["position"] += (
            now - last_position_update
        ) * playback_rate

    if elapsed is not None:
        state["position"] = max(0.0, elapsed)

    if rate is not None:
        playback_rate = max(0.0, rate)

    if state["duration"] > 0:
        state["position"] = min(
            state["position"],
            state["duration"],
        )

    state["playing"] = playback_rate > 0
    last_position_update = now


def reset_rtp_progress():
    global last_rtp_start
    global last_rtp_timestamp
    global last_frame_heartbeat_at
    global last_rtp_elapsed

    last_rtp_start = None
    last_rtp_timestamp = None
    last_frame_heartbeat_at = None
    last_rtp_elapsed = None


def mark_playing():
    global last_frame_heartbeat_at

    update_position(rate=1.0)
    if last_frame_heartbeat_at is not None:
        last_frame_heartbeat_at = last_position_update


def check_stale_playback_progress(now=None):
    if playback_rate <= 0 or last_frame_heartbeat_at is None:
        return False

    if now is None:
        now = time.monotonic()

    if now - last_frame_heartbeat_at < FRAME_HEARTBEAT_TIMEOUT:
        return False

    update_position(
        elapsed=last_rtp_elapsed,
        rate=0.0,
    )
    return True


def parse_frame_heartbeat(line):
    global last_rtp_timestamp
    global last_frame_heartbeat_at
    global last_rtp_elapsed

    match = re.fullmatch(
        r'(?:First frame/time|Playing frame/time): "(\d+)/\d+"\.',
        line,
    )
    if match is None:
        return False

    timestamp = int(match.group(1))
    if timestamp >= RTP_TIMESTAMP_MODULUS:
        return False

    now = time.monotonic()
    elapsed = None
    if last_rtp_start is not None:
        elapsed = (
            (timestamp - last_rtp_start) % RTP_TIMESTAMP_MODULUS
        ) / RTP_CLOCK_RATE
        last_rtp_timestamp = timestamp
        last_rtp_elapsed = elapsed

    last_frame_heartbeat_at = now
    update_position(elapsed=elapsed, rate=1.0)
    return True


async def monitor_playback_progress():
    while True:
        await asyncio.sleep(0.5)
        check_stale_playback_progress()


# Metadata parsing
def parse_reader_line(line):
    line = line.strip()
    metadata_changed = False

    if (
        line.startswith("The AirPlay client at ")
        and (
            line.endswith(" is about to connect to this player.")
            or line.endswith(" has disconnected from this player.")
        )
    ):
        state["source_format"] = ""

    match = re.match(r'Source Format "(.*)"\.$', line)
    if match:
        state["source_format"] = match.group(1)

    metadata_fields = {
        "Title": "title",
        "Artist": "artist",
        "Album Name": "album",
        "Genre": "genre",
    }

    for source, destination in metadata_fields.items():
        match = re.match(
            rf'{re.escape(source)}: "(.*)"\.$',
            line,
        )

        if match:
            value = match.group(1)

            if (
                destination == "title"
                and value != state["title"]
            ):
                state["position"] = 0.0
                reset_rtp_progress()

            if (
                destination in ("title", "artist", "album")
                and value != state[destination]
            ):
                state["genre"] = ""
                state["release_year"] = ""

            state[destination] = value
            if destination in ("title", "artist", "album"):
                metadata_changed = True

    if metadata_changed:
        schedule_animated_artwork_lookup()
        schedule_lyrics_lookup()
        schedule_album_metadata_lookup()

    # Track duration (milliseconds)
    match = re.match(
        r"Track length: (\d+) milliseconds\.",
        line,
    )

    if match:
        state["duration"] = int(match.group(1)) / 1000

    parse_frame_heartbeat(line)
    parse_shairport_progress(line)

    # Elapsed playback time (seconds)
    match = re.match(
        r"kMRMediaRemoteNowPlayingInfoElapsedTime: ([\d.]+)",
        line,
    )

    elapsed = float(match.group(1)) if match else None

    # Playback rate
    match = re.match(
        r"kMRMediaRemoteNowPlayingInfoPlaybackRate: ([\d.-]+)",
        line,
    )

    rate = float(match.group(1)) if match else None

    if elapsed is not None or rate is not None:
        update_position(elapsed, rate)

    # Playback events
    if line.startswith("Pause."):
        update_position(rate=0.0)

    elif (
        line.startswith("Resume.")
        or line.startswith("Play --")
    ):
        mark_playing()

    elif line.startswith("Play Session End."):
        update_position(rate=0.0)
        reset_rtp_progress()

    # Artwork
    if line.startswith("Artwork saved to"):
        if ARTWORK_FILE.exists():
            state["artwork"] = True
            state["artwork_version"] += 1


def parse_shairport_progress(line):
    global last_rtp_start
    global last_rtp_timestamp
    global last_rtp_progress_at
    global last_rtp_elapsed

    match = re.fullmatch(
        r'Progress String "(\d+)/(\d+)/(\d+)"\.',
        line,
    )
    if match is None:
        return False

    start, current, end = map(int, match.groups())
    if any(
        timestamp >= RTP_TIMESTAMP_MODULUS
        for timestamp in (start, current, end)
    ):
        return False

    duration_frames = (end - start) % RTP_TIMESTAMP_MODULUS
    if duration_frames == 0:
        return False

    elapsed_frames = (current - start) % RTP_TIMESTAMP_MODULUS
    elapsed = elapsed_frames / RTP_CLOCK_RATE
    now = time.monotonic()
    progress_advanced = (
        start != last_rtp_start
        or current != last_rtp_timestamp
    )

    state["duration"] = duration_frames / RTP_CLOCK_RATE
    if progress_advanced:
        last_rtp_start = start
        last_rtp_timestamp = current
        last_rtp_elapsed = elapsed
        update_position(elapsed=elapsed, rate=1.0)
    else:
        update_position(elapsed=elapsed)
    return True


def parse_shairport_playback(log_lines):
    playing = False
    source_format = ""

    for line in log_lines:
        if "player_play." in line or "SETRATEANCHORI Start playing" in line:
            playing = True
        elif "SETRATEANCHORI Pause playing." in line:
            playing = False
        elif (
            "player_stop." in line
            or "Playback stopped." in line
        ):
            playing = False
            source_format = ""

        match = re.search(
            r"Input format:\s*([^\s.]+)\.\s+Output format:",
            line,
        )
        if match:
            source_format = match.group(1)

    return playing, source_format


async def recover_source_format():
    await asyncio.sleep(2)

    try:
        process = await asyncio.create_subprocess_exec(
            "journalctl",
            "--unit=shairport-sync",
            "--since",
            "24 hours ago",
            "--grep",
            r"player_play\.|player_stop\.|SETRATEANCHORI (Start|Pause) playing|Playback stopped\.|Input format:",
            "--no-pager",
            "--output=cat",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(
            process.communicate(),
            timeout=5,
        )
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        print("Shairport source-format recovery timed out.")
        return
    except OSError as error:
        print(f"Could not read Shairport journal for source-format recovery: {error}")
        return

    if process.returncode != 0:
        detail = stderr.decode("utf-8", errors="replace").strip()
        print(
            "Could not read Shairport journal for source-format recovery "
            f"(exit {process.returncode}): {detail}"
        )
        return

    playing, source_format = parse_shairport_playback(
        stdout.decode("utf-8", errors="replace").splitlines()
    )
    if not state["playing"] and playing:
        update_position(rate=1.0)
    elif state["playing"] and not playing:
        update_position(rate=0.0)

    if playing and not state["source_format"] and source_format:
        state["source_format"] = source_format


# Metadata FIFO reader
async def read_metadata():
    global reader_process

    while True:
        fifo_fd = None

        try:
            # Open FIFO without blocking initialization.
            fifo_fd = os.open(
                FIFO,
                os.O_RDWR | os.O_NONBLOCK,
            )

            # Restore blocking mode for the C reader.
            flags = fcntl.fcntl(
                fifo_fd,
                fcntl.F_GETFL,
            )

            fcntl.fcntl(
                fifo_fd,
                fcntl.F_SETFL,
                flags & ~os.O_NONBLOCK,
            )

            # Launch the modified metadata reader.
            reader_process = await asyncio.create_subprocess_exec(
                str(READER),
                "--artwork-dir",
                str(ARTWORK_DIR),
                stdin=fifo_fd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )

            # The child now owns its copy.
            os.close(fifo_fd)
            fifo_fd = None

            # Process metadata output.
            while True:
                line = await reader_process.stdout.readline()

                if not line:
                    break

                parse_reader_line(
                    line.decode(
                        "utf-8",
                        errors="replace",
                    )
                )

            await reader_process.wait()

        except asyncio.CancelledError:
            raise

        except Exception as error:
            print(f"Metadata reader error: {error}")

        finally:
            if fifo_fd is not None:
                os.close(fifo_fd)

            if reader_process is not None:
                if reader_process.returncode is None:
                    reader_process.kill()
                    await reader_process.wait()

                reader_process = None

        # Retry if the reader exits unexpectedly.
        await asyncio.sleep(2)


# FastAPI lifecycle
@asynccontextmanager
async def lifespan(app: FastAPI):
    global dashboard_settings

    dashboard_settings = load_dashboard_settings()

    ARTWORK_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    ANIMATED_CACHE_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    STATIC_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    state["artwork"] = ARTWORK_FILE.exists()

    tasks = [
        asyncio.create_task(read_metadata()),
        asyncio.create_task(monitor_playback_progress()),
        asyncio.create_task(recover_source_format()),
    ]

    try:
        yield

    finally:
        for task in tasks:
            task.cancel()

        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass

        lookup_tasks = tuple(
            animated_lookup_tasks
            | lyrics_lookup_tasks
            | album_metadata_lookup_tasks
        )
        for lookup_task in lookup_tasks:
            lookup_task.cancel()

        if lookup_tasks:
            await asyncio.gather(
                *lookup_tasks,
                return_exceptions=True,
            )


# Application
app = FastAPI(lifespan=lifespan)


# Static files
app.mount(
    "/static",
    StaticFiles(directory=STATIC_DIR),
    name="static",
)


# API: Playback state
@app.get("/api/state")
async def get_state():
    state["receiver_name"] = get_shairport_name()
    update_position()
    return dict(state)


@app.get("/api/lyrics")
async def get_lyrics():
    return {
        **lyrics_payload,
        "lines": [dict(line) for line in lyrics_payload["lines"]],
    }


@app.get("/api/settings")
async def get_dashboard_settings(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return public_settings()


@app.put("/api/settings")
async def update_dashboard_settings(request: Request, response: Response):
    payload = await parse_settings_request(request)
    if isinstance(payload, dict) and "wallpaper_use_album_colors" not in payload:
        payload["wallpaper_use_album_colors"] = dashboard_settings["wallpaper_use_album_colors"]
    try:
        preferences = validate_settings_preferences(
            payload,
            dashboard_settings["custom_themes"],
            dashboard_settings["custom_backgrounds"],
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    store_dashboard_settings({
        **preferences,
        "custom_themes": dashboard_settings["custom_themes"],
        "custom_backgrounds": dashboard_settings["custom_backgrounds"],
    })
    schedule_animated_artwork_lookup()
    response.headers["Cache-Control"] = "no-store"
    return public_settings()


@app.post("/api/settings/themes")
async def create_custom_theme(request: Request, response: Response):
    payload = await parse_settings_request(request)
    try:
        theme = validate_custom_theme(payload)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    if len(dashboard_settings["custom_themes"]) >= MAX_CUSTOM_THEMES:
        raise HTTPException(
            status_code=409,
            detail=f"A maximum of {MAX_CUSTOM_THEMES} custom themes is allowed",
        )

    theme["id"] = f"custom-{uuid.uuid4().hex}"
    store_dashboard_settings({
        **dashboard_settings,
        "theme_id": theme["id"],
        "custom_themes": [
            *dashboard_settings["custom_themes"],
            theme,
        ],
    })
    response.headers["Cache-Control"] = "no-store"
    return public_settings()


@app.delete("/api/settings/themes/{theme_id}")
async def delete_custom_theme(theme_id: str, response: Response):
    custom_themes = dashboard_settings["custom_themes"]
    if not any(theme["id"] == theme_id for theme in custom_themes):
        raise HTTPException(status_code=404, detail="Custom theme not found")

    store_dashboard_settings({
        **dashboard_settings,
        "theme_id": (
            "midnight"
            if dashboard_settings["theme_id"] == theme_id
            else dashboard_settings["theme_id"]
        ),
        "custom_themes": [
            theme for theme in custom_themes
            if theme["id"] != theme_id
        ],
    })
    response.headers["Cache-Control"] = "no-store"
    return public_settings()


@app.post("/api/settings/backgrounds")
async def create_custom_background(request: Request, response: Response, select: bool = True):
    if len(dashboard_settings["custom_backgrounds"]) >= MAX_CUSTOM_BACKGROUNDS:
        raise HTTPException(
            status_code=409,
            detail=f"A maximum of {MAX_CUSTOM_BACKGROUNDS} custom backgrounds is allowed",
        )

    image_data = await read_limited_request_body(
        request,
        MAX_BACKGROUND_VIDEO_BYTES,
    )
    try:
        extension, media_type = inspect_background_media(image_data)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    supplied_media_type = request.headers.get("content-type", "").split(";", 1)[0].strip()
    if supplied_media_type and supplied_media_type not in {
        media_type,
        "application/octet-stream",
    }:
        raise HTTPException(
            status_code=415,
            detail="Uploaded background type does not match its contents",
        )

    name = request.query_params.get("filename", "")
    name = re.sub(r"[\x00-\x1f\x7f]", "", name.replace("\\", "/").rsplit("/", 1)[-1])
    name = name.strip()[:80] or f"Background.{extension}"
    background = {
        "id": f"bg-{uuid.uuid4().hex}",
        "name": name,
        "extension": extension,
    }
    background_path = save_background_image(
        background["id"],
        extension,
        image_data,
    )
    new_settings = {
        **dashboard_settings,
        "custom_backgrounds": [
            *dashboard_settings["custom_backgrounds"],
            background,
        ],
    }
    if select:
        new_settings["background_style"] = (
            "custom_video" if extension in {"mp4", "webm"} else "custom_image"
        )
        new_settings["background_image_id"] = background["id"]
    try:
        store_dashboard_settings(new_settings)
    except OSError:
        background_path.unlink(missing_ok=True)
        raise

    response.headers["Cache-Control"] = "no-store"
    result = public_settings()
    if not select:
        result["uploaded_background_id"] = background["id"]
    return result


@app.delete("/api/settings/backgrounds/{background_id}")
async def delete_custom_background(background_id: str, response: Response):
    background = next(
        (
            item
            for item in dashboard_settings["custom_backgrounds"]
            if item["id"] == background_id
        ),
        None,
    )
    if background is None:
        raise HTTPException(status_code=404, detail="Custom background not found")

    selected = dashboard_settings["background_image_id"] == background_id
    store_dashboard_settings({
        **dashboard_settings,
        "background_style": (
            "album_glow"
            if selected and dashboard_settings["background_style"] in {"custom_image", "custom_video"}
            else dashboard_settings["background_style"]
        ),
        "background_image_id": (
            ""
            if selected
            else dashboard_settings["background_image_id"]
        ),
        "custom_backgrounds": [
            item
            for item in dashboard_settings["custom_backgrounds"]
            if item["id"] != background_id
        ],
    })

    image_path = BACKGROUND_DIR / f"{background_id}.{background['extension']}"
    try:
        image_path.unlink(missing_ok=True)
    except OSError as error:
        raise HTTPException(
            status_code=500,
            detail="Background settings were removed, but the file could not be deleted",
        ) from error

    response.headers["Cache-Control"] = "no-store"
    return public_settings()


@app.get("/backgrounds/{background_id}")
async def get_custom_background(background_id: str):
    background = next(
        (
            item
            for item in dashboard_settings["custom_backgrounds"]
            if item["id"] == background_id
        ),
        None,
    )
    if background is None:
        raise HTTPException(status_code=404, detail="Custom background not found")

    image_path = BACKGROUND_DIR / f"{background_id}.{background['extension']}"
    if not image_path.is_file():
        raise HTTPException(status_code=404, detail="Custom background file not found")

    media_type = {
        "png": "image/png",
        "jpg": "image/jpeg",
        "mp4": "video/mp4",
        "webm": "video/webm",
    }[background["extension"]]
    return FileResponse(
        image_path,
        media_type=media_type,
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
        },
    )


# API: Album artwork
@app.get("/artwork")
async def get_artwork():
    if not ARTWORK_FILE.exists():
        return {"error": "No artwork available"}

    return FileResponse(
        ARTWORK_FILE,
        media_type="image/jpeg",
        headers={
            "Cache-Control": "no-cache",
        },
    )


@app.get("/animated-artwork")
async def get_animated_artwork():
    if (
        not state["animated_artwork"]
        or active_animated_artwork_file is None
        or not active_animated_artwork_file.exists()
    ):
        return Response(status_code=404)

    return FileResponse(
        active_animated_artwork_file,
        media_type="video/mp4",
        headers={
            "Cache-Control": "no-cache",
        },
    )


# Dashboard homepage
@app.get("/")
async def root():
    return FileResponse(
        STATIC_DIR / "index.html",
        media_type="text/html",
        headers={
            "Cache-Control": "no-cache",
        },
    )


@app.get("/config")
async def config_page():
    return FileResponse(
        STATIC_DIR / "config.html",
        media_type="text/html",
        headers={
            "Cache-Control": "no-cache",
        },
    )
    