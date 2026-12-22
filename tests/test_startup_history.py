"""临时历史、离屏桌宠和模拟模型，覆盖启动后实际显示的气泡与下一轮聊天。"""
from unittest import TestCase
from unittest.mock import patch

from tests import test_pet as desktop
from tests.test_song_history import card
from memory import conversations as history
from services import config, history_store, storage
from ui.pet_worker import ChatWorker


class StartupHistoryTests(TestCase):
    setUpClass = classmethod(desktop.TestPet.setUpClass.__func__)
    setUp = desktop.TestPet.setUp
    dispose = desktop.TestPet.dispose
    wait = desktop.TestPet.wait
    start = desktop.TestPet.start
    send = desktop.TestPet.send
    texts = desktop.TestPet.bubble_texts

    def restart(self):
        self.dispose()
        self.worker = ChatWorker()
        self.pet = desktop.pet.Pet(self.worker, self.root / "settings.json")
        self.panel = self.pet.panel
        self.pet.show()
        self.start()

    def test_default_restores_selected_older_session_and_continues_it(self):
        self.start()
        self.send("想去海边")
        self.send("新建对话")
        self.send("另一段对话")
        self.send("切换对话 1")
        original = self.history.read_bytes()
        self.model.reset_mock()
        self.restart()
        self.assertEqual(self.texts(), ["想去海边", "收到啦"])
        self.assertFalse(self.pet.unread)
        self.assertEqual(self.history.read_bytes(), original)
        self.model.assert_not_called()
        self.send("接着聊")
        sent = [r["content"] for r in self.model.call_args.args[1]]
        self.assertEqual(sent, ["想去海边", "收到啦", "接着聊"])
        self.assertEqual(history.load_book(self.history)["active"], 1)

    def test_legacy_history_in_moved_folder_opens_at_latest_without_conversion(self):
        records = [dict(role="user", content=f"消息 {i}") for i in range(96)]
        storage.save_json(self.history, records)
        folder = self.root / "新位置"
        folder.mkdir()
        target = history_store.relocate(self.root, folder)
        before = target.read_bytes()
        self.start()
        self.assertEqual(self.texts(), [r["content"] for r in records[-self.panel.MAX_BUBBLES:]])
        bar = self.panel.scroll.verticalScrollBar()
        self.wait(lambda: bar.maximum() > 0 and bar.value() == bar.maximum())
        self.assertEqual(target.read_bytes(), before)
        self.model.assert_not_called()

    def test_new_on_restart_preserves_old_chat_and_does_not_accumulate_empty_sessions(self):
        self.start()
        self.send("之前的话")
        config.update_option(self.root, "history", "resume_on_start", False)
        self.panel.hide()
        self.pet.show_panel()
        self.assertIn("之前的话", self.texts())
        self.model.reset_mock()
        self.restart()
        saved = history.load_book(self.history)
        self.assertEqual(saved["active"], 2)
        self.assertEqual(history.messages(saved), [])
        self.assertNotIn("之前的话", self.texts())
        self.assertEqual(self.worker.song_anchor[0], 2)
        self.restart()
        self.assertEqual(history.load_book(self.history), saved)
        self.model.assert_not_called()
        self.send("新的话")
        self.assertEqual(self.model.call_args.args[1], [dict(role="user", content="新的话")])
        self.send("切换对话 1")
        self.assertEqual(self.texts(), ["之前的话", "收到啦"])

    def test_song_card_only_counts_as_a_conversation(self):
        config.update_option(self.root, "history", "resume_on_start", False)
        book = history.load_book(self.history)
        self.assertTrue(history.save_song_card(self.history, book, 1, card()))
        self.start()
        saved = history.load_book(self.history)
        self.assertEqual(saved["active"], 2)
        self.assertEqual(len(saved["sessions"][0]["song_cards"]), 1)
        self.assertIsNone(self.pet.cover_dialog)
        self.model.assert_not_called()

    def test_failed_new_conversation_cannot_send_into_or_display_old_chat(self):
        config.update_option(self.root, "history", "resume_on_start", False)
        storage.save_json(self.history, [dict(role="user", content="原来的消息")])
        before = self.history.read_bytes()
        with patch("memory.conversations.save_json", side_effect=OSError):
            self.start()
        self.assertIn("未能新建对话", "".join(self.texts()))
        self.assertNotIn("原来的消息", "".join(self.texts()))
        self.send("试试发送")
        self.model.assert_not_called()
        self.assertEqual(before, self.history.read_bytes())
