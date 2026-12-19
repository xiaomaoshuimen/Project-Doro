"""在离屏聊天窗中验证查看决策和查看意愿，不启动聊天线程。"""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontDatabase, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QProgressBar

from ui.pet_ui import ChatPanel


class DecisionViewTests(unittest.TestCase):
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
        sprite = QPixmap(32, 32)
        sprite.fill(Qt.transparent)
        self.panel = ChatPanel(sprite, (0, 0, 1))
        self.addCleanup(self.panel.deleteLater)
        self.addCleanup(self.panel.close)
        self.panel.dialogue.answered("就绪")
        self.commands = []
        self.panel.submitted.connect(self.commands.append)
        self.decisions = dict(
            activity="自主思考", summary="想把刚才的灵感理一理。", next="约 8 分钟后",
            trigger="需求阶段变化", reason="想先安静一会儿。", paused="安静陪伴",
            reflection="下次先给自己留点时间。",
            candidates=[dict(name="安静陪伴", score=100), dict(name="自主思考", score=86),
                        dict(name="发呆", score=48), dict(name="休息", score=0)])
        self.intentions = dict(
            summary="有些事想今天做，有些想慢慢来。",
            items=[dict(kind="长期目标", title="慢慢积累自己的小发现", status="进行中", strength=76),
                   dict(kind="临时念头", title="找个机会聊聊天", status="稍后再说", strength=70),
                   dict(kind="短期计划", title="整理一下灵感", status="等待时机", strength=63)])
        self.panel.show()
        self.app.processEvents()

    def display(self, name, data):
        self.panel.show_page(name, data)
        self.panel.dialogue.answered("就绪")
        self.app.processEvents()
        return self.panel.info_pages[name]

    def labels(self, page):
        return [s.text() for s in page.findChildren(QLabel) if s.isVisible()]

    def test_menu_queries_leave_draft_and_previous_message_intact(self):
        self.panel.entry.setText("第一句")
        self.panel.submit()
        self.panel.entry.setText("草稿")
        for name, command, data in (("decisions", "查看决策", self.decisions),
                                    ("intentions", "查看意愿", self.intentions)):
            self.panel.more.click()
            self.panel.menu.items["查看"].click()
            self.panel.menu.items[command].click()
            self.assertEqual(self.commands[-1], command)
            page = self.display(name, data)
            self.assertTrue(page.isVisible())
            QTest.mouseClick(page.back, Qt.LeftButton)
            self.assertTrue(self.panel.entry.isVisible())
            self.assertEqual(self.panel.entry.text(), "草稿")
            self.assertEqual(self.panel.dialogue.lines, ["第一句"])
            self.assertEqual(self.panel.bubbles.count(), 1)

    def test_current_choice_can_differ_from_top_score(self):
        self.panel.entry.setText("查看决策")
        QTest.keyClick(self.panel.entry, Qt.Key_Return)
        self.assertEqual(self.commands, ["查看决策"])
        page = self.display("decisions", self.decisions)
        labels = self.labels(page)
        self.assertLess(labels.index("自主思考"), labels.index("安静陪伴"))
        for key in ("summary", "reason", "trigger", "paused", "reflection"):
            self.assertIn(self.decisions[key], labels)
        self.assertIn(self.decisions["next"], " ".join(labels))
        bars = [w for w in page.findChildren(QProgressBar) if w.isVisible()]
        self.assertEqual([w.value() for w in bars], [100, 86, 48, 0])
        self.assertIn("自主思考", bars[1].accessibleName())
        self.assertEqual(page.scroll.verticalScrollBar().maximum(), 0)
        QTest.keyClick(page, Qt.Key_Escape)
        self.assertFalse(self.panel.reading_page())
        self.assertEqual(self.panel.bubbles.count(), 0)

    def test_new_snapshot_removes_old_scores_paused_action_and_reflection(self):
        self.display("decisions", self.decisions)
        data = dict(self.decisions, candidates=[], paused="", reflection="", next="")
        page = self.display("decisions", data)
        self.assertFalse(any(w.isVisible() for w in page.findChildren(QProgressBar)))
        labels = self.labels(page)
        self.assertIn(data["reason"], labels)
        self.assertNotIn("安静陪伴", labels)
        self.assertNotIn("最近的感悟", labels)
        self.assertNotIn("候选行为评分", labels)

    def test_intentions_wrap_and_scroll_without_creating_bubbles(self):
        self.panel.entry.setText("查看意愿")
        QTest.keyClick(self.panel.entry, Qt.Key_Return)
        self.assertEqual(self.commands, ["查看意愿"])
        page = self.display("intentions", self.intentions)
        labels = self.labels(page)
        self.assertIn(self.intentions["summary"], labels)
        for item in self.intentions["items"]:
            for key in ("title", "status", "kind"):
                self.assertIn(item[key], labels)
            self.assertIn(str(item["strength"]), " ".join(labels))
        self.assertEqual(page.scroll.verticalScrollBar().maximum(), 0)
        long = dict(self.intentions, items=self.intentions["items"] * 2)
        self.display("intentions", long)
        self.app.processEvents()  # Qt 在新一轮布局计算后更新滚动范围。
        self.assertGreater(page.scroll.verticalScrollBar().maximum(), 0)
        self.assertEqual(page.scroll.horizontalScrollBar().maximum(), 0)
        self.assertEqual(self.panel.bubbles.count(), 0)

    def test_missing_and_unreadable_state_replace_previous_page(self):
        for name, data, blank in (("decisions", self.decisions, {"activity": ""}),
                                  ("intentions", self.intentions, {"items": []})):
            page = self.display(name, data)
            self.display(name, dict(blank, summary="先安静地待一会儿。"))
            self.assertTrue(page.empty.isVisible())
            self.assertEqual(page.empty.text(), "先安静地待一会儿。")
            self.assertNotIn(data["summary"], self.labels(page))
            self.display(name, None)
            self.assertIn("无法读取", page.empty.text())
            self.display(name, data)
            self.assertFalse(page.empty.isVisible())
            self.assertIn(data["summary"], self.labels(page))
