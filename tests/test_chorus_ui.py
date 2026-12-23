"""副歌选段与追问只接入离屏模拟播放器，所有音频都由临时目录生成。"""
from threading import Event
import unittest
from unittest.mock import patch

from services import lx_music, song_import, song_sources
from services.song_clips import Clip
from tests import test_cover_ui, test_song_import
from PySide6.QtWidgets import QPushButton
from ui.song_chat import _scope


class ChorusUI(unittest.TestCase):
    setUpClass = classmethod(test_cover_ui.CoverUITests.setUpClass.__func__)
    dispose = test_cover_ui.CoverUITests.dispose
    wait = test_cover_ui.CoverUITests.wait
    lines = test_cover_ui.CoverUITests.lines
    chat = test_cover_ui.CoverUITests.chat
    fake_cloud = test_cover_ui.CoverUITests.fake_cloud
    wav = test_song_import.SongImportTests.wav

    def setUp(self):
        test_cover_ui.CoverUITests.setUp(self)
        self.cloud = self.fake_cloud()
        self.pet.show_panel()
        self.controller = self.panel.dialogue.song_chat
        self.dialog = self.pet.cover_controls()

    def test_segment_round_trip(self):
        row = self.dialog.segment
        row.mode.setCurrentIndex(row.mode.findData("chorus"))
        self.assertEqual(row.value(), Clip("chorus"))
        self.assertEqual(row.duration.text(), "自动时长")
        self.assertNotIn("25", _scope(row.value()))
        for clip in (Clip("chorus", occurrence=2), Clip("chorus", occurrence=-1, fixed=True),
                     Clip("chorus", seconds=18, occurrence=4), Clip("chorus", occurrence=-1)):
            row.display(clip)
            self.assertEqual(row.value(), clip)
        self.assertIn("最后一段副歌", _scope(row.value()))
        self.dialog._controls(False)
        self.assertFalse(row.occurrence.isEnabled())
        row.mode.setCurrentIndex(row.mode.findData("excerpt"))
        self.assertEqual(row.value(), Clip("excerpt"))
        self.assertTrue(row.occurrence.isHidden())

    def test_lx_only_passes_the_query_user_supplied(self):
        media = song_import.import_media(self.wav("标签里的歌手 - 风.wav"), Event())
        with patch.object(lx_music, "import_song", return_value=media), patch.object(self.dialog, "_sing"):
            for command, artist in (("洛雪下载《风》", ""), ("洛雪下载 歌手 - 风", "歌手")):
                self.chat(command)
                card = self.controller.import_card
                self.wait(lambda: card.media)
                self.chat("我想听最后一段副歌")
                self.assertEqual(self.dialog.song.lyric_query, ("风", artist))
                self.assertEqual(self.dialog.segment.value(), Clip("chorus", occurrence=-1))
        self.cloud.assert_not_called()

    def _offer(self):
        self.controller.drop_file(self.wav("私有名字 - 收歌.wav"))
        card = self.controller.import_card
        self.wait(lambda: card.media)
        return card

    def test_lx_explicit_section_still_waits_for_confirming_the_button(self):
        media = song_import.import_media(self.wav("胡66 - 浪人琵琶.wav"), Event())
        with patch.object(lx_music, "import_song", return_value=media), patch.object(self.dialog, "_sing") as sing:
            self.chat("用洛雪唱胡66的《浪人琵琶》的最后一段副歌25秒")
            card = self.controller.import_card
            self.wait(lambda: card.media)
            sing.assert_not_called()
            self.assertIn("按量计费", card.notice.text())
            button = next(b for b in card.footer.findChildren(QPushButton) if b.text() == "最后一段副歌")
            self.assertGreaterEqual(button.width(), button.fontMetrics().horizontalAdvance(button.text()))
            button.click()
            sing.assert_called_once()
            self.assertEqual(self.dialog.song.clip, Clip("chorus", occurrence=-1, fixed=True))
            self.assertEqual(self.dialog.song.lyric_query, ("浪人琵琶", "胡66"))

    def test_yes_keeps_the_requested_lx_chorus(self):
        media = song_import.import_media(self.wav("胡66 - 浪人琵琶.wav"), Event())
        with patch.object(lx_music, "import_song", return_value=media), patch.object(self.dialog, "_sing") as sing:
            self.chat("用洛雪唱胡66的《浪人琵琶》的最后一段副歌25秒")
            card = self.controller.import_card
            self.wait(lambda: card.media)
            self.chat("是的，就这段")
            sing.assert_called_once()
            self.assertEqual(self.dialog.song.clip, Clip("chorus", occurrence=-1, fixed=True))

    def test_drop_without_scope_needs_more_than_yes(self):
        card = self._offer()
        with patch.object(self.dialog, "_sing") as sing:
            self.chat("可以")
            sing.assert_not_called()
            self.assertIs(self.controller.import_card, card)
            self.chat("整首")
            sing.assert_called_once()

    def test_import_mode_change_reasks_for_the_same_segment(self):
        self._offer()
        self.dialog.cloud.setChecked(False)
        with patch.object(self.dialog, "_sing") as sing:
            self.chat("第二段副歌")
            sing.assert_not_called()
            self.assertIn("本机显卡", self.lines()[-1])
            self.chat("我觉得可以")
            sing.assert_called_once()
            self.assertEqual(self.dialog.song.clip, Clip("chorus", occurrence=2))

    def test_drop_only_reuses_manually_chosen_timeline(self):
        card = self._offer()
        track = card.media.track
        local = song_sources.Song(song_sources.LocalLibrary(), track.title, track.artist,
                                  path=track.path, seconds=track.seconds)
        timeline = song_sources.Lyrics(local, "[00:01.0]歌词")
        self.dialog.music.timeline = timeline
        with patch.object(self.dialog, "_lookup") as lookup:
            self.chat("第二段副歌")
        passed = lookup.call_args.args[1]
        self.assertIsNone(passed.lyric_query)
        self.assertIs(passed.timeline, timeline)
        self.assertEqual(passed.clip, Clip("chorus", occurrence=2))
        self.assertFalse(self.dialog.query.text())
        self.online.assert_not_called()
        self.cloud.assert_not_called()

    def _finish(self):
        self.pet.worker.song_anchor = (1, 3, 0)
        card = self._offer()
        self.chat("整首")
        self.wait(lambda: self.player.play.called)
        self.assertEqual(self.cloud.call_count, 1)
        self.chat("我想听最后一段副歌")
        self.assertIn("按量计费", self.lines()[-1])
        self.assertIn("好不好呀", self.lines()[-1])
        self.assertNotIn("确认翻唱", self.lines()[-1])
        self.assertEqual(self.cloud.call_count, 1)
        return card

    def test_follow_up_keeps_source_requires_explicit_cloud_confirmation(self):
        card = self._finish()
        with patch.object(self.dialog, "_lookup") as lookup:
            self.chat("确认翻唱")
            lookup.assert_called_once()
            follow = lookup.call_args.args[1]
        self.assertEqual(follow.path, card.media.track.path)
        self.assertEqual(follow.clip, Clip("chorus", occurrence=-1))
        self.assertIsNone(follow.lyric_query)
        self.assertIsNot(card, self.controller.card)
        self.assertIsNotNone(card.output)

    def test_new_session_cannot_confirm_previous_song(self):
        self._finish()
        self.pet.worker.song_anchor = (2, 3, 0)
        with patch.object(self.dialog, "_sing") as sing:
            self.controller.handle("确认翻唱")
            sing.assert_not_called()

    def test_switching_gpu_requires_new_confirmation(self):
        self._finish()
        self.dialog.cloud.setChecked(False)
        with patch.object(self.dialog, "_sing") as sing:
            self.chat("确认翻唱")
            sing.assert_not_called()
            self.assertIn("本机显卡", self.lines()[-1])
            self.chat("确认翻唱")
            sing.assert_called_once()

    def test_replaced_file_invalidates_old_confirmation(self):
        card = self._finish()
        card.media.track.path.write_bytes(b"different recording")
        with patch.object(self.dialog, "_sing") as sing:
            self.chat("确认翻唱")
            sing.assert_not_called()
            self.assertIn("重新点歌", self.lines()[-1])

    def test_unrelated_chat_voids_price_consent(self):
        self._finish()
        with patch.object(self.dialog, "_sing") as sing:
            self.assertFalse(self.controller.handle("我们换个话题吧"))
            self.controller.handle("确认翻唱")
            sing.assert_not_called()
