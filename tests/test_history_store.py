"""只使用临时目录和模拟回复，验证迁移、回滚和运行中的读写位置。"""
import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from core import chat, initiative
from memory.conversations import load_book, messages
from services import history_store as store, storage


class TestHistoryStore(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = base / "data"
        self.folder = base / "聊天记录"
        self.root.mkdir()
        self.folder.mkdir()
        self.home = self.root / storage.HISTORY
        self.away = self.folder / storage.HISTORY
        self.enterContext(patch.object(chat, "HISTORY_FILE", self.home))
        self.enterContext(patch.object(chat, "get_current_price"))
        self.usage = self.enterContext(patch.object(chat, "record_usage"))
        self.generate = self.enterContext(patch.object(chat, "generate_reply", return_value=("收到", None, [], None)))

    def run_chat(self, commands):
        out = io.StringIO()
        with redirect_stdout(out), patch("builtins.input", side_effect=commands):
            chat.chat(Mock())
        return out.getvalue()

    def test_live_switch_commands_reopen_and_greetings(self):
        def commands():
            yield "第一条"
            store.relocate(self.root, self.folder)
            yield "记住 我喜欢猫"
            yield "新建对话 日常"
            yield "第二条"
            yield "再见"

        self.run_chat(commands())
        self.assertEqual(self.generate.call_count, 2)
        self.assertEqual(messages(load_book(self.home))[0]["content"], "第一条")
        self.assertEqual(len(load_book(self.away)["sessions"]), 2)
        self.assertEqual(chat.load_history()[0]["content"], "第二条")
        self.assertEqual(initiative.load_latest_turn(self.root)["user"], "第二条")
        self.assertIn("第二条", self.run_chat(["我刚才说了什么", "再见"]))
        self.assertTrue((self.root / storage.MEMORIES).exists())
        self.assertEqual(list(self.folder.iterdir()), [self.away])

    def test_switch_back_archives_previous_copy_without_altering_originals(self):
        original = b"[]\r\n"
        self.home.write_bytes(original)
        self.assertEqual(store.relocate(self.root, self.folder), self.away)
        self.assertEqual(self.away.read_bytes(), original)
        self.run_chat(["后来聊的", "再见"])
        updated = self.away.read_bytes()
        self.assertNotEqual(original, updated)
        self.assertEqual(self.home.read_bytes(), original)
        self.assertEqual(store.relocate(self.root, self.root), self.home)
        self.assertEqual(store.active_path(self.root), self.home)
        self.assertEqual(self.home.read_bytes(), updated)
        self.assertEqual(self.away.read_bytes(), updated)
        self.assertEqual([p.read_bytes() for p in self.root.glob("history-backup-*.json")], [original])

    def test_refuses_unrelated_files_or_manually_edited_old_copy(self):
        self.home.write_bytes(b"[]")
        self.away.write_bytes(b"other")
        with self.assertRaises(ValueError):
            store.relocate(self.root, self.folder)
        self.assertEqual(self.away.read_bytes(), b"other")
        self.assertEqual(store.history_path(self.root), self.home)
        self.away.write_bytes(b"[]")
        store.relocate(self.root, self.folder)
        self.home.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            store.relocate(self.root, self.root)
        self.assertEqual(store.history_path(self.root), self.away)
        self.assertEqual(self.home.read_bytes(), b"changed")

    def test_rollback_on_pointer_write_failure(self):
        self.home.write_bytes(b"[]")
        store.relocate(self.root, self.folder)
        self.run_chat(["新内容", "再见"])
        with patch.object(storage, "save_json", side_effect=OSError), self.assertRaises(OSError):
            store.relocate(self.root, self.root)
        self.assertEqual(self.home.read_bytes(), b"[]")
        self.assertEqual(store.active_path(self.root), self.away)
        self.assertEqual(chat.load_history()[0]["content"], "新内容")
        self.assertFalse(list(self.root.glob("history-backup-*.json")))
        self.assertFalse(list(self.root.glob("*.tmp")))

    def test_missing_folder_does_not_create_blank_history_or_fall_back(self):
        self.home.write_bytes(b"[]")
        store.relocate(self.root, self.folder)
        self.folder.rename(self.folder.with_name("离线"))
        self.assertEqual(store.history_path(self.root), self.away)
        with self.assertRaises(OSError):
            store.active_path(self.root)
        with self.assertRaises(ValueError):
            store.relocate(self.root, self.root)
        out = self.run_chat(["查看时间", "发送消息", "再见"])
        self.assertIn("北京时间", out)
        self.generate.assert_not_called()
        self.assertFalse(self.folder.exists())
        self.assertEqual(self.home.read_bytes(), b"[]")

    def test_file_disappears_while_waiting_for_reply(self):
        store.relocate(self.root, self.folder)

        def remove_file(*args, **kwargs):
            self.away.rename(self.folder / "moved.json")
            return "模拟回答", None, [], None

        self.generate.side_effect = remove_file
        self.assertIn("本轮对话未保存", self.run_chat(["发送消息", "再见"]))
        self.usage.assert_called_once()
        self.assertFalse(self.away.exists())
        self.assertFalse(self.home.exists())

    def test_corrupt_source_and_pointer_stop_switching(self):
        self.home.write_bytes(b"{")
        with self.assertRaises(ValueError):
            store.relocate(self.root, self.folder)
        self.assertFalse(self.away.exists())
        (self.root / store.LOCATION).write_bytes(b"{}")
        with self.assertRaises(ValueError):
            store.history_path(self.root)
