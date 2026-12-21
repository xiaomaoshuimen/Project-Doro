"""临时桌宠的对话框行为。测试不打开用户文件，也不操作真实桌面。"""
import unittest
from contextlib import closing
from unittest.mock import patch

from tests import test_pet as desktop
from PySide6.QtCore import QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QScreen
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox

from ui import dialog_position
from ui.explore_view import DouyinDialog
from ui.settings.background import BackgroundPage
from ui.settings.window import SettingsDialog


class DialogTests(unittest.TestCase):
    setUpClass = classmethod(desktop.TestPet.setUpClass.__func__)
    setUp = desktop.TestPet.setUp
    dispose = desktop.TestPet.dispose

    def test_nested_dialog_stays_by_pet_and_avoids_open_windows(self):
        area = self.pet.screen().availableGeometry()
        self.pet.move(area.topLeft() + QPoint(30, 30))
        self.pet.show_panel()
        self.panel.move(area.right() - self.panel.width(), area.top())
        outer = QDialog(self.panel)
        outer.setFixedSize(120, 80)
        outer.show()
        self.app.processEvents()
        outer.move(area.right() - 160, area.bottom() - 110)
        near = QDialog(self.pet)
        near.setFixedSize(110, 90)
        near.show()
        self.app.processEvents()
        popup = QDialog(outer)
        popup.setFixedSize(110, 90)
        popup.show()
        self.app.processEvents()
        frame = popup.frameGeometry()
        for window in (self.pet, self.panel, outer, near):
            self.assertFalse(frame.intersects(window.frameGeometry()))
        self.assertTrue(frame.intersects(self.pet.frameGeometry().adjusted(-11, -11, 11, 11)))
        self.assertTrue(area.contains(frame))
        popup.reject()
        near.reject()
        outer.reject()

    def test_sharing_window_avoids_pet_and_open_chat(self):
        self.pet.show_panel()
        self.pet.explorer.show()
        page = self.pet.explorer.page
        self.pet.explorer.share_douyin()
        self.app.processEvents()
        popup = self.pet.explorer.sharing
        self.assertIsInstance(popup, DouyinDialog)
        self.assertTrue(popup.isVisible())
        self.assertTrue(popup.windowFlags() & Qt.WindowStaysOnTopHint)
        area = self.pet.screen().availableGeometry()
        self.assertTrue(area.contains(popup.frameGeometry()))
        self.assertFalse(popup.frameGeometry().intersects(self.pet.frameGeometry()))
        # 位置取决于离屏测试屏幕的实际宽度。
        if area.width() >= self.panel.width() + self.pet.width() + popup.frameGeometry().width() + 50:
            self.assertFalse(popup.frameGeometry().intersects(self.panel.frameGeometry()))
        popup.reject()
        self.assertTrue(page.isVisible())
        self.assertIsNone(self.pet.explorer.sharing)

    def test_settings_and_nested_confirmation_use_actual_frames(self):
        self.assertFalse(self.panel.isVisible())
        settings = SettingsDialog(self.pet)
        self.addCleanup(settings.reject)
        settings.show()
        self.app.processEvents()
        self.assertFalse(settings.frameGeometry().intersects(self.pet.frameGeometry()))
        self.assertTrue(settings.windowFlags() & Qt.WindowStaysOnTopHint)
        box = QMessageBox(settings)
        box.setText("测试确认")
        box.setStandardButtons(QMessageBox.Cancel)
        box.open()
        self.app.processEvents()
        self.assertTrue(box.windowFlags() & Qt.WindowStaysOnTopHint)
        self.assertTrue(box.screen().availableGeometry().contains(box.frameGeometry()))
        self.assertFalse(box.frameGeometry().intersects(self.pet.frameGeometry()))
        box.reject()
        settings.close()
        self.app.processEvents()
        self.assertFalse(self.panel.isVisible())

    def test_settings_borrow_chat_space_until_saved_cancelled_or_closed(self):
        # 只模拟工作区大小，实际桌宠、聊天窗和设置窗仍由 Qt 布局。
        area = QRect(0, 0, 1500, 900)
        self.enterContext(patch.object(QScreen, "availableGeometry", return_value=area))
        self.pet.move(area.width() - self.pet.width(), area.height() - self.pet.height())
        self.pet.show_panel()
        self.panel.entry.setText("还没发完的草稿")
        self.app.processEvents()
        original = self.panel.frameGeometry()
        body = self.pet.frameGeometry()
        for action in ("保存", "取消", "Esc", "关闭"):
            with self.subTest(action=action), closing(SettingsDialog(self.pet)) as settings:
                self.addCleanup(settings.deleteLater)
                settings.open()
                self.app.processEvents()
                self.assertNotEqual(self.panel.frameGeometry(), original)
                settings.open_page("聊天背景", BackgroundPage)
                self.app.processEvents()
                popup = settings.frameGeometry()
                self.assertTrue(self.panel.isVisible())
                self.assertTrue(area.contains(popup) and area.contains(self.panel.frameGeometry()))
                self.assertTrue(popup.intersects(body.adjusted(-11, -11, 11, 11)))
                self.assertFalse(popup.intersects(body))
                self.assertFalse(popup.intersects(self.panel.frameGeometry()))
                self.assertFalse(self.panel.frameGeometry().intersects(body))
                if action == "保存":
                    settings.apply.click()
                elif action == "取消":
                    settings.cancel_button.click()
                elif action == "Esc":
                    QTest.keyClick(settings, Qt.Key_Escape)
                else:
                    child = QDialog(settings)
                    child.open()
                    self.app.processEvents()
                    child.reject()
                    self.app.processEvents()
                    self.assertNotEqual(self.panel.frameGeometry(), original)
                    settings.close()
                self.app.processEvents()
                self.assertFalse(settings.isVisible())
                self.assertEqual(settings.result(), QDialog.Accepted if action == "保存" else QDialog.Rejected)
                self.assertEqual(self.pet.frameGeometry(), body)
                self.assertEqual(self.panel.frameGeometry(), original)
                self.assertTrue(self.panel.isVisible())
                self.assertEqual(self.panel.entry.text(), "还没发完的草稿")

    def test_queued_placement_does_not_restore_cancelled_or_unrelated_dialogs(self):
        with patch.object(dialog_position, "_ensure_visible") as restore:
            popup = QDialog(self.pet)
            popup.open()
            popup.reject()
            unrelated = QDialog()
            unrelated.show()
            self.app.processEvents()
            self.assertFalse(popup.isVisible())
            self.assertFalse(unrelated.windowFlags() & Qt.WindowStaysOnTopHint)
            unrelated.close()
            restore.assert_not_called()

    def test_native_hidden_state_is_checked_only_for_the_open_window(self):
        popup = QDialog(self.pet)
        popup.show()
        self.app.processEvents()
        with patch.object(dialog_position.sys, "platform", "win32"), \
                patch.object(dialog_position.QApplication, "platformName", return_value="windows"), \
                patch("ctypes.windll", create=True) as windows:
            api = windows.user32
            api.IsWindowVisible.return_value = 0
            self.pet.dialogs._shown(popup)
            self.assertEqual(api.ShowWindow.call_count, 1)
            self.assertEqual(api.ShowWindow.call_args.args[0].value, int(popup.winId()))
            api.IsWindowVisible.return_value = 1
            self.pet.dialogs._shown(popup)
            popup.reject()
            self.pet.dialogs._shown(popup)
            self.assertEqual(api.ShowWindow.call_count, 1)

    def test_file_choice_is_managed_and_cancellation_starts_nothing(self):
        self.pet.show_panel()
        self.pet.explorer.show()
        observed = []
        def cancel():
            popup = self.app.activeModalWidget()
            if isinstance(popup, QFileDialog):
                observed.append((popup.testOption(QFileDialog.DontUseNativeDialog),
                                 bool(popup.windowFlags() & Qt.WindowStaysOnTopHint)))
            if popup:
                popup.reject()
        QTimer.singleShot(25, cancel)
        self.pet.explorer.choose_video("local", "")
        self.assertEqual(observed, [(True, True)])
        self.assertFalse(self.pet.explorer.busy)
