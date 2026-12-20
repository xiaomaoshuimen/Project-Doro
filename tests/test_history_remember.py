"""聊天记录选句保存为长期记忆。只使用临时目录和离屏 Qt，不访问网络或真实数据。"""
import os
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QContextMenuEvent, QFont, QFontDatabase, QKeySequence, QPixmap, QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from memory import conversations, long_term, prompt as memory_prompt
from services import history_store, storage
from ui.chat_widgets import Bubble
from ui.pet_ui import ChatPanel


class HistoryRememberTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyle("Fusion")
        if cls.app.platformName() == "offscreen":
            for face in ("msyh", "msyhbd"):
                font = Path(f"C:/Windows/Fonts/{face}.ttc")
                if font.exists():
                    QFontDatabase.addApplicationFont(str(font))
        cls.app.setFont(QFont("Microsoft YaHei UI", 10))

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.memory_path = self.root / storage.MEMORIES
        self.history_path = self.root / storage.HISTORY
        self.full = "明天要答辩，有点紧张。我紧张时，想先说完再听建议。"
        self.preference = "我紧张时，想先说完再听建议。"
        now = datetime(2026, 12, 20, 10, 0)
        book = conversations.load_book(self.history_path)
        conversations.append_turn(self.history_path, book, self.full, "好，先听你说完。", 0,
                                  sent_at=now, replied_at=now)
        self.book = book
        self.records = conversations.messages(book)
        self.saved_history = self.history_path.read_bytes()

        face = QPixmap(32, 32)
        face.fill(Qt.transparent)
        self.panel = ChatPanel(face, (0, 0, 1))
        self.addCleanup(self.panel.deleteLater)
        self.addCleanup(self.panel.close)
        self.view = self.panel.history_view
        self.view.memory_path = self.memory_path
        self.panel.dialogue.answered("就绪")
        self.panel.entry.setText("未发送的草稿")
        self.sent = []
        self.panel.submitted.connect(self.sent.append)
        self.panel.show()
        self.app.processEvents()
        self.panel.show_history(self.records)
        self.app.processEvents()
        self.assertTrue(self.view.isVisible())

    def bubbles(self):
        return [self.view.rows.itemAt(i).widget() for i in range(1, self.view.rows.count())
                if isinstance(self.view.rows.itemAt(i).widget(), Bubble)]

    def select(self, bubble, text):
        content = bubble.toPlainText()
        start = content.index(text)
        cursor = QTextCursor(bubble.document())
        cursor.setPosition(start)
        cursor.setPosition(start + len(text), QTextCursor.KeepAnchor)
        bubble.setTextCursor(cursor)
        self.assertEqual(bubble.textCursor().selectedText().replace("\u2029", "\n"), text)

    def open_menu(self, bubble):
        point = bubble.viewport().rect().center()
        target = bubble.viewport()
        event = QContextMenuEvent(QContextMenuEvent.Mouse, point, target.mapToGlobal(point))
        self.app.sendEvent(target, event)
        self.app.processEvents()
        menu = self.view.history_menu
        self.assertIsNotNone(menu)
        self.assertTrue(menu.isVisible())
        return menu

    def choose_remember(self, menu):
        action = next(a for a in menu.actions() if a.text() == "让 Doro 记住")
        QTest.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(action).center())
        for _ in range(20):
            self.app.processEvents()
            if self.view.remember_dialog is not None:
                break
        dialog = self.view.remember_dialog
        self.assertIsNotNone(dialog)
        self.assertTrue(dialog.isVisible())
        return dialog

    def open_remember(self, bubble):
        return self.choose_remember(self.open_menu(bubble))

    def save_dialog(self, dialog):
        QTest.mouseClick(dialog.save_button, Qt.LeftButton)
        self.app.processEvents()

    def memory_items(self):
        data = long_term.load_memory(self.memory_path, notify=False)
        self.assertIsNotNone(data)
        return data["items"]

    def write_memory(self, items, *, start=0, next_id=None, mode="自动"):
        storage.save_json(self.memory_path, {
            "next_id": next_id if next_id is not None else max((i["id"] for i in items), default=0) + 1,
            "mode": mode, "items": items, "start": start,
        })

    def assert_chat_untouched(self):
        self.assertEqual(self.panel.bubbles.count(), 0)
        self.assertEqual(self.panel.entry.text(), "未发送的草稿")
        self.assertEqual(self.sent, [])
        self.assertFalse(self.panel.busy)
        self.assertEqual(self.history_path.read_bytes(), self.saved_history)
        self.assertEqual(self.view.records, self.records)
        self.assertEqual([b.toPlainText() for b in self.bubbles()],
                         [record["content"] for record in self.records])

    def test_selected_sentence_saves_quietly_as_manual_memory(self):
        user, assistant = self.bubbles()
        self.assertIsNotNone(user.menu_provider)
        self.assertIsNone(assistant.menu_provider)
        self.select(user, self.preference)
        menu = self.open_menu(user)
        actions = menu.actions()
        remember = next(a for a in actions if a.text() == "让 Doro 记住")
        self.assertIs(actions[0], remember)
        self.assertTrue(actions[1].isSeparator())
        self.assertTrue(any(a.shortcut() == QKeySequence(QKeySequence.Copy) or
                            "复制" in a.text() or "Copy" in a.text() for a in actions))
        dialog = self.choose_remember(menu)
        self.assertEqual(dialog.input.toPlainText(), self.preference)
        with patch("memory.long_term.say") as say:
            self.save_dialog(dialog)
            say.assert_not_called()
        self.assertIsNone(self.view.remember_dialog)
        items = self.memory_items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["text"], self.preference)
        self.assertEqual(items[0]["source"], "手动")
        self.assertEqual(items[0]["kind"], "手记")
        saved = self.memory_path.read_text(encoding="utf-8")
        self.assertIn(self.preference, saved)
        self.assertNotIn("答辩", saved)
        self.assertNotIn("有点紧张", saved)
        self.assert_chat_untouched()

    def test_no_selection_prefills_whole_message_and_editor_can_change_it(self):
        user = self.bubbles()[0]
        dialog = self.open_remember(user)
        self.assertEqual(dialog.input.toPlainText(), self.full)
        edited = "我紧张时，希望先说完，再听建议。"
        dialog.input.setPlainText(edited)
        self.save_dialog(dialog)
        self.assertIsNone(self.view.remember_dialog)
        self.assertEqual([item["text"] for item in self.memory_items()], [edited])
        self.assert_chat_untouched()

    def test_cancel_and_escape_leave_no_memory(self):
        user = self.bubbles()[0]
        self.select(user, self.preference)
        dialog = self.open_remember(user)
        dialog.input.setPlainText("不保存的修改")
        QTest.mouseClick(dialog.cancel_button, Qt.LeftButton)
        self.app.processEvents()
        self.assertIsNone(self.view.remember_dialog)
        self.assertFalse(self.memory_path.exists())

        dialog = self.open_remember(user)
        dialog.input.setPlainText("也不保存的修改")
        QTest.keyClick(dialog, Qt.Key_Escape)
        self.app.processEvents()
        self.assertIsNone(self.view.remember_dialog)
        self.assertFalse(self.memory_path.exists())
        self.assert_chat_untouched()

    def test_duplicate_save_is_silent_and_keeps_one_memory(self):
        user = self.bubbles()[0]
        self.select(user, self.preference)
        dialog = self.open_remember(user)
        self.save_dialog(dialog)
        after_first = self.memory_path.read_bytes()

        dialog = self.open_remember(user)
        self.save_dialog(dialog)
        self.assertEqual(len(self.memory_items()), 1)
        self.assertEqual(self.memory_items()[0]["text"], self.preference)
        self.assertEqual(self.memory_path.read_bytes(), after_first)
        self.assert_chat_untouched()

    def test_existing_automatic_memory_is_promoted_without_duplicate(self):
        storage.save_json(self.memory_path, {
            "next_id": 2, "mode": "自动", "start": 0,
            "items": [{"id": 1, "text": self.preference, "source": "自动",
                       "kind": "基础", "date": "2026-12-20"}],
        })
        user = self.bubbles()[0]
        self.select(user, self.preference)
        dialog = self.open_remember(user)
        self.save_dialog(dialog)
        items = self.memory_items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], 1)
        self.assertEqual(items[0]["source"], "手动")
        self.assertEqual(items[0]["kind"], "手记")

    def test_privacy_length_and_write_failure_keep_editor_and_disk_consistent(self):
        user = self.bubbles()[0]
        self.select(user, self.preference)
        dialog = self.open_remember(user)

        for text, expected in (("   ", "180"), ("我的验证码是1234", "隐私"),
                               ("我喜欢" + "很长" * 100, "180")):
            with self.subTest(text=text[:12]):
                dialog.input.setPlainText(text)
                self.save_dialog(dialog)
                self.assertIs(self.view.remember_dialog, dialog)
                self.assertTrue(dialog.isVisible())
                self.assertEqual(dialog.input.toPlainText(), text)
                self.assertFalse(dialog.error.isHidden())
                self.assertIn(expected, dialog.error.text())
                self.assertFalse(self.memory_path.exists())

        valid = "我紧张时，想先说完。"
        dialog.input.setPlainText(valid)
        with patch("memory.long_term.save_json", side_effect=OSError("disk full")):
            self.save_dialog(dialog)
        self.assertIs(self.view.remember_dialog, dialog)
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.input.toPlainText(), valid)
        self.assertIn("未保存", dialog.error.text())
        self.assertFalse(self.memory_path.exists())
        self.assertEqual(self.memory_items(), [])

        self.save_dialog(dialog)
        self.assertIsNone(self.view.remember_dialog)
        self.assertEqual([item["text"] for item in self.memory_items()], [valid])

    def test_corrupt_memory_file_is_not_overwritten_when_save_fails(self):
        self.memory_path.write_text("{broken", encoding="utf-8")
        before = self.memory_path.read_bytes()
        user = self.bubbles()[0]
        self.select(user, self.preference)
        dialog = self.open_remember(user)
        self.save_dialog(dialog)
        self.assertIs(self.view.remember_dialog, dialog)
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.input.toPlainText(), self.preference)
        self.assertIn("无法读取", dialog.error.text())
        self.assertEqual(self.memory_path.read_bytes(), before)

    def test_new_conversation_reads_preference_without_the_other_sentence(self):
        user = self.bubbles()[0]
        self.select(user, self.preference)
        dialog = self.open_remember(user)
        self.save_dialog(dialog)
        memories_text = self.memory_path.read_text(encoding="utf-8")
        self.assertIn(self.preference, memories_text)
        self.assertNotIn("答辩", memories_text)

        book = conversations.load_book(self.history_path)
        conversations.new_session(book, "新对话")
        storage.save_json(self.history_path, book)
        new_book = conversations.load_book(self.history_path)
        self.assertEqual(conversations.messages(new_book), [])

        data = long_term.load_memory(self.memory_path, notify=False)
        self.assertEqual([item["text"] for item in data["items"]], [self.preference])
        request, extract = memory_prompt.build_request(
            [{"role": "user", "content": "我紧张时，你会怎么陪我？"}], data)
        sent = str(request)
        self.assertIn(self.preference, sent)
        self.assertNotIn("答辩", sent)
        self.assertNotIn("好，先听你说完", sent)

    def test_default_memory_location_follows_chat_data_root(self):
        from core import chat as core_chat
        from ui.info_pages import HistoryView
        view = HistoryView(self.panel)
        self.addCleanup(view.deleteLater)
        with patch.object(core_chat, "HISTORY_FILE", self.root / "history.json"):
            self.assertEqual(view.memory_path, self.memory_path)

    def test_real_chat_panel_entry_uses_chat_root_path_for_saving(self):
        from core import chat as core_chat
        face = QPixmap(32, 32)
        face.fill(Qt.transparent)
        with patch.object(core_chat, "HISTORY_FILE", self.history_path):
            panel = ChatPanel(face, (0, 0, 1))
            self.addCleanup(panel.deleteLater)
            self.addCleanup(panel.close)
            self.assertEqual(panel.history_view.memory_path, self.memory_path)
            panel.dialogue.answered("就绪")
            panel.entry.setText("未发送的草稿")
            panel.show()
            self.app.processEvents()
            panel.show_history(self.records)
            self.app.processEvents()
            self.panel = panel
            self.view = panel.history_view
            user = self.bubbles()[0]
            self.select(user, self.preference)
            dialog = self.open_remember(user)
            self.save_dialog(dialog)
            self.assertIsNone(self.view.remember_dialog)
            self.assertEqual([item["text"] for item in self.memory_items()], [self.preference])
            self.assertEqual(self.panel.entry.text(), "未发送的草稿")
            self.assertEqual(self.panel.bubbles.count(), 0)

    def test_replacing_profile_memory_advances_start_from_active_history_location(self):
        now = datetime(2026, 12, 20, 11, 0)
        book = conversations.load_book(self.history_path)
        conversations.append_turn(self.history_path, book, "我最喜欢的颜色是蓝色", "蓝色很好看。", 2,
                                  sent_at=now, replied_at=now)
        custom = self.root / "record-location"
        custom.mkdir()
        custom_history = history_store.relocate(self.root, custom)
        self.assertEqual(custom_history, custom / storage.HISTORY)
        active_book = conversations.load_book(custom_history)
        white = "我最喜欢的颜色是白色"
        conversations.append_turn(custom_history, active_book, white, "记住啦。", 4,
                                  sent_at=now, replied_at=now)
        self.assertEqual(active_book["next_pos"], 6)
        self.assertEqual(conversations.load_book(self.history_path)["next_pos"], 4)
        self.write_memory([{"id": 1, "text": "我最喜欢的颜色是蓝色", "source": "手动",
                            "kind": "手记", "date": "2026-12-20"}], start=0, next_id=2)
        self.panel.show_history(conversations.messages(active_book))
        self.app.processEvents()
        bubble = next(b for b in self.bubbles() if b.toPlainText() == white)
        self.select(bubble, white)
        dialog = self.open_remember(bubble)
        with patch("character.thoughts.clear") as clear:
            self.save_dialog(dialog)
        clear.assert_called_once_with(self.root)
        self.assertIsNone(self.view.remember_dialog)
        memory = long_term.load_memory(self.memory_path, notify=False)
        self.assertEqual([item["text"] for item in memory["items"]], [white])
        self.assertEqual(memory["items"][0]["id"], 1)
        self.assertEqual(memory["start"], 6)
        self.assertEqual(conversations.recent_turns(active_book, memory), [])
        self.assertEqual(conversations.context(active_book, memory), [])
        conversations.append_turn(custom_history, active_book, "今天穿什么颜色？", "白色呀。", 6,
                                  sent_at=now, replied_at=now)
        rows = conversations.recent_turns(active_book, memory)
        self.assertEqual([turn["user"] for turn in rows], ["今天穿什么颜色？"])
        saved = [m["content"] for m in conversations.messages(active_book)]
        self.assertIn("我最喜欢的颜色是蓝色", saved)

    def test_replacement_read_or_write_failure_keeps_editor_and_file(self):
        now = datetime(2026, 12, 20, 11, 0)
        book = conversations.load_book(self.history_path)
        white = "我最喜欢的颜色是白色"
        conversations.append_turn(self.history_path, book, white, "记住啦。", 2,
                                  sent_at=now, replied_at=now)
        self.write_memory([{"id": 1, "text": "我最喜欢的颜色是蓝色", "source": "手动",
                            "kind": "手记", "date": "2026-12-20"}], start=0, next_id=2)
        before = self.memory_path.read_bytes()
        self.panel.show_history(conversations.messages(book))
        self.app.processEvents()
        bubble = next(b for b in self.bubbles() if b.toPlainText() == white)
        dialog = self.open_remember(bubble)
        edited = "我最喜欢的颜色是白色。"
        dialog.input.setPlainText(edited)
        with patch("character.thoughts.clear") as clear, \
                patch("memory.long_term.history_store.active_path", side_effect=OSError("offline")):
            self.save_dialog(dialog)
            clear.assert_not_called()
        self.assertIs(self.view.remember_dialog, dialog)
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.input.toPlainText(), edited)
        self.assertIn("无法核对聊天记录", dialog.error.text())
        self.assertEqual(self.memory_path.read_bytes(), before)

        with patch("character.thoughts.clear") as clear, \
                patch("memory.long_term.save_json", side_effect=OSError("disk full")):
            self.save_dialog(dialog)
            clear.assert_not_called()
        self.assertIs(self.view.remember_dialog, dialog)
        self.assertEqual(dialog.input.toPlainText(), edited)
        self.assertIn("未保存", dialog.error.text())
        self.assertEqual(self.memory_path.read_bytes(), before)

        with patch("character.thoughts.clear") as clear:
            self.save_dialog(dialog)
        clear.assert_called_once_with(self.root)
        self.assertIsNone(self.view.remember_dialog)
        memory = long_term.load_memory(self.memory_path, notify=False)
        self.assertEqual([item["text"] for item in memory["items"]], [edited])
        self.assertEqual(memory["start"], 4)

    def test_new_and_duplicate_memory_do_not_advance_start_or_read_history(self):
        self.write_memory([], start=5)
        with patch("memory.long_term.history_store.active_path",
                   side_effect=AssertionError("新增不应读取聊天记录")), \
                patch("character.thoughts.clear") as clear:
            self.assertEqual(long_term.save_selected(self.memory_path, self.preference),
                             (True, True, ""))
            self.assertEqual(long_term.load_memory(self.memory_path, notify=False)["start"], 5)
            self.assertEqual(long_term.save_selected(self.memory_path, self.preference),
                             (True, False, ""))
            clear.assert_not_called()
        memory = long_term.load_memory(self.memory_path, notify=False)
        self.assertEqual(memory["start"], 5)
        self.assertEqual([item["text"] for item in memory["items"]], [self.preference])

        self.write_memory([{"id": 1, "text": "我喜欢看海", "source": "自动",
                            "kind": "基础", "date": "2026-12-20"}], start=7, next_id=2)
        with patch("memory.long_term.history_store.active_path",
                   side_effect=AssertionError("去重不应读取聊天记录")), \
                patch("character.thoughts.clear") as clear:
            self.assertEqual(long_term.save_selected(self.memory_path, "我喜欢看海。"),
                             (True, True, ""))
            clear.assert_not_called()
        memory = long_term.load_memory(self.memory_path, notify=False)
        self.assertEqual(memory["start"], 7)
        self.assertEqual(len(memory["items"]), 1)
        self.assertEqual((memory["items"][0]["source"], memory["items"][0]["kind"]), ("手动", "手记"))

    def test_confirm_waits_for_active_request_but_allows_entry_draft(self):
        user = self.bubbles()[0]
        self.select(user, self.preference)
        dialog = self.open_remember(user)
        edited = "我紧张时，想先说完。"
        dialog.input.setPlainText(edited)
        self.panel.dialogue.current = "上一句正在处理"
        self.save_dialog(dialog)
        self.assertIs(self.view.remember_dialog, dialog)
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.input.toPlainText(), edited)
        self.assertFalse(dialog.error.isHidden())
        self.assertIn("稍后再试", dialog.error.text())
        self.assertFalse(self.memory_path.exists())
        self.assertEqual(self.panel.entry.text(), "未发送的草稿")
        self.panel.dialogue.current = ""
        self.save_dialog(dialog)
        self.assertIsNone(self.view.remember_dialog)
        self.assertEqual([item["text"] for item in self.memory_items()], [edited])
        self.assertEqual(self.panel.entry.text(), "未发送的草稿")
        self.assertEqual(self.panel.bubbles.count(), 0)

    def test_save_suggestions_merges_into_latest_snapshot_and_keeps_manual_memory(self):
        stale = long_term.load_memory(self.memory_path, notify=False)
        self.assertEqual(long_term.save_selected(self.memory_path, self.preference), (True, True, ""))
        after_manual = self.memory_path.read_bytes()
        long_term.save_suggestions(
            self.memory_path, stale, self.preference,
            [{"kind": "情感", "text": self.preference}], 0)
        self.assertEqual(self.memory_path.read_bytes(), after_manual)
        items = self.memory_items()
        self.assertEqual(len(items), 1)
        self.assertEqual((items[0]["source"], items[0]["kind"]), ("手动", "手记"))

        long_term.save_suggestions(
            self.memory_path, stale, "我喜欢看海",
            [{"kind": "基础", "text": "我喜欢看海"}], 0)
        items = self.memory_items()
        self.assertEqual({item["text"] for item in items}, {self.preference, "我喜欢看海"})
        manual = next(item for item in items if item["text"] == self.preference)
        auto = next(item for item in items if item["text"] == "我喜欢看海")
        self.assertEqual((manual["source"], manual["kind"]), ("手动", "手记"))
        self.assertEqual(auto["source"], "自动")

    def test_menu_and_editor_close_when_leaving_history_page(self):
        user, assistant = self.bubbles()
        self.assertIsNone(self.view.remember_menu(assistant, self.records[1], QPoint()))
        menu = self.open_menu(user)
        self.view.clear()
        self.assertIsNone(self.view.history_menu)
        self.assertFalse(menu.isVisible())
        self.app.processEvents()

        self.panel.show_history(self.records)
        self.app.processEvents()
        user = self.bubbles()[0]
        self.select(user, self.preference)
        dialog = self.open_remember(user)
        self.view.clear()
        self.assertIsNone(self.view.remember_dialog)
        self.assertFalse(dialog.isVisible())
        self.app.processEvents()
        self.assertFalse(self.memory_path.exists())
        self.assertEqual(self.panel.bubbles.count(), 0)
        self.assertEqual(self.panel.entry.text(), "未发送的草稿")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.history_path.read_bytes(), self.saved_history)


if __name__ == "__main__":
    unittest.main()
