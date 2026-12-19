"""用临时目录、模拟时钟和假客户端验证需求与聊天、独处流程的衔接。"""
import io
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

from character import growth, needs
from core import chat, thinking
from core.interaction import channel
from core.turns import is_local, is_query, page_query
from services import billing, config, storage
from tests.test_memory import response
from time_system.network_clock import BEIJING, clock


MESSAGE = "我喜欢音乐，再说说鼓点吧"
REPLY = "我喜欢跳跃一点的。\n像雨点敲窗。"


class NeedsIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.now = self.enterContext(patch.object(clock, "now", return_value=datetime(
            2028, 1, 3, 10, tzinfo=BEIJING)))
        self.enterContext(patch.object(chat, "HISTORY_FILE", self.root / storage.HISTORY))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / storage.USAGE_STATS))
        self.enterContext(patch.object(chat, "get_current_price", return_value=(None, "", None, "")))
        self.client = Mock()
        self.create = self.client.chat.completions.create
        self.create.return_value = response(reply=REPLY)

    def run_chat(self, *lines):
        with patch("builtins.input", side_effect=[*lines, "再见"]), redirect_stdout(io.StringIO()) as out:
            chat.chat(self.client, show_help=False)
        self.assertNotIn("这次操作没能完成", out.getvalue())
        return out.getvalue()

    def values(self):
        data = needs.snapshot(chat.HISTORY_FILE.parent, clock.now())
        self.assertIsNotNone(data)
        return {item["name"]: item["value"] for item in data["items"]}

    def test_query_stays_local_even_offline_with_broken_history(self):
        self.assertTrue(is_local("查看需求"))
        self.assertTrue(is_query("查看需求"))
        self.assertEqual(page_query("查看需求"), ("needs", ""))
        before = self.values()
        self.assertEqual(len(before), 5)
        output = self.run_chat("查看需求")
        self.assertFalse(chat.HISTORY_FILE.exists())
        self.create.assert_not_called()
        self.client = None
        chat.HISTORY_FILE.write_bytes(b'{"broken":')
        offline = self.run_chat("查看需求")
        with patch.object(channel, "page", create=True) as page:
            self.run_chat("查看需求")
        page.assert_called_once_with("needs", needs.snapshot(self.root, clock.now()), "")
        for name in before:
            self.assertIn(name, output)
            self.assertIn(name, offline)
        self.assertEqual(chat.HISTORY_FILE.read_bytes(), b'{"broken":')
        self.assertFalse(billing.STATS_FILE.exists())
        self.assertEqual(self.values(), before)

    def test_complete_saved_chat_updates_needs_and_local_queries_leave_them_alone(self):
        before = self.values()
        self.run_chat(MESSAGE)
        self.assertEqual([m["content"] for m in chat.load_history()], [MESSAGE, REPLY])
        after = self.values()
        self.assertLess(after["社交"], before["社交"])
        self.assertGreater(after["休息"], before["休息"])
        original = chat.HISTORY_FILE.read_bytes()
        saved = (self.root / storage.NEEDS).read_bytes()
        self.run_chat("查看需求", "查看心情", "查看设置")
        self.assertEqual(self.values(), after)
        self.assertEqual((self.root / storage.NEEDS).read_bytes(), saved)
        self.assertEqual(chat.HISTORY_FILE.read_bytes(), original)
        self.create.assert_called_once()
        self.assertEqual(billing.load_stats()["rounds"], 1)

    def test_unsaved_empty_failed_and_truncated_replies_do_not_count(self):
        self.run_chat(MESSAGE)
        before = self.values()
        with patch.object(chat, "save_exchange", side_effect=OSError("写入失败")):
            self.assertIn("未保存", self.run_chat("继续聊聊"))
        self.assertEqual(self.values(), before)
        self.create.return_value = response(reply="")
        self.assertIn("没有收到完整回复", self.run_chat("空回复"))
        self.assertEqual(self.values(), before)
        self.create.side_effect = chat.APIConnectionError(request=Mock(headers={}))
        self.assertIn("本地模式", self.run_chat("断线了"))
        self.assertEqual(self.values(), before)
        self.assertEqual(len(chat.load_history()), 2)
        self.create.side_effect = None
        self.create.return_value = response(reply="没说完")
        self.create.return_value.choices[0].finish_reason = "length"
        self.run_chat("还有呢")
        self.assertEqual(chat.load_history()[-1]["content"], "没说完")
        self.assertEqual(self.values(), before)

    def test_quiet_only_blocks_proactive_chat(self):
        state = needs.initial(clock.now())
        state["values"].update(独处=99, 休息=92)
        storage.save_json(self.root / storage.NEEDS, state)
        self.assertTrue(needs.wants_quiet(self.root, clock.now()))
        self.run_chat(MESSAGE)
        self.create.assert_called_once()
        self.assertEqual(chat.load_history()[-1]["content"], REPLY)

    def test_query_during_pause_sees_no_change_and_resume_counts_once(self):
        # 两次送达从同一份初始兴趣出发，避免随机的音乐偏好影响比较。
        control = self.root / "full"
        growth.save(control, growth.load(self.root))
        with (patch.object(chat, "HISTORY_FILE", control / storage.HISTORY),
              patch.object(billing, "STATS_FILE", control / storage.USAGE_STATS)):
            self.run_chat(MESSAGE)
            expected = self.values()
        self.create.reset_mock()
        before = needs.snapshot(self.root, clock.now())
        with (patch.object(chat, "deliver", side_effect=[(1, True), (1, False)]),
              patch.object(channel, "page", create=True) as page):
            self.run_chat(MESSAGE, "等等", "查看需求", "继续说", "继续说")
        page.assert_called_once_with("needs", before, "")
        self.assertEqual(chat.load_history()[-1]["content"], REPLY)
        self.assertEqual(self.values(), expected)
        self.create.assert_called_once()
        self.assertEqual(billing.load_stats()["rounds"], 1)

    def test_failed_save_on_resume_leaves_partial_reply_and_needs_unchanged(self):
        before = self.values()
        with (patch.object(chat, "deliver", side_effect=[(1, True), (1, False)]),
              patch.object(chat, "commit", return_value=False) as commit):
            self.run_chat(MESSAGE, "继续说")
        commit.assert_called_once()
        self.assertEqual(chat.load_history()[-1]["content"], REPLY.splitlines()[0])
        self.assertEqual(self.values(), before)

    def test_local_details_do_not_enter_the_next_chat_request(self):
        self.run_chat(MESSAGE)
        summary = needs.snapshot(self.root, clock.now())["summary"]
        values = self.values()
        self.run_chat("查看需求", "你喜欢哪种节奏？")
        self.assertEqual(self.create.call_count, 2)
        messages = self.create.call_args.kwargs["messages"]
        sent = "\n".join(message["content"] for message in messages)
        self.assertNotIn("查看需求", sent)
        self.assertNotIn(summary, sent)
        self.assertNotIn(storage.NEEDS, sent)
        for name, value in values.items():
            self.assertNotRegex(sent, rf'{name}["\s:：=]*{value}\b')

    def test_broken_needs_file_is_preserved_without_blocking_chat(self):
        path = self.root / storage.NEEDS
        path.write_bytes(b'{"broken":')
        self.run_chat("查看需求", MESSAGE)
        self.assertEqual(chat.load_history()[-1]["content"], REPLY)
        self.assertEqual(path.read_bytes(), b'{"broken":')
        self.assertIsNone(needs.snapshot(self.root, clock.now()))
        self.create.assert_called_once()

    def test_only_accepted_local_idea_affects_needs(self):
        config.update_option(self.root, "thinking", "mode", "本地")
        self.run_chat(MESSAGE)
        seed = thinking.Seed("音乐", -1, 70, 90)
        idea = {"idea": "月光洒在琴键上", "importance": 72}
        for case in ("取消", "重要性过低", "采纳", "重复"):
            with self.subTest(case=case):
                self.now.return_value += timedelta(hours=1)
                before = self.values()
                cancelled = Event()

                def associate(*args):
                    if case == "取消":
                        cancelled.set()
                    if case == "重要性过低":
                        return dict(idea, importance=1), "好奇"
                    return idea, "好奇"

                with (patch.object(thinking.random, "random", return_value=0),
                      patch.object(thinking, "choose_seed", return_value=seed),
                      patch.object(thinking, "associate", side_effect=associate) as draw):
                    thinking.check(self.client, self.root, cancelled.is_set)
                draw.assert_called_once()
                if case == "采纳":
                    self.assertLess(self.values()["探索"], before["探索"])
                else:
                    self.assertEqual(self.values(), before)
        self.assertIn(idea["idea"], self.run_chat("查看想法"))
        self.client.with_options.assert_not_called()
        self.create.assert_called_once()
        self.assertEqual(billing.load_stats()["rounds"], 1)
