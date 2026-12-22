"""离屏操作聊天菜单，检查位置、键盘操作和数据边界。"""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ui.chat_menu import placement
from ui.pet_ui import ChatPanel


class PlacementTests(unittest.TestCase):
    def test_both_cards_fit_and_avoid_pet_and_chat_on_each_side(self):
        for x in (-1920, 0, 1600):
            area = QRect(x, -90, 1440, 880)
            for on_left in (True, False):
                pet = QRect(x if on_left else x + 1240, 465, 200, 310)
                panel = QRect(x + (204 if on_left else 873), 310, 364, 458)
                a, b, single = placement(area, panel, pet, panel.topRight(),
                                         QSize(152, 169), QSize(164, 408))
                self.assertFalse(single)
                self.assertEqual(a.x() < b.x(), on_left)
                self.assertFalse(a.intersects(b))
                for box in a, b:
                    self.assertTrue(area.contains(box.adjusted(-10, -10, 10, 10)))
                    self.assertFalse(box.intersects(pet))
                    self.assertFalse(box.intersects(panel))

    def test_limited_height_and_width_use_available_area(self):
        for width in (260, 360, 610):
            area = QRect(100, 0, width, 280)
            main, child, single = placement(area, area, QRect(), area.topRight(),
                                            QSize(152, 169), QSize(164, 408))
            self.assertTrue(area.contains(main) and area.contains(child))
            self.assertEqual(single, width == 260)
            self.assertEqual(main.intersects(child), single)
            self.assertLessEqual(child.height(), 260)


class ChatMenuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        art = QPixmap(32, 32)
        art.fill(Qt.transparent)
        self.panel = ChatPanel(art, (0, 0, 1))
        self.addCleanup(self.panel.deleteLater)
        self.addCleanup(self.panel.close)
        self.panel.dialogue.answered("我在听")
        self.panel.entry.setText("还在写")
        self.sent = []
        self.panel.submitted.connect(self.sent.append)
        self.panel.show()
        self.app.processEvents()
        self.menu = self.panel.menu
        self.click(self.panel.more)

    def click(self, target):
        self.assertTrue(target.isVisible())
        QTest.mouseClick(target, Qt.LeftButton)
        self.app.processEvents()

    def test_switch_groups_and_choose_one_local_action(self):
        self.assertEqual([b.accessibleName() for b in self.menu.main.buttons],
                         ["对话", "查看", "随便逛逛", "本地翻唱", "同步时间", "设置"])
        self.assertTrue({"查看时间", "查看相处时间", "查看聊天记录", "记忆帮助", "查看话题"}.isdisjoint(self.menu.items))
        self.assertIn("查看兴趣", self.menu.items)
        self.assertEqual([b.accessibleName() for b in self.menu.groups["对话"].buttons],
                         ["新建对话", "对话列表", "对话帮助"])
        items = self.menu.items
        start = items["对话"].mapToGlobal(QPoint())
        self.click(items["对话"])
        self.assertTrue(items["对话列表"].isVisible())
        self.click(items["查看"])
        self.assertFalse(items["对话列表"].isVisible())
        self.assertEqual(items["对话"].mapToGlobal(QPoint()), start)
        self.assertTrue(all(item.isVisible() for item in self.menu.groups["查看"].buttons))
        self.assertEqual(self.sent, [])
        self.click(items["查看价格"])
        self.assertEqual(self.sent, ["查看价格"])
        self.assertFalse(self.menu.isVisible())
        self.assertEqual(self.panel.bubbles.count(), 0)
        self.assertEqual(self.panel.entry.text(), "还在写")

    def test_return_outside_click_and_settings(self):
        opened = []
        self.panel.settings_requested.connect(lambda: opened.append(self.menu.isVisible()))
        self.click(self.menu.items["查看"])
        QTest.keyClick(self.menu.items["查看需求"], Qt.Key_Escape)
        self.assertTrue(self.menu.isVisible())
        self.assertFalse(self.menu.items["查看需求"].isVisible())
        QTest.keyClick(self.menu.items["查看"], Qt.Key_Escape)
        self.assertFalse(self.menu.isVisible())
        self.assertTrue(self.panel.isVisible())
        self.click(self.panel.more)
        QTest.mouseClick(self.menu, Qt.LeftButton, pos=QPoint(3, 3))
        self.assertFalse(self.menu.isVisible())
        self.click(self.panel.more)
        self.click(self.menu.items["设置"])
        self.assertEqual(opened, [False])
        self.assertEqual(self.sent, [])
        self.assertEqual(self.panel.entry.text(), "还在写")

    def test_keyboard_can_open_view_and_choose_mood(self):
        items = self.menu.items
        QTest.keyClick(items["对话"], Qt.Key_Down)
        self.assertTrue(items["查看"].hasFocus())
        QTest.keyClick(items["查看"], Qt.Key_Right)
        self.assertTrue(items["查看人格档案"].hasFocus())
        QTest.keyClick(items["查看人格档案"], Qt.Key_Down)
        self.assertTrue(items["情绪详情"].hasFocus())
        QTest.keyClick(items["情绪详情"], Qt.Key_Return)
        self.assertEqual(self.sent, ["情绪详情"])
        self.assertEqual(self.panel.bubbles.count(), 0)
        self.assertFalse(self.menu.isVisible())

    def test_narrow_card_has_back_button_and_scrollable_commands(self):
        self.menu.hide()
        with patch("ui.chat_menu.placement",
                   return_value=(QRect(20, 20, 152, 169), QRect(20, 20, 164, 238), True)):
            self.click(self.panel.more)
            self.click(self.menu.items["查看"])
            group = self.menu.groups["查看"]
            self.assertFalse(self.menu.main.isVisible())
            self.assertGreater(group.verticalScrollBar().maximum(), 0)
            self.click(group.back)
            self.assertTrue(self.menu.main.isVisible())
            self.click(self.menu.items["对话"])
            self.click(self.menu.items["对话帮助"])
            self.assertEqual(self.sent, ["对话帮助"])

    def test_panel_hide_closes_popup_and_restores_initial_state(self):
        self.click(self.menu.items["对话"])
        self.panel.hide()
        self.assertFalse(self.menu.isVisible())
        self.panel.show()
        self.click(self.panel.more)
        self.assertTrue(self.menu.main.isVisible())
        self.assertFalse(self.menu.items["对话帮助"].isVisible())
        self.assertEqual(self.panel.entry.text(), "还在写")
