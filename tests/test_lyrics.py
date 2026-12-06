import io
import json
import unittest
import urllib.error
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import app


class FakeResponse(io.BytesIO):
    def geturl(self):
        return "https://lrclib.net/api/get"


class FakeITunesResponse(io.BytesIO):
    def geturl(self):
        return "https://itunes.apple.com/search"


class AlbumMetadataTests(unittest.TestCase):
    def test_fetches_exact_album_and_parses_genre_and_release_year(self):
        body = json.dumps({
            "resultCount": 2,
            "results": [
                {
                    "artistName": "Miles Davis",
                    "collectionName": "Kind of Blue (Legacy Edition)",
                    "releaseDate": "2008-10-28T07:00:00Z",
                    "primaryGenreName": "Jazz",
                },
                {
                    "artistName": "Miles Davis",
                    "collectionName": "Kind of Blue",
                    "releaseDate": "1959-08-17T07:00:00Z",
                    "primaryGenreName": "Jazz",
                },
            ],
        }).encode()

        with patch.object(
            app.ALBUM_METADATA_OPENER,
            "open",
            return_value=FakeITunesResponse(body),
        ) as open_request:
            metadata = app.fetch_itunes_album_metadata(
                ("So What", "Miles Davis", "Kind of Blue")
            )

        request = open_request.call_args.args[0]
        query = parse_qs(urlsplit(request.full_url).query)
        self.assertEqual(query["term"], ["Miles Davis Kind of Blue"])
        self.assertEqual(query["entity"], ["album"])
        self.assertEqual(metadata, {
            "genre": "Jazz",
            "release_year": "1959",
        })

    def test_does_not_use_a_different_album_or_artist(self):
        metadata = app.select_itunes_album_metadata(
            [{
                "artistName": "Another Artist",
                "collectionName": "Kind of Blue",
                "releaseDate": "1959-08-17T07:00:00Z",
                "primaryGenreName": "Jazz",
            }],
            ("So What", "Miles Davis", "Kind of Blue"),
        )

        self.assertIsNone(metadata)


class MetadataParsingTests(unittest.TestCase):
    def test_recovers_the_format_and_play_state_from_shairport_events(self):
        logs = [
            "Connection 1: player_play.",
            "Connection 1: Input format: AAC/48000/F24/2. "
            "Output format: 48000/S24_LE/2.",
            "Connection 1: SETRATEANCHORI Pause playing.",
            "Connection 1: SETRATEANCHORI Start playing, with anchor clock 123.",
            "Connection 1: Playback stopped. Total playing time 00:01:00.",
            "Connection 2: player_play.",
            "Connection 2: Input format: ALAC/44100/S16_LE/2. "
            "Output format: 44100/S24_LE/2.",
        ]
        self.assertEqual(
            app.parse_shairport_playback(logs[:3]),
            (False, "AAC/48000/F24/2"),
        )
        self.assertEqual(
            app.parse_shairport_playback(logs[:4]),
            (True, "AAC/48000/F24/2"),
        )
        self.assertEqual(
            app.parse_shairport_playback(logs),
            (True, "ALAC/44100/S16_LE/2"),
        )
        self.assertEqual(
            app.parse_shairport_playback(
                logs + ["Connection 2: Playback stopped."]
            ),
            (False, ""),
        )

    def test_reads_and_clears_source_audio_format_per_connection(self):
        previous_format = app.state["source_format"]
        try:
            app.state["source_format"] = "AAC/48000/F24/2"
            app.parse_reader_line(
                'The AirPlay client at "iPhone" is about to connect to this player.'
            )
            self.assertEqual(app.state["source_format"], "")

            app.parse_reader_line(
                'Source Format "ALAC/44100/S16_LE/2".'
            )
            self.assertEqual(
                app.state["source_format"],
                "ALAC/44100/S16_LE/2",
            )
            app.parse_reader_line(
                'The AirPlay client at "iPhone" has disconnected from this player.'
            )
            self.assertEqual(app.state["source_format"], "")
        finally:
            app.state["source_format"] = previous_format


