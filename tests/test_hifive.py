"""模拟 HIFIVE 测试检索，不使用真实凭据或访问在线曲库。"""
from collections import OrderedDict
from io import BytesIO
import json
from threading import Event
from unittest import TestCase, mock
from urllib.error import HTTPError
from urllib.parse import parse_qs

from services import hifive as hf


def response(data):
    raw = BytesIO(data if isinstance(data, bytes) else json.dumps(data).encode())
    raw.headers = {}
    raw.status = 200
    return raw


def records(*rows):
    return response(dict(code=10200, data=dict(record=rows)))


def track(name):
    return dict(musicName=name, artist=[dict(name="小海"), dict(name="小星")],
                albumName="晚风", duration=224, musicId="123", url="https://invalid.test/song.mp3")


class HiFiveTests(TestCase):
    def setUp(self):
        self.stop = Event()
        self.source = hf.HiFive("a" * 32, "d" * 18)
        self.http = self.enterContext(mock.patch.object(hf, "build_opener")).return_value.open
        self.enterContext(mock.patch.multiple(hf, _CACHE=OrderedDict(), _day=0, _count=0, _next=0.))
        self.enterContext(mock.patch.object(self.stop, "wait", side_effect=lambda delay: self.stop.is_set()))

    def test_public_search_only_signed_request(self):
        with mock.patch.object(hf, "_CLIENT", "c" * 32), mock.patch.object(hf, "time", return_value=1700000000), \
                mock.patch.object(hf, "uuid4", return_value=mock.Mock(hex="b" * 32)):
            self.http.return_value = records(track("良辰 与光"))
            song, = self.source.search("良辰 与光", self.stop)
        self.assertEqual((song.title, song.artist, song.album, song.duration, song.seconds),
                         ("良辰 与光", "小海 & 小星", "晚风", "03:44", 224))
        self.assertTrue(song.discovery_only)
        self.assertFalse(song.url or song.track_id or song.path)
        self.assertNotIn("invalid.test", song.page)
        self.assertNotIn("d" * 18, repr(song))
        request = self.http.call_args.args[0]
        self.assertEqual((request.get_method(), request.full_url), ("POST", "https://gateway-open.haifanwu.com/"))
        headers = {k.lower(): v for k, v in request.header_items()}
        self.assertEqual(headers["x-hf-action"], "SearchMusic")
        self.assertEqual(headers["x-hf-version"], "V4.1.2")
        self.assertEqual(headers["authorization"], "HF3-HMAC-SHA1 Signature=40E5BCE4559E550A70FEABD74B2E84C4")
        self.assertNotIn("cookie", headers)
        self.assertEqual(parse_qs(request.data.decode()),
            dict(Keyword=["良辰 与光"], Page=["1"], PageSize=["30"], SearchFiled=["musicName"], SearchSmart=["0"]))
        with self.assertRaisesRegex(ValueError, "资料"):
            song.source.prepare(song, None, self.stop)
        self.http.assert_called_once()

    def test_empty_artist_fuzzy_version_and_no_cross_title_contamination(self):
        self.http.side_effect = [records(track("夏天的风") | dict(artist=[], duration=None),
                                         track("晴天"), None, dict(musicName="\x00")), records()]
        song, = self.source.search("夏天的枫", self.stop)
        self.assertTrue(song.fuzzy)
        self.assertEqual((song.artist, song.duration), ("", ""))
        self.assertEqual(self.source.search("无关", self.stop), [])

    def test_shared_cache_including_empty_results_and_expiry(self):
        self.http.side_effect = [records(), records(track("小雨"))]
        other = hf.HiFive("a" * 32, "d" * 18)
        with mock.patch.object(hf, "monotonic", return_value=1):
            self.assertFalse(self.source.search("小雨", self.stop))
            self.assertFalse(other.search("小雨", self.stop))
        self.http.assert_called_once()
        with mock.patch.object(hf, "monotonic", return_value=302):
            song, = other.search("小雨", self.stop)
        self.assertEqual(song.title, "小雨")
        self.assertEqual(self.http.call_count, 2)

    def test_per_process_daily_limit(self):
        with mock.patch.object(hf, "time", return_value=172800):
            hf._day, hf._count = 2, 100
            with self.assertRaisesRegex(ValueError, "限流"):
                self.source.search("星星", self.stop)
            self.http.assert_not_called()
        with mock.patch.object(hf, "time", return_value=259200):
            self.http.return_value = records()
            self.assertEqual(self.source.search("星星", self.stop), [])
            self.assertEqual(hf._count, 1)

    def test_invalid_queries_and_cancellation(self):
        for query in ("", "x" * 81, "a\nb", "sk-private", "https://invalid.test/"):
            with self.assertRaises(ValueError):
                self.source.search(query, self.stop)
        self.stop.set()
        with self.assertRaises(InterruptedError):
            self.source.search("小雨", self.stop)
        self.http.assert_not_called()
        self.stop.clear()
        self.http.side_effect = lambda *a, **kw: self.stop.set() or records()
        with self.assertRaises(InterruptedError):
            self.source.search("小雨", self.stop)
        self.assertFalse(hf._CACHE)

    def test_no_error_echo_redirect_or_retry(self):
        self.assertIsNone(hf._NoRedirect().redirect_request(None, None, 301, "", {}, "https://invalid.test/"))
        for value in (b"invalid", b"X" * (hf._LIMIT + 1), dict(code=10200, data=dict(record=True)),
                      dict(code=500, msg="private"), dict(code="private")):
            self.http.return_value = response(value)
            with self.assertRaises(ValueError) as exc:
                self.source.search("小雨", self.stop)
            self.assertNotIn("private", str(exc.exception))
        self.http.reset_mock()
        self.http.side_effect = HTTPError("https://invalid.test", 429, "private", {}, BytesIO())
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, "限流"):
                self.source.search("小雨", self.stop)
        self.http.assert_called_once()
