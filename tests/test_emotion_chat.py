"""在临时目录模拟普通聊天，验证情绪和记忆共用一次模型请求。"""
import io
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from character.emotions import read_state
from core import chat
from memory.long_term import load_memory
from memory.prompt import unpack_reply
from services import billing, storage
from tests.test_memory import response
from time_system import network_clock


NOW = datetime(2028, 1, 3, 10, 0, tzinfo=network_clock.BEIJING)
EVENT = '<DORO_EMOTION>{"好奇":20}'


class EmotionChatTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / storage.EMOTIONS
        self.memory = self.root / storage.MEMORIES
        self.enterContext(patch.object(network_clock.clock, "now", return_value=NOW))
        self.enterContext(patch.object(chat, "HISTORY_FILE", self.root / storage.HISTORY))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / storage.USAGE_STATS))
        self.enterContext(patch.object(chat, "get_current_price", return_value=(None, "", None, "")))
        self.client = Mock()
        self.create = self.client.chat.completions.create
        self.create.return_value = response(reply="能讲讲吗？\n" + EVENT)

    def run_chat(self, *messages):
        output = io.StringIO()
        with redirect_stdout(output), patch("builtins.input", side_effect=[*messages, "再见"]):
            chat.chat(self.client, show_help=False)
        return output.getvalue()

    def test_one_request_saves_both_and_displays_only_body(self):
        before = read_state(self.root, NOW)
        self.create.return_value = response("我喜欢观星", reply="能讲讲吗？\n" + EVENT)
        output = self.run_chat("我喜欢观星")
        self.create.assert_called_once()
        self.assertEqual(billing.load_stats()["rounds"], 1)
        self.assertIn("能讲讲吗？", output)
        self.assertNotIn("<DORO_", output)
        self.assertEqual(chat.load_history()[-1]["content"], "能讲讲吗？")
        self.assertEqual(load_memory(self.memory)["items"][0]["text"], "我喜欢观星")
        self.assertNotIn("观星", self.path.read_text(encoding="utf8"))
        after = read_state(self.root, NOW)
        self.assertAlmostEqual(after["好奇"] - before["好奇"], 20)
        self.assertAlmostEqual(after["期待"] - before["期待"], 6)
        self.assertAlmostEqual(after["无聊"] - before["无聊"], -10)

    def test_new_session_receives_changed_mood_in_system_prompt(self):
        # 固定时间提示，排除首轮和重启时相处时间描述的差异。
        with patch("memory.prompt.time_context", return_value="同一时刻"):
            self.run_chat("有个谜语")
            self.run_chat("有个谜语")
        first, second = [call.kwargs["messages"][0]["content"] for call in self.create.call_args_list]
        self.assertNotEqual(first, second)
        self.assertIn("好奇", second)

    def test_local_queries_do_not_call_model_or_create_records(self):
        output = self.run_chat("查看情绪", "查看心情", "情绪详情")
        self.assertIn("好奇", output)
        self.assertIn("担心", output)
        self.create.assert_not_called()
        for file in (chat.HISTORY_FILE, self.path, self.memory, billing.STATS_FILE):
            self.assertFalse(file.exists())

    def test_only_successful_saved_turn_can_change_mood(self):
        self.run_chat("有个谜语")
        before = self.path.read_bytes()
        with patch.object(chat, "save_exchange", side_effect=OSError("模拟写入失败")):
            self.assertIn("未保存", self.run_chat("再猜一次"))
        self.assertEqual(self.path.read_bytes(), before)
        self.create.return_value = response(reply=EVENT)
        self.assertIn("没有收到完整回复", self.run_chat("要提示吗"))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(len(chat.load_history()), 2)

    def test_corrupt_file_preserved_without_blocking_chat(self):
        self.path.write_bytes(b'{"broken":')
        output = self.run_chat("有个谜语")
        self.assertNotIn("<DORO_", output)
        self.assertEqual(chat.load_history()[-1]["content"], "能讲讲吗？")
        self.assertEqual(self.path.read_bytes(), b'{"broken":')

    def test_paused_memory_does_not_block_emotions_or_send_old_facts(self):
        self.run_chat("记住 我喜欢观星", "暂停记忆", "我喜欢猜谜")
        self.create.assert_called_once()
        sent = str(self.create.call_args.kwargs["messages"])
        self.assertNotIn("观星", sent)
        self.assertNotIn("<DORO_MEMORY>", sent)
        self.assertEqual(len(load_memory(self.memory)["items"]), 1)
        self.assertTrue(self.path.exists())
        self.assertEqual(chat.load_history()[-1]["content"], "能讲讲吗？")


    def test_truncated_answer_does_not_trigger_reaction_or_memory(self):
        result = response("我喜欢观星", reply="一起看看吧。\n" + EVENT)
        result.choices[0].finish_reason = "length"
        self.create.return_value = result
        self.assertIn("一起看看吧。", self.run_chat("我喜欢观星"))
        self.assertFalse(self.path.exists())
        self.assertFalse(self.memory.exists())
        self.assertEqual(billing.load_stats()["rounds"], 1)

    def test_praise_and_negative_delta_reach_storage(self):
        before = read_state(self.root, NOW)
        self.create.return_value = response(reply='哎呀。\n<DORO_EMOTION>{"害羞":10,"无聊":-5,"被夸":true}')
        self.run_chat("你做得真好")
        after = read_state(self.root, NOW)
        self.assertAlmostEqual(after["开心"] - before["开心"], 2)
        self.assertAlmostEqual(after["无聊"] - before["无聊"], -5)


