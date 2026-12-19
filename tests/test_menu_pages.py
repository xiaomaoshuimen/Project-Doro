"""菜单详情和记忆帮助只在桌宠本地阅读。只给离屏窗口传入模拟数据。"""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontDatabase, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QProgressBar

from ui.pet_ui import ChatPanel


class MenuPageTests(unittest.TestCase):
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
        self.panel.entry.setText("这条草稿先留着")
        self.sent = []
        self.panel.submitted.connect(self.sent.append)
        self.panel.show()
        self.app.processEvents()

    def display(self, name, data):
        self.panel.show_page(name, data)
        self.app.processEvents()
        page = self.panel.info_pages[name]
        self.assertTrue(page.isVisible())
        return page

    def labels(self, page):
        return [label.text() for label in page.findChildren(QLabel) if label.isVisible()]

    def assert_chat_intact(self):
        self.assertTrue(self.panel.entry.isVisible())
        self.assertEqual(self.panel.entry.text(), "这条草稿先留着")
        self.assertEqual(self.panel.bubbles.count(), 0)
        self.assertEqual(self.sent, [])

    def test_separate_pages_replace_old_rows_and_recover_from_empty_or_read_error(self):
        for name, title, text in (("interests", "音乐", "感兴趣"), ("topics", "阅读", "2 轮 · 2 天"),
                                  ("prices", "输出", "4 元"), ("mood", "好奇", "67 / 100"),
                                  ("chat_help", "新建对话", "输入「新建对话」\n也可以为对话取名。")):
            with self.subTest(name=name):
                data = dict(summary="只在本机查看", items=[dict(title=title, text=text)])
                page = self.display(name, data)
                labels = self.labels(page)
                self.assertTrue({title, text, data["summary"]}.issubset(labels))
                self.display(name, None)
                self.assertIn("无法读取", page.empty.text())
                self.assertNotIn(text, self.labels(page))
                self.display(name, dict(summary="暂时没有内容", items=[]))
                self.assertEqual(page.empty.text(), "暂时没有内容")
                self.display(name, data)
                self.assertFalse(page.empty.isVisible())
                QTest.mouseClick(page.back, Qt.LeftButton)
                self.assert_chat_intact()

    def test_mood_summary_and_all_eight_strengths_fit_in_one_page(self):
        names = "开心 难过 生气 害羞 好奇 担心 无聊 期待".split()
        scores = [35, 4, 0, 3, 67, 9, 13, 100]
        rows = [dict(title=k, text=f"{v} / 100") for k, v in zip(names, scores)]
        page = self.display("mood", dict(summary="现在很好奇，也有些期待。", items=rows))
        meters = page.findChildren(QProgressBar)
        self.assertEqual([m.value() for m in meters], scores)
        for name, bar in zip(names, meters):
            self.assertIn(name, bar.accessibleName())
        self.assertEqual(page.scroll.verticalScrollBar().maximum(), 0)
        self.assertEqual(page.scroll.horizontalScrollBar().maximum(), 0)
        QTest.keyClick(page.back, Qt.Key_Escape)
        self.assert_chat_intact()

    def test_long_help_scrolls_and_keeps_plain_text(self):
        text = "名称示例 <读书笔记>\n切换对话时仍然可以返回列表。"
        data = dict(summary="对话说明", items=[dict(title=f"示例 {i}", text=text) for i in range(10)])
        page = self.display("chat_help", data)
        labels = [s for s in page.findChildren(QLabel) if s.text() == text]
        self.assertEqual(len(labels), 10)
        self.assertTrue(all(s.textFormat() == Qt.PlainText and s.wordWrap() for s in labels))
        self.assertGreater(page.scroll.verticalScrollBar().maximum(), 0)
        self.assertEqual(page.scroll.horizontalScrollBar().maximum(), 0)

    def test_memory_help_returns_to_same_filtered_rows_and_position(self):
        records = [dict(text=f"想看第{i}次日出", kind="共同", source="手动", date="2026-12-18")
                   for i in range(55)]
        page = self.display("memory", dict(mode="手动", items=records))
        page.search.setText("日出")
        page.more.click()
        bar = page.scroll.verticalScrollBar()
        for _ in range(5):
            self.app.processEvents()
            if bar.maximum() >= 700:
                break
        bar.setValue(700)
        before = bar.value()
        self.assertGreater(before, 0)
        self.assertEqual(page.help_button.accessibleName(), "记忆帮助")
        for escape in (False, True):
            QTest.mouseClick(page.help_button, Qt.LeftButton)
            self.assertTrue(page.help_page.isVisible())
            self.assertFalse(page.search.isVisible())
            self.assertIn("确认", "".join(self.labels(page)))
            self.assertIn("返回长期记忆", page.back.accessibleName())
            if escape:
                QTest.keyClick(page.back, Qt.Key_Escape)
            else:
                QTest.mouseClick(page.back, Qt.LeftButton)
            self.app.processEvents()
            self.assertTrue(page.search.isVisible())
            self.assertEqual(page.search.text(), "日出")
            self.assertFalse(page.more.isVisible())
            self.assertEqual(bar.value(), before)
        QTest.keyClick(page.back, Qt.Key_Escape)
        self.assert_chat_intact()

    def test_memory_help_works_with_empty_or_damaged_records_and_on_reopen(self):
        for data in (None, dict(mode="自动", items=[])):
            page = self.display("memory", data)
            old = page.empty.text()
            page.help_button.click()
            self.assertFalse(page.empty.isVisible())
            page.back.click()
            self.assertTrue(page.empty.isVisible())
            self.assertEqual(page.empty.text(), old)
            page.help_button.click()
            self.panel.hide()
            self.panel.show()
            self.assert_chat_intact()
            page = self.display("memory", data)
            self.assertFalse(page.help_page.isVisible())
            self.assertEqual(page.heading.text(), "长期记忆")
            self.assertTrue(page.help_button.isVisible())

    def test_direct_memory_help_returns_to_chat(self):
        page = self.display("memory_help", None)
        self.assertIn("记忆帮助", self.labels(page))
        self.assertIn("暂停记忆", "".join(self.labels(page)))
        page.back.click()
        self.assert_chat_intact()
