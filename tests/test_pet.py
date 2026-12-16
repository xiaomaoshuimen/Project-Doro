"""桌宠离线测试。临时数据和模拟模型与平时聊天隔离。"""
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QFont, QFontDatabase, QIcon
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

import billing
import main
import pet
from pet_worker import ChatWorker


class TestPet(unittest.TestCase):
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
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.history = self.root / "history.json"
        self.enterContext(patch.object(main, "HISTORY_FILE", self.history))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / "stats.json"))
        self.enterContext(patch.object(main, "create_client", return_value=Mock()))
        self.enterContext(patch.object(main, "start_auto_update", return_value=Event()))
        self.enterContext(patch.object(main, "get_current_price", return_value=(None, "", None, "")))
        self.model = self.enterContext(patch.object(main, "generate_reply", return_value=("收到啦", None, [])))
        self.worker = ChatWorker()
        self.pet = pet.Pet(self.worker, self.root / "settings.json")
        self.addCleanup(self.dispose)
        self.panel = self.pet.panel
        self.pet.show()
        self.app.processEvents()

    def dispose(self):
        self.pet.shutdown()
        self.pet.hide()
        self.app.processEvents()
        self.panel.deleteLater()
        self.pet.deleteLater()

    def wait(self, condition):
        end = time.monotonic() + 4
        while time.monotonic() < end:
            self.app.processEvents()
            if condition():
                return
            time.sleep(.01)
        self.fail("等待界面响应超时")

    def start(self):
        self.worker.start()
        self.wait(lambda: not self.panel.busy)
        self.pet.show_panel()

    def send(self, text):
        self.assertTrue(self.panel.send(text))
        self.wait(lambda: not self.panel.busy)
        bubbles = self.panel.bubbles
        return bubbles.itemAt(bubbles.count()-1).widget().toPlainText()

    def test_desktop_icon_and_sprite(self):
        self.assertFalse(self.pet.art.isNull())
        self.assertTrue(self.pet.art.hasAlphaChannel())
        icon = QIcon(str(pet.ART.with_suffix(".ico")))
        self.assertFalse(icon.pixmap(32, 32).isNull())
        self.assertTrue(self.pet.grab().hasAlphaChannel())

    def test_click_drag_and_preferences(self):
        point = self.pet.rect().center()
        QTest.mouseClick(self.pet, Qt.LeftButton, pos=point)
        self.assertTrue(self.panel.isVisible())
        QTest.keyClick(self.panel.entry, Qt.Key_Escape)
        self.assertFalse(self.panel.isVisible())
        old = self.pet.pos()
        QTest.mousePress(self.pet, Qt.LeftButton, pos=point)
        QTest.mouseMove(self.pet, point-QPoint(36, 30))
        QTest.mouseRelease(self.pet, Qt.LeftButton, pos=point)
        self.assertNotEqual(old, self.pet.pos())
        self.assertFalse(self.panel.isVisible())
        self.pet.toggle_motion()
        self.pet.set_size("小巧")
        prefs = pet.read_settings(self.pet.settings)
        self.assertEqual(prefs, dict(size="小巧", motion=False, x=self.pet.x(), y=self.pet.y()))
        self.assertFalse(self.pet.timer.isActive())

    def test_screen_edges(self):
        area = self.pet.screen().availableGeometry()
        self.pet.show_panel()
        for pos in [area.topLeft(), area.bottomRight(), area.bottomLeft(), area.topRight()]:
            self.pet.move_with_panel(pos)
            self.assertTrue(area.contains(self.pet.geometry()))
            self.assertTrue(area.contains(self.panel.geometry()))
        self.assertEqual(pet.clamp(QPoint(9, -800), QSize(200, 300),
                                   QRect(-1000, -500, 1000, 600)), QPoint(-200, -500))

    def test_enter_draft_and_collapse(self):
        self.start()
        self.panel.entry.setText("你好")
        QTest.keyClick(self.panel.entry, Qt.Key_Return)
        self.assertTrue(self.panel.busy)
        self.assertFalse(self.panel.send("重复发送"))
        self.panel.entry.setText("还没发的草稿")
        self.panel.hide()
        self.wait(lambda: self.pet.unread)
        self.pet.show_panel()
        self.assertFalse(self.pet.unread)
        self.assertEqual(self.panel.entry.text(), "还没发的草稿")
        self.assertEqual(self.model.call_count, 1)
        self.assertEqual([r["content"] for r in main.load_history()], ["你好", "收到啦"])
        self.assertIn("你好", self.send("查看聊天记录"))
        self.assertIn("当前对话", self.send("新建对话 读书"))
        self.assertEqual(self.panel.bubbles.count(), 1)
        self.assertEqual(main.load_history(), [])
        self.assertIn("当前对话", self.send("切换对话 1"))
        self.assertIn("你好", self.send("我刚才说了什么"))
        self.assertEqual(self.model.call_count, 1)

    def test_deletion_confirmation(self):
        self.start()
        self.send("一句测试")
        with patch.object(self.panel, "confirm_delete", return_value=False) as ask:
            self.assertIn("已取消", self.send("清空当前对话"))
            self.assertIn("2 条消息", ask.call_args.args[0])
        self.assertEqual(len(main.load_history()), 2)
        with patch.object(self.panel, "confirm_delete", return_value=True):
            self.assertIn("已删除", self.send("清空当前对话"))
        self.assertEqual(main.load_history(), [])
        self.assertEqual(self.panel.bubbles.count(), 1)
        self.send("记住 我喜欢天文")
        with patch.object(self.panel, "confirm_delete", return_value=False):
            self.assertIn("取消", self.send("忘记 1"))
        self.assertIn("天文", self.send("查看记忆"))
        with patch.object(self.panel, "confirm_delete", return_value=True):
            self.assertIn("已忘记", self.send("忘记 1"))
        self.assertNotIn("我喜欢天文", self.send("查看记忆"))
        self.assertEqual(self.model.call_count, 1)

    def test_modal_defaults_to_cancel(self):
        self.pet.show_panel()
        def press_return():
            box = self.panel.findChild(QMessageBox)
            QTest.keyClick(box, Qt.Key_Return)
        QTimer.singleShot(50, press_return)
        self.assertFalse(self.panel.confirm_delete("模拟一条待删除记录"))

    def test_local_commands_and_no_key(self):
        with patch.object(main, "create_client", return_value=None):
            self.start()
            self.assertIn("本地模式", self.panel.state.text())
            self.assertIn("配置密钥", self.send("你好"))
            self.assertIn("记忆", self.send("记忆帮助"))
            self.assertIn("对话", self.send("对话列表"))
            self.assertFalse(self.history.exists())
            self.assertFalse(self.model.called)

    def test_restart_after_invalid_file(self):
        self.history.write_text("bad-data", encoding="utf8")
        self.worker.start()
        self.wait(lambda: "请重新启动" in self.panel.state.text())
        self.assertEqual(self.history.read_text(encoding="utf8"), "bad-data")
        self.assertTrue(self.panel.isVisible())
        self.assertTrue(self.panel.busy)

    def test_long_and_literal_text(self):
        self.pet.show_panel()
        text = "<img src='file:///missing'>\n" + "好" * 320 + "a" * 100
        self.panel.add(text)
        self.app.processEvents()
        bubble = self.panel.bubbles.itemAt(0).widget()
        self.assertEqual(bubble.toPlainText(), text)
        self.assertEqual(bubble.verticalScrollBar().maximum(), 0)
        bar = self.panel.scroll.verticalScrollBar()
        self.wait(lambda: bar.maximum() > 0)
        self.panel.add("末尾")
        self.wait(lambda: bar.maximum() == bar.value())


if __name__ == "__main__":
    unittest.main()
