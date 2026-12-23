"""离屏验证同名曲目的选择和计费边界。只用临时曲库、合成音频与模拟云端。"""
import unittest
from unittest.mock import patch

from services import song_origin, song_sources, storage
from services.song_clips import Clip
from tests import test_cover_ui, test_song_recommend


class SongVersionsUI(unittest.TestCase):
    setUpClass = classmethod(test_cover_ui.CoverUITests.setUpClass.__func__)
    dispose = test_cover_ui.CoverUITests.dispose
    wait = test_cover_ui.CoverUITests.wait
    chat = test_cover_ui.CoverUITests.chat
    lines = test_cover_ui.CoverUITests.lines
    fake_cloud = test_cover_ui.CoverUITests.fake_cloud
    track_file = test_song_recommend.RecommendTests.track

    def setUp(self):
        self.enterContext(patch("socket.getaddrinfo", side_effect=AssertionError("测试禁止联网")))
        test_cover_ui.CoverUITests.setUp(self)
        self.enterContext(patch.object(storage, "DATA_DIR", self.root))
        self.enterContext(patch.object(song_sources, "sources", return_value=(song_sources.LocalLibrary(),)))
        self.enterContext(patch.object(self.pet.worker, "request_feedback", return_value=False))
        self.cloud = self.fake_cloud()
        self.folder = self.root / "songs"
        # 一份只写歌名，另一份带歌手。过去前者会遮住后者。
        self.short = self.track_file("云水谣", seconds=28).rename(self.folder / "云水谣.wav")
        self.full = self.track_file("云水谣", seconds=241)
        self.enterContext(patch.object(song_origin, "describe", side_effect=self.describe))
        self.pet.worker.song_anchor = (1, 3, 0)
        self.pet.show_panel()
        self.dialog = self.pet.cover_controls()
        self.controller = self.panel.dialogue.song_chat

    def describe(self, song, cancel):
        return ("抖音", 28.) if song.path == self.short else ("本地", 241.)

    def offer(self, text="唱《云水谣》"):
        self.chat(text)
        self.wait(lambda: not self.dialog.busy)
        self.cloud.assert_not_called()
        self.command.assert_not_called()
        self.assertEqual(self.dialog.query.text(), "云水谣")
        return self.lines()[-1]

    def assert_no_job(self):
        self.wait(lambda: not self.dialog.busy)
        self.cloud.assert_not_called()
        self.command.assert_not_called()
        self.player.play.assert_not_called()

    def test_both_versions_visible_and_yes_does_not_choose(self):
        prompt = self.offer()
        self.assertEqual(self.controller.listed, 2)
        self.assertIn("抖音", prompt)
        self.assertIn("本地", prompt)
        self.assertIn("计费", prompt)
        self.chat("好")
        self.assert_no_job()
        self.assertIn("版", self.lines()[-1])

    def test_previous_without_history_must_not_guess(self):
        prompt = self.offer()
        self.chat("之前那个")
        self.assert_no_job()
        self.assertRegex(self.lines()[-1], "之前|上次|哪一?版|没|不确定")
        self.assertNotIn(self.lines()[-1], (prompt, "之前那个"))

    def test_full_version_uses_long_recording(self):
        self.offer()
        self.chat("完整版")
        self.wait(lambda: not self.dialog.busy)
        self.cloud.assert_called_once()
        self.assertEqual(self.cloud.call_args.args[0], self.full)
        self.assertIsNone(self.dialog.song.clip)

    def test_platform_and_chorus_are_both_applied(self):
        self.offer()
        # 检查交给选段器的原曲，避免真实查词和解码。
        with patch.object(self.dialog, "_sing") as sing:
            self.chat("抖音那版的副歌")
            sing.assert_called_once()
        self.assertEqual(self.dialog.song.path, self.short)
        self.assertEqual(self.dialog.song.clip, Clip("chorus"))
        self.cloud.assert_not_called()

    def test_context_only_follows_playback_and_current_turn(self):
        from core.interaction import channel
        self.offer()
        self.chat("小雨那版")
        self.wait(lambda: not self.dialog.busy)
        self.assertTrue((self.root / storage.SONG_VERSIONS).exists())
        self.assertIn("4:01", self.controller.card.detail)
        self.assertFalse(self.controller.handle("我更喜欢这版"))
        worker = self.pet.worker
        self.assertIsNotNone(worker.song_opinion)
        self.assertEqual(worker.song_opinion[2], "我更喜欢《云水谣》的长版")
        worker.inbox.put("我更喜欢这版")
        with patch.object(channel, "song_opinion", None, create=True):
            self.assertEqual(worker.read(False), "我更喜欢这版")
            self.assertEqual(channel.song_opinion, ("我更喜欢这版", "我更喜欢《云水谣》的长版"))
            worker.inbox.put("我更喜欢这版")
            worker.read(False)
            self.assertIsNone(channel.song_opinion)

    def test_failed_playback_cannot_bias_selection(self):
        self.player.play.return_value = False
        self.offer()
        self.chat("完整版")
        self.wait(lambda: not self.dialog.busy)
        self.assertFalse((self.root / storage.SONG_VERSIONS).exists())
        self.assertFalse(self.controller.handle("我更喜欢这版"))
        self.assertIsNone(self.pet.worker.song_opinion)

    def test_previous_and_explicit_choice(self):
        self.offer()
        self.chat("完整版")
        self.wait(lambda: not self.dialog.busy)
        self.dialog.stop_playback()
        self.cloud.reset_mock()
        prompt = self.offer()
        self.assertIn("上次听的", prompt)
        with patch.object(self.dialog, "_sing") as sing:
            self.chat("之前那个")
            sing.assert_called_once()
        self.assertEqual(self.dialog.song.path, self.full)

    def test_one_wrong_version_is_not_an_offer_to_charge(self):
        self.short.unlink()
        prompt = self.offer("我想听抖音那版《云水谣》")
        self.assertIn("抖音", prompt)
        self.chat("好")
        self.assert_no_job()

    def test_source_replaced_after_listing_cannot_be_charged(self):
        self.offer()
        self.full.write_bytes(b"another recording")
        self.chat("完整版")
        self.assert_no_job()
        self.assertRegex(self.lines()[-1], "重新|更改|变|失效|改动|再搜")
