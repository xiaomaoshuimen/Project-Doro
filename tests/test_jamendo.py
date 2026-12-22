"""Jamendo 离线协议测试。只用示例结构和内存生成的短 MP3。"""
from dataclasses import replace
from email.message import Message
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from services import cover, jamendo as api, song_sources
from tests.test_song_audio import encode


_TEST = "offline_fixture"
_AUDIO = "https://prod-1.storage.jamendo.com/download/track/42/mp32/"
_SONG = dict(id="42", name="小花园", artist_name="测试歌手", duration=1,
             license_ccurl="http://creativecommons.org/licenses/by/3.0/",
             musicinfo={"vocalinstrumental": "vocal"}, audiodownload_allowed=True,
             audiodownload=_AUDIO, audio="https://example.invalid/preview.mp3")


def response(payload, mime="application/json"):
    stream = BytesIO(payload if isinstance(payload, bytes) else json.dumps(payload).encode())
    stream.status = 200
    stream.headers = Message()
    stream.headers["Content-Type"] = mime
    return stream


def results(*rows):
    return response(dict(headers={"status": "success", "code": 0}, results=rows))


class JamendoTests(TestCase):
    def setUp(self):
        self.enterContext(patch.object(api, "_retry_after", 0.))
        self.opener = self.enterContext(patch.object(api, "build_opener"))
        self.request = self.opener.return_value.open
        self.source = api.Jamendo(_TEST)
        self.cancel = Event()
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(cover, "HOME", self.root))

    def search(self, title="小花园"):
        return self.source.search(title, self.cancel)

    def test_config_and_unsafe_queries_fail_before_network(self):
        for invalid in (None, "", " ", "abc&xyz", 123):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                api.Jamendo(invalid).search("小花园", self.cancel)
        for name in ("", "https://example.com", "a\nb", "x" * 81):
            with self.assertRaises(ValueError):
                self.search(name)
        self.cancel.set()
        with self.assertRaises(InterruptedError):
            self.search()
        self.request.assert_not_called()

    def test_search_uses_title_and_public_page_only(self):
        self.request.return_value = results(_SONG, _SONG, dict(_SONG, id="13", name="另一首"), None)
        song, = self.search()
        url = urlsplit(self.request.call_args.args[0].full_url)
        self.assertEqual((url.netloc, url.path), ("api.jamendo.com", "/v3.0/tracks/"))
        params = parse_qs(url.query)
        self.assertEqual(params["namesearch"], ["小花园"])
        self.assertEqual(params["include"], ["musicinfo"])
        self.assertEqual(params["client_id"], [_TEST])
        self.assertEqual(song.page, "https://www.jamendo.com/track/42")
        self.assertFalse(song.discovery_only or song.url or song.track_id)
        self.assertNotIn(_TEST, repr(song) + song.credit())
        self.assertIn("https://creativecommons.org/licenses/by/3.0/", song.credit())
        self.assertIsNone(self.opener.call_args.args[0].redirect_request())

    def test_weak_match_must_be_confirmed(self):
        row = dict(_SONG, name="浪人琵琶", license_ccurl="https://creativecommons.org/publicdomain/zero/1.0/")
        self.request.return_value = results(row)
        song, = self.search("浪人琵")
        self.assertTrue(song.fuzzy)
        self.assertFalse(song.discovery_only)

    def test_unknown_voice_or_rights_never_gives_a_download(self):
        cases = [
            {"audiodownload_allowed": False}, {"audiodownload_allowed": "true"},
            {"license_ccurl": "https://creativecommons.org/licenses/by-nc-nd/3.0/"},
            {"license_ccurl": "https://creativecommons.org/licenses/by-nc/3.0/"},
            {"license_ccurl": "https://creativecommons.org.invalid/licenses/by/3.0/"},
            {"duration": 601}, {"musicinfo": None}, {"musicinfo": {"vocalinstrumental": "instrumental"}},
            {"audiodownload": ""}, {"audiodownload": _AUDIO.replace("42", "43")},
            {"audiodownload": _AUDIO.replace("https:", "http:")},
            {"audiodownload": _AUDIO.replace(".com/", ".com.invalid/")},
            {"audiodownload": _AUDIO + "?token=secret"},
        ]
        for change in cases:
            with self.subTest(change=change):
                self.request.return_value = results(_SONG | change)
                song, = self.search()
                self.assertTrue(song.discovery_only)
                with self.assertRaises(ValueError):
                    song_sources.prepare(song, self.cancel)
        self.assertEqual(self.request.call_count, len(cases))

    def test_preparation_rechecks_id_then_writes_only_temporary_mp3(self):
        raw = encode()
        self.request.side_effect = [results(_SONG), results(_SONG), response(raw, "audio/mpeg")]
        song, = self.search()
        prepared = song_sources.prepare(song, self.cancel)
        try:
            self.assertEqual(prepared.path.read_bytes(), raw)
            urls = [call.args[0].full_url for call in self.request.call_args_list]
            self.assertEqual(parse_qs(urlsplit(urls[1]).query)["id"], ["42"])
            self.assertEqual(urls[2], _AUDIO)
        finally:
            prepared.close()
        self.assertFalse(prepared.path.exists())

    def test_licence_revoked_or_track_replaced_does_not_download(self):
        song = self.source._track(_SONG)
        for change in ({"audiodownload_allowed": False}, {"name": "其他"},
                       {"artist_name": "另一人"}, {"duration": 230},
                       {"license_ccurl": "https://creativecommons.org/licenses/by/4.0/"}):
            self.request.return_value = results(_SONG | change)
            with self.assertRaises(ValueError):
                song_sources.prepare(song, self.cancel)
        self.assertEqual(self.request.call_count, 5)
        with self.assertRaises(ValueError):
            song_sources.prepare(replace(song, page="https://example.invalid"), self.cancel)
        self.assertFalse(list((self.root / "temp").iterdir()))

    def test_duration_truncation_and_bad_mp3_cleanup(self):
        data = dict(_SONG, duration=214)
        song = self.source._track(data)
        short = response(b"ID3", "audio/mpeg")
        short.headers["Content-Length"] = "300"
        huge = response(b"a", "audio/mpeg")
        huge.headers["Content-Length"] = str(api._MAX_AUDIO + 1)
        for media in (short, huge, response(b"html", "text/html"), response(b"fake", "audio/mpeg"),
                      response(encode(), "audio/mpeg")):
            self.request.side_effect = [results(data), media]
            with self.assertRaises(ValueError):
                song_sources.prepare(song, self.cancel)
            self.assertFalse(list((self.root / "temp").iterdir()))

    def test_api_failure_is_distinct_from_empty_results(self):
        self.request.return_value = results()
        self.assertEqual(self.search(), [])
        for code, reason in ((11, "停用"), (5, "无效"), (13, "权限"), (6, "限流")):
            self.request.return_value = response(dict(headers=dict(
                code=code, status="failed", error_message=_TEST), results=[]))
            with self.assertRaisesRegex(ValueError, reason) as failure:
                self.search()
            self.assertNotIn(_TEST, str(failure.exception))
        with self.assertRaisesRegex(ValueError, "限流"):
            self.search()
        self.assertEqual(self.request.call_count, 5)

    def test_redirect_or_timing_failure_never_echoes_credentials(self):
        url = "https://api.jamendo.com/?client_id=" + _TEST
        for exc in (HTTPError(url, 302, url, {}, None), TimeoutError(url),
                    HTTPError(url, 429, url, {"Retry-After": "10"}, None)):
            self.request.side_effect = exc
            with self.assertRaises(ValueError) as failure:
                self.search()
            self.assertNotIn(_TEST, str(failure.exception))

    def test_cancel_mid_download_removes_partial_data(self):
        song = self.source._track(_SONG)
        stream = response(b"ID3", "audio/mpeg")
        def interrupt(*args):
            self.cancel.set()
            return b"ID3"
        stream.read1 = interrupt
        self.request.side_effect = [results(_SONG), stream]
        with self.assertRaises(InterruptedError):
            song_sources.prepare(song, self.cancel)
        self.assertFalse(list((self.root / "temp").iterdir()))
