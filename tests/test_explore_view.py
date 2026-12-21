"""离屏验证「随便逛逛」。内容全为模拟数据，不启动桌宠、不访问网络。"""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QStackedLayout, QWidget

from ui.explore_view import ExploreView


class ExploreViewTests(unittest.TestCase):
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
        self.panel = QWidget()
        self.panel.setFixedSize(364, 458)
        self.addCleanup(self.panel.deleteLater)
        self.addCleanup(self.panel.close)
        self.page = ExploreView(self.panel)
        QStackedLayout(self.panel).addWidget(self.page)
        self.items = [
            dict(id="rain", source="bili", title="春天的第一场雨", url="https://example.org/rain",
                 author="小猫", topic="自然", summary="一起听春雨。", opinion="想躲在屋檐下听。",
                 comment="这个标题好有画面感呀。", when="12/20 16:50"),
            dict(id="star", source="article", title="认识星空", url="https://example.org/star",
                 author="小鱼", topic="科普", summary="今天来看看北斗星。", when="12/20 10:30")
        ]
        self.panel.show()
        self.app.processEvents()

    def test_empty_filter_and_busy_are_local_until_requested(self):
        page = self.page
        requested = []
        page.browse_requested.connect(requested.append)
        page.display(dict(items=[], auto=True, busy=False, note=""))
        self.assertTrue(page.empty.isVisible())
        self.assertIn("计入用量", page.note.text())
        self.assertFalse(page.clear_button.isEnabled())
        for tab in page.sources.buttons():
            tab.click()
            self.assertEqual(len(requested), page.sources.buttons().index(tab))
            page.browse.click()
        self.assertEqual(requested, ["all", "bili", "article"])
        page.render(self.items[:1], True, busy=True)
        self.assertTrue(page.empty.isVisible())
        self.assertFalse(page.clear_button.isEnabled())
        page.browse.click()
        self.assertEqual(len(requested), 3)
        page.render(self.items[:1], True, note="暂时连不上，等会再试试。")
        self.assertIn("暂时连不上", page.note.text())
        self.assertTrue(page.browse.isEnabled())

    def test_history_selects_only_the_visible_id(self):
        page = self.page
        opened, discussed, browsed = [], [], []
        page.open_requested.connect(opened.append)
        page.discuss_requested.connect(discussed.append)
        page.browse_requested.connect(browsed.append)
        page.render(self.items, True)
        for key in ("title", "author", "when", "opinion", "summary"):
            self.assertIn(self.items[0][key], page.story.toPlainText())
        self.assertIn("视频简介", page.source_label.text())
        self.assertFalse(page.previous.isEnabled())
        page.next.click()
        self.assertIn("摘要", page.source_label.text())
        self.assertFalse(page.next.isEnabled())
        self.assertFalse(page.copy_button.isVisible())
        page.render(self.items, False, note="保留之前的内容")
        self.assertIn("认识星空", page.story.toPlainText())
        page.open_button.click()
        page.discuss.click()
        page.previous.click()
        page.discuss.click()
        self.assertEqual(opened, ["star"])
        self.assertEqual(discussed, ["star", "rain"])
        self.assertEqual(browsed, [])

    @patch("ui.explore_view.QApplication")
    def test_edit_copy_uses_only_local_draft_and_forgets_removed_items(self, app):
        page = self.page
        page.render(self.items, True)
        original = self.items[0]["comment"]
        edited = "只在页面改写的草稿"
        page.draft.setPlainText(edited)
        page.next.click()
        page.previous.click()
        page.render(self.items, True, busy=True)
        self.assertEqual(page.draft.toPlainText(), edited)
        app.clipboard.assert_not_called()
        page.copy_button.click()
        app.clipboard.return_value.setText.assert_called_once_with(edited)
        self.assertEqual(self.items[0]["comment"], original)
        page.draft.setPlainText(" ")
        self.assertFalse(page.copy_button.isVisible())
        page.render([], True)
        self.assertEqual(page.draft.toPlainText(), "")
        self.assertEqual(page.story.toPlainText(), "")
        page.render(self.items, True)
        self.assertEqual(page.draft.toPlainText(), original)

    def test_new_item_and_later_opinion_refresh_without_replacing_edit(self):
        page = self.page
        latest, old = self.items
        page.render([old], True)
        self.assertIn(old["title"], page.story.toPlainText())
        page.render(self.items, True)
        self.assertIn(latest["title"], page.story.toPlainText())
        page.draft.setPlainText("自己的想法")
        latest.update(opinion="雨停后可能会有彩虹呢。", comment="更新后的建议")
        page.render(self.items, True)
        self.assertIn(latest["opinion"], page.story.toPlainText())
        self.assertEqual(page.draft.toPlainText(), "自己的想法")

    def test_auto_clear_and_back_send_only_explicit_requests(self):
        page = self.page
        switches, cleared, returned = [], [], []
        page.auto_changed.connect(switches.append)
        page.clear_requested.connect(lambda: cleared.append(True))
        page.back_requested.connect(lambda: returned.append(True))
        page.render(self.items, True)
        QTest.mouseClick(page.auto_button, Qt.LeftButton)
        page.render(self.items, False)
        QTest.mouseClick(page.auto_button, Qt.LeftButton)
        self.assertEqual(switches, [False, True])
        page.clear_button.click()
        self.assertEqual(cleared, [True])
        self.assertTrue(page.card.isVisible())  # 外层收到用户确认后才给出空列表
        page.back.click()
        self.assertEqual(returned, [True])
        page.clear()
        self.assertTrue(page.empty.isVisible())
        self.assertEqual(switches, [False, True])

    def test_literal_remote_text_and_long_content_fit_panel(self):
        page = self.page
        text = "<b>这不是 HTML</b>" + "hello" * 100
        item = dict(self.items[0], title=text, author=text, comment=text, topic=text)
        page.render([item], True, note=text)
        self.app.processEvents()
        self.assertIn(text, page.story.toPlainText())
        self.assertEqual(page.draft.toPlainText(), text)
        self.assertEqual(page.note.textFormat(), Qt.PlainText)
        self.assertEqual(page.source_label.textFormat(), Qt.PlainText)
        self.assertGreater(page.story.verticalScrollBar().maximum(), 0)
        self.assertLessEqual(page.minimumSizeHint().width(), self.panel.width())
        self.assertLessEqual(page.minimumSizeHint().height(), self.panel.height())
        for widget in (page.story, page.draft, page.open_button, page.copy_button, page.discuss):
            self.assertTrue(widget.isVisible())
            self.assertTrue(page.card.rect().contains(widget.geometry()))
