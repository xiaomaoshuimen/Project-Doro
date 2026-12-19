"""通过聊天循环验证只读指令、隐私边界及完整送达后的决策反馈。"""
import io
import json
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch

from core import chat, decisions
from core.interaction import channel
from core.turns import is_local, is_query, page_query
from services import billing, pricing, storage
from tests.test_memory import response
from time_system.network_clock import BEIJING, clock


NOW = datetime(2028, 1, 3, 10, tzinfo=BEIJING)
COMMANDS = {"查看决策": "decisions", "查看意愿": "intentions"}
MESSAGE = "我刚编了一首叫蓝莓圆舞曲的歌"
REPLY = "我想到了纸风铃。\n它会跟着鼓点轻轻响。"


class DecisionIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / storage.DECISIONS
        self.enterContext(patch.object(clock, "now", return_value=NOW))
        self.enterContext(patch.object(chat, "HISTORY_FILE", self.root / storage.HISTORY))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / storage.USAGE_STATS))
        self.enterContext(patch.object(pricing, "CACHE_FILE", self.root / storage.PRICES_CACHE))
        self.client = Mock()
        self.create = self.client.chat.completions.create
        self.create.return_value = response(reply=REPLY)
        self.complete = self.enterContext(patch.object(decisions, "complete", wraps=decisions.complete))

    def run_chat(self, *lines):
        with patch("builtins.input", side_effect=[*lines, "再见"]), redirect_stdout(io.StringIO()) as out:
            chat.chat(self.client, show_help=False)
        self.assertNotIn("这次操作没能完成", out.getvalue())
        return out.getvalue()

    def chats(self):
        return [c for c in self.complete.call_args_list if c.args[2] == "聊天"]

    def test_commands_are_local_on_terminal_and_desktop_even_with_broken_history(self):
        for command, name in COMMANDS.items():
            self.assertTrue(is_local(command))
            self.assertTrue(is_query(command))
            self.assertEqual(page_query(command), (name, ""))
        terminal = self.run_chat(*COMMANDS)
        self.assertFalse(chat.HISTORY_FILE.exists())
        self.client = None
        chat.HISTORY_FILE.write_bytes(b'{"broken":')
        offline = self.run_chat(*COMMANDS)
        with patch.object(channel, "page", create=True) as page:
            self.run_chat(*COMMANDS)
        expected = []
        for name in COMMANDS.values():
            data = decisions.snapshot(self.root, NOW, name)
            self.assertIsNotNone(data)
            self.assertIn(data["summary"], terminal)
            self.assertIn(data["summary"], offline)
            expected.append(call(name, data, ""))
        self.assertEqual(page.call_args_list, expected)
        self.assertEqual(chat.HISTORY_FILE.read_bytes(), b'{"broken":')
        self.assertFalse(billing.STATS_FILE.exists())
        self.create.assert_not_called()
        self.assertEqual(self.chats(), [])

    def test_queries_are_observations_and_keep_private_text_out_of_decisions(self):
        self.run_chat(MESSAGE)
        self.assertEqual(len(self.chats()), 1)
        self.assertEqual(self.chats()[0].args[:3], (self.root, NOW, "聊天"))
        saved = self.path.read_bytes()
        history = chat.HISTORY_FILE.read_bytes()
        decoded = str(json.loads(saved))
        for private in ("蓝莓圆舞曲", "纸风铃", "跟着鼓点"):
            self.assertNotIn(private, decoded)
        with patch.object(channel, "page", create=True) as page:
            self.run_chat(*COMMANDS, *COMMANDS)
        self.assertEqual(page.call_args_list, [
            call(name, decisions.snapshot(self.root, NOW, name), "") for name in COMMANDS.values()
        ] * 2)
        self.assertEqual(self.path.read_bytes(), saved)
        self.assertEqual(chat.HISTORY_FILE.read_bytes(), history)
        self.assertEqual(len(self.chats()), 1)
        self.create.assert_called_once()
        self.assertEqual(billing.load_stats()["rounds"], 1)

    def test_local_views_do_not_become_chat_context(self):
        self.run_chat(MESSAGE, *COMMANDS, "它用什么乐器合适呀")
        self.assertEqual(self.create.call_count, 2)
        prompt = "\n".join(m["content"] for m in self.create.call_args.kwargs["messages"])
        for token in (*COMMANDS, storage.DECISIONS):
            self.assertNotIn(token, prompt)
        self.assertEqual(len(chat.load_history()), 4)
        self.assertEqual(billing.load_stats()["rounds"], 2)

    def test_broken_decisions_are_preserved_and_chat_remains_available(self):
        original = b'{"unfinished":'
        self.path.write_bytes(original)
        self.assertIn("原文件已保留", self.run_chat(*COMMANDS))
        self.create.assert_not_called()
        self.assertFalse(billing.STATS_FILE.exists())
        with patch.object(channel, "page", create=True) as page:
            self.run_chat(MESSAGE, *COMMANDS)
        self.assertEqual(page.call_args_list, [call(name, None, "") for name in COMMANDS.values()])
        self.create.assert_called_once()
        self.assertEqual(chat.load_history()[-1]["content"], REPLY)
        self.assertEqual(self.path.read_bytes(), original)

    def test_queries_during_pause_and_repeated_resume_count_once(self):
        counts = []
        with (patch.object(chat, "deliver", side_effect=[(1, True), (1, False)]) as deliver,
              patch.object(channel, "page", create=True, side_effect=lambda *_: counts.append(len(self.chats())))):
            self.run_chat(MESSAGE, "等等", *COMMANDS, "继续说", "继续说")
        self.assertEqual(counts, [0, 0])
        self.assertEqual(deliver.call_count, 2)
        self.assertEqual(len(self.chats()), 1)
        self.assertEqual(self.chats()[0].args[:3], (self.root, NOW, "聊天"))
        self.assertEqual([m["content"] for m in chat.load_history()], [MESSAGE, REPLY])
        self.create.assert_called_once()
        self.assertEqual(billing.load_stats()["rounds"], 1)

    def test_failed_resume_save_or_dropped_reply_does_not_count(self):
        with (patch.object(chat, "deliver", side_effect=[(1, True), (1, False)]),
              patch.object(chat, "commit", return_value=False) as commit):
            self.run_chat(MESSAGE, "继续说")
        commit.assert_called_once()
        self.assertEqual(chat.load_history()[-1]["content"], REPLY.splitlines()[0])
        with patch.object(chat, "deliver", return_value=(1, True)):
            self.run_chat("再说说", "算了")
        self.assertEqual(self.chats(), [])

    def test_failed_empty_unsaved_or_truncated_reply_does_not_count(self):
        with patch.object(chat, "save_exchange", side_effect=OSError("模拟写入失败")):
            self.assertIn("未保存", self.run_chat(MESSAGE))
        self.create.return_value = response(reply="")
        self.assertIn("没有收到完整回复", self.run_chat("空回复"))
        self.create.side_effect = chat.APIConnectionError(request=Mock(headers={}))
        self.assertIn("本地模式", self.run_chat("模拟断线"))
        self.create.side_effect = None
        self.create.return_value = response(reply="只说了一半")
        self.create.return_value.choices[0].finish_reason = "length"
        self.run_chat("模拟截断")
        self.assertEqual(chat.load_history()[-1]["content"], "只说了一半")
        self.assertEqual(self.chats(), [])