class ReplyFormatTests(unittest.TestCase):
    def test_invalid_reaction_keeps_body_and_memory(self):
        for data in ('{"生气":999}', '{"开心":true}', '{"担心":"10"}', '{"好奇":2.5}',
                     '{"开心":10,"期待":5,"害羞":5}', '{"好奇":NaN}', '{"心情":3}', '[1]', '{'):
            with self.subTest(data=data):
                raw = '谢谢！\n<DORO_EMOTION>' + data + '\n<DORO_MEMORY>[{"kind":"基础","text":"我叫小明"}]'
                reply, suggestions, event = unpack_reply(raw, True)
                self.assertEqual(reply, '谢谢！')
                self.assertEqual(suggestions[0]["text"], "我叫小明")
                self.assertIsNone(event)

    def test_reordered_markers_and_incomplete_memory(self):
        reply, suggestions, event = unpack_reply("问我吧！\n<DORO_MEMORY>[{\n" + EVENT, True)
        self.assertEqual((reply, suggestions), ("问我吧！", []))
        self.assertEqual(event.changes, {"好奇": 20})
        self.assertEqual(unpack_reply("好呀" + EVENT, False)[0], "好呀")
        self.assertEqual(unpack_reply("好呀\n" + EVENT + "\n" + EVENT, True), ("好呀", [], None))

    def test_consecutive_or_cut_off_inline_markers_are_hidden(self):
        reply, items, reaction = unpack_reply("好呀。" + EVENT + '<DORO_MEMORY>[{"kind":"基础","text":"我叫小明"}]', True)
        self.assertEqual(reply, "好呀。")
        self.assertEqual(items[0]["text"], "我叫小明")
        self.assertEqual(reaction.changes, {"好奇": 20})
        self.assertEqual(unpack_reply('好呀。<DORO_EMOTION>{"生气":', False), ("好呀。", [], None))

    def test_keep_code_examples_and_quoted_text(self):
        for example in ("比如 `" + EVENT + "` 这个例子", "示例\n```text\n" + EVENT + "\n```"):
            self.assertEqual(unpack_reply(example, True), (example, [], None))
        text = '我正在学用 <DORO_EMOTION> 标签'
        raw = '嗯。\n<DORO_MEMORY>[{"kind":"事件","text":"' + text + '"}]\n' + EVENT
        reply, items, reaction = unpack_reply(raw, True)
        self.assertEqual(items[0]["text"], text)
        self.assertEqual(reaction.changes, {"好奇": 20})
