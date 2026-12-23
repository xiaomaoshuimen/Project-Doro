"""将分享页响应与本地生成的 MP4 串起来，检查缓存不联网、拒绝受限作品及清理。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import av

from services import cover, douyin_audio, douyin_http, music_library
from tests.test_douyin_http import response, SHORT, PAGE, VIDEO, MEDIA
from tests import test_song_import


def share(item, *, code=0, page_id="123"):
    value = {"status_code": code, "item_list": [item]}
    data = {"video_layout": None, "video_(id)/page": {"videoInfoRes": value, "itemId": page_id}}
    return ("<script>window._ROUTER_DATA = " + json.dumps({"loaderData": data}) + ";</script>").encode()


def work():
    return {"aweme_id": "123", "desc": "练习《雨声》 #测试", "music": {"title": "@昵称创作的原声"},
            "video": {"duration": 1000, "play_addr": {"url_list": [MEDIA]}},
            "risk_infos": {"warn": False, "reflow_unplayable": 0}}


class DouyinAudioTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.home = self.root / "voice"
        self.home.mkdir()
        self.enterContext(patch.object(cover, "HOME", self.home))
        self.connect = self.enterContext(patch.object(douyin_http, "HTTPSConnection"))
        self.replies = self.connect.return_value.getresponse
        self.cancel = Event()
        self.sample = test_song_import.SongImportTests.video(self).read_bytes()

    def files(self):
        return sorted((self.home / "songs").iterdir())

    def test_download_once_short_direct_and_alias_no_video_stored(self):
        self.replies.side_effect = [response(redirect=PAGE + "?secret=tracking"), response(share(work())),
                                    response(self.sample, "video/mp4"), response(redirect=PAGE)]
        saved = douyin_audio.import_link((SHORT, ""), self.cancel)
        self.assertFalse(saved.duplicate)
        self.assertEqual(saved.track.title, "雨声")
        self.assertEqual(self.files(), [saved.track.path])
        self.assertEqual(saved.track.path.suffix, ".flac")
        with av.open(str(saved.track.path)) as data:
            self.assertEqual(len(data.streams.video), 0)
            self.assertEqual(next(data.decode(audio=0)).sample_rate, 44100)
        self.assertEqual(self.connect.call_count, 3)
        for link in (VIDEO, SHORT):
            cached = douyin_audio.import_link((link, "不同的文案"), self.cancel)
            self.assertTrue(cached.duplicate)
            self.assertEqual(cached.track.path, saved.track.path)
        self.assertEqual(self.connect.call_count, 3)
        alias = "https://v.douyin.com/other/"
        for _ in range(2):
            self.assertTrue(douyin_audio.import_link((alias, ""), self.cancel).duplicate)
        self.assertEqual(self.connect.call_count, 4)
        index = (self.home / music_library.DB_NAME).read_bytes()
        for token in (b"secret", b"https://", b"abc123", b"redacted"):
            self.assertNotIn(token, index)

    def test_failed_content_is_not_cached_and_deleted_audio_refetches(self):
        self.replies.side_effect = [response(share(work())), response(b"bad", "text/html")] + [
            r for _ in range(2) for r in (response(share(work())), response(self.sample, "video/mp4"))]
        with self.assertRaises(ValueError):
            douyin_audio.import_link((VIDEO, ""), self.cancel)
        self.assertEqual(self.files(), [])
        media = douyin_audio.import_link((VIDEO, "自己起的歌名"), self.cancel)
        self.assertEqual(media.track.title, "自己起的歌名")
        media.track.path.unlink()
        second = douyin_audio.import_link((VIDEO, "自己起的歌名"), self.cancel)
        self.assertFalse(second.duplicate)
        self.assertEqual(self.files(), [second.track.path])

    def test_restricted_wrong_page_or_unsupported_source_stops_before_download(self):
        for sample in (share(work() | {"status": {"is_private": True}}),
                       share(work() | {"video_control": {"allow_download": False}}),
                       share(work() | {"prevent_download": "1"}),
                       share(work() | {"risk_infos": {"reflow_unplayable": 1}}),
                       share(work() | {"need_login": True}),
                       share(work() | {"images": [{"url": MEDIA}]}),
                       share(work() | {"aweme_id": "124"}), share(work(), page_id="124"),
                       share(work(), code=5), share(None), share({"aweme_id": "123"}),
                       share(work() | {"video": work()["video"] | {"duration": 600001}}),
                       b"<html>Login</html>", b"<script>window._ROUTER_DATA={broken"):
            self.connect.reset_mock()
            self.replies.return_value = response(sample)
            with self.assertRaises(ValueError):
                douyin_audio.import_link((VIDEO, ""), self.cancel)
            self.connect.assert_called_once()
            self.assertEqual(self.files(), [])

    def test_only_canonical_input_is_accepted_and_cancelled_jobs_do_not_publish(self):
        for url in ("http://v.douyin.com/a/", "https://127.0.0.1/", SHORT + "?secret=xyz"):
            with self.assertRaises(ValueError):
                douyin_audio.import_link((url, "春天"), self.cancel)
        self.connect.assert_not_called()
        def stop(url, target, cancel):
            target.write_bytes(self.sample)
            cancel.set()
        self.replies.return_value = response(share(work()))
        with patch.object(douyin_http, "download", side_effect=stop), self.assertRaises(InterruptedError):
            douyin_audio.import_link((VIDEO, "春天"), self.cancel)
        self.assertEqual(self.files(), [])
        with self.assertRaises(InterruptedError):
            douyin_audio.import_link((SHORT, "春天"), self.cancel)
        self.connect.assert_called_once()

    def test_title_and_explicit_download_precedence(self):
        item = work()
        item["video"]["download_addr"] = {"url_list": [MEDIA + "&dl=1"]}
        self.assertEqual(douyin_audio._source(item), MEDIA + "&dl=1")
        self.assertEqual(douyin_audio._title("夜晚", item, VIDEO), "夜晚")
        self.assertEqual(douyin_audio._title("", item, VIDEO), "雨声")
        item["desc"] = "又是一天"
        self.assertTrue(douyin_audio._title("", item, VIDEO).startswith("抖音片段 "))
        item["music"]["title"] = "夏日"
        self.assertEqual(douyin_audio._title("", item, VIDEO), "夏日")
