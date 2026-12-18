"""只用临时文件和模拟回复，测试会话切换、历史兼容和确认删除。"""
import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from openai import APIStatusError, APITimeoutError

from services import billing, config
from memory import conversations
from core import chat as main
from core.interaction import reply_parts
from memory import long_term as memory


class ReplyPartsTests(unittest.TestCase):
    def test_short_replies_prefer_natural_breaks_and_keep_all_text(self):
        self.assertEqual(reply_parts("晚安呀"), ["晚安呀"])
        self.assertEqual(reply_parts("欸？！真的？\n太好了！"), ["欸？！真的？", "太好了！"])
        self.assertEqual(reply_parts("欸？！真的？太好了！"), ["欸？！", "真的？", "太好了！"])
        self.assertEqual(reply_parts("我猜 3.14。对不对？"), ["我猜 3.14。", "对不对？"])
        text = "等一下。我想到了！等等。再给个提示？"
        parts = reply_parts(text)
        self.assertEqual(len(parts), 3)
        self.assertEqual("".join(parts), text)

    def test_a_longer_middle_paragraph_does_not_merge_the_whole_reply(self):
        for length in (44, 45, 46, 80, 100, 101, 165):
            lines = ["我想想。", "嗯" * length, "猜中了吗？"]
            with self.subTest(length=length):
                self.assertEqual(reply_parts("\r\n\r\n".join(lines)), lines)
        self.assertEqual(reply_parts("我猜“海边”。我就押这个！"), ["我猜“海边”。", "我就押这个！"])
        lines = ["等等。", "我想想。", "有了！", "是不是去了山上？"]
        bubbles = reply_parts("\n".join(lines))
        self.assertTrue(2 <= len(bubbles) <= 3)
        self.assertEqual("\n".join(bubbles), "\n".join(lines))

    def test_keep_structured_and_long_answers_intact(self):
        for text in ("1. 导入模块\n2. 创建窗口", "买点水果：\n- 西瓜\n- 草莓",
                     "可以！\nhttps://example.org/a?b=1", "她说“真的吗？我也想去。”",
                     "第一步：打开程序。\n第二步：输入文字。", "可以。\n" + "详细说明" * 30):
            with self.subTest(text=text):
                self.assertEqual(reply_parts(text), [text])


