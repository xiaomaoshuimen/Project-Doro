"""在临时目录里用真实聊天线程验证设置页，模型和网络由桌宠测试夹具隔离。"""
import unittest
from unittest.mock import patch

from tests import test_pet as desktop
from memory.conversations import load_book
from memory.long_term import load_memory
from services import history_store, storage
from ui.settings.window import SettingsDialog
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox, QPushButton


class TestDataSettings(unittest.TestCase):
    # 仅复用桌宠的初始化和操作，不再次运行 TestPet 的所有测试。
    setUpClass = classmethod(desktop.TestPet.setUpClass.__func__)
    dispose = desktop.TestPet.dispose
    wait = desktop.TestPet.wait
    start = desktop.TestPet.start
    send = desktop.TestPet.send

    def setUp(self):
        desktop.TestPet.setUp(self)
        self.memory = self.root / storage.MEMORIES
        self.enterContext(patch.object(QMessageBox, "warning"))
        self.start()

    def settings(self, title):
        dialog = SettingsDialog(self.pet)
        self.addCleanup(dialog.deleteLater)
        dialog.show()
        rows = {row.accessibleName(): row for row in dialog.findChildren(QPushButton, "row")}
        rows[title].click()
        self.app.processEvents()
        return dialog

    def test_clear_requires_confirmation_and_only_clears_the_active_store(self):
        self.send("记住 我喜欢看海")
        self.send("周末去海边")
        self.send("新建对话")
        self.send("明天去看展")
        self.model.reset_mock()
        self.panel.entry.setText("还没写完的草稿")
        folder = self.root / "新目录"
        folder.mkdir()
        active = history_store.relocate(self.root, folder)
        original = active.read_bytes()
        memories = self.memory.read_bytes()
        count = self.panel.bubbles.count()
        dialog = self.settings("聊天记录")
        with patch.object(self.panel, "confirm_delete", return_value=False) as ask:
            dialog.page.clear_button.click()
            self.wait(lambda: not self.panel.busy)
            ask.assert_called_once()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(active.read_bytes(), original)
        self.assertEqual(self.panel.bubbles.count(), count)
        with patch.object(self.panel, "confirm_delete", return_value=True) as ask:
            dialog.page.clear_button.click()
            self.wait(lambda: not self.panel.busy)
            ask.assert_called_once()
        sessions = load_book(active)["sessions"]
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["turns"], [])
        self.assertEqual(self.history.read_bytes(), original)
        self.assertEqual(self.memory.read_bytes(), memories)
        self.assertEqual(self.panel.bubbles.count(), 0)
        self.assertEqual(self.panel.entry.text(), "还没写完的草稿")
        self.model.assert_not_called()
        self.send("新的话题")
        self.assertEqual(self.model.call_args.args[1], [{"role": "user", "content": "新的话题"}])
        self.assertEqual(load_book(active)["sessions"][0]["turns"][0]["user"], "新的话题")

    def test_search_and_edit_only_the_selected_memory_without_replaying_old_facts(self):
        self.send("记住 我喜欢听音乐")
        self.send("我喜欢绿茶")
        self.send("记住 我喜欢绿茶")
        self.model.reset_mock()
        original = self.history.read_bytes()
        before = load_memory(self.memory)
        dialog = self.settings("长期记忆")
        page = dialog.page
        page.search.setText("绿茶")
        self.app.processEvents()
        self.assertEqual(page.editor.toPlainText(), "我喜欢绿茶")
        self.assertNotIn("[2]", page.list.currentItem().text())
        page.editor.setPlainText("我喜欢红茶")
        dialog.save()
        self.wait(lambda: not self.panel.busy)
        saved = load_memory(self.memory)
        self.assertEqual(saved["items"][0], before["items"][0])
        self.assertEqual(saved["items"][1]["id"], before["items"][1]["id"])
        self.assertEqual(saved["items"][1]["text"], "我喜欢红茶")
        self.assertEqual(saved["start"], load_book(self.history)["next_pos"])
        self.assertEqual(self.history.read_bytes(), original)
        self.model.assert_not_called()
        self.send("我喜欢喝什么茶？")
        _, history, memory = self.model.call_args.args
        self.assertEqual(history, [{"role": "user", "content": "我喜欢喝什么茶？"}])
        self.assertIn("我喜欢红茶", [item["text"] for item in memory["items"]])

    def test_real_clear_dialog_defaults_to_cancel_and_failure_keeps_view(self):
        self.send("留住这轮")
        dialog = self.settings("聊天记录")
        before = self.history.read_bytes()
        count = self.panel.bubbles.count()
        seen = []

        def press_return():
            box = dialog.findChild(QMessageBox)
            seen.append((box.defaultButton().text(), box.text(), box.isEnabled()))
            QTest.keyClick(box, Qt.Key_Return)

        confirm = self.panel.confirm_delete
        def confirm_with_keyboard(*args, **kwargs):
            QTimer.singleShot(30, press_return)
            return confirm(*args, **kwargs)

        with patch.object(self.panel, "confirm_delete", side_effect=confirm_with_keyboard):
            dialog.page.clear_button.click()
            self.wait(lambda: not self.panel.busy)
        self.assertEqual(seen[0][0], "取消")
        self.assertTrue(seen[0][2])
        self.assertIn("2 条消息", seen[0][1])
        self.assertEqual(self.history.read_bytes(), before)
        with (patch.object(self.panel, "confirm_delete", return_value=True),
              patch("memory.conversations.save_json", side_effect=OSError)):
            dialog.page.clear_button.click()
            self.wait(lambda: not self.panel.busy)
        self.assertEqual(self.history.read_bytes(), before)
        self.assertEqual(self.panel.bubbles.count(), count)
        self.assertTrue(dialog.isEnabled())
        self.assertTrue(dialog.isVisible())
        self.assertIsNone(self.pet.clearing_history)

    def test_empty_search_restore_and_small_layout(self):
        dialog = self.settings("长期记忆")
        self.assertFalse(dialog.apply.isEnabled())
        self.assertFalse(dialog.page.editor.isEnabled())
        self.assertFalse(dialog.page.delete_button.isEnabled())
        self.assertFalse(dialog.page.clear_button.isEnabled())
        dialog.reject()
        self.send("记住 我喜欢音乐")
        self.send("记住 我喜欢写日记")
        dialog = self.settings("长期记忆")
        page = dialog.page
        self.assertLess(page.list.geometry().bottom(), page.undo.geometry().top())
        page.search.setText("森林")
        self.assertTrue(page.empty.isVisible())
        self.assertFalse(page.editor.isEnabled())
        page.search.clear()
        page.list.setCurrentRow(1)
        page.editor.setPlainText("我喜欢旅行")
        self.assertTrue(dialog.apply.isEnabled())
        self.assertFalse(page.search.isEnabled())
        self.assertFalse(page.delete_button.isEnabled())
        self.assertFalse(page.clear_button.isEnabled())
        page.undo.click()
        self.assertEqual(page.editor.toPlainText(), "我喜欢写日记")
        self.assertTrue(page.search.isEnabled())
        self.assertFalse(dialog.apply.isEnabled())
        self.assertTrue(page.delete_button.isEnabled())
        self.assertTrue(page.clear_button.isEnabled())

    def test_memory_confirmations_default_to_cancel(self):
        self.send("记住 我喜欢画画")
        before = self.memory.read_bytes()
        page = self.settings("长期记忆").page
        seen = []

        def press_return():
            box = self.app.activeModalWidget()
            seen.append((box.defaultButton().text(), [button.text() for button in box.buttons()]))
            QTest.keyClick(box, Qt.Key_Return)

        for button, label in ((page.delete_button, "确认删除"), (page.clear_button, "确认清空")):
            QTimer.singleShot(30, press_return)
            button.click()
            default, labels = seen.pop()
            self.assertEqual(default, "取消")
            self.assertIn(label, labels)
            self.assertEqual(self.memory.read_bytes(), before)
            self.assertEqual(page.editor.toPlainText(), "我喜欢画画")
        self.model.assert_not_called()

    def test_delete_selected_then_clear_even_the_hidden_memories(self):
        self.send("关闭自动记忆")
        for fact in ("我喜欢茶", "我喜欢旅行", "我喜欢音乐"):
            self.send("记住 " + fact)
        self.send("旅行是我的爱好")
        self.model.reset_mock()
        history = self.history.read_bytes()
        dialog = self.settings("长期记忆")
        page = dialog.page
        # Qt 信号槽里的异常可能只交给 excepthook，普通 unittest 不会报失败。
        with (patch.object(page, "confirm_delete", return_value=True) as ask,
              patch("sys.excepthook") as slot_error):
            page.search.setText("旅行")
            page.delete_button.click()
            self.assertIn("我喜欢旅行", ask.call_args.args[0])
            remaining = load_memory(self.memory)
            self.assertEqual([m["text"] for m in remaining["items"]], ["我喜欢茶", "我喜欢音乐"])
            self.assertEqual(remaining["start"], load_book(self.history)["next_pos"])
            self.assertNotIn("旅行", page.editor.toPlainText())
            page.search.setText("音乐")
            self.assertEqual(page.list.count(), 1)
            page.clear_button.click()
            self.assertEqual(ask.call_count, 2)
            self.assertIn("全部 2 条", ask.call_args.args[0])
            self.assertIn("未显示的 1 条", ask.call_args.args[0])
            slot_error.assert_not_called()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(page.list.count(), 0)
        self.assertFalse(page.editor.toPlainText())
        self.assertFalse(page.delete_button.isEnabled())
        self.assertFalse(page.clear_button.isEnabled())
        data = load_memory(self.memory)
        self.assertEqual((data["mode"], data["items"]), ("手动", []))
        self.assertEqual(self.history.read_bytes(), history)
        self.model.assert_not_called()
        dialog.reject()
        self.send("我有哪些爱好？")
        _, history, memory = self.model.call_args.args
        self.assertEqual(history, [{"role": "user", "content": "我有哪些爱好？"}])
        self.assertEqual(memory["items"], [])

    def test_memory_delete_rechecks_after_confirmation_and_preserves_failed_writes(self):
        self.send("记住 我喜欢画画")
        before = self.memory.read_bytes()
        page = self.settings("长期记忆").page
        with (patch.object(page, "confirm_delete", return_value=True), patch("memory.long_term.say"),
              patch("memory.long_term.save_json", side_effect=OSError) as save):
            page.delete_button.click()
            save.assert_called_once()
        self.assertEqual(self.memory.read_bytes(), before)
        self.assertEqual(page.editor.toPlainText(), "我喜欢画画")
        external = load_memory(self.memory)
        external["items"][0]["text"] = "我喜欢写字"

        def change_while_confirming(preview, *, clear_all=False):
            storage.save_json(self.memory, external)
            return True

        with patch.object(page, "confirm_delete", side_effect=change_while_confirming):
            page.clear_button.click()
        self.assertEqual(load_memory(self.memory), external)
        self.model.assert_not_called()

    def test_pending_location_or_paused_reply_blocks_clear(self):
        self.send("一条消息")
        dialog = self.settings("聊天记录")
        before = self.history.read_bytes()
        dialog.page.select(self.root / "别处")
        self.assertFalse(dialog.page.clear_button.isEnabled())
        dialog.page.select(self.root)
        with patch.object(self.panel.dialogue, "held", True):
            dialog.page.clear_button.click()
            self.assertFalse(self.panel.busy)
            self.assertIsNone(self.pet.clearing_history)
        self.assertEqual(self.history.read_bytes(), before)

    def test_invalid_edits_and_cancel_keep_the_original(self):
        self.send("记住 我喜欢跑步")
        self.send("记住 我喜欢散步")
        original = self.memory.read_bytes()
        dialog = self.settings("长期记忆")
        self.assertEqual(dialog.page.list.currentRow(), 0)
        for value in ("  ", "密码是测试内容", "长" * 181, "我喜欢散步"):
            with self.subTest(value=value):
                dialog.page.editor.setPlainText(value)
                dialog.save()
                self.assertTrue(dialog.isVisible())
                self.assertEqual(self.memory.read_bytes(), original)
        dialog.page.editor.setPlainText("我喜欢游泳")
        dialog.reject()
        self.assertEqual(self.memory.read_bytes(), original)
        self.model.assert_not_called()

    def test_busy_or_stale_editor_cannot_overwrite_memory(self):
        self.send("记住 我喜欢画画")
        original = self.memory.read_bytes()
        dialog = self.settings("长期记忆")
        dialog.page.editor.setPlainText("我喜欢看书")
        with patch.object(self.panel, "busy", True):
            dialog.save()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(self.memory.read_bytes(), original)
        external = load_memory(self.memory)
        external["items"][0]["text"] = "我喜欢写字"
        storage.save_json(self.memory, external)
        dialog.save()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(load_memory(self.memory), external)
        self.model.assert_not_called()
