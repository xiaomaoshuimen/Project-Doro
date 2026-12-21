"""用临时目录、虚构输入和模拟回复检验自动记忆，不需要联网。"""
import io
import json
import unittest
from contextlib import redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from core import chat
from memory import conversations, impressions, long_term, prompt
from memory.recall import recall
from services import billing, diagnostics, storage
from tests.test_memory import response


DAY = date(2026, 12, 1)


class MemoryPipelineTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.file = self.root / storage.MEMORIES
        self.book = conversations.from_old_history([])
        self.rows = conversations.current(self.book)["turns"]

    def data(self):
        return long_term.load_memory(self.file, notify=False)

    def turn(self, message, day=0, *, proposals=(), answer="嗯嗯。", checked=None):
        pos = self.book["next_pos"]
        today = (DAY + timedelta(days=day)).isoformat()
        self.rows.append(dict(user=message, assistant=answer, pos=pos, replied_at=today + "T12:00:00+08:00"))
        self.book["next_pos"] += 2
        long_term.save_suggestions(self.file, self.data(), message, list(proposals), pos,
                                   today=today, book=self.book, checked=checked)

    def impression(self, query="又下雨啦", day=3, can_ask=True, graph=None):
        return impressions.context(self.book, self.data(), query, DAY + timedelta(days=day),
                                   can_ask=can_ask, graph=graph)

    def test_model_and_local_merge_in_original_order_without_double_counting(self):
        self.turn("最喜欢蓝色啦！\n我第一次登上了舞台，你呢？", proposals=[
            dict(kind="事件", text="我第一次登上了舞台。"), dict(kind="基础", text="最喜欢蓝色")])
        a, b = self.data()["items"]
        self.assertEqual((a["text"], b["text"], b["kind"]), ("最喜欢蓝色啦", "我第一次登上了舞台", "事件"))
        self.assertNotIn("mentions", a)
        self.turn("我喜欢猫\n不对，我不喜欢猫。你呢？", proposals=[dict(kind="基础", text="我喜欢猫")])
        self.assertEqual(self.data()["items"][-1]["text"], "我不喜欢猫")

    def test_privacy_and_unrelated_model_outputs(self):
        for msg in ("不要记\n说错了，我喜欢猫", "我喜欢猫。密码是abc", "我试试，假如我喜欢猫",
                    "她说我喜欢猫", "测试，我喜欢猫", "我喜欢猫吗？", "我有个问题"):
            self.turn(msg, proposals=[dict(kind="基础", text="我喜欢猫"), dict(kind="事件", text=msg)])
        self.assertFalse(self.file.exists())

    def test_never_infer_liking_from_mentions_or_model_guess(self):
        for day in range(6):
            self.turn("今天又下雨了", day, proposals=[dict(kind="基础", text="我喜欢雨天")],
                      answer="你很喜欢雨天吧！")
        self.assertIsNone(self.impression(day=6))
        info = self.impression("为什么你觉得我喜欢雨天？", day=6)
        self.assertEqual(info["判断"], "依据不足")
        self.assertEqual(len(info["依据"]), 2)
        self.assertNotIn("你很喜欢", str(info))
        self.assertNotIn("下雨", self.file.read_text(encoding="utf8"))
        self.assertEqual(self.data()["items"], [])
        self.assertIsNone(self.impression("你为什么觉得我喜欢雨声？", day=6))

    def test_evidence_needs_different_days_and_expires_even_without_new_messages(self):
        for _ in range(6):
            self.turn("我听雨声很放松", proposals=[dict(kind="基础", text="我听雨声很放松")])
        self.assertEqual(len(self.data()["clues"]), 1)
        self.assertIsNone(self.impression("聊聊雨声"))
        self.turn("我听雨声很放松", 1)
        for _ in range(35):
            self.turn("我听雨声很放松", 2)
        self.assertEqual(len(self.data()["clues"]), 3)
        self.assertEqual(self.impression("聊聊雨声")["话题"], "雨声")
        self.assertIsNone(self.impression("聊聊雨声", can_ask=False))
        self.assertIsNone(self.impression("聊聊雨声", graph={"雨声": {"blocked": True}}))
        self.assertIsNone(self.impression("聊聊雨声", day=20))
        self.assertIsNone(self.impression("为什么你觉得我喜欢雨声", day=33))
        self.assertIsNone(self.impression())
        self.assertFalse(self.data()["items"])

    def test_contrary_evidence_outweighs_coincidence(self):
        for i in range(3):
            self.turn("下雨的时候好开心", i)
        self.assertIsNotNone(self.impression())
        self.turn("今天下雨了，我只是无聊才找你聊天", 3)
        self.turn("今天下雨好烦", 3)
        self.turn("今天下雨了很开心", 3)
        self.assertIsNone(self.impression())
        self.assertIn("好烦", str(self.impression("你为什么觉得我喜欢雨天")))
        self.turn("我喜欢听雨声，但我不喜欢雨天", 4)
        self.assertEqual([m["text"] for m in self.data()["items"]], ["我喜欢听雨声", "但我不喜欢雨天"])
        self.assertIsNone(self.impression("为什么你觉得我喜欢雨声？", day=4))

    def test_correction_can_name_a_different_preference_in_the_same_turn(self):
        self.turn("我只是碰巧在下雨时和你聊天", answer="你喜欢雨天吗？")
        self.assertIn("其他原因", str(list(impressions.evidence(self.book, self.data(), DAY))))
        self.turn("你猜错了，我只是喜欢听雨声。")
        self.assertNotIn("clues", self.data())
        self.assertEqual([i["text"] for i in self.data()["items"]], ["我只是喜欢听雨声"])
        self.turn("我挺喜欢下雨天的")
        self.turn("我从没喜欢过雨天")
        self.assertTrue(self.data()["items"][1]["corrected"])
        self.assertNotIn("我挺喜欢下雨天的", str(recall(self.data()["items"], "以前喜欢雨天吗", today=DAY)))

    def test_third_person_and_misleading_continuations(self):
        self.turn("我妹妹喜欢足球，最喜欢蓝色啦")
        self.turn("我喜欢摄影，这句别往记忆里写")
        self.turn("今天我妹妹打篮球很开心")
        self.turn("我喜欢雨天，是你误会了")
        self.assertFalse(self.file.exists())
        self.turn("我是深圳大学的学生，我平时喜欢听音乐。你呢？")
        self.assertEqual([i["text"] for i in self.data()["items"]], ["我是深圳大学的学生", "我平时喜欢听音乐"])

    def test_cooldown_then_explicit_correction(self):
        for i in range(3):
            self.turn("我打篮球特别开心", i)
        self.assertIsNotNone(self.impression("聊聊篮球"))
        self.turn("聊聊篮球", 3, answer="你喜欢打篮球吗？", checked="篮球")
        self.assertIsNone(self.impression("聊聊篮球", day=4))
        self.assertIsNotNone(self.impression("聊聊篮球", day=10))
        self.turn("你猜错了", 3)
        self.assertNotIn("clues", self.data())
        self.assertEqual(self.data()["items"], [])

    def test_explicit_fact_confirms_and_misunderstanding_is_not_a_previous_preference(self):
        self.turn("今天又去打篮球了")
        self.assertIn("clues", self.data())
        self.turn("我喜欢打篮球")
        self.assertNotIn("clues", self.data())
        self.turn("我从来没喜欢过打篮球")
        items = self.data()["items"]
        self.assertTrue(items[0]["corrected"])
        self.assertEqual([i["原话"] for i in recall(items, "以前喜欢打篮球吗", today=DAY)], ["我从来没喜欢过打篮球"])

    def test_deleting_or_switching_conversation_and_editing_source_remove_context(self):
        self.turn("我今天去打篮球了")
        ask = "为什么你觉得我喜欢篮球"
        self.assertIn("打篮球", str(self.impression(ask)))
        conversations.new_session(self.book)
        self.assertIsNone(self.impression(ask))
        self.book["active"] = 1
        self.rows[0]["user"] = "今天天气晴朗"
        self.assertIsNone(self.impression(ask))
        self.rows.clear()
        self.assertIsNone(self.impression(ask))
        self.turn("我今天去打篮球了")
        with redirect_stdout(io.StringIO()):
            long_term.handle_command(self.file, "关闭自动记忆", [])
        self.assertNotIn("clues", self.data())

    def test_model_reference_is_separate_and_budgeted(self):
        for i in range(4):
            self.turn("今天又下雨了", i)
        data = self.data()
        for i in range(5):
            long_term.remember(data, "雨天" * 55 + str(i), 0)
        query = "你为什么觉得我喜欢雨天？"
        data["impression"] = self.impression(query)
        history = [dict(role="user", content=query)]
        messages, extract = prompt.build_request(history, data)
        self.assertFalse(extract)
        self.assertNotIn("今天又下雨了", messages[0]["content"])
        self.assertIn("今天又下雨了", messages[-1]["content"])
        self.assertLessEqual(messages[-1]["content"].count('"原话"'), 5)
        self.assertEqual(history[-1]["content"], query)
        for mode in ("手动", "暂停"):
            self.assertNotIn("临时印象", str(prompt.build_request(history, dict(data, mode=mode))))

    def test_invalid_clue_never_allows_replacing_an_existing_file(self):
        data = self.data()
        data["clues"] = [{"pos": 0, "day": "2026-12-01", "digest": "bad"}]
        self.file.write_text(json.dumps(data), encoding="utf8")
        before = self.file.read_bytes()
        self.assertIsNone(self.data())
        self.turn("我喜欢滑雪")
        self.assertEqual(self.file.read_bytes(), before)

    def test_chat_uses_one_request_and_silent_statistics_without_private_text(self):
        self.enterContext(patch.object(chat, "HISTORY_FILE", self.root / storage.HISTORY))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / storage.USAGE_STATS))
        self.enterContext(patch.object(chat, "get_current_price", return_value=(None, "", None, "")))
        client = Mock()
        call = client.chat.completions.create
        call.side_effect = [response("我喜欢海鸥"), response(), response()]
        with diagnostics.session(self.root), redirect_stdout(io.StringIO()) as out:
            for msg in ("我喜欢海鸥呀，你呢？", "今天又下雨了", "你为什么觉得我喜欢雨天？"):
                with patch("builtins.input", side_effect=[msg, "再见"]):
                    chat.chat(client)
                report = diagnostics.summary(self.root)
                if "海鸥" in msg:
                    self.assertIn("合并重复 1 条", report)
                    self.assertIn("新增或更新 1 条", report)
                    self.assertNotIn("海鸥", report)
                elif "又下雨" in msg:
                    self.assertIn("待确认 1 条", report)
        self.assertEqual(call.call_count, 3)
        self.assertIn("依据不足", str(call.call_args.kwargs["messages"]))
        self.assertEqual([i["text"] for i in self.data()["items"]], ["我喜欢海鸥呀"])
        self.assertNotIn("新增或更新", out.getvalue())
        self.assertNotIn("临时印象", str(chat.load_history()))
