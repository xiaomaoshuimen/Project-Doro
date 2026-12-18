"""用临时文件跑一次真正的聊天循环。模型、时钟和价格全部离线替代。"""
import io
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from character import growth, interests
from core import chat, initiative
from memory import topics
from services import billing, storage
from tests.test_memory import response
from time_system.network_clock import BEIJING, clock


class GrowthTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.file = self.root / storage.GROWTH
        self.now = datetime(2028, 1, 2, 10, tzinfo=BEIJING)
        self.time = self.enterContext(patch.object(clock, "now", return_value=self.now))
        self.enterContext(patch.object(chat, "HISTORY_FILE", self.root / storage.HISTORY))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / storage.USAGE_STATS))
        self.enterContext(patch.object(chat, "get_current_price", return_value=(None, "", None, "")))
        self.client = Mock()
        self.create = self.client.chat.completions.create
        self.create.return_value = response(reply='我也想看看！\n<DORO_EMOTION>{"好奇":20}')

    def run_chat(self, *lines):
        with redirect_stdout(io.StringIO()) as output, patch("builtins.input", side_effect=[*lines, "再见"]):
            chat.chat(self.client, show_help=False)
        return output.getvalue()

    def test_daily_learning_and_hidden_queries(self):
        start = growth.load(self.root)["interests"]
        for n in range(3):
            self.time.return_value = self.now + timedelta(days=n)
            output = self.run_chat("和小明拍了星空\n天文真有意思")
            self.assertNotIn("好奇", output)
            self.assertNotIn("话题详情", output)
        data = growth.load(self.root)
        self.assertTrue(topics.validate(data["topics"]))
        self.assertTrue(interests.validate(data["interests"]))
        self.assertEqual(data["topics"]["天文学"]["days"], 3)
        self.assertNotIn("小明", self.file.read_text(encoding="utf8"))
        self.assertEqual(start["音乐"], data["interests"]["音乐"])
        query = self.run_chat("查看兴趣", "话题详情 天文学", "兴趣详情 天文学")
        self.assertIn("天文学", query)
        self.assertIn("3 天", query)
        self.assertIn("熟悉", query)
        self.assertEqual(self.create.call_count, 3)
        self.assertEqual(len(chat.load_history()), 6)
        self.assertEqual(billing.load_stats()["rounds"], 3)

    def test_pause_skips_old_profile_and_changes(self):
        self.run_chat("听音乐啦")
        self.assertIn("你自己对音乐", self.create.call_args.kwargs["messages"][0]["content"])
        before = self.file.read_bytes()
        self.run_chat("暂停记忆", "听音乐啦", "我在学编程")
        for call in self.create.call_args_list[-2:]:
            self.assertNotIn("你自己对音乐", call.kwargs["messages"][0]["content"])
        self.assertEqual(self.file.read_bytes(), before)

    def test_links_require_topic_in_current_context(self):
        self.run_chat("编程和摄影", "编程和摄影", "又在编程")
        self.assertIn("摄影", self.create.call_args.kwargs["messages"][0]["content"])
        self.run_chat("新建对话", "又在编程")
        self.assertNotIn("摄影", str(self.create.call_args.kwargs["messages"]))

    def test_reset_is_local_confirmed_and_keeps_original_tastes_and_chat(self):
        profile = growth.load(self.root)
        self.run_chat("今天天文观测很成功")
        before = self.file.read_bytes()
        self.assertIn("已取消", self.run_chat("清空兴趣和话题", "取消"))
        self.assertEqual(self.file.read_bytes(), before)
        self.assertIn("已清空", self.run_chat("清空兴趣和话题", "确认删除"))
        self.assertEqual(growth.load(self.root), profile)
        self.assertEqual(len(chat.load_history()), 2)
        self.create.assert_called_once()

    def test_blocked_topic_and_no_topic_in_prior_reply(self):
        self.run_chat("今天想聊游戏", "先别聊这个了")
        data = growth.load(self.root)
        self.assertTrue(topics.blocked(data["topics"], "游戏"))
        self.assertTrue(growth.assess(data, "游戏", self.now).avoid)
        self.run_chat("可以聊游戏了")
        self.assertFalse(topics.blocked(growth.load(self.root)["topics"], "游戏"))

    def test_failed_save_skip_and_bad_file_stays_untouched(self):
        profile = growth.load(self.root)
        with patch.object(chat, "save_exchange", side_effect=OSError):
            self.run_chat("学编程")
        self.assertEqual(profile, growth.load(self.root))
        self.file.write_bytes(b"broken")
        self.assertIn("我也想看看", self.run_chat("学编程"))
        self.assertIn("保留原文件", self.run_chat("查看兴趣"))
        self.assertEqual(self.file.read_bytes(), b"broken")

    def test_private_opt_out_and_no_learning_from_empty_answer(self):
        profile = growth.load(self.root)
        self.run_chat("别记这个，我喜欢听音乐", "我忘了游戏密码")
        self.create.return_value = response(reply='<DORO_EMOTION>{"好奇":10}')
        self.run_chat("我在学编程")
        self.assertEqual(growth.load(self.root), profile)

    def test_truncated_model_response_cannot_grow_topics(self):
        result = response(reply="先聊聊摄影。")
        result.choices[0].finish_reason = "length"
        self.create.return_value = result
        self.run_chat("我爱摄影")
        self.assertFalse(growth.load(self.root)["topics"])
        self.assertIn("摄影", chat.load_history()[-1]["content"])

    def test_no_proactive_call_after_do_not_discuss(self):
        self.run_chat("我不想再聊工作")
        self.time.return_value += timedelta(hours=4)
        from services import config
        config.update_option(self.root, "initiative", "enabled", True)
        with patch.object(initiative, "next_attempt", return_value=(1, 1)):
            self.assertIsNone(initiative.check(self.client, self.root, lambda: False))
        self.client.with_options.assert_not_called()
