"""首启窗口、聊天线程和设置入口联调。只使用临时项目和模拟的远端响应。"""
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QTimer
from PySide6.QtWidgets import QApplication, QLineEdit

from core import chat, model
from services import billing, credentials, onboarding, storage
from time_system.session import read_record
from ui import desktop
from ui.onboarding import HELLO, IntroDialog
from ui.pet_worker import ChatWorker
from ui.settings.window import SettingsDialog


class IntroTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.project = Path(self.enterContext(TemporaryDirectory()))
        self.root = self.project / "data"
        self.history = self.root / storage.HISTORY
        self.enterContext(patch.object(desktop, "ASSETS", self.project / "assets"))
        self.enterContext(patch.object(model, "ROOT", self.project))
        self.enterContext(patch.object(chat, "HISTORY_FILE", self.history))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / storage.USAGE_STATS))
        self.enterContext(patch.object(chat, "start_auto_update", return_value=Event()))
        self.enterContext(patch.object(chat, "get_current_price", return_value=(None, "", None, "")))
        self.enterContext(patch("time_system.session.clock.sync", return_value=False))
        self.enterContext(patch.object(credentials, "WINDOWS", False))
        self.check = self.enterContext(patch.object(credentials, "validate_key", return_value=""))
        self.client = self.enterContext(patch.object(model, "OpenAI"))
        self.generate = self.client.return_value.chat.completions.create
        reply = SimpleNamespace(message=SimpleNamespace(content="你好，小月！"), finish_reason="stop")
        self.generate.return_value = SimpleNamespace(choices=[reply], usage=None)
        self.pet = None
        self.addCleanup(self.dispose)

    def dispose(self):
        if self.pet:
            self.pet.shutdown()
            self.pet.hide()
            self.panel.hide()
            self.app.processEvents()
            self.panel.deleteLater()
            self.pet.deleteLater()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)
            self.pet = None

    def wait(self, condition):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            self.app.processEvents()
            if condition():
                return
            time.sleep(.01)
        self.fail("等待引导或聊天线程超时")

    def launch(self):
        self.dispose()
        self.pet = desktop.Pet(ChatWorker(), self.root / storage.PET_SETTINGS)
        self.panel = self.pet.panel
        self.pet.show()
        self.pet.start()
        if self.pet.intro:
            self.pet.show_panel()
            self.assertTrue(self.pet.intro.isVisible())
            self.assertFalse(self.panel.isVisible())
        return self.pet.intro

    def ready(self):
        self.wait(lambda: self.panel.dialogue.online_label and not self.panel.busy)

    def bubbles(self):
        items = self.panel.bubbles
        return [items.itemAt(i).widget().toPlainText() for i in range(items.count())]

    def test_explicit_hello_uses_real_chat_once_and_records_first_reply(self):
        intro = self.launch()
        self.assertEqual(intro.step, "welcome")
        self.pet.show_panel()  # 重复双击桌面快捷方式只能唤醒同一个引导。
        self.assertIs(self.pet.intro, intro)
        intro.entry.setText("小月")
        intro.go.click()
        self.assertEqual(intro.step, "connect")
        self.assertEqual(intro.entry.echoMode(), QLineEdit.Password)
        self.assertFalse(self.pet.thinking_timer.isActive())
        self.assertIsNone(self.pet.worker.thread)
        self.client.assert_not_called()
        self.check.assert_not_called()
        intro.entry.setText("fake-key")
        intro.go.click()
        self.ready()
        self.assertTrue(self.pet.connected)
        self.check.assert_called_once_with("fake-key")
        self.generate.assert_called_once()
        request = self.generate.call_args.kwargs["messages"]
        self.assertIn("第一次打招呼", request[0]["content"])
        self.assertNotIn("像见到熟悉的人", request[0]["content"])
        self.assertIn("小月", request[-1]["content"])
        self.assertIn(HELLO, request[-1]["content"])
        self.assertNotIn("fake-key", str(request))
        self.assertEqual(self.bubbles(), [HELLO, "你好，小月！"])
        self.assertEqual([m["content"] for m in chat.load_history()], self.bubbles())
        self.assertTrue(read_record(self.root / storage.TIME_STATS)["first_meeting"])
        self.assertIsNone(self.launch())
        self.ready()
        self.generate.assert_called_once()
        self.check.assert_called_once()

    def test_skip_stays_local_even_with_existing_key_until_settings_reconnect(self):
        credentials.save_key(self.project, "existing")
        intro = self.launch()
        intro.skip.click()
        self.assertFalse(intro.entry.text())
        intro.skip.click()
        self.ready()
        self.assertIsNone(self.launch())
        self.ready()
        self.assertFalse(self.pet.connected)
        self.check.assert_not_called()
        self.client.assert_not_called()
        self.assertFalse((self.root / storage.MEMORIES).exists())
        before = self.bubbles()
        self.panel.entry.setText("草稿")
        dialog = SettingsDialog(self.pet)
        dialog.show()

        def connect():
            page = dialog.findChild(IntroDialog)
            if page:
                QTimer.singleShot(3000, page, page.reject)
                page.entry.setText("new-key")
                page.go.click()

        QTimer.singleShot(0, dialog, connect)
        dialog.connection.click()
        self.ready()
        self.check.assert_called_once_with("new-key")
        self.assertEqual(self.client.call_args.kwargs["api_key"], "new-key")
        self.assertTrue(self.pet.connected)
        self.assertFalse(onboarding.local_only(self.root))
        self.assertEqual(self.bubbles(), before)
        self.assertEqual(self.panel.entry.text(), "草稿")
        self.assertFalse(self.history.exists())
        self.assertIsNone(read_record(self.root / storage.TIME_STATS)["first_meeting"])
        self.generate.assert_not_called()

    def test_old_profile_keeps_first_meeting_and_bypasses_intro(self):
        path = self.root / storage.TIME_STATS
        storage.save_json(path, {"version": 1, "first_meeting": "2026-01-05"})
        self.assertIsNone(self.launch())
        self.ready()
        self.assertEqual(read_record(path)["first_meeting"], "2026-01-05")
        self.check.assert_not_called()
        self.generate.assert_not_called()

    def test_skip_while_checking_never_uses_late_result(self):
        release = Event()
        self.addCleanup(release.set)
        self.check.side_effect = lambda _: "" if release.wait(4) else "超时"
        intro = self.launch()
        intro.skip.click()
        intro.entry.setText("skip-me")
        intro.go.click()
        previous = intro.check
        finished = Event()
        previous.finished.connect(lambda _: finished.set())
        intro.skip.click()
        self.ready()
        release.set()
        self.wait(finished.is_set)
        self.assertFalse(self.pet.connected)
        self.assertFalse((self.project / ".env").exists())
        self.assertIsNone(read_record(self.root / storage.TIME_STATS)["first_meeting"])
        self.generate.assert_not_called()

    def test_incomplete_reply_does_not_create_an_anniversary_or_repeat_on_restart(self):
        self.generate.return_value = SimpleNamespace(choices=[], usage=None)
        intro = self.launch()
        intro.skip.click()
        intro.entry.setText("demo")
        intro.go.click()
        self.ready()
        self.assertIsNone(read_record(self.root / storage.TIME_STATS)["first_meeting"])
        self.assertFalse(self.history.exists())
        self.assertIsNone(self.launch())
        self.ready()
        self.generate.assert_called_once()

    def test_save_error_can_retry_without_exposing_key(self):
        intro = self.launch()
        intro.skip.click()
        intro.entry.setText("test-secret")
        with patch.object(credentials, "save_key", side_effect=OSError("test-secret")):
            intro.go.click()
            self.wait(intro.error.isVisible)
        self.assertNotIn("test-secret", intro.error.text())
        self.assertTrue(intro.go.isEnabled())
        self.assertIsNone(self.pet.worker.thread)
        intro.go.click()
        self.ready()
        self.generate.assert_called_once()

    def test_failed_validation_preserves_old_key_and_resumes_after_restart(self):
        credentials.save_key(self.project, "old-key")
        self.check.return_value = credentials.BALANCE
        intro = self.launch()
        intro.entry.setText("小月")
        intro.go.click()
        intro.entry.setText("replacement")
        intro.go.click()
        self.wait(intro.error.isVisible)
        self.assertEqual(intro.error.text(), credentials.BALANCE)
        self.assertTrue(intro.go.isEnabled())
        intro.reject()
        self.assertFalse(intro.entry.text())
        resumed = self.launch()
        self.assertEqual(resumed.step, "connect")
        self.assertFalse(resumed.entry.text())
        self.assertEqual(credentials.read_key(self.project), "old-key")
        self.client.assert_not_called()

    def test_cancelled_check_cannot_overwrite_key_or_send_late_hello(self):
        release = Event()
        self.addCleanup(release.set)
        self.check.side_effect = lambda _: "" if release.wait(4) else "超时"
        intro = self.launch()
        intro.skip.click()
        intro.entry.setText("cancelled")
        intro.go.click()
        late = Event()
        previous = intro.check
        previous.finished.connect(lambda _: late.set())
        intro.reject()
        self.pet.show_panel()
        release.set()
        self.wait(late.is_set)
        self.app.processEvents()
        self.assertTrue(intro.isVisible())
        self.assertEqual(onboarding.begin(self.root), "connect")
        self.assertFalse((self.project / ".env").exists())
        self.assertIsNone(self.pet.worker.thread)
        self.generate.assert_not_called()