class LyricsParsingTests(unittest.TestCase):
    def test_parses_multiple_timestamps_and_offset(self):
        lyrics = (
            "[offset:+100]\n"
            "[00:02.30]Second\n"
            "[00:01.2]First\n"
            "[00:03.000][00:04.25]Repeat"
        )

        self.assertEqual(
            app.parse_synced_lyrics(lyrics),
            [
                {"time": 1.3, "text": "First"},
                {"time": 2.4, "text": "Second"},
                {"time": 3.1, "text": "Repeat"},
                {"time": 4.35, "text": "Repeat"},
            ],
        )

    def test_discards_lines_moved_before_start_by_offset(self):
        lyrics = (
            "[offset:-200]\n"
            "[00:00.10]Before\n"
            "[00:01.0]After"
        )

        self.assertEqual(
            app.parse_synced_lyrics(lyrics),
            [{"time": 0.8, "text": "After"}],
        )

    def test_parses_plain_lyrics_without_sync_times(self):
        self.assertEqual(
            app.parse_plain_lyrics("One\n\nTwo"),
            [
                {"time": None, "text": "One"},
                {"time": None, "text": "Two"},
            ],
        )


class LyricsRequestTests(unittest.TestCase):
    def test_requests_exact_track_with_identifying_user_agent(self):
        body = json.dumps({
            "trackName": "Track",
            "syncedLyrics": "[00:01.00]Line",
        }).encode()

        with patch.object(
            app.LYRICS_OPENER,
            "open",
            return_value=FakeResponse(body),
        ) as open_request:
            record = app.fetch_lrclib_lyrics(
                ("Track", "Artist", "Album"),
                180.0,
            )

        request = open_request.call_args.args[0]
        query = parse_qs(urlsplit(request.full_url).query)
        self.assertEqual(record["trackName"], "Track")
        self.assertEqual(query["track_name"], ["Track"])
        self.assertEqual(query["artist_name"], ["Artist"])
        self.assertEqual(query["album_name"], ["Album"])
        self.assertEqual(query["duration"], ["180"])
        self.assertEqual(
            request.get_header("User-agent"),
            app.LYRICS_USER_AGENT,
        )

    def test_missing_track_returns_no_record(self):
        error = urllib.error.HTTPError(
            "https://lrclib.net/api/get",
            404,
            "Not found",
            {},
            None,
        )
        with patch.object(app.LYRICS_OPENER, "open", side_effect=error):
            self.assertIsNone(
                app.fetch_lrclib_lyrics(("Track", "Artist", ""), 0.0)
            )


class LyricsRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_retries_transient_failure_once_for_current_track(self):
        track = ("Track", "Artist", "Album")
        generation = app.lyrics_generation + 1
        app.lyrics_generation = generation
        app.lyrics_track_key = track
        app.lyrics_request_lock = app.asyncio.Lock()
        app.lyrics_last_request_at = 0.0
        app.lyrics_retry_after_at = 0.0
        app.lyrics_payload.update({
            "version": 0,
            "status": "loading",
            "synced": False,
            "lines": [],
        })
        app.state["lyrics_version"] = 0

        with (
            patch.object(app, "LYRICS_LOOKUP_DELAY", 0.0),
            patch.object(app, "LYRICS_TRANSIENT_RETRY_DELAY", 0.0),
            patch.object(
                app,
                "fetch_lrclib_lyrics",
                side_effect=[
                    urllib.error.URLError("temporary failure"),
                    {"syncedLyrics": "[00:01.00]Recovered"},
                ],
            ) as fetch,
        ):
            await app.load_track_lyrics(track, generation)

        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(app.lyrics_payload["status"], "synced")
        self.assertEqual(
            app.lyrics_payload["lines"],
            [{"time": 1.0, "text": "Recovered"}],
        )

    async def test_stops_after_one_retry_if_service_remains_unavailable(self):
        track = ("Track", "Artist", "Album")
        generation = app.lyrics_generation + 1
        app.lyrics_generation = generation
        app.lyrics_track_key = track
        app.lyrics_request_lock = app.asyncio.Lock()
        app.lyrics_last_request_at = 0.0
        app.lyrics_retry_after_at = 0.0
        app.lyrics_payload.update({
            "version": 0,
            "status": "loading",
            "synced": False,
            "lines": [],
        })
        app.state["lyrics_version"] = 0

        with (
            patch.object(app, "LYRICS_LOOKUP_DELAY", 0.0),
            patch.object(app, "LYRICS_TRANSIENT_RETRY_DELAY", 0.0),
            patch.object(
                app,
                "fetch_lrclib_lyrics",
                side_effect=[
                    urllib.error.URLError("temporary failure"),
                    urllib.error.URLError("still unavailable"),
                    AssertionError("retry limit exceeded"),
                ],
            ) as fetch,
        ):
            await app.load_track_lyrics(track, generation)

        self.assertEqual(fetch.call_count, app.LYRICS_MAX_RETRIES + 1)
        self.assertEqual(app.lyrics_payload["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
