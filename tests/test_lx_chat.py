"""模拟洛雪桌面调用，只读临时音轨，不启动下载、播放或云端任务。"""
from dataclasses import replace
from threading import Event
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QPushButton

from services import lx_automation, lx_files, lx_music, song_import, song_requests
from tests import test_cover_ui, test_song_import


class LXCommands(unittest.TestCase):
    def test_explicit_download_only(self):
        for text, artist in (("用洛雪下载《夏天的风》", ""), ("用落雪唱 温岚 - 夏天的风", "温岚"),
                             ("洛雪下载 夏天的风", ""), ("洛雪点歌 夏天的风", ""),
                             ("用洛雪唱温岚的《夏天的风》", "温岚"),
                             ("Doro，帮我用落雪音乐翻唱 温岚的《夏天的风》！", "温岚")):
            with self.subTest(text):
                expected = song_requests.Order("夏天的风", artist, provider="lx")
                self.assertEqual(song_requests.parse(text), expected)
                self.assertEqual(song_requests.parse_manual(text), expected)
        for text in ("帮我唱《夏天的风》", "洛雪可以下载歌吗", "用洛雪下载《夏天的风》？",
                     "不要用洛雪下载《夏天的风》", "洛雪下载 怎么用", "用洛雪下载《晴天》吗",
                     "洛雪下载 只搜歌", "洛雪下载 晴天 #音乐", "洛雪下载 晴天\n整首",
                     "洛雪下载 https://example.org/test", "洛雪下载 晴天.mp3", "洛雪下载 晴天 失败了",
                     "只搜歌 洛雪下载 晴天", "我发现落雪可以直接下载音乐", "说说洛雪下载的歌"):
            with self.subTest(text):
                order = song_requests.parse(text)
                self.assertFalse(order and order.provider == "lx")
        with self.assertRaises(ValueError):
            song_requests.parse_manual("洛雪下载《夏天的风》吗？")
        link = song_requests.parse("洛雪下载《夏天的风》 https://v.douyin.com/AbCd/")
        self.assertTrue(link.shared)
        self.assertNotEqual(link.provider, "lx")


class LXChat(unittest.TestCase):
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
        self.media = song_import.import_media(self.wav("温岚 - 夏天的风.wav"), Event())
        self.real_import = lx_music.import_song
        self.download = self.enterContext(patch.object(lx_music, "import_song", return_value=self.media))
        self.pet.show_panel()
        self.controller = self.panel.dialogue.song_chat

    def test_temporary_download_reaches_chat_card_without_generating_audio(self):
        self.download.side_effect = self.real_import
        folder = self.root / "洛雪"
        folder.mkdir()

        def receive(title, artist, cancel):
            self.wav("洛雪/春天 - 小雨.wav")
            return title, artist

        with patch.object(lx_files, "configured", return_value=lx_files.Library(folder)), \
                patch.object(lx_automation, "download", side_effect=receive) as handoff, \
                patch.object(lx_files, "_STABLE", .03), patch.object(lx_files, "_POLL", .01):
            self.chat("用洛雪唱小雨的《春天》")
            card = self.controller.import_card
            self.wait(lambda: card.media)
            handoff.assert_called_once_with("春天", "小雨", card.ticket)
            self.assertEqual(card.media.track.path.read_bytes(), (folder / "春天 - 小雨.wav").read_bytes())
            self.assertTrue(card.handle("只入库"))
            self.player.play.assert_not_called()
            self.cloud.assert_not_called()

    def test_download_waits_for_explicit_choice_then_uses_same_card(self):
        self.chat("用落雪唱 温岚 - 夏天的风")
        card = self.controller.import_card
        self.panel.entry.setText("暂时不发送")
        self.wait(lambda: card.media)
        self.download.assert_called_once_with(("夏天的风", "温岚"), card.ticket)
        self.assertEqual({b.text() for b in card.footer.findChildren(QPushButton)},
                         {"整首", "副歌", "一小段", "只入库"})
        self.assertIn("按量计费", card.notice.text())
        self.cloud.assert_not_called()
        self.online.assert_not_called()
        self.assertTrue(self.pet.worker.inbox.empty())
        next(b for b in card.footer.findChildren(QPushButton) if b.text() == "整首").click()
        self.wait(lambda: self.player.play.called)
        self.assertEqual(self.cloud.call_args.args[0], self.media.track.path)
        self.assertIs(self.controller.card, card)
        self.assertEqual(self.panel.entry.text(), "暂时不发送")

    def test_panel_search_then_duplicate_and_store_only(self):
        self.download.return_value = replace(self.media, duplicate=True)
        self.panel.entry.setText("草稿")
        self.panel.hide()
        self.pet.open_cover()
        dialog = self.pet.cover_dialog
        dialog.query.setText("洛雪点歌 夏天的风")
        dialog.search.click()
        self.wait(lambda: not dialog.busy)
        self.assertTrue(dialog.request.search_only)
        self.assertEqual(dialog.request.title, "夏天的风")
        self.download.assert_not_called()
        dialog.query.setText("用洛雪下载《夏天的风》")
        dialog.order.click()
        card = self.controller.import_card
        self.wait(lambda: card.media)
        self.assertFalse(dialog.isVisible())
        self.assertIn("已经有", card.status.text())
        self.assertTrue(card.handle("只入库"))
        self.assertIsNone(self.controller.import_card)
        self.assertEqual(self.panel.entry.text(), "草稿")
        self.cloud.assert_not_called()

    def test_no_fallback_after_failure(self):
        self.download.side_effect = ValueError("请在洛雪中手动选择版本。")
        self.chat("洛雪下载 夏天的风")
        self.wait(lambda: self.controller.import_card is None)
        self.assertIn("请在洛雪中手动选择版本。", "".join(self.lines()))
        self.assertIsNone(self.pet.cover_dialog)
        self.cloud.assert_not_called()
        self.online.assert_not_called()

    def hold_download(self):
        started, finished = Event(), Event()

        def delayed(request, cancel):
            started.set()
            cancel.wait(3)
            finished.set()
            return self.media

        self.download.side_effect = delayed
        self.chat("洛雪下载 夏天的风")
        self.wait(started.is_set)
        return self.controller.import_card, finished

    def test_pending_cancel_and_late_result(self):
        card, finished = self.hold_download()
        self.assertIn("洛雪可能弹窗", card.toPlainText())
        self.chat("落雪点歌 夏天的风")
        self.download.assert_called_once()
        self.chat("整首")
        self.assertIs(self.controller.import_card, card)
        card.action.click()
        self.wait(finished.is_set)
        self.assertTrue(card.ticket.is_set())
        card._received(card.ticket, self.media, "")
        self.assertIsNone(self.controller.import_card)
        self.assertIsNone(card.media)
        self.cloud.assert_not_called()

    def test_switching_dialogue_cancels_download(self):
        card, finished = self.hold_download()
        self.panel.clear_messages()
        self.wait(finished.is_set)
        self.assertTrue(card.ticket.is_set())
        self.assertIsNone(self.panel.dialogue.song_chat.import_card)
        self.cloud.assert_not_called()
