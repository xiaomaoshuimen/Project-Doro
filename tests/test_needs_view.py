"""离屏检查需求页。只向聊天窗传入模拟快照，不启动桌宠或聊天线程。"""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontDatabase, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QProgressBar

from ui.pet_ui import ChatPanel


class NeedsViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyle("Fusion")
        if cls.app.platformName() == "offscreen":
            for face in ("msyh", "msyhbd"):
                QFontDatabase.addApplicationFont(f"C:/Windows/Fonts/{face}.ttc")
        cls.app.setFont(QFont("Microsoft YaHei UI", 10))

    def setUp(self):
        face = QPixmap(32, 32)
        face.fill(Qt.transparent)
        self.panel = ChatPanel(face, (0, 0, 1))
        self.addCleanup(self.panel.deleteLater)
        self.addCleanup(self.panel.close)
        self.panel.dialogue.answered("就绪")
        self.submitted = []
        self.panel.submitted.connect(self.submitted.append)
        self.view = self.panel.needs_view
        self.data = dict(
            summary="想尝试一点新东西，聊聊最近看到的那些有趣的小事。",
            items=[dict(name="休息", value=0, stage="正常"),
                   dict(name="社交", value=68, stage="渴望"),
                   dict(name="探索", value=100, stage="受挫"),
                   dict(name="创造", value=42, stage="正常"),
                   dict(name="独处", value=63, stage="适应")],
        )
        self.panel.show()
        self.app.processEvents()

    def display(self, data):
        self.panel.show_page("needs", data)
        self.panel.dialogue.answered("就绪")
        self.app.processEvents()

    def meters(self):
        return [bar for bar in self.view.findChildren(QProgressBar) if bar.isVisible()]

    def test_menu_preserves_draft_and_buffered_message_on_back(self):
        self.assertFalse(self.view.isVisible())
        self.panel.entry.setText("上一句")
        self.panel.submit()
        self.panel.entry.setText("还在写的草稿")
        self.panel.more.click()
        self.panel.menu.items["查看"].click()
        self.panel.menu.items["查看需求"].click()
        self.assertEqual(self.submitted, ["查看需求"])
        self.display(self.data)
        self.assertTrue(self.view.isVisible())
        QTest.mouseClick(self.view.back, Qt.LeftButton)
        self.assertTrue(self.panel.entry.isVisible())
        self.assertEqual(self.panel.entry.text(), "还在写的草稿")
        self.assertEqual(self.panel.dialogue.lines, ["上一句"])
        self.assertEqual(self.panel.bubbles.count(), 1)

    def test_typed_query_displays_five_values_and_esc_returns_without_bubbles(self):
        self.panel.entry.setText("查看需求")
        QTest.keyClick(self.panel.entry, Qt.Key_Return)
        self.assertEqual(self.submitted, ["查看需求"])
        self.display(self.data)
        labels = [x.text() for x in self.view.findChildren(QLabel) if x.isVisible()]
        self.assertIn(self.data["summary"], labels)
        self.assertIn("越高", "".join(labels))
        self.assertEqual(self.view.scroll.verticalScrollBar().maximum(), 0)
        self.assertEqual(self.view.scroll.horizontalScrollBar().maximum(), 0)
        self.assertEqual(len(self.meters()), 5)
        for item, meter in zip(self.data["items"], self.meters()):
            self.assertEqual((meter.minimum(), meter.value(), meter.maximum()), (0, item["value"], 100))
            self.assertIn(item["name"], meter.accessibleName())
            for value in item.values():
                self.assertIn(str(value), labels)
        QTest.keyClick(self.view, Qt.Key_Escape)
        self.assertTrue(self.panel.entry.isVisible())
        self.assertEqual(self.panel.bubbles.count(), 0)

    def test_unreadable_snapshot_replaces_old_values_and_can_recover(self):
        self.display(self.data)
        self.display(None)
        self.assertTrue(self.view.empty.isVisible())
        self.assertIn("无法读取", self.view.empty.text())
        self.assertEqual(self.meters(), [])
        self.data["items"][0]["value"] = 23
        self.display(self.data)
        self.assertFalse(self.view.empty.isVisible())
        self.assertEqual([bar.value() for bar in self.meters()], [23, 68, 100, 42, 63])

    def test_hidden_panel_ignores_late_results(self):
        self.panel.hide()
        self.display(self.data)
        self.panel.show()
        self.assertTrue(self.panel.entry.isVisible())
        self.assertFalse(self.view.isVisible())
