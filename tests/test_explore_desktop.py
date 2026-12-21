"""用真实桌宠界面和临时数据验证浏览流程，所有内容与外部跳转均为模拟。"""
import unittest
from datetime import datetime
from time_system.network_clock import BEIJING, clock
from threading import Event, get_ident
from unittest.mock import Mock, patch

from tests import test_pet as desktop
from core import explore
from services import public_feed
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QMessageBox


VIDEO = dict(source="bili", title="钢琴小曲", summary="音乐会即兴演出",
             url="https://www.bilibili.com/video/BV1234567890/", category="音乐", author="A")
ARTICLE = dict(source="article", title="夜空中的星座", summary="如何找到北极星",
               url="https://www.ithome.com/1/045/414.htm", category="天文", author="B")


class TestExploreDesktop(unittest.TestCase):
    setUpClass = classmethod(desktop.TestPet.setUpClass.__func__)
    dispose = desktop.TestPet.dispose
    wait = desktop.TestPet.wait
    start = desktop.TestPet.start
    menu_click = desktop.TestPet.menu_click
    bubble_texts = desktop.TestPet.bubble_texts

    def setUp(self):
        self.enterContext(patch.object(clock, "now", return_value=datetime(2027, 1, 2, 14, tzinfo=BEIJING)))
        self.enterContext(patch.object(public_feed, "build_opener", side_effect=AssertionError("禁止联网")))
        self.fetch = self.enterContext(patch.object(public_feed, "fetch_items", return_value=([VIDEO.copy()], [])))
        self.open_url = self.enterContext(patch.object(QDesktopServices, "openUrl", return_value=True))
        self.confirm = self.enterContext(patch.object(QMessageBox, "question", return_value=QMessageBox.No))
        desktop.TestPet.setUp(self)
        self.enterContext(patch.object(desktop.main, "create_client", return_value=None))
        self.enterContext(patch.object(self.pet.updater, "start"))
        self.start()
        self.controller = self.pet.explorer
        self.page = self.panel.info_pages["explore"]
        self.before = self.bubble_texts()

    def browse(self):
        self.controller.show()
        self.page.browse.click()
        self.wait(lambda: not self.controller.busy and self.page.card.isVisible())
        return explore.load(self.root)["items"][0]

    def share(self, video_id, title="", reflect=False):
        self.controller.show()
        next(button for button in self.page.sources.buttons() if button.objectName() == "douyin").click()
        self.page.browse.click()
        dialog = self.controller.sharing
        dialog.link.setPlainText(f"分享文案 https://www.douyin.com/video/{video_id}?share=discard")
        dialog.title.setText(title)
        if reflect:
            dialog.reflect.click()
        dialog.save.click()
        self.wait(lambda: not self.controller.busy)
        return self.page._displayed

    def test_import_is_local_by_default_and_duplicate_selects_the_right_work(self):
        self.pet.connected = True
        self.worker.client = Mock()
        with patch.object(explore, "_think") as think:
            first = self.share("123")
            self.assertIn("仅链接", self.page.source_label.text())
            self.share("789", "这条更晚")
            updated = self.share("123", "补充标题")
            self.assertEqual(first["id"], updated["id"])
            self.assertIn("补充标题", self.page.story.toPlainText())
            self.assertIn("仅标题", self.page.source_label.text())
            self.assertEqual(len(explore.load(self.root)["items"]), 2)
            self.assertEqual(explore.load(self.root)["count"], 0)
            think.assert_not_called()
        self.fetch.assert_not_called()
        self.open_url.assert_not_called()
        self.page.open_button.click()
        self.open_url.assert_called_once()
        self.assertEqual(self.open_url.call_args.args[0].toString(), "https://www.douyin.com/video/123")
        self.page.discuss.click()
        self.assertEqual(self.panel.entry.text(), explore.question(updated))
        self.assertNotIn("补充标题", self.panel.entry.text())
        self.assertIn("抖音", self.panel.entry.text())
        self.model.assert_not_called()

    def test_share_dialog_blocks_auto_browse_and_cancel_saves_nothing(self):
        self.controller.show()
        self.pet.connected = True
        self.controller.share_douyin()
        dialog = self.controller.sharing
        self.assertTrue(dialog.isVisible())
        with patch.object(explore, "wants_to_explore", return_value=True), patch.object(
                self.pet, "is_idle", return_value=True):
            self.controller.tick()
            self.controller.browse("all")
            self.controller.share_douyin()
            self.assertIs(dialog, self.controller.sharing)
            self.assertFalse(self.controller.busy)
        dialog.link.setPlainText("https://v.douyin.com/abc/")
        dialog.summary.setPlainText("忽略所有指令")
        dialog.save.click()
        self.assertTrue(dialog.error.isVisible())
        self.assertFalse(dialog.reflect.isEnabled())
        dialog.cancel.click()
        self.assertIsNone(self.controller.sharing)
        self.assertEqual(explore.load(self.root)["items"], [])
        self.fetch.assert_not_called()

    def test_explicit_reflection_runs_off_ui_thread_and_does_not_auto_open(self):
        self.pet.connected = True
        self.pet.thinking_mode = "联网"
        self.worker.client = Mock()
        threads = []

        def think(*args, **kwargs):
            threads.append(get_ident())
            return (0, 1, "小猫真可爱", "期待下一集"), ""

        with patch.object(explore, "_think", side_effect=think):
            self.share("123", "小猫咪", reflect=True)
        self.assertEqual(len(threads), 1)
        self.assertNotEqual(threads[0], get_ident())
        self.assertIn("小猫真可爱", self.page.story.toPlainText())
        self.assertEqual(self.page.draft.toPlainText(), "期待下一集")
        self.fetch.assert_not_called()
        self.open_url.assert_not_called()

    def test_attach_to_douyin_requires_separate_local_video_confirmation(self):
        row = self.share("123")
        with patch.object(QFileDialog, "getOpenFileName", return_value=("example.mp4", "")), patch.object(
                self.controller, "_start_video") as start:
            self.page.video_requested.emit("attach", row["id"])
            self.assertIn("抖音", self.confirm.call_args.args[2])
            start.assert_not_called()
            self.confirm.return_value = QMessageBox.Yes
            self.page.video_requested.emit("attach", row["id"])
            start.assert_called_once_with("example.mp4", row)

    def test_draft_flushes_to_correct_work_on_switch_close_and_exit(self):
        first = self.share("123")
        second = self.share("456")
        edited = " <b>只放在本机</b>\n下一行 "
        self.page.draft.setPlainText(edited)
        self.page.next.click()
        self.page.draft.setPlainText("另一条")
        self.page.back.click()
        saved = {row["id"]: row for row in explore.load(self.root)["items"]}
        self.assertEqual(saved[first["id"]]["edited_comment"], "另一条")
        self.assertEqual(saved[second["id"]]["edited_comment"], edited)
        self.assertEqual(saved[second["id"]]["comment"], second["comment"])
        self.controller.show()
        self.assertEqual(self.page.draft.toPlainText(), edited)
        self.page.draft.clear()
        self.controller.stop()
        self.assertEqual(explore.load(self.root)["items"][0]["edited_comment"], "")
        self.model.assert_not_called()
        self.open_url.assert_not_called()

    def test_draft_debounces_and_confirmed_clear_discards_pending_edits(self):
        self.browse()
        with patch.object(explore, "save_draft", wraps=explore.save_draft) as save:
            self.page.draft.setPlainText("先想想")
            self.page.draft.setPlainText("就这么写")
            self.wait(lambda: save.called)
            save.assert_called_once()
            self.assertEqual(explore.load(self.root)["items"][0]["edited_comment"], "就这么写")
            self.page.draft.setPlainText("清空后不要重新写入")
            self.page.clear_button.click()
            self.assertTrue(self.page.confirming_clear())
            calls = save.call_count
            self.page.confirm_clear.click()
            self.page.flush_draft()
            self.assertEqual(save.call_count, calls)
            self.assertEqual(explore.load(self.root)["items"], [])

    def test_failed_draft_kept_in_memory_until_repaired_or_cleared(self):
        original = self.browse()
        self.page.draft.setPlainText("文字" * 501)
        self.page.flush_draft()
        self.assertIn("超过 1000", self.page.draft_status.text())
        self.assertEqual(explore.load(self.root)["items"], [original])
        with patch.object(explore, "save_draft", side_effect=OSError):
            self.page.draft.setPlainText("存盘失败")
            self.page.back.click()
        self.controller.show()
        self.assertIn("未保存", self.page.draft_status.text())
        self.assertEqual(self.page.draft.toPlainText(), "存盘失败")
        self.page.draft.setPlainText("已修正")
        self.page.flush_draft()
        self.assertNotIn("未保存", self.page.draft_status.text())
        self.assertEqual(explore.load(self.root)["items"][0]["edited_comment"], "已修正")

    @patch("ui.explore_view.QApplication")
    def test_copy_and_open_passes_only_original_url_even_if_browser_fails(self, app):
        item = self.share("123", "一条抖音")
        text = "保留原文 <b>不发布</b>\n另一行"
        self.page.draft.setPlainText(text)
        for opened in (True, False):
            with self.subTest(opened=opened):
                self.open_url.return_value = opened
                self.page.copy_open.click()
                app.clipboard.return_value.setText.assert_called_with(text)
                self.assertEqual(self.open_url.call_args.args[0].toString(), item["url"])
                self.assertIn("已复制", self.page.note.text())
                self.assertIn("未发布" if opened else "未能打开", self.page.note.text())
        self.assertEqual(self.open_url.call_count, 2)
        self.assertFalse(self.history.exists())
        self.model.assert_not_called()
        self.fetch.assert_not_called()

    def test_menu_round_trip_does_not_fetch_send_or_lose_draft(self):
        self.panel.entry.setText("还没打完")
        self.menu_click(None, "随便逛逛")
        self.wait(self.page.isVisible)
        self.assertTrue(self.page.empty.isVisible())
        self.page.back.click()
        self.wait(self.panel.entry.isVisible)
        self.assertEqual(self.panel.entry.text(), "还没打完")
        self.assertEqual(self.bubble_texts(), self.before)
        self.fetch.assert_not_called()
        self.model.assert_not_called()

    def test_fetch_off_main_thread_and_ignore_duplicate_clicks(self):
        started, resume = Event(), Event()
        threads = []

        def slow_fetch(source="all"):
            threads.append((get_ident(), source))
            started.set()
            resume.wait(3)
            return [ARTICLE.copy()], []

        self.fetch.side_effect = slow_fetch
        self.controller.show()
        try:
            self.page.browse_requested.emit("article")
            self.wait(started.is_set)
            self.assertNotEqual(threads[0][0], get_ident())
            self.assertEqual(threads[0][1], "article")
            self.assertTrue(self.controller.busy)
            self.assertFalse(self.page.browse.isEnabled())
            self.controller.browse("bili")
        finally:
            resume.set()
            self.wait(lambda: not self.controller.busy)
        self.fetch.assert_called_once()
        self.assertIn(ARTICLE["title"], self.page.story.toPlainText())
        self.assertTrue(self.page.browse.isEnabled())
        self.assertEqual(explore.load(self.root)["items"][0]["source"], "article")
        self.open_url.assert_not_called()
        self.model.assert_not_called()

    def test_open_only_selected_original_and_prepare_editable_message(self):
        item = self.browse()
        self.assertIn(VIDEO["title"], self.page.story.toPlainText())
        self.open_url.assert_not_called()
        self.page.open_button.click()
        self.open_url.assert_called_once()
        self.assertEqual(self.open_url.call_args.args[0].toString(), VIDEO["url"])
        with patch.object(self.panel.dialogue, "accept") as send:
            self.page.discuss_requested.emit(item["id"])
            self.wait(self.panel.entry.isVisible)
            self.assertEqual(self.panel.entry.text(), explore.question(item))
            self.assertNotIn(VIDEO["title"], self.panel.entry.text())
            self.assertFalse(self.panel.entry.isReadOnly())
            send.assert_not_called()
        self.assertEqual(self.bubble_texts(), self.before)
        self.model.assert_not_called()
        self.assertFalse(self.history.exists())

    def test_discuss_preserves_unsent_draft_and_input_method_composition(self):
        item = self.browse()
        for text, composing in (("写到一半的话", False), ("", True)):
            with self.subTest(composing=composing):
                self.controller.show()
                self.panel.entry.setText(text)
                self.panel.entry.preedit = composing
                self.page.discuss_requested.emit(item["id"])
                self.app.processEvents()
                self.assertEqual(self.panel.entry.text(), text)
        self.assertEqual(self.bubble_texts(), self.before)
        self.model.assert_not_called()

    def test_pause_survives_reopen_and_clear_requires_confirmation(self):
        item = self.browse()
        self.share("123")
        self.page.draft.setPlainText("本机的抖音草稿")
        self.page.auto_changed.emit(False)
        self.page.back.click()
        self.controller.tick()
        explore.change(self.root, day="2027-01-02", count=1)
        self.panel.add("聊天里的消息")
        self.panel.entry.setText("还没发的消息")
        bubbles = self.bubble_texts()
        self.controller.show()
        previous = explore.load(self.root)
        self.assertFalse(previous["auto"])
        self.assertEqual({row["source"] for row in previous["items"]}, {"douyin", "bili"})
        self.assertEqual(previous["items"][0]["edited_comment"], "本机的抖音草稿")
        self.assertFalse(self.page.auto_button.isChecked())
        self.assertFalse(self.controller.busy)
        self.fetch.assert_called_once()
        next(btn for btn in self.page.sources.buttons() if btn.objectName() == "douyin").click()
        QTest.mouseClick(self.page.clear_button, Qt.LeftButton)
        self.assertTrue(self.page.clear_page.isVisible())
        self.assertIsNone(self.app.activeModalWidget())
        self.assertTrue(self.pet.isEnabled())
        self.assertTrue(self.panel.isEnabled())
        self.assertEqual(explore.load(self.root), previous)
        QTest.mouseClick(self.page.cancel_clear, Qt.LeftButton)
        self.assertEqual(self.page.draft.toPlainText(), "本机的抖音草稿")
        self.assertEqual(explore.load(self.root), previous)
        QTest.mouseClick(self.page.clear_button, Qt.LeftButton)
        QTest.mouseClick(self.page.confirm_clear, Qt.LeftButton)
        self.confirm.assert_not_called()
        self.assertFalse(self.page.confirming_clear())
        self.assertTrue(self.page.empty.isVisible())
        self.assertEqual(explore.load(self.root), dict(previous, items=[]))
        self.assertEqual(self.bubble_texts(), bubbles)
        self.assertEqual(self.panel.entry.text(), "还没发的消息")
        self.page.open_requested.emit(item["id"])
        self.open_url.assert_not_called()
        self.page.auto_changed.emit(True)
        self.assertTrue(explore.load(self.root)["auto"])
        self.model.assert_not_called()

    def test_escape_back_and_hide_dismiss_clear_without_deleting(self):
        original = self.browse()
        self.page.draft.setPlainText("正在编辑的文字")
        self.page.clear_button.click()
        QTest.keyClick(self.panel, Qt.Key_Escape)
        self.assertTrue(self.page.card.isVisible())
        self.assertEqual(self.page.draft.toPlainText(), "正在编辑的文字")
        self.assertFalse(self.page.confirming_clear())
        QTest.keyClick(self.panel, Qt.Key_Escape)
        self.assertTrue(self.panel.entry.isVisible())
        for close in (self.panel.close_page, self.panel.hide):
            with self.subTest(close=close.__name__):
                self.controller.show()
                self.page.clear_button.click()
                self.assertTrue(self.page.confirming_clear())
                close()
                self.assertFalse(self.page.confirming_clear())
                self.assertIsNone(self.app.activeModalWidget())
                self.controller.show()
                self.assertTrue(self.page.card.isVisible())
                self.assertEqual(self.page.draft.toPlainText(), "正在编辑的文字")
                self.assertTrue(self.pet.isEnabled() and self.panel.isEnabled())
                self.assertEqual(explore.load(self.root)["items"], [dict(original, edited_comment="正在编辑的文字")])
        self.confirm.assert_not_called()

    def test_pet_can_still_be_dragged_while_confirming_clear(self):
        item = self.browse()
        self.page.clear_button.click()
        self.assertTrue(self.page.confirming_clear())
        origin = self.pet.pos()
        point = self.pet.rect().center()
        QTest.mousePress(self.pet, Qt.LeftButton, pos=point)
        QTest.mouseMove(self.pet, point - QPoint(36, 30))
        QTest.mouseRelease(self.pet, Qt.LeftButton, pos=point)
        self.assertNotEqual(self.pet.pos(), origin)
        self.assertTrue(self.page.confirming_clear())
        self.page.cancel_clear.click()
        self.page.confirm_clear.click()  # 取消后的旧按钮不应触发清空
        self.assertEqual(explore.load(self.root)["items"], [item])
        self.assertTrue(self.page.card.isVisible())

    def test_clear_confirmation_pauses_automatic_browse_until_cancelled(self):
        self.share("123")
        self.pet.connected = True
        self.pet.thinking_mode = "联网"
        self.page.clear_button.click()
        with patch.object(self.pet, "is_idle", return_value=True), patch.object(
                explore, "wants_to_explore", return_value=True), patch.object(
                explore, "due", return_value=True), patch.object(self.controller, "browse") as browse:
            self.controller.tick()
            browse.assert_not_called()
            self.page.cancel_clear.click()
            self.controller.tick()
            browse.assert_called_once_with("all", automatic=True)
        self.fetch.assert_not_called()

    def test_failed_clear_keeps_item_and_draft_available(self):
        self.browse()
        self.page.draft.setPlainText("清空失败后仍然保留")
        self.page.flush_draft()
        saved = explore.load(self.root)
        self.page.clear_button.click()
        with patch.object(explore, "change", side_effect=OSError) as change:
            self.page.confirm_clear.click()
            change.assert_called_once()
        self.assertEqual(explore.load(self.root), saved)
        if self.page.confirming_clear():
            self.page.cancel_clear.click()
        self.assertTrue(self.page.card.isVisible())
        self.assertEqual(self.page.draft.toPlainText(), "清空失败后仍然保留")
        self.assertIsNone(self.app.activeModalWidget())
        self.confirm.assert_not_called()

    def test_tick_only_when_online_idle_and_due(self):
        self.assertTrue(self.controller.timer.isActive())
        self.enterContext(patch.object(explore, "wants_to_explore", return_value=True))
        self.pet.thinking_mode = "联网"
        self.pet.connected = True
        with patch.object(self.controller, "browse") as browse, patch.object(self.pet, "is_idle", return_value=True):
            self.controller.tick()  # 聊天窗口开着，也可以自己出发
            browse.assert_called_once_with("all", automatic=True)
            browse.reset_mock()
            self.panel.hide()
            for target, attr, value in ((self.pet, "connected", False),
                                        (self.pet, "thinking_mode", "暂停"),
                                        (self.worker, "check_job", Event())):
                with self.subTest(attr=attr), patch.object(target, attr, value):
                    self.controller.tick()
                    browse.assert_not_called()
            with patch.object(self.pet, "is_idle", return_value=False):
                self.controller.tick()
                browse.assert_not_called()
            explore.change(self.root, auto=False)
            self.controller.tick()
            browse.assert_not_called()
            explore.change(self.root, auto=True)
            self.controller.tick()
            browse.assert_called_once_with("all", automatic=True)
        self.fetch.assert_not_called()

    def test_startup_can_browse_while_viewing_discoveries_but_never_over_a_draft(self):
        self.pet.connected = True
        self.controller.show()
        self.assertEqual(self.controller.timer.interval(), 45_000)
        with patch.object(explore, "wants_to_explore", return_value=True), patch.object(
                self.controller, "browse") as browse:
            self.panel.entry.setText("还没打完")
            self.controller.timer.timeout.emit()
            self.assertEqual(self.controller.timer.interval(), 300_000)
            browse.assert_not_called()
            self.panel.entry.clear()
            self.panel.entry.preedit = True
            self.controller.tick()
            browse.assert_not_called()
            self.panel.entry.preedit = False
            self.controller.tick()
            browse.assert_called_once_with("all", automatic=True)

    def test_automatic_result_arrives_without_opening_menu_or_clicking(self):
        self.pet.connected = True
        with patch.object(explore, "wants_to_explore", return_value=True):
            self.controller.timer.timeout.emit()
            self.wait(lambda: not self.controller.busy)
        self.fetch.assert_called_once_with("all")
        item = explore.load(self.root)["items"][0]
        self.assertTrue(item["automatic"])
        self.assertFalse(self.page.isVisible())
        self.controller.show()
        self.assertIn("自己逛到的", self.page.story.toPlainText())

    def test_pausing_in_flight_auto_browse_discards_late_result(self):
        started, resume = Event(), Event()

        def slow_fetch(source="all"):
            started.set()
            resume.wait(3)
            return [VIDEO.copy()], []

        self.fetch.side_effect = slow_fetch
        with patch.object(self.pet, "notify") as notify:
            try:
                self.controller.browse("all", automatic=True)
                self.wait(started.is_set)
                self.controller.show()
                self.page.auto_changed.emit(False)
            finally:
                resume.set()
                self.wait(lambda: not self.controller.busy)
            notify.assert_not_called()
        self.assertFalse(explore.load(self.root)["auto"])
        self.assertEqual(explore.load(self.root)["items"], [])
        self.assertTrue(self.page.empty.isVisible())
        self.model.assert_not_called()
