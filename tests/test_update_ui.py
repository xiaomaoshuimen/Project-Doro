"""桌面更新流程。只用临时数据、模拟清单和模拟安装助手。"""
import os
import time
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, current_thread, main_thread
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from services import update_install, updates
from ui.desktop import Pet
from ui.pet_worker import ChatWorker


class UpdateUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyle("Fusion")
        if cls.app.platformName() == "offscreen":
            QFontDatabase.addApplicationFont("C:/Windows/Fonts/msyh.ttc")
        cls.app.setFont(QFont("Microsoft YaHei UI", 10))

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.file = self.root / "Doro-Setup.exe"
        self.release = updates.Release("1.2.3", "1. 新增功能\n2. <b>原样显示</b>", True,
                                       43_093_643, "0" * 64)
        self.configured = self.enterContext(patch.object(updates, "configured", return_value=True))
        self.due = self.enterContext(patch.object(updates, "due", return_value=False))
        self.check = self.enterContext(patch.object(updates, "check", return_value=self.release))
        self.download = self.enterContext(patch.object(updates, "download", return_value=self.file))
        self.snooze = self.enterContext(patch.object(updates, "snooze"))
        self.available = self.enterContext(patch.object(update_install, "available", return_value=True))
        self.launch = self.enterContext(patch.object(update_install, "launch"))
        self.quit = self.enterContext(patch.object(QApplication, "quit"))
        self.quiet = self.enterContext(patch("ui.desktop.quiet", return_value=False))
        self.worker = ChatWorker()
        self.worker.started = True
        self.pet = Pet(self.worker, self.root / "pet_settings.json")
        self.addCleanup(self.dispose)
        self.pet.show()
        self.pet.panel.dialogue.answered("就绪")
        self.panel = self.pet.panel
        self.ctrl = self.pet.updater
        self.app.processEvents()

    def dispose(self):
        self.pet.shutdown()
        self.pet.hide()
        self.app.processEvents()
        self.panel.deleteLater()
        self.pet.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def wait(self, condition):
        until = time.monotonic() + 4
        while time.monotonic() < until:
            self.app.processEvents()
            if condition():
                return
            QTest.qWait(5)
        self.fail("等待异步更新超时")

    def open(self):
        menu = self.pet.make_menu()
        next(action for action in menu.actions() if action.text() == "检查更新").trigger()
        menu.deleteLater()
        self.wait(lambda: self.ctrl.dialog and not self.ctrl.operation)
        return self.ctrl.dialog

    def test_automatic_check_starts_only_on_configured_installed_desktop_after_intro(self):
        self.available.return_value = False
        self.ctrl.start()
        self.assertFalse(self.ctrl.timer.isActive())
        self.available.return_value = True
        self.configured.return_value = False
        self.ctrl.start()
        self.assertFalse(self.ctrl.timer.isActive())
        self.configured.return_value = True
        with patch.object(self.pet, "intro", object()):
            self.ctrl.start()
            self.assertFalse(self.ctrl.timer.isActive())
            self.assertNotIn("检查更新", [a.text() for a in self.pet.make_menu().actions()])
        self.ctrl.start()
        self.assertTrue(self.ctrl.timer.isActive())
        self.ctrl.tick()
        self.check.assert_not_called()
        self.due.return_value = True
        self.ctrl.tick()
        self.wait(lambda: bool(self.pet.hint))
        self.check.assert_called_once_with(self.root)
        self.assertIsNone(self.ctrl.dialog)

    def test_important_bubble_respects_quiet_hours_chat_draft_busy_and_current_hints(self):
        self.ctrl.pending = self.release
        self.quiet.return_value = True
        self.ctrl.tick()
        self.assertFalse(self.pet.hint)
        self.quiet.return_value = False
        self.panel.show()
        self.ctrl.tick()
        self.assertFalse(self.pet.hint)
        self.panel.hide()
        self.panel.entry.setText("先等等")
        self.ctrl.tick()
        self.assertFalse(self.pet.hint)
        self.panel.entry.clear()
        with patch.object(self.pet.awareness, "can_contact", return_value=False):
            self.ctrl.tick()
            self.assertFalse(self.pet.hint)
        self.pet.notify("有话想和你说")
        self.ctrl.tick()
        self.assertEqual(self.pet.hint, "有话想和你说")
        self.pet.notify("")
        self.ctrl.tick()
        self.assertIn("重要", self.pet.hint)
        QTest.mouseClick(self.pet, Qt.LeftButton, pos=self.pet.hint_bubble.body.center().toPoint())
        self.assertTrue(self.ctrl.dialog.isVisible())
        self.assertEqual(self.ctrl.dialog.notes.toPlainText(), self.release.notes)
        self.assertIn("v1.2.3", self.ctrl.dialog.version.text())
        self.assertFalse(self.panel.isVisible())
        self.assertEqual(self.panel.bubbles.count(), 0)
        self.ctrl.dialog.cancel.click()
        self.snooze.assert_called_once_with(self.root, self.release)
        self.ctrl.tick()
        self.assertFalse(self.pet.hint)
        self.check.assert_not_called()
        self.download.assert_not_called()

    def test_ordinary_release_waits_for_idle_and_replaced_hint_is_not_actionable(self):
        self.ctrl.pending = replace(self.release, important=False)
        self.ctrl.tick()
        self.assertFalse(self.pet.hint)
        self.ctrl.idle_since -= 150
        self.panel.entry.setText("把我的话说完")
        self.panel.entry.clear()
        self.ctrl.tick()
        self.assertFalse(self.pet.hint)
        self.ctrl.idle_since -= 150
        self.ctrl.tick()
        self.assertTrue(self.pet.hint)
        point = self.pet.hint_bubble.body.center().toPoint()
        QTest.mousePress(self.pet, Qt.LeftButton, pos=point)
        self.pet.notify("我回复啦")
        QTest.mouseRelease(self.pet, Qt.LeftButton, pos=point)
        self.assertIsNone(self.ctrl.dialog)

    def test_manual_without_channels_preserves_hidden_source_and_never_installs(self):
        self.pet.hide()
        self.configured.return_value = False
        dlg = self.open()
        self.check.assert_not_called()
        self.assertIn("暂未配置", dlg.message.text())
        self.assertIn(updates.current_version(), dlg.version.text())
        self.assertTrue(dlg.isVisible())
        dlg.reject()
        self.configured.return_value = True
        self.available.return_value = False
        dlg = self.open()
        self.check.assert_called_once_with(self.root, manual=True)
        self.assertFalse(dlg.action.isVisible())
        self.assertEqual(dlg.notes.toPlainText(), self.release.notes)
        self.assertFalse(self.pet.isVisible())
        self.download.assert_not_called()
        self.launch.assert_not_called()

    def test_manual_check_failure_retries_without_revealing_raw_errors(self):
        self.check.side_effect = [OSError("private-path"), None]
        dlg = self.open()
        self.assertNotIn("private-path", dlg.message.text())
        self.assertEqual(dlg.action.text(), "重新检查")
        dlg.action.click()
        self.wait(lambda: "最新版本" in dlg.heading.text())
        self.assertFalse(dlg.action.isVisible())
        self.download.assert_not_called()

    def test_drafts_ime_pending_paused_and_inflight_messages_prevent_restart(self):
        dlg = self.open()
        self.panel.entry.setText("我的草稿")
        dlg.action.click()
        self.assertEqual(self.panel.entry.text(), "我的草稿")
        self.panel.entry.clear()
        self.panel.entry.preedit = True
        dlg.action.click()
        self.panel.entry.preedit = False
        self.panel.dialogue.accept("等等")
        dlg.action.click()
        self.panel.dialogue.expire()
        self.panel.dialogue.accept("等一等")
        dlg.action.click()
        self.panel.dialogue.flush()
        dlg.action.click()
        self.assertTrue(self.panel.busy)
        self.download.assert_not_called()
        self.launch.assert_not_called()

    def pause_download(self):
        resume = Event()
        self.addCleanup(resume.set)

        def transfer(root, release, progress, cancelled):
            progress(42, 100)
            resume.wait(3)
            if cancelled():
                raise updates.UpdateCancelled()
            return self.file

        self.download.side_effect = transfer
        dlg = self.open()
        dlg.action.click()
        self.wait(lambda: dlg.progress.value() == 42)
        return dlg, resume

    def test_cancel_transfer_never_exits_or_installs(self):
        dlg, resume = self.pause_download()
        dlg.cancel.click()
        resume.set()
        self.wait(lambda: not self.ctrl.operation)
        self.assertIsNone(self.ctrl.dialog)
        self.launch.assert_not_called()
        self.quit.assert_not_called()

    def test_typing_mid_download_requires_explicit_restart_after_draft_cleared(self):
        dlg, resume = self.pause_download()
        self.panel.entry.setText("稍等")
        self.panel.entry.clear()
        resume.set()
        self.wait(lambda: dlg.action.text() == "重启安装")
        self.launch.assert_not_called()
        self.panel.entry.setText("又想起点什么")
        dlg.action.click()
        self.launch.assert_not_called()
        self.panel.entry.clear()
        dlg.action.click()
        self.wait(lambda: self.quit.called)
        self.download.assert_called_once()
        self.launch.assert_called_once_with(self.file, self.release)

    def test_success_hands_off_on_worker_thread_and_locks_input_before_exiting(self):
        resume = Event()
        self.addCleanup(resume.set)
        threads = []

        def launch(path, release):
            threads.append(current_thread())
            resume.wait(3)

        self.launch.side_effect = launch
        dlg = self.open()
        dlg.action.click()
        self.wait(lambda: bool(threads))
        self.assertIsNot(threads[0], main_thread())
        self.assertFalse(self.panel.isEnabled())
        self.pet.show_panel()
        self.assertFalse(self.panel.isVisible())
        dlg.close()
        self.assertTrue(dlg.isVisible())
        self.quit.assert_not_called()
        resume.set()
        self.wait(lambda: self.quit.called)
        self.launch.assert_called_once_with(self.file, self.release)

    def test_install_error_restores_input_and_keeps_desktop_running(self):
        self.launch.side_effect = OSError("hidden-path")
        dlg = self.open()
        dlg.action.click()
        self.wait(lambda: not self.ctrl.operation)
        self.assertTrue(self.panel.isEnabled())
        self.assertIn("没有启动", dlg.message.text())
        self.assertNotIn("hidden-path", dlg.message.text())
        self.assertTrue(dlg.action.isEnabled())
        self.assertIsNone(QApplication.activeModalWidget())
        self.quit.assert_not_called()

    def test_invalid_download_does_not_start_installation(self):
        self.download.side_effect = updates.UpdateError("签名校验失败。")
        dlg = self.open()
        dlg.action.click()
        self.wait(lambda: not self.ctrl.operation)
        self.assertIn("签名校验失败", dlg.message.text())
        self.launch.assert_not_called()
        self.quit.assert_not_called()
