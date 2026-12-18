"""只使用临时文件、测试色块和离屏聊天窗。"""
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter, QPixmap
from PySide6.QtWidgets import QApplication

from ui.pet_ui import ChatPanel
from ui.settings import background


class BackgroundTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        face = QPixmap(64, 64)
        face.fill(Qt.blue)
        self.panel = ChatPanel(face, (0, 0, 1))
        self.addCleanup(self.panel.deleteLater)
        self.pet = SimpleNamespace(panel=self.panel, settings=self.root / "pet.json")
        self.page = background.BackgroundPage(self.pet)
        self.addCleanup(self.page.deleteLater)
        self.saved = self.root / background.FILENAME
        self.source = self.root / "私人背景.png"
        self.image = QImage(800, 400, QImage.Format_RGB32)
        self.image.fill(Qt.red)
        painter = QPainter(self.image)
        painter.fillRect(220, 0, 360, 400, Qt.black)
        painter.end()
        self.image.setText("Comment", "PRIVATE")
        self.assertTrue(self.image.save(str(self.source)))
        self.warning = self.enterContext(patch.object(background.QMessageBox, "warning"))

    def choose(self):
        with patch.object(background.QFileDialog, "getOpenFileName", return_value=(str(self.source), "")):
            self.page.choose()
        self.warning.assert_not_called()

    def test_local_image_formats_and_center_crop(self):
        for suffix in ("png", "jpeg", "webp"):
            with self.subTest(suffix=suffix):
                path = self.source.with_suffix("." + suffix)
                self.assertTrue(self.image.save(str(path)))
                cropped = background.read_picture(path)
                self.assertEqual(cropped.size(), background.SIZE)
                self.assertLess(cropped.pixelColor(5, 5).red(), 10)
                self.assertFalse(cropped.text("Comment"))

    def test_live_preview_only_changes_background(self):
        before = self.panel.grab().toImage()
        self.choose()
        self.page.transparency.setValue(0)
        dark = self.panel.grab().toImage()
        self.assertLess(dark.pixelColor(182, 228).red(), 10)
        self.assertGreater(dark.pixelColor(245, 20).red(), 160)
        self.page.blur.setValue(5)
        cached = self.panel.background.frame
        self.page.transparency.setValue(100)
        self.assertIs(cached, self.panel.background.frame)
        self.assertEqual(self.panel.grab().toImage().pixelColor(182, 228), before.pixelColor(182, 228))
        self.page.cancel()
        self.assertIsNone(self.panel.background)
        self.assertFalse(self.saved.exists())

    def test_save_reload_cancel_and_restore_without_original(self):
        original = self.source.read_bytes()
        self.choose()
        self.page.transparency.setValue(45)
        self.page.blur.setValue(3)
        self.page.save()
        self.assertEqual(self.source.read_bytes(), original)
        saved = self.saved.read_text(encoding="utf-8")
        self.assertNotIn(self.source.name, saved)
        self.source.unlink()
        background.load_background(self.panel, self.root)
        self.assertEqual(self.panel.background.transparency, 45)
        self.assertEqual(self.panel.background.blur, 3)
        self.assertFalse(self.panel.background.image.text("Comment"))
        self.page.transparency.setValue(90)
        self.page.restore()
        self.assertIsNone(self.panel.background)
        self.page.cancel()
        self.assertEqual(self.panel.background.transparency, 45)
        self.assertEqual(self.saved.read_text(encoding="utf-8"), saved)
        self.page.restore()
        self.page.save()
        self.assertEqual(json.loads(self.saved.read_bytes()), {})
        background.load_background(self.panel, self.root)
        self.assertIsNone(self.panel.background)

    def test_bad_image_and_failed_save_keep_previous_choice(self):
        self.choose()
        self.page.save()
        previous = self.saved.read_bytes()
        self.source.write_bytes(b"invalid")
        with patch.object(background.QFileDialog, "getOpenFileName", return_value=(str(self.source), "")):
            self.page.choose()
        self.warning.assert_called_once()
        self.assertNotIn(self.source.name, str(self.warning.call_args))
        self.assertIsNotNone(self.panel.background)
        self.page.restore()
        with patch.object(background.storage, "save_json", side_effect=OSError):
            with self.assertRaises(OSError):
                self.page.save()
        self.page.cancel()
        self.assertIsNotNone(self.panel.background)
        self.assertEqual(self.saved.read_bytes(), previous)

    def test_corrupted_data_falls_back_without_overwriting(self):
        for data in (b"bad", b'{"png":"!","transparency":20,"blur":0}', b"[]", b'{"blur":300}'):
            with self.subTest(data=data):
                self.saved.write_bytes(data)
                background.load_background(self.panel, self.root)
                self.assertIsNone(self.panel.background)
                self.page.save()
                self.assertEqual(self.saved.read_bytes(), data)
