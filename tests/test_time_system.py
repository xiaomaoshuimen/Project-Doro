"""时间与身份测试。只用模拟服务器、模拟模型和临时文件。"""
import io
import json
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from memory import conversations
from core import chat as main
from memory import prompt as memory_prompt
from time_system import network_clock
from time_system import time_chat
from character.identity import BIRTHDAY
from time_system.network_clock import BEIJING, Clock, NTP_EPOCH
from time_system.session import TimeSession, read_record

NOW = datetime(2028, 2, 29, 23, 59, 54, tzinfo=BEIJING)


class ClockTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.tick = self.enterContext(patch("time_system.network_clock.time.monotonic", return_value=100))
        self.clock.anchor = NOW.timestamp(), 100

    def test_follows_monotonic_across_midnight(self):
        self.tick.return_value = 110
        self.assertEqual(self.clock.now(), NOW + timedelta(seconds=10))
        self.assertEqual(self.clock.now().date(), date(2028, 3, 1))

    def test_small_difference_needs_one_source(self):
        source = Mock()
        self.assertTrue(self.clock.sync([("主站", lambda: NOW.timestamp()+30), ("备站", source)]))
        source.assert_not_called()
        self.assertEqual(self.clock.now(), NOW + timedelta(seconds=30))

    def test_mismatch_needs_second_source(self):
        far = NOW.timestamp() + 3600
        self.assertFalse(self.clock.sync([("甲", lambda: far)]))
        self.assertFalse(self.clock.sync([("甲", lambda: far), ("乙", lambda: far-4)]))
        self.assertEqual(self.clock.now(), NOW)
        self.assertTrue(self.clock.sync([("甲", lambda: far), ("乙", lambda: far+1)]))
        self.assertEqual(self.clock.now(), NOW + timedelta(hours=1, seconds=1))

    def test_failed_network_never_discards_previous_time(self):
        bad = Mock(side_effect=TimeoutError())
        self.assertFalse(self.clock.sync([("超时", bad)]))
        self.assertEqual(self.clock.now(), NOW)
        fresh = Clock()
        self.assertFalse(fresh.sync([("错误", bad)]))
        self.assertIn("电脑时间", fresh.describe())
        self.assertEqual(fresh.now().tzinfo, BEIJING)

    def test_ntp_response_validation(self):
        packet = bytearray(48)
        packet[:2] = b"\x24\x02"
        packet[24:32] = b"abcdefgh"
        packet[40:48] = int((NOW.timestamp()+NTP_EPOCH)*2**32).to_bytes(8, "big")
        with patch("time_system.network_clock.secrets.token_bytes", return_value=b"abcdefgh"), \
             patch("time_system.network_clock.socket.socket") as sock:
            recv = sock.return_value.__enter__.return_value.recv
            recv.return_value = packet
            self.assertEqual(network_clock.ntp_time("example"), NOW.timestamp())
            for i, value in ((0, 227), (1, 0), (24, 0)):
                broken = packet.copy()
                broken[i] = value
                recv.return_value = broken
                with self.assertRaises(ValueError):
                    network_clock.ntp_time("example")
            recv.return_value = b""
            with self.assertRaises(ValueError):
                network_clock.ntp_time("example")

    def test_https_uses_only_fresh_headers(self):
        with patch("time_system.network_clock.urlopen") as opening:
            response = opening.return_value.__enter__.return_value
            response.status = 200
            response.headers = {"Date": "Tue, 29 Feb 2028 15:59:54 GMT"}
            def stub(request, **kw):
                self.assertEqual(request.method, "HEAD")
                self.assertIsNone(request.data)
                response.url = request.full_url
                return opening.return_value
            opening.side_effect = stub
            self.assertEqual(network_clock.https_time(), NOW.timestamp())
            response.headers["Age"] = "120"
            with self.assertRaises(ValueError):
                network_clock.https_time()


class LocalTimeTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.path = root / "time_stats.json"
        self.history = root / "history.json"
        self.enterContext(patch.object(main, "HISTORY_FILE", self.history))
        self.enterContext(patch.object(main, "get_current_price", return_value=(None, "", None, "")))
        self.enterContext(patch.object(main, "record_usage"))
        self.enterContext(patch.object(network_clock.clock, "now", return_value=NOW))
        self.client = Mock()
        self.create = self.client.chat.completions.create
        self.create.return_value = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="好的"))], usage=None)

    def chat(self, *lines):
        out = io.StringIO()
        with redirect_stdout(out), patch("builtins.input", side_effect=[*lines, "再见"]):
            main.chat(self.client, show_help=False)
        return out.getvalue()

    def test_no_meeting_in_public_defaults(self):
        out = self.chat("Doro，你叫什么名字？", "你的生日是哪天", "我们认识多久了？", "查看时间",
                        "现在几点了？", "明天星期几？", "昨天几号？")
        self.assertIn("我是 Doro", out)
        self.assertEqual(BIRTHDAY, date(2026, 12, 17))
        self.assertIn("2026 年 12 月 17 日", out)
        self.assertIn("还没有记录到我们的初遇日", out)
        self.assertIn("23:59:54", out)
        self.assertIn("2028年3月1日，星期三", out)
        self.assertIn("2028年2月28日，星期一", out)
        self.assertFalse(self.history.exists())
        self.assertIsNone(read_record(self.path)["first_meeting"])
        self.create.assert_not_called()

    def test_new_user_meets_on_first_success(self):
        self.chat("你好")
        self.assertEqual(read_record(self.path)["first_meeting"], "2028-02-29")
        self.assertIn("第 1 天", self.chat("我们认识几天了？"))
        self.assertNotIn("你好", self.path.read_text(encoding="utf8"))
        self.assertIn("初遇日尚不确定", self.create.call_args.kwargs["messages"][0]["content"])

    def test_returning_user_gets_a_familiar_local_introduction(self):
        self.chat("好久不见")
        self.assertIn("我是 Doro 呀", self.chat("你是谁？"))
        self.create.assert_called_once()
        self.assertEqual(len(main.load_history()), 2)

    def test_forget_or_clear_does_not_change_identity(self):
        first = {"version": 1, "first_meeting": "2028-02-28"}
        self.path.write_text(json.dumps(first), encoding="utf8")
        self.chat("记住 我喜欢春天", "你好", "忘记 1", "确认删除", "清空全部聊天记录", "确认删除")
        self.assertEqual(main.load_history(), [])
        out = self.chat("查看相处时间", "你的生日是什么时候")
        self.assertIn("相识的第 2 天", out)
        self.assertIn("还没有可确认时间", out)
        self.assertIn("2026 年 12 月 17 日", out)

    def test_prompt_is_current_and_history_is_plain(self):
        self.chat("暂停记忆", "现在几点了，你想出去走走吗？")
        self.assertEqual(self.create.call_count, 1)
        sent = self.create.call_args.kwargs["messages"]
        self.assertIn("Doro", sent[0]["content"])
        self.assertIn("星期二 23:59", sent[0]["content"])
        self.assertIn("深夜", sent[0]["content"])
        self.assertNotIn("北京时间", self.history.read_text(encoding="utf8"))
        self.assertEqual(sent[-1], main.load_history()[0])
        self.assertEqual(set(sent[-1]), {"role", "content"})
        self.assertIn("replied_at", conversations.current(conversations.load_book(self.history))["turns"][0])

    def test_no_old_or_cross_session_times(self):
        self.history.write_text('[{"role":"user","content":"旧记录"}]', encoding="utf8")
        self.assertIn("还没有可确认时间", self.chat("查看相处时间"))
        self.chat("你好", "又见面啦")
        self.assertIn("上次交流", self.create.call_args.kwargs["messages"][0]["content"])
        self.chat("新建对话", "你好")
        self.assertNotIn("上次交流", self.create.call_args.kwargs["messages"][0]["content"])

    def test_no_meeting_on_failure(self):
        self.create.return_value.choices = []
        self.chat("你好")
        self.assertIsNone(read_record(self.path)["first_meeting"])
        self.assertFalse(self.history.exists())

    def test_total_chat_excludes_long_gaps_and_downtime(self):
        with patch("time_system.session.time.monotonic", return_value=0) as tick:
            with TimeSession(self.path, online=False) as session:
                tick.return_value = 500
                session.record_chat(0, 1, NOW)
                session.record_chat(15, 16, NOW)
                session.record_chat(480, 482, NOW)
                self.assertEqual(session.chat_seconds, 18)
            saved = read_record(self.path)
            self.assertEqual(saved["total_runtime"], 500)
            with patch("time_system.session.beijing_now", return_value=NOW + timedelta(hours=2)):
                with TimeSession(self.path, online=False) as again:
                    self.assertEqual(again.offline_duration(), 7200)
                    self.assertEqual(again.chat_seconds, 18)

    def test_streak_does_not_include_background_or_idle(self):
        with patch("time_system.session.time.monotonic", return_value=0) as tick:
            session = TimeSession(self.path, online=False)
            self.assertIsNone(session.streak())
            tick.return_value = 600
            session.record_chat(600, 602, NOW)
            session.record_chat(902, 903, NOW)
            tick.return_value = 1203
            self.assertEqual(session.streak(), (2, 303, True))
            self.assertIn("5分钟3秒", time_chat.streak_text(session))
            tick.return_value += 1
            self.assertEqual(session.streak(), (2, 303, False))
            self.assertIn("上一段", time_chat.streak_text(session))
            session.record_chat(1204, 1206, NOW)
            tick.return_value = 1206
            self.assertEqual(session.streak(), (1, 2, True))
            self.assertEqual(session.chat_seconds, 305)
            session.reset_streak()
            self.assertIsNone(session.streak())
            self.assertEqual(session.chat_seconds, 305)

    def test_queries_do_not_count_as_chat(self):
        out = self.chat("你好", "Doro，我们多久没聊天了？", "你这次运行了多久", "这次聊了多久",
                        "新建对话", "我们聊了多久", "你上次离线了多久？")
        self.assertEqual(self.create.call_count, 1)
        self.assertIn("上次聊天距今", out)
        self.assertIn("这次已运行", out)
        self.assertIn("这段聊了 1 轮", out)
        self.assertIn("还没有正在计时", out)
        self.assertIn("计算离线时长", out)
        self.assertNotIn("聊了多久", self.history.read_text(encoding="utf8"))

    def test_gap_is_different_from_offline_and_only_sent_once(self):
        self.chat("你好")
        with patch.object(network_clock.clock, "now", return_value=NOW+timedelta(days=2)):
            with TimeSession(self.path, online=False) as early:
                early.checkpoint(exiting=True)
        # 同时冻结两个时钟，以免查询时实际经过的毫秒被从整 3 小时里减去。
        with patch.object(network_clock.clock, "now", return_value=NOW+timedelta(days=2, hours=3)), \
             patch("time_system.session.time.monotonic", return_value=100):
            out = self.chat("我们多久没聊了", "你离线了多久", "继续吧", "再讲一次")
        self.assertIn("2天3小时", out)
        self.assertIn("离线了 3小时", out)
        first = self.create.call_args_list[-2].kwargs["messages"][0]["content"]
        second = self.create.call_args_list[-1].kwargs["messages"][0]["content"]
        self.assertIn("隔天再聊", first)
        self.assertIn("离线了 3小时", first)
        self.assertIn("2天3小时", first)
        self.assertIn("直接接话", second)
        self.assertNotIn("隔天再聊", second)
        self.assertNotIn("离线了", second)
        self.assertNotIn("2天3小时", self.history.read_text(encoding="utf8"))

    def test_interval_hints_not_based_on_calendar_day_or_future(self):
        for seconds, expected in [(15, "直接接话"), (300, "直接接话"), (301, "短暂停顿"),
                                  (3600, "隔了一阵"), (10800, "隔了几个小时"),
                                  (86400, "隔天再聊"), (604800, "一周以上")]:
            self.assertIn(expected, time_chat.time_context(NOW+timedelta(seconds=seconds), NOW))
        self.assertNotIn("上次交流", time_chat.time_context(NOW, NOW+timedelta(minutes=1)))
        self.chat("你好", "暂停记忆", "继续")
        self.assertNotIn("上次交流", self.create.call_args.kwargs["messages"][0]["content"])

    def test_interruption_does_not_invent_exit_time(self):
        session = TimeSession(self.path, online=False)
        session.checkpoint()
        self.assertIsNone(TimeSession(self.path, online=False).offline_duration())
        self.assertIn("退出时间不确定", self.chat("查看相处时间"))

    def test_bad_state_is_preserved(self):
        for content in ("{", '{"first_meeting": 3}', '{"version":1,"first_meeting":"broken"}'):
            self.path.write_text(content, encoding="utf8")
            self.assertIn("已保留原文件", self.chat("查看相处时间"))
            self.assertEqual(self.path.read_text(encoding="utf8"), content)

    def test_no_inferred_offline_stories(self):
        text = time_chat.time_context(NOW, NOW-timedelta(days=2))
        self.assertIn("2天", text)
        self.assertIn("不要推断", text)
        self.assertNotIn("睡", text)


class ConfigClockTests(unittest.TestCase):
    def test_offline_still_runs_checkpoints_and_manual_sync_is_blocked(self):
        settings = {"online_sync": False, "sync_interval_hours": 9}
        with TemporaryDirectory() as folder, patch("time_system.session.clock.sync") as sync:
            path = Path(folder) / "time_stats.json"
            session = TimeSession(path, online=True, sync_settings=settings)
            self.assertEqual(session.sync_interval, 9 * 3600)
            self.assertTrue(session.background)
            self.assertFalse(session.online)
            self.assertIn("未启用", time_chat.local_answer("同步时间", session, {}))
            with patch.object(session.wake, "wait", side_effect=lambda _: session.__exit__()):
                session.run()
            sync.assert_not_called()
            self.assertTrue(read_record(path)["last_exit_time"])


if __name__ == "__main__":
    unittest.main()
