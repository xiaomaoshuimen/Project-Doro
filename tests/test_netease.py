"""离线验证网易云曲目和时间轴。模拟响应只包含虚构数据。"""
from collections import OrderedDict
from io import BytesIO
import json
from threading import Event
from unittest import TestCase, mock
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from services import netease
from services.song_sources import Song


def track(title="星星", *, artist="小雨", track_id=42, artist_id=1):
    return dict(id=track_id, name=title, duration=153456, album={"name": "夏夜"},
                artists=[{"id": artist_id, "name": artist}])


def response(body):
    raw = BytesIO(json.dumps(dict(code=200) | body).encode() if isinstance(body, dict) else body)
    raw.status = 200
    raw.headers = {}
    return raw


class NeteaseTests(TestCase):
    def setUp(self):
        self.source = netease.Netease()
        self.stop = Event()
        self.http = self.enterContext(mock.patch.object(netease, "build_opener")).return_value.open
        self.enterContext(mock.patch.object(netease, "_CACHE", OrderedDict()))
        self.enterContext(mock.patch.object(netease, "_next", 0.))
        self.enterContext(mock.patch.object(self.stop, "wait", side_effect=lambda delay: self.stop.is_set()))

    def test_only_query_title_exact_match_comes_before_live_and_cache_is_shared(self):
        rows = [track("星星 (Live)", track_id=10), track(), track(), track("小星星"), None,
                track(track_id="42"), track(artist=""), track(track_id=[])]
        self.http.return_value = response(dict(result={"songs": rows}))
        first, second = self.source.search("星星", self.stop, "小雨")
        self.assertEqual((first.track_id, first.album, first.duration, first.seconds), (42, "夏夜", "02:33", 153.456))
        self.assertEqual(second.track_id, 10)
        self.assertEqual(first.page, "https://music.163.com/song?id=42")
        self.assertTrue(first.discovery_only)
        self.assertFalse(first.url)
        self.assertEqual(netease.Netease().search("星星", self.stop)[0].track_id, 42)
        self.http.assert_called_once()
        request = self.http.call_args.args[0]
        parsed = urlsplit(request.full_url)
        self.assertEqual((parsed.scheme, parsed.netloc), ("https", "music.163.com"))
        self.assertEqual(parse_qs(parsed.query)["s"], ["星星"])
        self.assertFalse(request.has_header("Cookie"))
        self.assertFalse(request.has_header("Authorization"))
        with self.assertRaisesRegex(ValueError, "音频"):
            self.source.prepare(first, None, self.stop)

    def test_recording_recovered_from_second_artist_page(self):
        rows = [track(artist="小云", track_id=13, artist_id=2), track("星星（原唱：小雨）", artist="小云", artist_id=2),
                track("其他歌", track_id=21)]
        original = dict(name="星星", id=42, dt=120010, al={"name": "夏夜"}, ar=[dict(id=1, name="小雨")])
        self.http.side_effect = [response(dict(result={"songs": rows})),
                                 response(dict(more=True, songs=[track(artist="小白", artist_id=3)])),
                                 response(dict(more=True, songs=[original]))]
        songs = self.source.search("星星", self.stop)
        self.assertEqual([s.artist for s in songs], ["小雨", "小云"])
        self.assertEqual(songs[0].seconds, 120.01)
        self.assertEqual(songs[0].album, "夏夜")
        self.assertEqual(len(self.source.search("星星", self.stop, "小雨")), 1)
        self.assertEqual(self.http.call_count, 3)
        query = parse_qs(urlsplit(self.http.call_args.args[0].full_url).query)
        self.assertEqual((query["order"], query["id"], query["offset"]), (["time"], ["1"], ["120"]))

    def test_explicit_artist_search_never_replaces_a_missing_recording_with_another_singer(self):
        self.http.side_effect = [response(dict(result={"songs": [track()]})),
                                 response(dict(result={"artists": [{"name": "小白", "id": 9}]})),
                                 response(dict(songs=[track()]))]
        self.assertEqual(self.source.search("星星", self.stop, "小白"), [])
        self.assertEqual(self.http.call_count, 3)

    def test_artist_lookup_failure_keeps_already_matched_tracks(self):
        rows = [track(), track("星星（原唱：小云）"), track("月光", artist="小云", artist_id=9)]
        self.http.side_effect = [response(dict(result={"songs": rows})), TimeoutError()]
        song, = self.source.search("星星", self.stop)
        self.assertEqual(song.artist, "小雨")

    def test_by_id_and_lyric_use_only_selected_track_id(self):
        lrc = "[00:01.23]第一行\n[00:04.56]第二行"
        self.http.side_effect = [response(dict(songs=[track(track_id=12), track()])),
                                 response(dict(lrc={"lyric": lrc}))]
        selected = self.source.by_id(42, self.stop)
        self.assertEqual(selected.track_id, 42)
        self.assertEqual(self.source.lyric(selected, self.stop), lrc)
        lyric_request = urlsplit(self.http.call_args.args[0].full_url)
        self.assertEqual(lyric_request.path, "/api/song/lyric")
        self.assertEqual(parse_qs(lyric_request.query), dict(id=["42"], lv=["-1"], tv=["-1"], kv=["-1"]))
        for invalid in ("42", True, 0, -1, 2**64, "../album/3"):
            with self.assertRaises(ValueError):
                self.source.by_id(invalid, self.stop)
        with self.assertRaises(ValueError):
            self.source.lyric(Song(object(), "其他音源", track_id=42), self.stop)
        self.assertEqual(self.http.call_count, 2)

    def test_invalid_lyrics(self):
        cases = [None, "未提供时间", "[00:01]纯音乐，请欣赏", "[00:01]\ud800", "[00:01]a" + "b"*524288]
        for i, text in enumerate(cases, start=1):
            self.http.return_value = response(dict(lrc={"lyric": text}))
            with self.assertRaisesRegex(ValueError, "歌词"):
                self.source.lyric(Song(self.source, "星星", track_id=i), self.stop)

    def test_bad_queries_no_network_and_invalid_responses(self):
        for text in ("", "D:\\music", "a\nb", "https://example.com", "sk-secret", "12345678901"):
            with self.assertRaises(ValueError):
                self.source.search(text, self.stop)
        self.http.assert_not_called()
        for content in [b"<html>", b"x"*(netease._MAX_BYTES+1), {"result": {"songs": False}}]:
            self.http.return_value = response(content)
            with self.assertRaises(ValueError):
                self.source.search("星星", self.stop)
        self.http.return_value = response(dict(songs=[track(track_id=17)]))
        with self.assertRaisesRegex(ValueError, "曲目"):
            self.source.by_id(42, self.stop)

    def test_cancel_before_and_during_read(self):
        self.stop.set()
        with self.assertRaises(InterruptedError):
            self.source.by_id(42, self.stop)
        self.http.assert_not_called()
        self.stop.clear()
        r = response(dict(songs=[track()]))
        r.read1 = mock.Mock(side_effect=lambda n: self.stop.set() or b"data")
        self.http.return_value = r
        with self.assertRaises(InterruptedError):
            self.source.by_id(42, self.stop)
        self.assertFalse(netease._CACHE)

    def test_temporary_limit_and_no_redirects(self):
        self.assertIsNone(netease._NoRedirect().redirect_request(None))
        self.http.side_effect = HTTPError("https://music.163.com/", 429, "", {"Retry-After": "60"}, None)
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, "限制"):
                self.source.by_id(42, self.stop)
        self.http.assert_called_once()
