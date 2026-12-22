"""用临时目录和假客户端检查桌宠的只读详情以及原有的终端输出。"""
import io
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from character import emotions, growth
from core import chat, commands, turns
from core.interaction import channel
from memory import topics
from services import billing, pricing, storage
from time_system.network_clock import BEIJING, clock
from time_system.session import TimeSession


NOW = datetime(2026, 12, 17, 10, tzinfo=BEIJING)
ROUTES = {
    "查看兴趣": "interests", "查看话题": "topics", "查看价格": "prices",
    "情绪详情": "mood", "查看直觉": "intuition", "查看音乐审美": "music_taste",
    "对话帮助": "chat_help", "记忆帮助": "memory_help",
}


class DetailQueryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(clock, "now", return_value=NOW))
        self.enterContext(patch.object(chat, "HISTORY_FILE", self.root / storage.HISTORY))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / storage.USAGE_STATS))
        self.enterContext(patch.object(pricing, "CACHE_FILE", self.root / storage.PRICES_CACHE))
        self.enterContext(patch.object(pricing, "PRICE_FILE", self.root / "prices.json"))
        self.refresh = self.enterContext(patch.object(commands, "refresh_prices"))
        self.client = Mock()

    def local_queries(self):
        with patch("builtins.input", side_effect=[*ROUTES, "再见"]), redirect_stdout(io.StringIO()) as out:
            chat.chat(self.client, show_help=False)
        self.assertNotIn("这次操作没能完成", out.getvalue())
        self.assertFalse(chat.HISTORY_FILE.exists())
        self.assertFalse(billing.STATS_FILE.exists())
        self.client.chat.completions.create.assert_not_called()
        self.client.with_options.assert_not_called()
        self.refresh.assert_not_called()
        return out.getvalue()

    def view(self, command, book=None):
        with patch.object(channel, "page", create=True) as page, patch.object(channel, "write", create=True) as write:
            self.assertTrue(commands.handle_local_command(command, book, None, self.root, None))
        write.assert_not_called()
        page.assert_called_once()
        name, data, keyword = page.call_args.args
        self.assertEqual((name, keyword), (ROUTES[command], ""))
        return data

    def test_only_exact_commands_open_these_pages(self):
        for command, name in ROUTES.items():
            self.assertTrue(turns.is_local(command))
            self.assertTrue(turns.is_query(command))
            self.assertEqual(turns.page_query(command), (name, ""))
            self.assertIsNone(turns.page_query(command + "之后再聊"))
        for other in ("查看话题状态", "查看心情", "更新价格", "话题详情 音乐"):
            self.assertIsNone(turns.page_query(other))

    def test_desktop_queries_stay_local_without_creating_a_profile(self):
        with patch.object(channel, "page", create=True) as page:
            output = self.local_queries()
        self.assertEqual([entry.args[0] for entry in page.call_args_list], list(ROUTES.values()))
        for entry in page.call_args_list:
            name, data, keyword = entry.args
            self.assertEqual(keyword, "")
            self.assertNotIn(data["summary"], output)
            self.assertTrue(data["summary"])
            if name in ("topics", "interests", "prices", "intuition", "music_taste"):
                self.assertEqual(data["items"], [])
            else:
                self.assertTrue(data["items"])
                for item in data["items"]:
                    self.assertTrue(item["title"] and item["text"])
        self.assertFalse((self.root / storage.GROWTH).exists())
        self.assertFalse((self.root / storage.MEMORIES).exists())

    def test_intuition_shares_read_only_snapshot_with_terminal(self):
        book = commands.load_book(chat.HISTORY_FILE)
        data = dict(summary="仅在本地统计", items=[dict(title="短句和问号", text="同一轮继续补发了 3 次")])
        with patch.object(commands.intuition, "snapshot", return_value=data) as snapshot:
            self.assertEqual(self.view("查看直觉", book), data)
            snapshot.assert_called_once_with(book, commands.load_memory(self.root / storage.MEMORIES))
            with redirect_stdout(io.StringIO()) as out:
                self.assertTrue(commands.handle_local_command("查看直觉", book, None, self.root, None))
        for part in ("仅在本地统计", "短句和问号", "同一轮继续补发了 3 次"):
            self.assertIn(part, out.getvalue())
        self.assertFalse(chat.HISTORY_FILE.exists())
        self.assertFalse((self.root / storage.MEMORIES).exists())

    def test_intuition_handles_missing_book_and_preserves_broken_memory(self):
        self.assertIsNone(self.view("查看直觉"))
        path = self.root / storage.MEMORIES
        path.write_bytes(b'{"incomplete":')
        book = commands.load_book(chat.HISTORY_FILE)
        self.assertIsNone(self.view("查看直觉", book))
        with redirect_stdout(io.StringIO()) as out:
            self.assertTrue(commands.handle_local_command("查看直觉", book, None, self.root, None))
        self.assertIn("无法读取聊天直觉", out.getvalue())
        self.assertEqual(path.read_bytes(), b'{"incomplete":')
        self.assertIn("查看直觉", str(self.view("对话帮助")))

    def test_music_taste_is_shared_without_needing_a_chat_book(self):
        data = dict(summary="本地观察", items=[dict(title="声音起伏", text="还在了解自己的偏好")])
        with patch.object(commands.music_taste, "snapshot", return_value=data) as snapshot:
            self.assertEqual(self.view("查看音乐审美"), data)
            snapshot.assert_called_once_with(self.root)
            with redirect_stdout(io.StringIO()) as out:
                self.assertTrue(commands.handle_local_command("查看音乐审美", None, None, self.root, None))
            self.assertEqual(snapshot.call_count, 2)
        for part in ("本地观察", "声音起伏", "还在了解自己的偏好"):
            self.assertIn(part, out.getvalue())
        self.assertIn("查看音乐审美", str(self.view("对话帮助")))

    def test_unavailable_music_taste_is_not_treated_as_an_empty_profile(self):
        with patch.object(commands.music_taste, "snapshot", return_value=None):
            self.assertIsNone(self.view("查看音乐审美"))
            with redirect_stdout(io.StringIO()) as out:
                self.assertTrue(commands.handle_local_command("查看音乐审美", None, None, self.root, None))
        self.assertIn("无法读取音乐审美", out.getvalue())

    def test_topics_filter_blocked_and_interests_describe_saved_preferences(self):
        profile = growth.load(self.root)
        profile["interests"]["音乐"]["liking"] = 85
        graph = profile["topics"]
        topics.update(graph, ["绘画"], NOW - timedelta(days=31), "绘画")
        topics.update(graph, ["编程"], NOW, "我在学编程")
        topics.update(graph, ["游戏"], NOW, "别聊游戏了")
        self.assertTrue(topics.blocked(graph, "游戏"))
        growth.save(self.root, profile)
        path = self.root / storage.GROWTH
        before = path.read_bytes()
        self.assertIn(dict(title="音乐", text="很喜欢"), self.view("查看兴趣")["items"])
        rows = self.view("查看话题")["items"]
        self.assertEqual({row["title"] for row in rows}, {"绘画", "编程"})
        self.assertIn(dict(title="编程", text="1 轮 · 1 天"), rows)
        self.assertIn("已沉寂", next(row["text"] for row in rows if row["title"] == "绘画"))
        self.assertEqual(path.read_bytes(), before)

    def test_mood_uses_all_eight_current_values_and_rounds_for_meters(self):
        state = dict(emotions.BASELINE, 好奇=60.6)
        emotions.save_state(self.root, state, NOW)
        path = self.root / storage.EMOTIONS
        before = path.read_bytes()
        data = self.view("情绪详情")
        self.assertIn("好奇", data["summary"])
        self.assertEqual(data["items"], [dict(title=k, text=f"{v:.0f} / 100") for k, v in state.items()])
        self.assertEqual(path.read_bytes(), before)

    def test_price_uses_selected_model_and_local_time_without_refresh(self):
        rates = {"peak": {"cache_hit": .04, "cache_miss": 2, "output": 8},
                 "off_peak": {"cache_hit": .02, "cache_miss": 1, "output": 4}}
        storage.save_json(pricing.CACHE_FILE, {"deepseek-example": rates, "last_updated": NOW.isoformat()})
        storage.save_json(self.root / storage.CONFIG, {"model": {"name": "deepseek-example"}})
        for hour, period, price in ((10, "高峰", "8 元"), (21, "空闲", "4 元")):
            clock.now.return_value = NOW.replace(hour=hour)
            data = self.view("查看价格")
            for word in ("deepseek-example", period, "每百万 Token"):
                self.assertIn(word, data["summary"])
            self.assertIn(dict(title="输出", text=price), data["items"])
            self.assertIn(dict(title="上次同步", text="2026-12-17 10:00"), data["items"])
        self.refresh.assert_not_called()

    def test_broken_files_are_preserved_and_help_still_works(self):
        for file, labels in ((storage.GROWTH, ("查看兴趣", "查看话题")), (storage.EMOTIONS, ("情绪详情",))):
            path = self.root / file
            path.write_bytes(b'{"incomplete":')
            for label in labels:
                self.assertIsNone(self.view(label))
            self.assertEqual(path.read_bytes(), b'{"incomplete":')
        self.assertIn("清空当前对话", str(self.view("对话帮助")))
        self.assertEqual(self.view("记忆帮助"), turns.MEMORY_HELP)

    def test_terminal_keeps_existing_text_commands(self):
        output = self.local_queries()
        for label in ("兴趣详情", "还没有可显示的话题", "更新价格", "担心", "删除消息 3",
                      "暂停记忆", "查看直觉", "查看音乐审美"):
            self.assertIn(label, output)

    def test_manual_sync_notification_has_no_empty_chat_line(self):
        notify = Mock()
        timer = TimeSession(self.root / storage.TIME_STATS, online=False, on_sync_result=notify)
        with patch.object(channel, "write", create=True) as write:
            self.assertTrue(commands.handle_local_command("同步时间", None, timer, self.root, None))
        notify.assert_called_once_with("sync_disabled")
        write.assert_not_called()
