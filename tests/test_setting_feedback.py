"""离屏设置页使用临时图片、临时目录和桌宠替身。"""
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QMessageBox, QWidget

from ui.settings import background
from ui.settings.appearance import SizeControl
from ui.settings.window import SettingsDialog


class SettingFeedbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.pet = QWidget()
        self.addCleanup(self.pet.deleteLater)
        self.pet.settings = self.root / "pet.json"
        self.pet.clearing_history = None
        self.pet.art = QPixmap(48, 48)
        self.pet.art.fill(Qt.blue)
        self.pet.panel = QWidget(self.pet)
        self.pet.panel.face = QLabel(self.pet.panel)
        self.pet.panel.face.setPixmap(self.pet.art)
        self.pet.panel.background = None
        self.pet.size_name = "标准"
        self.pet.set_size = lambda name, save: setattr(self.pet, "size_name", name)
        self.pet.move_with_panel = Mock()
        self.pet.save_settings = Mock(return_value=True)
        self.pet.react = Mock()
        self.warning = self.enterContext(patch.object(QMessageBox, "warning"))

    def open(self, page_type):
        dialog = SettingsDialog(self.pet)
        self.addCleanup(dialog.deleteLater)
        dialog.open_page("测试", page_type)
        dialog.show()
        return dialog

    def choose(self, dialog, color=Qt.blue):
        image = QImage(80, 80, QImage.Format_RGB32)
        image.fill(color)
        source = self.root / "picture.png"
        self.assertTrue(image.save(str(source)))
        with patch.object(background.QFileDialog, "getOpenFileName", return_value=(str(source), "")):
            dialog.page.choose()

    def test_resize_is_announced_only_after_release_and_persistence(self):
        size = SizeControl(self.pet)
        self.addCleanup(size.deleteLater)
        for percent, event in [(128, "larger"), (80, "smaller")]:
            with self.subTest(percent=percent):
                size.slider.setSliderDown(True)
                size.slider.setValue(146)
                size.slider.setValue(percent)
                self.pet.react.assert_not_called()
                order = []
                self.pet.save_settings.side_effect = lambda: order.append("写入") or True
                self.pet.react.side_effect = order.append
                size.slider.setSliderDown(False)
                self.assertEqual(order, ["写入", event])
                self.pet.react.reset_mock()

    def test_cancel_error_and_restored_slider_are_silent(self):
        self.pet.size_name = "小巧"
        size = SizeControl(self.pet)
        self.addCleanup(size.deleteLater)
        start = size.slider.value()
        size.slider.setSliderDown(True)
        size.slider.setValue(124)
        size.slider.setValue(start)
        size.slider.setSliderDown(False)
        self.pet.save_settings.assert_not_called()
        self.assertEqual(self.pet.size_name, "小巧")
        self.pet.save_settings.return_value = False
        size.slider.setValue(141)
        self.assertEqual(size.slider.value(), start)
        self.assertEqual(self.pet.size_name, "小巧")
        self.pet.react.assert_not_called()

    def test_background_selection_and_restore_only_after_real_changes(self):
        dialog = self.open(background.BackgroundPage)
        self.choose(dialog)
        self.pet.react.assert_not_called()
        dialog.save()
        self.pet.react.assert_called_once_with("background")
        self.pet.react.reset_mock()
        dialog = self.open(background.BackgroundPage)
        self.choose(dialog)
        dialog.page.blur.setValue(4)
        dialog.page.blur.setValue(0)
        dialog.save()
        self.pet.react.assert_not_called()
        dialog = self.open(background.BackgroundPage)
        dialog.page.restore()
        dialog.save()
        self.pet.react.assert_called_once_with("background")
        self.pet.react.reset_mock()
        dialog = self.open(background.BackgroundPage)
        dialog.page.restore()
        dialog.save()
        self.pet.react.assert_not_called()

    def test_background_cancel_failed_save_and_retry(self):
        dialog = self.open(background.BackgroundPage)
        self.choose(dialog)
        dialog.reject()
        self.assertIsNone(self.pet.panel.background)
        dialog = self.open(background.BackgroundPage)
        self.choose(dialog, Qt.yellow)
        with patch.object(background.storage, "save_json", side_effect=OSError):
            dialog.save()
        self.warning.assert_called_once()
        self.pet.react.assert_not_called()
        self.assertFalse(dialog.result())
        dialog.save()
        self.assertEqual(dialog.result(), QDialog.Accepted)
        self.pet.react.assert_called_once_with("background")
        self.pet.react.reset_mock()
        dialog = self.open(background.BackgroundPage)
        dialog.page.transparency.setValue(46)
        dialog.save()
        self.pet.react.assert_called_once_with("background")
