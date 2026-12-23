"""真实拖放、解码、入库和选段。云端运行和播放都用替身。"""
import unittest
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QPushButton

from services import song_import
from tests import test_cover_ui, test_media_drop, test_song_import


class SongDropFlow(unittest.TestCase):
    setUpClass = classmethod(test_cover_ui.CoverUITests.setUpClass.__func__)
    dispose = test_cover_ui.CoverUITests.dispose
    wait = test_cover_ui.CoverUITests.wait
    lines = test_cover_ui.CoverUITests.lines
    chat = test_cover_ui.CoverUITests.chat
    fake_cloud = test_cover_ui.CoverUITests.fake_cloud
    send = test_media_drop.MediaDropTests.send
    wav = test_song_import.SongImportTests.wav
    video = test_song_import.SongImportTests.video

    def setUp(self):
        test_cover_ui.CoverUITests.setUp(self)
        self.cloud = self.fake_cloud()
        self.pet.show_panel()
        self.controller = self.panel.dialogue.song_chat

    def drop(self, path):
        url = QUrl.fromLocalFile(str(path))
        for kind in (QDragEnterEvent, QDropEvent):
            self.assertTrue(self.send(self.panel.entry, kind, url)[0])
        return self.controller.import_card

    def offer(self, path):
        card = self.drop(path)
        self.assertIsNotNone(card)
        self.wait(lambda: card.media or not self.controller.import_card)
        self.assertIsNotNone(card.media, self.lines())
        self.assertFalse(card.footer.isHidden())
        return card

    def click(self, card, text):
        next(b for b in card.footer.findChildren(QPushButton) if b.text() == text).click()

    def test_shared_video_goes_through_real_extraction_into_cached_card_before_cloud(self):
        from services import douyin_http
        from tests.test_douyin_audio import share, work
        from tests.test_douyin_http import response, SHORT, VIDEO, PAGE
        conn = self.enterContext(patch.object(douyin_http, "HTTPSConnection"))
        conn.return_value.getresponse.side_effect = [
            response(redirect=PAGE), response(share(work())), response(self.video().read_bytes(), "video/mp4")]
        self.chat(f"《雨声》 {SHORT}?track_id=abc")
        first = self.controller.import_card
        self.wait(lambda: first.media)
        self.click(first, "只入库")
        self.chat(VIDEO)
        second = self.controller.import_card
        self.wait(lambda: second.media)
        self.assertIn("缓存", second.status.text())
        self.assertEqual(first.media.track.path, second.media.track.path)
        self.assertEqual(conn.call_count, 3)
        self.cloud.assert_not_called()
        self.chat("整段")
        self.wait(lambda: self.player.play.called)
        self.assertEqual(self.cloud.call_args.args[0], first.media.track.path)
        self.assertIn("视频整段", second.detail)
        self.assertTrue(second.action.voice)
        self.assertTrue(second.footer.isHidden())
        self.assertEqual(sum("先学" in line or "先听" in line for line in self.lines()), 1)
        self.assertNotIn("track_id", "".join(self.lines()))

    def test_drop_whole_confirms_file_without_search_then_pause(self):
        self.panel.entry.setText("还在打字呢")
        source = self.wav()
        other = self.root / "songs" / source.name
        other.write_bytes(b"other")
        card = self.offer(source)
        self.assertEqual(card.name, "春天")
        self.assertIn("歌手", card.detail)
        self.assertIn("计费", card.notice.text())
        self.assertFalse(self.pet.cover_dialog.isVisible())
        self.cloud.assert_not_called()
        self.assertTrue(self.pet.worker.inbox.empty())
        self.click(card, "整首")
        self.assertIs(self.controller.card, card)
        self.assertIsNone(self.controller.import_card)
        self.wait(lambda: self.player.play.called)
        self.cloud.assert_called_once()
        selected = self.cloud.call_args.args[0]
        self.assertNotIn(selected, (other, source))
        self.assertEqual(selected.read_bytes(), source.read_bytes())
        self.assertEqual(other.read_bytes(), b"other")
        self.assertEqual(self.panel.entry.text(), "还在打字呢")
        self.online.assert_not_called()
        card.action.click()
        self.player.pause.assert_called_once()
        self.assertNotIn(str(self.root), "".join(self.lines()))

    def test_video_text_range_prepared_locally_and_original_preserved(self):
        original = self.video()
        card = self.offer(original)
        self.assertEqual(card.name, "清晨")
        self.assertIn("小雨", card.detail)
        self.assertEqual(card.media.track.path.suffix, ".flac")
        self.chat("00:45-01:15")
        self.assertIn("超出", self.lines()[-1])
        self.cloud.assert_not_called()
        self.chat("00:00-00:01")
        self.wait(lambda: self.player.play.called)
        self.assertEqual(self.cloud.call_args.args[0].suffix, ".wav")
        self.assertEqual(card.song.clip.kind, "range")
        self.assertTrue(original.is_file())
        self.assertFalse(list((self.root / "songs").glob("*.mp4")))

    def test_only_store_then_switch_conversation_or_expire(self):
        source = self.wav()
        card = self.offer(source)
        self.click(card, "只入库")
        self.assertIsNone(self.controller.import_card)
        self.assertTrue(card.media.track.path.is_file())
        again = self.offer(source)
        self.assertTrue(again.media.duplicate)
        again.until = .1
        self.click(again, "整首")
        self.assertIsNone(self.controller.import_card)
        third = self.offer(source)
        self.panel.clear_messages()
        self.assertIsNone(self.controller.import_card)
        self.assertFalse(third.handle("整首"))
        self.cloud.assert_not_called()

    def test_switched_mode_or_replaced_file_does_not_launch(self):
        card = self.offer(self.wav())
        self.pet.cover_dialog.cloud.setChecked(False)
        self.chat("整首")
        self.assertIn("本机", card.notice.text())
        self.command.assert_not_called()
        self.pet.cover_dialog.cloud.setChecked(True)
        self.click(card, "副歌")
        self.assertIn("云端", card.notice.text())
        card.media.track.path.write_bytes(b"new")
        self.chat("唱整首吧")
        self.assertIn("重新拖入", self.lines()[-1])
        self.cloud.assert_not_called()
        self.assertFalse(self.pet.cover_dialog.busy)

    def test_missing_chorus_allows_retry_on_same_song(self):
        card = self.offer(self.wav())
        self.click(card, "副歌")
        self.wait(lambda: not self.pet.cover_dialog.busy)
        self.assertIs(self.controller.import_card, card)
        self.assertIn("起止时间", self.lines()[-1])
        self.cloud.assert_not_called()
        self.chat("00:00-00:01")
        self.wait(lambda: self.player.play.called)
        self.assertIs(self.controller.card, card)
        self.cloud.assert_called_once()

    def test_old_session_and_cleared_generation_cannot_authorize_spend(self):
        source = self.wav()
        for new in ((2, 6, 0), (1, 6, 1)):
            self.pet.worker.song_anchor = (1, 2, 0)
            card = self.offer(source)
            self.pet.worker.song_anchor = new
            self.click(card, "整首")
            self.assertIsNone(self.controller.import_card)
        self.cloud.assert_not_called()

    def test_store_only_while_reading_and_malformed_request(self):
        original = song_import.import_media
        resume = Event()
        self.addCleanup(resume.set)
        def hold(path, cancel):
            resume.wait(3)
            return original(path, cancel)
        with patch.object(song_import, "import_media", side_effect=hold):
            card = self.drop(self.wav())
            self.chat("只入库")
            self.chat("查曲库")
            self.assertIn("歌名", self.lines()[-1])
            resume.set()
            self.wait(lambda: self.controller.import_card is None)
        self.assertTrue(card.media.track.path.is_file())
        self.cloud.assert_not_called()

    def test_cancel_ignores_late_result_and_damaged_input_is_retryable(self):
        source = self.wav()
        finished = Event()
        def read(path, cancel):
            cancel.wait(3)
            finished.set()
            raise InterruptedError
        with patch.object(song_import, "import_media", side_effect=read):
            card = self.drop(source)
            self.assertIs(self.drop(source), card)
            card.action.click()
            self.wait(finished.is_set)
            self.assertIsNone(self.controller.import_card)
        source.write_bytes(b"broken")
        self.drop(source)
        self.wait(lambda: self.controller.import_card is None)
        self.assertNotIn(str(self.root), "".join(self.lines()))
        self.offer(self.wav())
        self.chat("谢谢，明天再说")
        self.assertIsNone(self.controller.import_card)
        self.cloud.assert_not_called()