class TestConversations(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.path = root / "history.json"
        self.memory = root / "memories.json"
        self.enterContext(patch.object(main, "HISTORY_FILE", self.path))
        self.enterContext(patch.object(billing, "STATS_FILE", root / "stats.json"))
        self.enterContext(patch.object(main, "get_current_price", return_value=(None, "", None, "")))
        self.client = Mock()
        self.create = self.client.chat.completions.create
        answer = SimpleNamespace(message=SimpleNamespace(content="收到啦"))
        self.create.return_value = SimpleNamespace(choices=[answer], usage=None)

    def chat(self, *commands):
        out = io.StringIO()
        with redirect_stdout(out), patch("builtins.input", side_effect=[*commands, "再见"]):
            main.chat(self.client)
        return out.getvalue()

    def book(self):
        return conversations.load_book(self.path)

    def contents(self):
        return [entry["content"] for entry in main.load_history()]

    def legacy(self):
        rows = []
        for i in range(1, 4):
            rows.append({"role": "user", "content": f"问题{i}"})
            rows.append({"role": "assistant", "content": f"回答{i}"})
        self.path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf8")

    def test_one_reply_with_multiple_parts_is_stored_and_billed_once(self):
        body = "我猜是火锅！\n再给我一次机会嘛。"
        answer = self.create.return_value.choices[0].message
        answer.content = body + '\n<DORO_EMOTION>{"好奇":10}\n<DORO_MEMORY>[{"kind":"基础","text":"我喜欢火锅"}]'
        output = self.chat("我喜欢火锅")
        self.assertIn("Doro： 我猜是火锅！\nDoro： 再给我一次机会嘛。", output)
        self.assertNotIn("<DORO", output)
        self.create.assert_called_once()
        self.assertEqual(billing.load_stats()["rounds"], 1)
        self.assertEqual(self.contents(), ["我喜欢火锅", body])
        self.assertEqual(len(memory.load_memory(self.memory)["items"]), 1)
        answer.content = "好呀。"
        self.chat("再猜猜")
        sent = self.create.call_args.kwargs["messages"]
        self.assertEqual([m["content"] for m in sent if m["role"] == "assistant"], [body])

    def test_local_commands_stay_local_without_a_key(self):
        self.client = None
        result = self.chat("  ", "查看人格档案", "查看时间", "我刚才说了什么", "你好")
        self.assertEqual(result.count("配置密钥"), 1)
        self.assertIn("北京时间", result)
        self.assertIn("当前对话还没有你说过的话", result)
        self.assertFalse(self.path.exists())
        self.assertFalse(self.memory.exists())
        self.create.assert_not_called()

    def test_errors_are_explained_and_the_next_message_still_works(self):
        cases = {401: "API密钥", 402: "账户余额", 429: "发送得太快", 502: "服务器", 404: "404"}
        request = SimpleNamespace(headers={})
        failures = [APITimeoutError(request=request)]
        for code in cases:
            response = SimpleNamespace(status_code=code, request=request, headers={},
                                       history=[], next_request=None)
            failures.append(APIStatusError("模拟失败", response=response, body=None))
        self.create.side_effect = failures + [self.create.return_value]
        # 超时、401 和 402 会暂停请求，显式恢复后只发送新输入。
        steps = []
        for index in range(len(failures)):
            steps.append(f"失败的消息{index}")
            if index < 3:
                steps.extend(["不会发送", "重新连接"])
        with patch("core.model.create_client", return_value=self.client) as reconnect:
            output = self.chat(*steps, "查看时间", "成功的消息")
        self.assertEqual(reconnect.call_count, 3)
        self.assertNotIn("不会发送", str(self.create.call_args_list))
        for text in ["等得有点久", *cases.values()]:
            self.assertIn(text, output)
        self.assertEqual(self.create.call_count, len(failures) + 1)
        self.assertEqual(self.contents(), ["成功的消息", "收到啦"])

    def test_client_and_updater_stop_on_exception(self):
        stop = Mock()
        with patch.object(main, "create_client", return_value=self.client), \
             patch.object(main, "start_auto_update", return_value=stop):
            with self.assertRaises(RuntimeError):
                with main.chat_client() as client:
                    self.assertIs(client, self.client)
                    raise RuntimeError("模拟聊天意外中断")
        self.client.close.assert_called_once_with()
        stop.set.assert_called_once_with()

    def test_no_key_still_stops_the_updater(self):
        stop = Mock()
        with patch.object(main, "create_client", return_value=None), \
             patch.object(main, "start_auto_update", return_value=stop):
            with main.chat_client() as client:
                self.assertIsNone(client)
        stop.set.assert_called_once_with()

    def test_old_file_is_not_rewritten_on_view(self):
        self.legacy()
        raw = self.path.read_bytes()
        output = self.chat("查看聊天记录", "对话列表", "对话帮助")
        self.assertIn("[3] 你：问题2", output)
        self.assertIn("[6] Doro：回答3", output)
        self.assertEqual(self.path.read_bytes(), raw)
        self.chat("新建对话 测试")
        self.assertEqual(self.book()["active"], 2)
        self.chat("切换对话 1")
        self.assertEqual(main.load_history(), json.loads(raw))
        self.create.assert_not_called()

    def test_every_delete_needs_explicit_confirmation(self):
        self.legacy()
        self.chat("新建对话 第二段", "切换对话 1")
        before = self.path.read_bytes()
        for command in ("删除消息 2", "删除最近 2 轮", "清空当前对话", "清空全部聊天记录",
                        "删除对话 1", "删除对话 2"):
            for answer in ("", "取消", "好", "确认删除吗", "查看统计", KeyboardInterrupt(), EOFError()):
                with self.subTest(command=command, answer=answer):
                    output = self.chat(command, answer)
                    self.assertIn("已取消", output)
                    self.assertEqual(self.path.read_bytes(), before)
        self.chat("确认删除")
        self.assertEqual(self.path.read_bytes(), before)
        self.create.assert_not_called()

    def test_single_message_preserves_partner_and_role_lookup(self):
        self.legacy()
        output = self.chat("删除消息 5", "确认删除", "查看聊天记录", "我刚才说了什么", "记住这件事")
        self.assertIn("第 5 条（你）「问题3」", output)
        self.assertIn("[5] Doro：回答3", output)
        self.assertIn("你刚才说的是 问题2", output)
        self.assertEqual(memory.load_memory(self.memory)["items"][0]["text"], "问题2")
        self.assertEqual(self.contents(), ["问题1", "回答1", "问题2", "回答2", "回答3"])
        self.chat("删除消息 5", "确认删除", "删除消息 4", "确认删除")
        self.assertEqual(self.contents(), ["问题1", "回答1", "问题2"])
        self.create.assert_not_called()

    def test_incomplete_turns_not_sent_or_mispaired(self):
        self.legacy()
        self.chat("删除消息 2", "确认删除", "删除消息 2", "确认删除", "继续")
        sent = self.create.call_args.kwargs["messages"][1:]
        self.assertEqual([m["content"] for m in sent], ["问题3", "回答3", "继续"])
        self.assertEqual(self.contents()[:2], ["问题1", "回答2"])
        self.chat("删除最近3轮", "确认删除")
        self.assertEqual(self.contents(), ["问题1"])

    def test_recent_turns_and_bad_input(self):
        self.legacy()
        raw = self.path.read_bytes()
        output = self.chat("删除最近 0 轮", "删除最近 4 轮", "删除最近 -1 轮", "删除最近 2.5 轮",
                           "删除消息 0", "删除记录 7", "删除对话 8", "切换对话 0", "删除消息",
                           "删除消息 2 确认删除", "新建对话 " + "甲" * 41)
        self.assertNotIn("即将", output)
        self.assertEqual(self.path.read_bytes(), raw)
        output = self.chat("删除最近 2 轮", "确认删除")
        self.assertIn("共 4 条", output)
        self.assertEqual(self.contents(), ["问题1", "回答1"])
        self.create.assert_not_called()

    def test_dialogues_are_isolated_and_share_only_memory(self):
        self.chat("记住 我喜欢下棋", "第一段独有内容", "新建对话 下棋", "你记得我的爱好吗？")
        sent = str(self.create.call_args.kwargs["messages"])
        self.assertIn("我喜欢下棋", sent)
        self.assertNotIn("第一段独有内容", sent)
        self.assertEqual(self.book()["active"], 2)
        self.assertEqual(self.contents(), ["你记得我的爱好吗？", "收到啦"])
        out = self.chat("对话列表", "切换对话 1", "接着讲")
        self.assertIn("[2] 下棋", out)
        sent = str(self.create.call_args.kwargs["messages"])
        self.assertIn("第一段独有内容", sent)
        self.assertNotIn("你记得我的爱好吗", sent)
        self.assertEqual(self.create.call_count, 3)

    def test_clear_current_then_all_keeps_memory_and_usage(self):
        self.chat("记住 我喜欢茶", "问候甲", "新建对话 乙", "问候乙")
        mem = self.memory.read_bytes()
        stats = billing.STATS_FILE.read_bytes()
        self.chat("清空当前对话", "确认删除")
        self.assertEqual(self.contents(), [])
        self.assertEqual(len(self.book()["sessions"]), 2)
        self.chat("切换对话 1")
        self.assertEqual(self.contents(), ["问候甲", "收到啦"])
        output = self.chat("清空全部聊天记录", "确认删除")
        self.assertIn("全部 2 个对话", output)
        self.assertEqual(len(self.book()["sessions"]), 1)
        self.assertEqual(self.contents(), [])
        self.assertNotIn("问候", self.path.read_text(encoding="utf8"))
        self.assertEqual(mem, self.memory.read_bytes())
        self.assertEqual(stats, billing.STATS_FILE.read_bytes())
        self.assertEqual(self.create.call_count, 2)

    def test_delete_active_or_last_session_and_never_reuse_ids(self):
        self.chat("新建对话 第二段", "新建对话 第三段", "删除对话 1", "确认删除")
        self.assertEqual(self.book()["active"], 3)
        self.chat("删除对话 3", "确认删除")
        self.assertEqual(self.book()["active"], 2)
        self.chat("删除对话 2", "确认删除")
        self.assertEqual(self.book()["active"], 4)
        self.assertEqual(self.contents(), [])
        self.create.assert_not_called()

    def test_empty_commands_are_local(self):
        out = self.chat("清空聊天记录", "删除消息 5", "删除最近2轮", "查看聊天记录", "确认删除")
        self.assertIn("还没有聊天记录", out)
        self.assertNotIn("共 0 轮", out)
        self.assertNotIn("即将", out)
        self.assertFalse(self.path.exists())
        self.create.assert_not_called()

    def test_write_failure_preserves_memory_and_disk(self):
        self.legacy()
        raw = self.path.read_bytes()
        with patch("memory.conversations.save_json", side_effect=OSError("read-only")):
            output = self.chat("删除消息 1", "确认删除", "查看聊天记录", "新建对话 测试", "对话列表")
        self.assertIn("未保存", output)
        self.assertNotIn("已删除", output)
        self.assertIn("[1] 你：问题1", output)
        self.assertNotIn("[2] 测试", output)
        self.assertEqual(raw, self.path.read_bytes())

    def test_corrupt_or_changed_file_is_never_wiped(self):
        for text in ('{', 'null', '[{"role":"user"}]', '{"version":9}'):
            self.path.write_text(text, encoding="utf8")
            self.assertIn("原文件已保留", self.chat("清空全部聊天记录", "确认删除"))
            self.assertEqual(self.path.read_text(encoding="utf8"), text)
        self.legacy()
        snapshot = self.book()
        self.chat("删除消息 1", "确认删除")
        updated = self.path.read_bytes()
        with redirect_stdout(io.StringIO()):
            self.assertFalse(conversations.commit(self.path, snapshot, snapshot))
        self.assertEqual(self.path.read_bytes(), updated)

    def test_memory_cutoff_valid_across_switch_and_delete(self):
        self.legacy()
        self.chat("新建对话 二", "记住 我喜欢茶", "早先的内容", "忘记 1", "确认删除", "切换对话 1",
                  "删除最近 1 轮", "确认删除", "新的内容", "再问一次")
        sent = str(self.create.call_args.kwargs["messages"])
        self.assertIn("新的内容", sent)
        self.assertNotIn("问题1", sent)
        self.chat("切换对话 2", "继续")
        self.assertNotIn("早先的内容", str(self.create.call_args.kwargs["messages"]))
        self.chat("清空全部聊天记录", "确认删除", "新的开始", "然后呢")
        self.assertIn("新的开始", str(self.create.call_args.kwargs["messages"]))


    def test_config_command_is_local_and_new_turn_picks_up_edited_settings(self):
        result = self.chat("查看设置")
        self.assertIn("最近 10 轮", result)
        self.assertFalse(self.path.exists())
        self.create.assert_not_called()
        self.chat("第一轮", "第二轮")
        config.save_config({"model": {"context_turns": 1, "timeout": 31, "max_retries": 0},
                            "personality": {"initial_style": "独立直率"}}, self.path.parent)
        request = self.client.with_options.return_value.chat.completions.create
        request.return_value = self.create.return_value
        self.chat("第三轮")
        self.client.with_options.assert_called_once_with(timeout=31, max_retries=0)
        sent = str(request.call_args.kwargs["messages"])
        self.assertNotIn("独立直率", sent)
        self.assertIn("温柔、可爱、活泼", sent)
        self.assertIn("第二轮", sent)
        self.assertNotIn("第一轮", sent)
        self.assertIn("第一轮", self.contents())
