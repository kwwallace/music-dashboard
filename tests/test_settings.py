import json
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

import app
from fastapi import HTTPException, Request, Response


def make_png(width=1, height=1):
    def chunk(kind, data):
        body = kind + data
        return (
            struct.pack(">I", len(data))
            + body
            + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
        )

    image_header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    image_data = zlib.compress(b"\x00\xff\x00\x00\xff" * height)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", image_header)
        + chunk(b"IDAT", image_data)
        + chunk(b"IEND", b"")
    )


class DashboardSettingsTests(unittest.TestCase):
    def setUp(self):
        self.preferences = {
            "theme_id": "midnight",
            "album_color_text": True,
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
        }

    def test_validates_preferences_and_accepts_custom_theme_ids(self):
        custom_themes = [{
            "id": "custom-0123456789abcdef0123456789abcdef",
            "name": "Custom",
            "colors": {
                key: "#123456"
                for key in app.THEME_COLOR_KEYS
            },
        }]
        self.preferences["theme_id"] = custom_themes[0]["id"]

        self.assertEqual(
            app.validate_settings_preferences(
                self.preferences,
                custom_themes,
            ),
            self.preferences,
        )

    def test_rejects_invalid_values_and_unknown_themes(self):
        invalid_preferences = [
            {**self.preferences, "theme_id": "missing"},
            {**self.preferences, "album_color_text": "true"},
            {**self.preferences, "show_airplay_badge": "false"},
            {**self.preferences, "disable_animated_artwork": "false"},
            {**self.preferences, "wallpaper_motion": "sometimes"},
            {**self.preferences, "wallpaper_use_album_colors": "yes"},
            {**self.preferences, "wallpaper_use_theme_colors": "yes"},
            {**self.preferences, "wallpaper_primary_color": "red"},
            {**self.preferences, "wallpaper_secondary_color": "#123456;"},
            {**self.preferences, "lyric_delay_seconds": -5.01},
            {**self.preferences, "lyric_delay_seconds": 5.01},
            {**self.preferences, "lyrics_auto_switch_seconds": float("nan")},
        ]

        for preferences in invalid_preferences:
            with self.subTest(preferences=preferences):
                with self.assertRaises(ValueError):
                    app.validate_settings_preferences(preferences, [])

    def test_lyric_timing_accepts_and_persists_signed_range(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(app, "SETTINGS_FILE", Path(directory) / "settings.json"):
                for delay in (-5, -1.32, 0, 5):
                    with self.subTest(delay=delay):
                        preferences = app.validate_settings_preferences(
                            {**self.preferences, "lyric_delay_seconds": delay}, []
                        )
                        settings = {
                            **preferences,
                            "custom_themes": [],
                            "custom_backgrounds": [],
                        }
                        app.save_dashboard_settings(settings)
                        self.assertEqual(
                            app.load_dashboard_settings()["lyric_delay_seconds"], delay
                        )

    def test_badge_visibility_can_be_disabled(self):
        preferences = {
            **self.preferences,
            "show_airplay_badge": False,
        }

        self.assertFalse(
            app.validate_settings_preferences(preferences, [])["show_airplay_badge"]
        )

    def test_custom_image_background_requires_a_saved_image(self):
        image_id = "bg-0123456789abcdef0123456789abcdef"
        background = {
            "id": image_id,
            "name": "Room",
            "extension": "png",
        }
        preferences = {
            **self.preferences,
            "background_style": "custom_image",
            "background_image_id": image_id,
        }

        self.assertEqual(
            app.validate_settings_preferences(
                preferences,
                [],
                [background],
            )["background_image_id"],
            image_id,
        )
        with self.assertRaisesRegex(ValueError, "does not exist"):
            app.validate_settings_preferences(
                {**preferences, "background_image_id": ""},
                [],
                [],
            )

    def test_video_background_requires_matching_saved_media(self):
        video = {
            "id": "bg-0123456789abcdef0123456789abcdef",
            "name": "Motion",
            "extension": "mp4",
        }
        preferences = {
            **self.preferences,
            "background_style": "custom_video",
            "background_image_id": video["id"],
            "wallpaper_motion": "playing",
        }
        self.assertEqual(
            app.validate_settings_preferences(preferences, [], [video]),
            preferences,
        )
        with self.assertRaisesRegex(ValueError, "does not match"):
            app.validate_settings_preferences(
                {**preferences, "background_style": "custom_image"}, [], [video]
            )

    def test_floating_dots_accepts_custom_colors(self):
        preferences = {
            **self.preferences,
            "background_style": "floating_dots",
            "wallpaper_use_album_colors": True,
            "wallpaper_use_theme_colors": False,
            "wallpaper_primary_color": "#123abc",
            "wallpaper_secondary_color": "#fedcba",
        }
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(app, "SETTINGS_FILE", Path(directory) / "settings.json"):
                settings = {
                    **app.validate_settings_preferences(preferences, []),
                    "custom_themes": [],
                    "custom_backgrounds": [],
                }
                app.save_dashboard_settings(settings)
                self.assertEqual(app.load_dashboard_settings(), settings)

    def test_new_animated_wallpaper_styles_persist(self):
        styles = (
            "flowing_waves",
            "starfield",
            "floating_bubbles",
            "clouds",
            "geometric",
        )
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(app, "SETTINGS_FILE", Path(directory) / "settings.json"):
                for style in styles:
                    with self.subTest(style=style):
                        settings = {
                            **app.validate_settings_preferences(
                                {**self.preferences, "background_style": style}, []
                            ),
                            "custom_themes": [],
                            "custom_backgrounds": [],
                        }
                        app.save_dashboard_settings(settings)
                        self.assertEqual(app.load_dashboard_settings(), settings)

    def test_video_formats_and_image_size_limit(self):
        self.assertEqual(
            app.inspect_background_media(b"\x00\x00\x00\x18ftypisom"),
            ("mp4", "video/mp4"),
        )
        self.assertEqual(
            app.inspect_background_media(b"\x1a\x45\xdf\xa3" + b"webm"),
            ("webm", "video/webm"),
        )
        with self.assertRaisesRegex(ValueError, "8 MB"):
            app.inspect_background_media(b"x" * (app.MAX_BACKGROUND_IMAGE_BYTES + 1))
        with self.assertRaises(ValueError):
            app.inspect_background_media(b"not a video")

    def test_disabling_animated_artwork_clears_the_active_video(self):
        original_settings = app.dashboard_settings
        original_track = app.animated_track_key
        original_file = app.active_animated_artwork_file
        original_artwork = app.state["animated_artwork"]
        original_version = app.state["animated_artwork_version"]
        try:
            app.dashboard_settings = {
                **original_settings,
                "disable_animated_artwork": True,
            }
            app.animated_track_key = ("Track", "Artist", "Album")
            app.active_animated_artwork_file = Path("/tmp/animated-artwork-test.mp4")
            app.state["animated_artwork"] = True
            app.state["animated_artwork_version"] = 4

            app.schedule_animated_artwork_lookup()

            self.assertIsNone(app.animated_track_key)
            self.assertIsNone(app.active_animated_artwork_file)
            self.assertFalse(app.state["animated_artwork"])
            self.assertEqual(app.state["animated_artwork_version"], 5)
        finally:
            app.dashboard_settings = original_settings
            app.animated_track_key = original_track
            app.active_animated_artwork_file = original_file
            app.state["animated_artwork"] = original_artwork
            app.state["animated_artwork_version"] = original_version

    def test_accepts_png_and_rejects_oversized_background_dimensions(self):
        self.assertEqual(
            app.inspect_background_image(make_png()),
            ("png", "image/png"),
        )

        with self.assertRaisesRegex(ValueError, "dimensions are too large"):
            app.inspect_background_image(
                make_png(width=app.MAX_BACKGROUND_IMAGE_DIMENSION + 1)
            )

    def test_rejects_non_hex_custom_theme_colors(self):
        theme = {
            "name": "Invalid",
            "colors": {
                key: "#123456"
                for key in app.THEME_COLOR_KEYS
            },
        }
        theme["colors"]["background"] = "url(javascript:alert(1))"

        with self.assertRaisesRegex(ValueError, "hexadecimal"):
            app.validate_custom_theme(theme)

    def test_requires_custom_theme_text_to_have_contrast(self):
        theme = {
            "name": "Readable",
            "colors": dict(app.BUILTIN_THEMES["midnight"]["colors"]),
        }
        self.assertEqual(
            app.validate_custom_theme(theme)["name"],
            "Readable",
        )

        theme["colors"]["muted"] = theme["colors"]["background"]
        with self.assertRaisesRegex(ValueError, "Muted color needs more contrast"):
            app.validate_custom_theme(theme)

    def test_builtin_themes_keep_text_contrast(self):
        for theme_name, theme in app.BUILTIN_THEMES.items():
            background_luminance = app.theme_color_luminance(
                theme["colors"]["background"]
            )
            for key, minimum in {
                "foreground": 4.5,
                "secondary": 4.5,
                "muted": 3,
                "accent": 3,
            }.items():
                with self.subTest(theme=theme_name, color=key):
                    self.assertGreaterEqual(
                        app.theme_color_contrast(
                            theme["colors"][key],
                            background_luminance,
                        ),
                        minimum,
                    )

    def test_persists_and_reloads_settings_atomically(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            with patch.object(app, "SETTINGS_FILE", settings_path):
                settings = {
                    **app.validate_settings_preferences(
                        self.preferences,
                        [],
                    ),
                    "custom_themes": [],
                    "custom_backgrounds": [],
                }

                app.save_dashboard_settings(settings)

                self.assertEqual(app.load_dashboard_settings(), settings)
                self.assertEqual(
                    [path.name for path in Path(directory).iterdir()],
                    ["settings.json"],
                )

    def test_older_settings_default_to_showing_the_airplay_badge(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            older_settings = {
                "theme_id": "midnight",
                "album_color_text": False,
                "lyric_delay_seconds": 1.32,
                "lyrics_auto_switch_seconds": 15,
                "custom_themes": [],
            }
            settings_path.write_text(
                json.dumps(older_settings),
                encoding="utf-8",
            )
            with patch.object(app, "SETTINGS_FILE", settings_path):
                settings = app.load_dashboard_settings()

        self.assertTrue(settings["show_airplay_badge"])
        self.assertFalse(settings["disable_animated_artwork"])
        self.assertEqual(settings["wallpaper_motion"], "always")
        self.assertFalse(settings["wallpaper_use_album_colors"])
        self.assertTrue(settings["wallpaper_use_theme_colors"])


class BackgroundUploadTests(unittest.IsolatedAsyncioTestCase):
    async def test_old_settings_client_preserves_album_color_preference(self):
        settings = {
            **app.DEFAULT_SETTINGS,
            "wallpaper_use_album_colors": True,
            "custom_themes": [],
            "custom_backgrounds": [],
        }
        preferences = {
            key: value for key, value in settings.items()
            if key not in {"wallpaper_use_album_colors", "custom_themes", "custom_backgrounds"}
        }
        body = json.dumps(preferences).encode()

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        request = Request({
            "type": "http",
            "method": "PUT",
            "path": "/api/settings",
            "query_string": b"",
            "headers": [(b"content-type", b"application/json")],
        }, receive)
        with (
            patch.object(app, "dashboard_settings", settings),
            patch.object(app, "schedule_animated_artwork_lookup"),
        ):
            result = await app.update_dashboard_settings(request, Response())
        self.assertTrue(result["wallpaper_use_album_colors"])

    async def test_video_upload_serving_and_deletion(self):
        body = b"\x00\x00\x00\x18ftypisom"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = {**app.DEFAULT_SETTINGS, "custom_themes": [], "custom_backgrounds": []}
            with (
                patch.object(app, "BACKGROUND_DIR", root / "backgrounds"),
                patch.object(app, "SETTINGS_FILE", root / "settings.json"),
                patch.object(app, "dashboard_settings", settings),
            ):
                async def receive():
                    return {"type": "http.request", "body": body, "more_body": False}

                request = Request({
                    "type": "http",
                    "method": "POST",
                    "path": "/api/settings/backgrounds",
                    "query_string": b"filename=motion.mp4",
                    "headers": [(b"content-type", b"video/mp4")],
                }, receive)
                result = await app.create_custom_background(request, Response())
                background = result["custom_backgrounds"][0]
                self.assertEqual(result["background_style"], "custom_video")
                self.assertEqual(app.load_dashboard_settings()["background_image_id"], background["id"])
                response = await app.get_custom_background(background["id"])
                self.assertEqual(response.media_type, "video/mp4")
                self.assertEqual(Path(response.path).read_bytes(), body)

                await app.delete_custom_background(background["id"], Response())
                self.assertEqual(app.dashboard_settings["background_style"], "album_glow")
                self.assertFalse(Path(response.path).exists())
                with self.assertRaises(HTTPException):
                    await app.get_custom_background(background["id"])


if __name__ == "__main__":
    unittest.main()
