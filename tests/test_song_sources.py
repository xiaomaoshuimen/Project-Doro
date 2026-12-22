"""点歌和来源核验。所有 HTTP 响应均在内存中生成，只使用临时曲库。"""
import json
import tempfile
import unittest
from dataclasses import replace
from email.message import Message
from io import BytesIO
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from services import ccmixter, cover, song_sources as sources


PAGE = "https://ccmixter.org/files/alice/42"
MP3 = "https://ccmixter.org/content/alice/song.mp3"
LICENSE = "https://creativecommons.org/licenses/by/3.0/"
HTML = f'<a rel="license" href="{LICENSE}">CC BY</a><audio src="{MP3}"></audio>'
DATA = b"ID3-test"
FILE = dict(download_url=MP3, file_rawsize=len(DATA), file_format_info={"ps": "2:34"})
TRACK = dict(upload_id=42, upload_name="So Hot!!!!", user_real_name="Alice",
             upload_extra={"featuring": "Bob"}, file_page_url=PAGE, files=[FILE],
             upload_tags=",remix,male_vocals,drums,", license_url=LICENSE.replace("https:", "http:"))


def response(body, mime="text/plain"):
    if isinstance(body, list):
        body = json.dumps(body)
    stream = BytesIO(body.encode() if isinstance(body, str) else body)
    stream.status = 200
    stream.headers = Message()
    stream.headers["Content-Type"] = mime
    return stream


class SongSourceTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(cover, "HOME", self.home))
        self.http = self.enterContext(patch.object(ccmixter, "build_opener")).return_value.open
        self.http.side_effect = AssertionError("不应联网")
        self.cancel = Event()
        for provider in ("openverse.Openverse", "openverse.WikimediaCommons", "song_catalog.MusicBrainz", "netease.Netease"):
            self.enterContext(patch(f"services.{provider}.search", return_value=[]))

    def test_local_exact_preferred_then_all_artists_without_network(self):
        library = self.home / "songs"
        library.mkdir()
        tracks = [library / name for name in ("A - 星光.mp3", "B - 星光.wav", "星光.flac")]
        for track in tracks:
            track.touch()
        song, = sources.search(" 星光 ", self.cancel)
        self.assertEqual(song.path, tracks[-1])
        prepared = sources.prepare(song, self.cancel)
        prepared.close()
        self.assertTrue(song.path.is_file())
        song.path.unlink()
        self.assertEqual([s.path for s in sources.search("星光", self.cancel)], tracks[:2])
        with self.assertRaises(ValueError):
            sources.prepare(song, self.cancel)
        self.http.assert_not_called()

    def test_custom_source_and_cleanup(self):
        source = Mock()
        source.search.return_value = [sources.Song(source, "星光")]
        source.prepare.side_effect = lambda song, folder, cancel: folder / "song.mp3"
        with patch.object(sources, "sources", return_value=(sources.LocalLibrary(), source)):
            song, = sources.search(" 星光 ", self.cancel)
            source.search.assert_called_once_with("星光", self.cancel)
            prepared = sources.prepare(song, self.cancel)
        self.assertTrue(prepared.path.parent.is_dir())
        prepared.close()
        self.assertFalse(prepared.path.parent.exists())

    def test_only_song_titles_reach_sources(self):
        for bad in ("", "a" * 81, "D:\\song.mp3", "../song", "https://example.org", "abc.flac",
                    "a@b.com", "12345678901", "sk-private", "a\nb"):
            with self.subTest(title=bad), self.assertRaises(ValueError):
                sources.search(bad, self.cancel)
        self.cancel.set()
        with self.assertRaises(InterruptedError):
            sources.search("星光", self.cancel)
        self.http.assert_not_called()

    def test_search_filters_summary_then_checks_details_and_credits(self):
        summary = {"upload_id": 42, "upload_name": "So Hot!!!!"}
        self.http.side_effect = [
            response([summary, summary, {"upload_id": 8, "upload_name": "Another Song"}]),
            response([TRACK, TRACK | dict(upload_id=8, file_page_url=PAGE[:-2] + "8")]),
        ]
        song, = sources.search("so hot", self.cancel)
        first, second = [urlsplit(call.args[0].full_url) for call in self.http.call_args_list]
        self.assertEqual(first.netloc, "ccmixter.org")
        self.assertEqual(parse_qs(first.query)["search"], ["so hot"])
        self.assertEqual(parse_qs(second.query)["ids"], ["42"])
        self.assertEqual((song.url, song.duration, song.size), (MP3, "2:34", len(DATA)))
        for value in ("Alice", "Bob", PAGE, LICENSE):
            self.assertIn(value, song.credit())

    def test_id_lookup_and_empty_or_invalid_results(self):
        self.http.side_effect = [response([TRACK]), response([]), response("<html>"), response("{}")]
        self.enterContext(patch.object(ccmixter.CCMixter, "retry_variant", False))
        song, = sources.search("ccMixter #42", self.cancel)
        self.assertEqual(song.page, PAGE)
        self.assertEqual(self.http.call_count, 1)
        self.assertEqual(sources.search("无匹配", self.cancel), [])
        for _ in range(2):
            with self.assertRaises(ValueError):
                sources.search("无效响应", self.cancel)

    def test_reject_unverified_tracks(self):
        invalid = [
            dict(license_url=LICENSE.replace("/by/", "/by-nd/")),
            dict(license_url=LICENSE.replace(".org/", ".org.example/")),
            dict(upload_tags=""), dict(upload_tags="instrumental,vocals"),
            dict(file_page_url=PAGE + "0"), dict(file_page_url=PAGE.replace("alice", "bob")),
        ]
        for bad in (dict(download_url=MP3.replace(".org/", ".org.example/")),
                    dict(download_url=MP3 + "?next=x"), dict(download_url=MP3.replace("alice", "..")),
                    dict(file_rawsize=0), dict(file_rawsize=32 * 1024 * 1024 + 1),
                    dict(file_format_info={"ps": "10:01"})):
            invalid.append(dict(files=[FILE | bad]))
        for changes in invalid:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.http.side_effect = [response([TRACK | changes])]
                sources.search("ccMixter 42", self.cancel)

    def test_page_must_confirm_license_and_audio_before_download(self):
        song = ccmixter.CCMixter()._track(TRACK)
        for page in (HTML.replace("by/", "by-nd/"), HTML.replace("song.mp3", "other.mp3"),
                     HTML.replace(MP3, MP3 + ".bak"), HTML.replace(MP3, "https://example.org/" + MP3),
                     HTML.replace('rel="license"', 'rel="external"')):
            with self.subTest(page=page), self.assertRaises(ValueError):
                self.http.side_effect = [response(page)]
                sources.prepare(song, self.cancel)
        self.assertEqual(list((self.home / "temp").iterdir()), [])

    def test_recheck_artist_directory_before_fetching_page(self):
        song = ccmixter.CCMixter()._track(TRACK)
        with self.assertRaises(ValueError):
            sources.prepare(replace(song, url=MP3.replace("alice", "bob")), self.cancel)
        self.http.assert_not_called()

    @patch.object(ccmixter, "check_download")
    def test_download_checked_then_removed_on_close(self, check):
        song = ccmixter.CCMixter()._track(TRACK)
        self.http.side_effect = [response(HTML), response(DATA, "audio/mpeg")]
        prepared = sources.prepare(song, self.cancel)
        check.assert_called_once_with(prepared.path)
        self.assertEqual(prepared.path.read_bytes(), DATA)
        urls = [call.args[0].full_url for call in self.http.call_args_list]
        self.assertEqual(urls, [PAGE, MP3])
        prepared.close()
        prepared.close()
        self.assertFalse(prepared.path.parent.exists())

    def test_failed_download_removes_partial_files(self):
        song = ccmixter.CCMixter()._track(TRACK)
        for data, mime in ((DATA[:-1], "audio/mpeg"), (DATA + b"x", "audio/mpeg"),
                           (DATA, "text/html"), (b"not mp3!", "audio/mpeg")):
            with self.subTest(data=data, mime=mime), self.assertRaises(ValueError):
                self.http.side_effect = [response(HTML), response(data, mime)]
                sources.prepare(song, self.cancel)
            self.assertEqual(list((self.home / "temp").iterdir()), [])

    def test_forbidden_does_not_retry_or_keep_file(self):
        song = ccmixter.CCMixter()._track(TRACK)
        self.http.side_effect = [response(HTML.replace('"', "'")),
                                 HTTPError(MP3, 403, "Forbidden", {}, BytesIO())]
        with self.assertRaisesRegex(ValueError, "403"):
            sources.prepare(song, self.cancel)
        self.assertEqual(self.http.call_count, 2)
        self.assertEqual(list((self.home / "temp").iterdir()), [])

    def test_cancel_during_download_cleans_partial_file(self):
        song = ccmixter.CCMixter()._track(TRACK)
        audio = response(DATA, "audio/mpeg")

        def cancel_after_read(size):
            self.cancel.set()
            return audio.read(3)

        audio.read1 = cancel_after_read
        self.http.side_effect = [response(HTML), audio]
        with self.assertRaises(InterruptedError):
            sources.prepare(song, self.cancel)
        self.assertEqual(list((self.home / "temp").iterdir()), [])
