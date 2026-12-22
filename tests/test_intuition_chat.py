"""离线跑真实聊天循环，核对桌宠连发样本的采集、查看与删除。"""
import io
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from core import chat, interaction, turns
from memory.conversations import current, load_book
from services import billing, storage
from tests.test_memory import response
from time_system.network_clock import BEIJING, clock


class IntuitionChatTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.path = root / storage.HISTORY
        now = datetime(2028, 1, 2, 10, tzinfo=BEIJING)
        self.enterContext(patch.object(clock, "now", return_value=now))
        self.enterContext(patch.object(chat, "HISTORY_FILE", self.path))
        self.enterContext(patch.object(billing, "STATS_FILE", root / storage.USAGE_STATS))
        self.enterContext(patch.object(chat, "get_current_price", return_value=(None, "", None, "")))
        self.client = Mock()
        self.create = self.client.chat.completions.create
        self.create.return_value = response(reply="我也想看看！")

    def run_chat(self, *lines):
        with redirect_stdout(io.StringIO()) as output, patch("builtins.input", side_effect=[*lines, "再见"]):
            chat.chat(self.client, show_help=False)
        return output.getvalue()

    def desktop(self, *lines):
        with patch.object(interaction.channel, "reply", side_effect=lambda parts, *_: (len(parts), False),
                          create=True):
            return self.run_chat(*lines)

    def rows(self):
        return current(load_book(self.path))["turns"]

    def test_only_desktop_records_the_wait_for_the_first_bubble(self):
        first = "事情是这样的"  # 「你说」紧接换行会被已有的引述过滤器跳过。
        text = first + "\n今天看见一只小松鼠，你想看吗？"
        self.assertNotEqual(turns.delay_ms(first), turns.delay_ms(text))
        self.desktop(text)
        self.run_chat(text)
        desktop, terminal = self.rows()
        self.assertEqual(desktop["rhythm_ms"], turns.delay_ms(first))
        self.assertNotIn("rhythm_ms", terminal)
        self.assertEqual(desktop["user"], text)
        self.assertNotIn("rhythm_ms", str(chat.load_history()))
        self.assertNotIn("rhythm_ms", str(self.create.call_args.kwargs["messages"]))

    def test_query_is_local_and_deleting_either_half_removes_the_sample(self):
        self.desktop("屋檐下有只小松鼠\n抱着一颗松果", "我画了小鲸鱼\n还涂上了蓝色")
        before = self.path.read_bytes()
        with patch.object(interaction.channel, "page", create=True) as page:
            output = self.desktop("查看直觉")
        page.assert_called_once()
        name, data, _ = page.call_args.args
        self.assertEqual(name, "intuition")
        self.assertIn("2 轮", data["summary"])
        self.assertNotIn(data["summary"], output)
        self.assertNotIn("小松鼠", str(data))
        self.assertNotIn("小鲸鱼", str(data))
        self.assertEqual(self.path.read_bytes(), before)
        self.run_chat("删除消息 1", "确认删除")
        self.assertNotIn("rhythm_ms", self.rows()[0])
        self.assertIn("1 轮", self.run_chat("查看直觉"))
        # 首轮只剩回复，第二轮的回复现在是第 3 条。
        self.run_chat("删除消息 3", "确认删除")
        self.assertNotIn("rhythm_ms", self.rows()[1])
        self.assertEqual(self.create.call_count, 2)
        self.assertEqual(billing.load_stats()["rounds"], 2)
        self.assertEqual([m["role"] for m in chat.load_history()], ["assistant", "user"])
        self.desktop("我想学画水彩\n刚买了颜料")
        self.assertIn("1 轮", self.run_chat("查看直觉"))
        self.assertEqual(self.create.call_count, 3)
        sent = str(self.create.call_args.kwargs["messages"])
        for hidden in ("查看直觉", data["summary"], "rhythm_ms", "小松鼠", "小鲸鱼"):
            self.assertNotIn(hidden, sent)

    def test_manual_turns_never_become_samples_after_auto_resumes(self):
        self.desktop("关闭自动记忆", "今天走了好远\n一直走到河边", "开启自动记忆")
        self.desktop("今天去看了花展\n兰花开得真好")
        manual, automatic = self.rows()
        self.assertNotIn("rhythm_ms", manual)
        self.assertIn("rhythm_ms", automatic)
        self.assertIn("1 轮", self.run_chat("查看直觉"))
        self.assertEqual(self.create.call_count, 2)

    def test_sensitive_opt_out_and_paused_turns_are_skipped(self):
        self.desktop("我在整理相册\n忘了相册密码", "别记这个\n今天我去河边散步了",
                     "暂停记忆", "今天买了个杯子\n印了小星星")
        rows = self.rows()
        self.assertEqual(len(rows), 3)
        for row in rows:
            self.assertNotIn("rhythm_ms", row)

    def test_truncation_and_partial_delivery_do_not_create_samples(self):
        truncated = response(reply="画得真好！")
        truncated.choices[0].finish_reason = "length"
        self.create.side_effect = [truncated, response(reply="我看到啦！\n这颜色真好看。")]
        self.desktop("画了一朵花\n画了好久")
        with patch.object(interaction.channel, "reply", return_value=(1, True), create=True):
            self.run_chat("我又画了片叶子\n用了浅绿色")
        first, second = self.rows()
        self.assertEqual(first["assistant"], "画得真好！")
        self.assertEqual(second["assistant"], "我看到啦！")
        self.assertNotIn("rhythm_ms", first)
        self.assertNotIn("rhythm_ms", second)
