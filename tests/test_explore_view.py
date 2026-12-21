"""离屏验证「随便逛逛」。内容全为模拟数据，不启动桌宠、不访问网络。"""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QStackedLayout, QWidget

from ui.explore_view import DouyinDialog, ExploreView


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
        shares = []
        page.browse_requested.connect(requested.append)
        page.share_requested.connect(lambda: shares.append(True))
        page.display(dict(items=[], auto=True, busy=False, note=""))
        self.assertTrue(page.empty.isVisible())
        self.assertIn("计入用量", page.note.text())
        self.assertFalse(page.clear_button.isEnabled())
        for tab in page.sources.buttons():
            tab.click()
            self.assertEqual(len(requested), page.sources.buttons().index(tab))
            page.browse.click()
        self.assertEqual(requested, ["all", "bili", "article"])
        self.assertEqual(shares, [True])
        self.assertIn("分享", page.hint.text())
        page.render(self.items[:1], True, busy=True)
        self.assertTrue(page.empty.isVisible())
        self.assertFalse(page.clear_button.isEnabled())
        page.browse.click()
        self.assertEqual(len(requested), 3)
        self.assertEqual(shares, [True])
        page.render(self.items[:1], True, note="暂时连不上，等会再试试。")
        self.assertIn("暂时连不上", page.note.text())
        self.assertTrue(page.browse.isEnabled())

    def test_share_requires_valid_link_and_separate_consent_for_typed_text(self):
        dialog = DouyinDialog(self.page, online=True)
        self.addCleanup(dialog.close)
        dialog.open()
        dialog.link.setPlainText("https://www.douyin.com.example/video/123")
        dialog.save.click()
        self.assertTrue(dialog.isVisible())
        self.assertTrue(dialog.error.isVisible())
        dialog.link.setPlainText("复制这条文案 https://v.douyin.com/MyShare/ 一起看！")
        self.assertFalse(dialog.error.isVisible())
        self.assertFalse(dialog.reflect.isEnabled())
        dialog.summary.setPlainText("雨声")
        self.assertTrue(dialog.reflect.isEnabled())
        self.assertFalse(dialog.reflect.isChecked())
        dialog.reflect.click()
        dialog.summary.clear()
        self.assertFalse(dialog.reflect.isChecked())
        self.assertFalse(dialog.reflect.isEnabled())
        dialog.title.setText("一场小雨")
        dialog.summary.setPlainText("路边突然下起了小雨。")
        self.app.processEvents()
        self.assertLessEqual(dialog.width(), self.panel.width())
        self.assertLessEqual(dialog.height(), self.panel.height())
        self.assertTrue(dialog.rect().contains(dialog.save.geometry()))
        dialog.save.click()
        self.assertEqual(dialog.result(), DouyinDialog.Accepted)
        self.assertEqual(dialog.row["title"], "一场小雨")
        self.assertEqual(dialog.row["summary"], "路边突然下起了小雨。")
        self.assertNotIn("复制这条文案", str(dialog.row))

    def test_douyin_filter_draft_and_attached_video_fit_small_window(self):
        page = self.page
        row = dict(self.items[0], source="douyin", id="dy", url="https://www.douyin.com/video/123")
        page.render([*self.items, row], True)
        tab = next(btn for btn in page.sources.buttons() if btn.objectName() == "douyin")
        tab.click()
        self.assertEqual(page.browse.text(), "分享")
        self.assertEqual(page.count.text(), "1 / 1")
        self.assertIn("抖音", page.open_button.text())
        self.assertIn("你分享的简介", page.source_label.text())
        self.assertIn("你分享的", page.story.toPlainText())
        page.draft.setPlainText("保留手改的文字")
        page.sources.buttons()[0].click()
        self.assertEqual(page.draft.toPlainText(), self.items[0]["comment"])
        tab.click()
        row.update(watch=dict(complete=False, parts=[dict(end=12, speech=True, summary="小猫躲雨")]),
                   comment="模型的新草稿")
        page.render([*self.items, row], True)
        self.app.processEvents()
        self.assertIn("看了一段", page.source_label.text())
        self.assertIn("抖音", page.source_label.text())
        self.assertIn("小猫躲雨", page.story.toPlainText())
        self.assertNotIn(row["summary"], page.story.toPlainText())
        self.assertEqual(page.draft.toPlainText(), "保留手改的文字")
        self.assertLessEqual(page.minimumSizeHint().width(), self.panel.width())
        for widget in (page.open_button, page.copy_open, page.discuss):
            self.assertTrue(widget.isVisible())
            self.assertTrue(page.card.rect().contains(widget.geometry()))
            self.assertGreaterEqual(widget.width(), widget.minimumSizeHint().width())
        for widget in (*page.sources.buttons(), page.browse, page.video_button):
            self.assertTrue(page.rect().contains(widget.geometry()))
            self.assertGreaterEqual(widget.width(), widget.minimumSizeHint().width())

    def test_empty_edit_overrides_model_and_local_video_has_no_external_action(self):
        page = self.page
        item = dict(self.items[0], edited_comment="")
        page.render([item], True)
        self.assertEqual(page.draft.toPlainText(), "")
        self.assertFalse(page.copy_button.isVisible())
        self.assertFalse(page.copy_open.isVisible())
        page.render([dict(item, edited_comment="手改草稿", source="local", url="local:abc")], True)
        self.assertEqual(page.draft.toPlainText(), "手改草稿")
        self.assertTrue(page.copy_button.isVisible())
        self.assertFalse(page.copy_open.isVisible())
        self.assertFalse(page.open_button.isVisible())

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
        QTest.mouseClick(page.clear_button, Qt.LeftButton)
        self.assertEqual(cleared, [])
        self.assertTrue(page.confirming_clear())
        self.assertIs(page.stack.currentWidget(), page.clear_page)
        QTest.mouseClick(page.cancel_clear, Qt.LeftButton)
        self.assertTrue(page.card.isVisible())
        self.assertEqual(cleared, [])
        QTest.mouseClick(page.clear_button, Qt.LeftButton)
        QTest.mouseClick(page.confirm_clear, Qt.LeftButton)
        self.assertEqual(cleared, [True])
        page.render([], False)
        self.assertFalse(page.confirming_clear())
        page.back.click()
        self.assertEqual(returned, [True])
        page.clear()
        self.assertTrue(page.empty.isVisible())
        self.assertEqual(switches, [False, True])

    def test_clear_confirmation_fits_and_second_click_in_place_cannot_delete(self):
        page = self.page
        cleared = []
        page.clear_requested.connect(lambda: cleared.append(True))
        page.render(self.items, True)
        self.app.processEvents()
        point = page.clear_button.mapTo(page, page.clear_button.rect().center())
        QTest.mouseClick(page.clear_button, Qt.LeftButton)
        self.app.processEvents()
        self.assertTrue(page.clear_page.isVisible())
        self.assertIsNone(self.app.activeModalWidget())
        self.assertLessEqual(page.minimumSizeHint().width(), self.panel.width())
        self.assertLessEqual(page.minimumSizeHint().height(), self.panel.height())
        for button in (page.cancel_clear, page.confirm_clear):
            self.assertTrue(button.isVisibleTo(page.clear_page))
            self.assertTrue(page.rect().contains(button.mapTo(page, button.rect().bottomRight())))
        # 按布局变化后实际落在原位置的控件，避免双击直接确认。
        target = page.childAt(point) or page
        self.assertIsNot(target, page.confirm_clear)
        QTest.mouseClick(target, Qt.LeftButton, Qt.NoModifier, target.mapFrom(page, point))
        self.assertEqual(cleared, [])

    def test_back_from_clear_restores_filtered_card_and_edited_text(self):
        page = self.page
        returned, cleared = [], []
        page.back_requested.connect(lambda: returned.append(True))
        page.clear_requested.connect(lambda: cleared.append(True))
        page.render([*self.items, dict(self.items[0], id="second", title="第二段雨声")], True)
        tab = next(btn for btn in page.sources.buttons() if btn.objectName() == "bili")
        tab.click()
        page.next.click()
        page.draft.setPlainText("自己写的想法")
        page.clear_button.click()
        self.assertTrue(page.confirming_clear())
        page.back.click()
        self.assertFalse(page.confirming_clear())
        self.assertTrue(tab.isChecked())
        self.assertTrue(page.card.isVisible())
        self.assertEqual(page.count.text(), "2 / 2")
        self.assertIn("第二段雨声", page.story.toPlainText())
        self.assertEqual(page.draft.toPlainText(), "自己写的想法")
        self.assertEqual((returned, cleared), ([], []))
        page.go_back()
        self.assertEqual(returned, [True])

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
