"""模拟 DeepSeek、时钟与气泡投递，走实际聊天、持久化和本地指令流程。"""
import io
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from core import chat
from memory.prompt import IDEA_MARKER
from services import billing, config, pricing, storage
from tests.test_memory import response
from time_system.network_clock import BEIJING, clock


REQUEST = "我也喜欢音乐，再说说你喜欢的节奏吧"
IDEA = "聊聊雨点敲窗的切分音"
NOTE = IDEA_MARKER + '{"idea":"' + IDEA + '","importance":75}'
ACK = IDEA_MARKER + '{"shared":true}'


class ThoughtChatTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.now = self.enterContext(patch.object(clock, "now", return_value=datetime(
            2028, 1, 3, 10, tzinfo=BEIJING)))
        self.enterContext(patch.object(chat, "HISTORY_FILE", self.root / storage.HISTORY))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / storage.USAGE_STATS))
        self.enterContext(patch.object(pricing, "CACHE_FILE", self.root / storage.PRICES_CACHE))
        self.client = Mock()
        self.create = self.client.chat.completions.create

    def run_chat(self, *lines):
        with patch("builtins.input", side_effect=[*lines, "再见"]), redirect_stdout(io.StringIO()) as out:
            chat.chat(self.client, show_help=False)
        self.assertNotIn("这次操作没能完成", out.getvalue())
        self.assertNotIn(IDEA_MARKER, out.getvalue())
        return out.getvalue()

    def ask(self, line, reply="好呀。", finish="stop"):
        before = self.create.call_count
        result = response(reply=reply)
        result.choices[0].finish_reason = finish
        self.create.return_value = result
        self.assertNotIn(IDEA, self.run_chat(line))
        self.assertEqual(self.create.call_count, before + 1)
        return "\n".join(m["content"] for m in self.create.call_args.kwargs["messages"])

    def seed(self):
        self.assertIn(IDEA_MARKER, self.ask(REQUEST, "我喜欢跳跃一点的。" + NOTE))
        self.assertIn(IDEA, self.run_chat("查看想法"))

    def test_hidden_idea_survives_restart_then_is_shared_once(self):
        self.seed()
        self.assertEqual([row["content"] for row in chat.load_history()], [REQUEST, "我喜欢跳跃一点的。"])
        from memory.long_term import load_memory
        records = load_memory(self.root / storage.MEMORIES)["items"]
        self.assertEqual([record["text"] for record in records], ["我也喜欢音乐"])
        self.assertNotIn(IDEA, str(records))
        local = self.run_chat("查看表达欲", "查看自主思考")
        self.assertIn("/100", local)
        self.assertIn("自主思考", local)
        self.assertEqual(self.create.call_count, 1)
        self.assertIn(IDEA, self.ask("然后呢？"))
        self.assertIn(IDEA, self.ask(REQUEST, "雨点落在窗上也很有节奏感。" + ACK))
        self.assertNotIn(IDEA, self.run_chat("查看想法"))
        self.assertNotIn(IDEA, self.ask(REQUEST))
        self.assertNotIn(IDEA_MARKER, str(chat.load_history()))
        self.assertEqual(billing.load_stats()["rounds"], 4)

    def test_unrelated_or_brief_turn_does_not_consume_the_idea(self):
        self.seed()
        for line in ("你好呀", "猜猜我去哪了！", "我在练习游泳", "音乐的话简单说说", "今天练音乐好累啊"):
            self.assertNotIn(IDEA, self.ask(line, "嗯。" + ACK))
        self.assertIn(IDEA, self.run_chat("查看想法"))
        self.assertNotIn(IDEA, self.ask("先不聊音乐了"))
        self.assertNotIn(IDEA, self.run_chat("查看想法"))
        self.assertNotIn(IDEA, self.ask(REQUEST))

    def test_archived_or_expired_topics_stay_closed(self):
        self.seed()
        self.now.return_value += timedelta(days=4)
        self.assertNotIn(IDEA, self.ask(REQUEST))
        self.seed()
        self.assertNotIn(IDEA, self.ask("以后不要再提音乐了"))
        self.assertNotIn(IDEA_MARKER, self.ask(REQUEST, "嗯。" + NOTE))
        self.assertNotIn(IDEA, self.run_chat("查看想法"))

    def test_clear_ideas_is_local_and_confirmed_separately_from_chat(self):
        self.seed()
        original = chat.load_history()
        self.run_chat("清空想法", "取消")
        self.assertIn(IDEA, self.run_chat("查看想法"))
        self.run_chat("清空想法", "确认删除")
        self.assertNotIn(IDEA, self.run_chat("查看想法"))
        self.assertEqual(chat.load_history(), original)
        self.assertEqual(self.create.call_count, 1)

    def test_history_or_profile_reset_forgets_pending_subjects(self):
        for commands in (("删除上一轮", "确认删除"), ("新建对话", "切换对话 1"),
                         ("清空全部聊天记录", "确认删除"), ("清空兴趣和话题", "确认删除"),
                         ("记住 我喜欢看海", "忘记 看海", "确认删除")):
            with self.subTest(commands=commands):
                self.seed()
                self.run_chat(*commands)
                self.assertNotIn(IDEA, self.run_chat("查看想法"))
                self.assertNotIn(IDEA, self.ask(REQUEST))

    def test_paused_thinking_or_disabled_automatic_memory_suppresses_notes(self):
        self.seed()
        self.assertIn(IDEA, self.run_chat("开启自动记忆", "查看想法"))
        config.update_option(self.root, "thinking", "mode", "暂停")
        prompt = self.ask(REQUEST, "嗯。" + ACK)
        self.assertNotIn(IDEA, prompt)
        self.assertNotIn(IDEA_MARKER, prompt)
        config.update_option(self.root, "thinking", "mode", "本地")
        for command in ("关闭自动记忆", "暂停记忆"):
            self.run_chat(command)
            self.assertNotIn(IDEA_MARKER, self.ask(REQUEST, "嗯。" + NOTE))
            self.run_chat("开启自动记忆")
            self.assertNotIn(IDEA, self.run_chat("查看想法"))

    def test_partial_answer_only_saves_idea_once_fully_delivered(self):
        self.create.return_value = response(reply="我喜欢跳跃一点的。\n尤其是鼓点。" + NOTE)
        with patch.object(chat, "deliver", side_effect=[(1, True), (1, False)]):
            output = self.run_chat(REQUEST, "等等", "查看想法", "继续说", "查看想法")
        self.assertEqual(output.count(IDEA), 1)
        self.assertEqual(chat.load_history()[-1]["content"], "我喜欢跳跃一点的。\n尤其是鼓点。")
        self.assertEqual(self.create.call_count, 1)
        self.assertEqual(billing.load_stats()["rounds"], 1)

    def test_truncation_or_unsaved_message_cannot_change_ideas(self):
        self.ask(REQUEST, "好呀。" + NOTE, finish="length")
        self.assertNotIn(IDEA, self.run_chat("查看想法"))
        with patch.object(chat, "append_turn", return_value=False):
            self.ask(REQUEST, "好呀。" + NOTE)
        self.assertNotIn(IDEA, self.run_chat("查看想法"))
        self.seed()
        self.ask(REQUEST, "雨点的节奏。" + ACK, finish="length")
        with patch.object(chat, "deliver", return_value=(1, True)):
            self.ask(REQUEST, "好呀。\n雨点落在窗上也很有节奏感。" + ACK)
        self.assertEqual(chat.load_history()[-1]["content"], "好呀。")
        self.assertIn(IDEA, self.run_chat("查看想法"))

    def test_broken_state_is_preserved_and_does_not_interrupt_chat(self):
        path = self.root / storage.THOUGHTS
        path.write_bytes(b'{"version":1,')
        self.assertNotIn(IDEA_MARKER, self.ask(REQUEST, "我也喜欢。" + NOTE))
        self.assertEqual(chat.load_history()[-1]["content"], "我也喜欢。")
        self.assertEqual(path.read_bytes(), b'{"version":1,')
