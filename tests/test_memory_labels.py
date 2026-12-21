"""过往记忆的标识只出现在界面，不拼进可复制或可修改的原话。"""
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel, QWidget

from services import storage
from ui.chat_widgets import Bubble
from ui.info_pages import MemoryView
from ui.settings.memory import MemoryPage


class MemoryLabelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.past = dict(id=1, kind="基础", source="自动", date="2026-04-10",
                         text="我喜欢咖啡", ended="2026-06-20", mentions=3)
        self.current = dict(id=2, kind="手记", source="手动", date="2026-06-20",
                            text="我喜欢红茶")
        self.data = dict(mode="自动", items=[self.past, self.current], next_id=3, start=0)

    def test_memory_view_keeps_labels_separate_and_supports_legacy_data(self):
        self.panel = QWidget()
        self.addCleanup(self.panel.deleteLater)
        view = MemoryView(self.panel)
        self.addCleanup(view.deleteLater)
        self.addCleanup(view.close)
        view.setFixedSize(340, 458)
        view.display(self.data)
        view.show()
        self.app.processEvents()
        current = view.rows.itemAt(0).widget().findChild(QLabel)
        self.assertNotIn("以前", current.text())
        self.assertNotIn("提过", current.text())
        view.search.setText("咖啡")
        self.app.processEvents()
        row = view.rows.itemAt(0).widget()
        note = row.findChild(QLabel)
        self.assertIn("以前", note.text())
        self.assertIn("提过 3 次", note.text())
        self.assertIn(self.past["ended"], note.toolTip())
        self.assertEqual(row.findChild(Bubble).toPlainText(), self.past["text"])
        self.assertEqual(view.scroll.horizontalScrollBar().maximum(), 0)

    def test_settings_labels_do_not_modify_original_text_or_skip_confirmation(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        path = root / storage.MEMORIES
        storage.save_json(path, self.data)
        original = path.read_bytes()
        page = MemoryPage(SimpleNamespace(settings=root / storage.PET_SETTINGS))
        self.addCleanup(page.deleteLater)
        self.assertEqual(page.list.item(1).text(), self.current["text"])
        page.search.setText("咖啡")
        self.assertIn("以前", page.list.currentItem().text())
        self.assertEqual(page.editor.toPlainText(), self.past["text"])
        with (patch("ui.settings.memory.require_idle"),
              patch.object(page, "confirm_delete", return_value=False) as confirm):
            page.remove(clear_all=False)
            self.assertIn("以前", confirm.call_args.args[0])
        self.assertEqual(path.read_bytes(), original)

    def open_settings_with_clues(self, items):
        root = Path(self.enterContext(TemporaryDirectory()))
        data = dict(self.data, items=items, last_check="2026-12-20",
                    clues=[dict(pos=0, day="2026-12-20", digest="a" * 64)])
        storage.save_json(root / storage.MEMORIES, data)
        pet = SimpleNamespace(settings=root / storage.PET_SETTINGS, bubbles=Mock())
        page = MemoryPage(pet)
        self.addCleanup(page.deleteLater)
        self.enterContext(patch("ui.settings.memory.require_idle"))
        return page

    def test_clues_alone_remain_hidden_but_can_be_cleared_after_confirmation(self):
        page = self.open_settings_with_clues([])
        before = page.path.read_bytes()
        self.assertEqual(page.list.count(), 0)
        self.assertFalse(page.search.isEnabled())
        self.assertFalse(page.editor.isEnabled())
        self.assertFalse(page.delete_button.isEnabled())
        self.assertTrue(page.clear_button.isEnabled())
        self.assertNotIn("a" * 64, page.empty.text())
        with patch.object(page, "confirm_delete", return_value=False) as confirm:
            page.remove(clear_all=True)
            self.assertTrue(confirm.call_args.kwargs["clear_all"])
            self.assertIn("待确认线索", confirm.call_args.args[0])
            self.assertNotIn("a" * 64, confirm.call_args.args[0])
            self.assertNotIn("0 条", confirm.call_args.args[0])
        self.assertEqual(page.path.read_bytes(), before)
        with patch.object(page, "confirm_delete", return_value=True):
            page.remove(clear_all=True)
        self.assertFalse(page.clear_button.isEnabled())
        saved = json.loads(page.path.read_text(encoding="utf8"))
        self.assertEqual(saved["items"], [])
        self.assertTrue({"clues", "last_check"}.isdisjoint(saved))

    def test_edit_and_remove_clear_clues_without_altering_other_items(self):
        for edit in (True, False):
            with self.subTest(edit=edit):
                page = self.open_settings_with_clues([self.current, self.past])
                if edit:
                    page.editor.setPlainText("我喜欢奶茶")
                    self.assertIn("待确认线索", page.tip.text())
                    self.assertFalse(page.clear_button.isEnabled())
                    self.assertTrue(page.save())
                else:
                    with patch.object(page, "confirm_delete", return_value=True) as confirm:
                        page.remove(clear_all=False)
                    self.assertIn("待确认线索", confirm.call_args.args[0])
                saved = json.loads(page.path.read_text(encoding="utf8"))
                self.assertTrue({"clues", "last_check"}.isdisjoint(saved))
                self.assertIn(self.past, saved["items"])

    def test_correction_takes_precedence_over_past_label(self):
        item = dict(self.past, corrected=True)
        panel = QWidget()
        self.addCleanup(panel.deleteLater)
        view = MemoryView(panel)
        view.display(dict(self.data, items=[item]))
        caption = view.rows.itemAt(0).widget().findChild(QLabel)
        self.assertIn("已纠正", caption.text())
        self.assertNotIn("以前", caption.text())
        self.assertNotIn("过往", caption.toolTip())
        page = self.open_settings_with_clues([item])
        self.assertIn("已纠正", page.list.currentItem().text())
        self.assertEqual(page.editor.toPlainText(), item["text"])
        with patch.object(page, "confirm_delete", return_value=False) as confirm:
            page.remove(clear_all=False)
        self.assertIn("已纠正", confirm.call_args.args[0])
