"""聊天中的抖音音轨。只用临时合成音频，屏蔽下载、显卡和播放。"""
from dataclasses import replace
from threading import Event
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QPushButton

from services import douyin_audio, song_import, song_requests
from tests import test_cover_ui, test_song_import


SHORT = "https://v.douyin.com/AbCd/"
DIRECT = "https://www.douyin.com/video/12345"


class SongLinkTests(unittest.TestCase):
    setUpClass = classmethod(test_cover_ui.CoverUITests.setUpClass.__func__)
    dispose = test_cover_ui.CoverUITests.dispose
    wait = test_cover_ui.CoverUITests.wait
    lines = test_cover_ui.CoverUITests.lines
    chat = test_cover_ui.CoverUITests.chat
    fake_cloud = test_cover_ui.CoverUITests.fake_cloud
    video = test_song_import.SongImportTests.video

    def setUp(self):
        test_cover_ui.CoverUITests.setUp(self)
        self.run_cloud = self.fake_cloud()
        self.media = song_import.import_media(self.video(), Event())
        self.read = self.enterContext(patch.object(douyin_audio, "import_link", return_value=self.media))
        self.pet.show_panel()
        self.controller = self.panel.dialogue.song_chat

    def hold_read(self):
        started, release, finished = Event(), Event(), Event()
        self.addCleanup(release.set)
        def delayed(request, cancel):
            if request[0] == SHORT:
                started.set()
                release.wait(4)
                finished.set()
                raise ValueError("旧请求已失败")
            return self.media
        self.read.side_effect = delayed
        self.chat(f"《旧歌》 {SHORT}")
        self.wait(started.is_set)
        return self.controller.import_card, release, finished

    def test_link_uses_only_normalized_url_and_title_waits_for_explicit_choice(self):
        self.chat(f"唱《清晨》整首！#私密文案 {SHORT}?share_token=abc")
        card = self.controller.import_card
        self.panel.entry.setText("未发送的草稿")
        self.wait(lambda: card.media)
        self.assertEqual(self.read.call_args.args[0], (SHORT, "清晨"))
        self.assertIn("已提取视频音轨", card.status.text())
        for private in ("AbCd", "share_token", "私密文案", str(self.root)):
            self.assertNotIn(private, "".join(self.lines()))
        self.assertTrue(self.pet.worker.inbox.empty())
        self.online.assert_not_called()
        self.command.assert_not_called()
        self.run_cloud.assert_not_called()
        next(b for b in card.footer.findChildren(QPushButton) if b.text() == "整段").click()
        self.wait(lambda: self.player.play.called)
        self.assertEqual(self.run_cloud.call_args.args[0], self.media.track.path)
        self.assertEqual(self.panel.entry.text(), "未发送的草稿")
        self.assertIs(self.controller.card, card)
        self.assertFalse(self.pet.cover_dialog.isVisible())

    def test_affirmative_after_the_whole_video_question(self):
        self.chat(SHORT)
        card = self.controller.import_card
        self.wait(lambda: card.media)
        self.chat("没问题！")
        self.wait(lambda: self.player.play.called)
        self.run_cloud.assert_called_once()
        self.assertIsNone(card.song.clip)
        self.assertEqual(self.run_cloud.call_args.args[0], self.media.track.path)

    def test_cache_hit_and_explicit_range_uses_only_the_selected_audio(self):
        self.read.return_value = replace(self.media, duplicate=True)
        self.chat("https://www.iesdouyin.com/share/video/12345/?from=abc")
        card = self.controller.import_card
        self.wait(lambda: card.media)
        self.assertEqual(self.read.call_args.args[0], (DIRECT, ""))
        self.assertIn("缓存", card.status.text())
        self.chat("00:30-00:40")
        self.run_cloud.assert_not_called()
        self.chat("00:00-00:01")
        self.wait(lambda: self.player.play.called)
        self.assertEqual(card.song.clip.kind, "range")
        self.assertNotEqual(self.run_cloud.call_args.args[0], self.media.track.path)

    def test_repeated_link_coalesces_pending_only_and_late_failure_cannot_search(self):
        first, release, finished = self.hold_read()
        self.chat(SHORT)
        self.assertIs(first, self.controller.import_card)
        self.read.assert_called_once()
        self.chat(DIRECT)
        second = self.controller.import_card
        self.assertTrue(first.ticket.is_set())
        self.wait(lambda: second.media)
        release.set()
        self.wait(finished.is_set)
        first._received(first.ticket, None, "旧请求已失败")
        self.assertNotIn("旧请求已失败", "".join(self.lines()))
        self.assertIs(second, self.controller.import_card)
        self.chat("整段")
        self.wait(lambda: self.player.play.called)
        self.run_cloud.assert_called_once()
        self.online.assert_not_called()

    def test_other_topic_cancels_network_read_and_disables_old_confirmation(self):
        card, release, finished = self.hold_read()
        self.chat("明天再说吧")
        self.assertTrue(card.ticket.is_set())
        release.set()
        self.wait(finished.is_set)
        self.assertIsNone(self.controller.import_card)
        self.assertFalse(card.handle("整段"))
        self.run_cloud.assert_not_called()
        self.online.assert_not_called()

    def test_session_switch_cancels_and_blocks_late_result(self):
        card, release, finished = self.hold_read()
        self.panel.clear_messages()
        release.set()
        self.wait(finished.is_set)
        self.assertTrue(card.ticket.is_set())
        self.assertIsNone(self.panel.dialogue.song_chat.import_card)
        self.assertNotIn("旧请求已失败", "".join(self.lines()))
        self.run_cloud.assert_not_called()

    def test_store_only_never_searches_alternatives_on_failure(self):
        card, release, finished = self.hold_read()
        self.chat("只入库")
        release.set()
        self.wait(lambda: finished.is_set() and self.controller.import_card is None)
        self.assertFalse(card.media)
        self.online.assert_not_called()
        self.run_cloud.assert_not_called()
        self.assertFalse(self.pet.cover_dialog)

    def test_unavailable_without_title_offers_file_or_search_not_paid_job(self):
        self.read.side_effect = ValueError("该作品未开放下载。")
        self.chat(SHORT)
        self.wait(lambda: self.controller.import_card is None)
        self.assertIn("拖给我", self.lines()[-1])
        self.assertIn("《歌名》", self.lines()[-1])
        self.assertFalse(self.pet.cover_dialog)
        self.chat("《夏天的风》")
        self.wait(lambda: not self.pet.cover_dialog.busy)
        self.assertIn("和视频里的剪辑可能不同", self.lines()[-1])
        self.read.assert_called_once()
        self.run_cloud.assert_not_called()

    def test_manual_entry_preserves_draft_and_rejects_other_hosts(self):
        order = song_requests.parse(SHORT)
        self.assertFalse(self.controller.import_link("https://example.com/", order))
        self.read.assert_not_called()
        self.panel.entry.setText("我的草稿")
        self.assertTrue(self.controller.import_link(SHORT, order))
        card = self.controller.import_card
        self.wait(lambda: card.media)
        self.assertEqual(self.panel.entry.text(), "我的草稿")
        card.handle("取消")
        self.assertIsNone(self.controller.import_card)
        self.run_cloud.assert_not_called()

    def test_panel_search_by_caption_never_downloads_video(self):
        self.panel.hide()
        self.pet.open_cover()
        dialog = self.pet.cover_dialog
        dialog.query.setText(f"《夏天的风》 {SHORT}")
        dialog.search.click()
        self.wait(lambda: not dialog.busy)
        self.assertTrue(dialog.isVisible())
        self.assertFalse(self.panel.isVisible())
        self.assertEqual(dialog.request.title, "夏天的风")
        self.assertTrue(dialog.request.search_only)
        self.assertGreater(dialog.choices.count(), 1)
        self.assertIsNone(self.controller.import_card)
        self.read.assert_not_called()
        self.run_cloud.assert_not_called()

    def test_panel_order_hands_link_to_chat_and_keeps_unsent_text(self):
        self.panel.entry.setText("还没发出去")
        self.panel.hide()
        self.pet.open_cover()
        dialog = self.pet.cover_dialog
        self.assertTrue(dialog.isVisible())
        dialog.query.setText(SHORT + "?from=copy")
        dialog.order.click()
        card = self.controller.import_card
        self.assertIsNotNone(card)
        self.wait(lambda: card.media)
        self.assertFalse(dialog.isVisible())
        self.assertFalse(dialog.query.text())
        self.assertTrue(self.panel.isVisible())
        self.assertTrue(card.footer.isVisible())
        self.assertEqual(self.panel.entry.text(), "还没发出去")
        self.assertEqual(self.read.call_args.args[0], (SHORT, ""))
        self.run_cloud.assert_not_called()

    def test_caption_cannot_select_previous_search_result_or_authorize_spend(self):
        self.chat("搜歌 夏天的风")
        self.wait(lambda: self.controller.choice_until)
        self.chat("第一首 " + SHORT)
        card = self.controller.import_card
        self.assertIsNotNone(card)
        self.wait(lambda: card.media)
        self.assertFalse(self.controller.choice_until)
        self.assertNotIn("AbCd", "".join(self.lines()))
        self.run_cloud.assert_not_called()

    def test_invalid_link_does_not_reach_model_or_confirm_previous_selection(self):
        self.chat(SHORT)
        card = self.controller.import_card
        self.wait(lambda: card.media)
        self.chat("http://v.douyin.com/abc/")
        self.assertFalse(card.handle("整段"))
        self.assertTrue(self.pet.worker.inbox.empty())
        self.assertFalse(self.panel.dialogue.messages)
        self.read.assert_called_once()
        self.run_cloud.assert_not_called()
