"""用真实桌宠界面和临时数据验证浏览流程，所有内容与外部跳转均为模拟。"""
import unittest
from datetime import datetime
from time_system.network_clock import BEIJING, clock
from threading import Event, get_ident
from unittest.mock import patch

from tests import test_pet as desktop
from core import explore
from services import public_feed
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QMessageBox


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
        self.page.auto_changed.emit(False)
        self.page.back.click()
        self.controller.tick()
        self.controller.show()
        self.assertFalse(explore.load(self.root)["auto"])
        self.assertFalse(self.page.auto_button.isChecked())
        self.assertFalse(self.controller.busy)
        self.fetch.assert_called_once()
        self.page.clear_button.click()
        self.confirm.assert_called_once()
        self.assertEqual(explore.load(self.root)["items"], [item])
        self.confirm.return_value = QMessageBox.Yes
        self.page.clear_button.click()
        self.assertEqual(self.confirm.call_count, 2)
        self.assertTrue(self.page.empty.isVisible())
        self.assertEqual(explore.load(self.root)["items"], [])
        self.assertFalse(explore.load(self.root)["auto"])
        self.page.open_requested.emit(item["id"])
        self.open_url.assert_not_called()
        self.page.auto_changed.emit(True)
        self.assertTrue(explore.load(self.root)["auto"])
        self.model.assert_not_called()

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
