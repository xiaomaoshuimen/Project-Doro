"""用临时目录测试启动偏好和迁移目录共同保存，不启动桌宠。"""
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox
from services import config, history_store, storage
from ui.settings.history import HistoryPage


class HistoryPreferencesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.pet = Mock(settings=self.root / storage.PET_SETTINGS)
        self.page = self.open_page()
        self.idle = self.enterContext(patch("ui.settings.history.require_idle"))
        self.ask = self.enterContext(patch.object(QMessageBox, "question", return_value=QMessageBox.Yes))

    def open_page(self):
        page = HistoryPage(self.pet)
        self.addCleanup(page.deleteLater)
        return page

    def test_default_cancel_and_change_only_the_selected_option(self):
        self.assertEqual(self.page.startup.currentText(), "继续上次对话")
        self.page.startup.setCurrentText("新建对话")
        self.assertFalse(self.page.clear_button.isEnabled())
        self.page.cancel()
        self.assertFalse((self.root / storage.CONFIG).exists())
        page = self.open_page()
        self.assertIs(page.startup.currentData(), True)
        page.startup.setCurrentIndex(1)
        # 另一个模块在设置页打开后改动了配置。
        config.update_option(self.root, "initiative", "enabled", True)
        page.save()
        self.assertTrue(config.load_config(self.root)["initiative"]["enabled"])
        restored = self.open_page()
        self.assertEqual(restored.startup.currentText(), "新建对话")
        restored.startup.setCurrentIndex(0)
        restored.save()
        self.assertTrue(config.load_config(self.root)["history"]["resume_on_start"])
        self.assertFalse((self.root / storage.HISTORY).exists())
        self.idle.assert_not_called()
        self.ask.assert_not_called()

    def test_cancel_or_failed_move_leaves_startup_unchanged(self):
        self.page.startup.setCurrentIndex(1)
        self.page.select(self.root / "尚不存在")
        self.ask.return_value = QMessageBox.No
        self.assertIs(self.page.save(), False)
        self.ask.return_value = QMessageBox.Yes
        with self.assertRaises(OSError):
            self.page.save()
        self.assertFalse((self.root / storage.CONFIG).exists())
        self.assertEqual(history_store.history_path(self.root).parent, self.root)

    def test_after_successful_move_a_failed_preference_save_can_be_retried_alone(self):
        folder = self.root / "新位置"
        folder.mkdir()
        self.page.select(folder)
        self.page.startup.setCurrentIndex(1)
        with patch.object(config, "update_option", side_effect=OSError):
            with self.assertRaisesRegex(ValueError, "已切换到新位置.*启动选项未保存"):
                self.page.save()
        self.assertEqual(history_store.active_path(self.root).parent, folder)
        self.assertEqual(self.page.current, folder)
        self.assertEqual(self.page.address.text(), str(folder / storage.HISTORY))
        self.assertTrue(config.load_config(self.root)["history"]["resume_on_start"])
        self.page.save()
        self.ask.assert_called_once()
        self.assertFalse(config.load_config(self.root)["history"]["resume_on_start"])
