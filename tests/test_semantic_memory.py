"""只使用虚构内容。验证原话、语义建议、本地兜底和聊天入口之间的约定。"""
from contextlib import redirect_stdout
from datetime import date, datetime
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from core import chat
from memory import lifecycle, long_term, prompt, topics
from memory.recall import filter_turns, recall, strength
from services import billing, diagnostics, storage
from tests.test_memory import response


DAY = date(2026, 12, 21)


def hint(text, kind="事件", importance=4):
    return dict(kind=kind, text=text, importance=importance)


class SemanticMemoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / storage.MEMORIES

    def data(self):
        return long_term.load_memory(self.path, notify=False)

    def turn(self, message, *notes):
        long_term.save_suggestions(self.path, self.data(), message, list(notes), 4, today=DAY.isoformat())
        return [i["text"] for i in self.data()["items"] if not i.get("ended")]

    def test_model_can_select_a_person_view_experience_and_shared_moment(self):
        for text, kind in (("奶奶对我很重要", "情感"), ("比起输赢我更看重诚实", "基础"),
                           ("从小陪我长大的那只猫叫栗子", "情感"), ("咱俩约好每年春天去看海", "共同"),
                           ("刚才那段聊天让我有了重新出发的勇气", "共同"), ("独自坐火车去了拉萨", "事件")):
            with self.subTest(text=text):
                self.assertTrue(long_term.can_extract(text))
                self.assertNotIn(text, self.turn(text))
                self.assertIn(text, self.turn(text, hint(text, kind)))
                self.assertEqual(self.data()["items"][-1]["kind"], kind)

    def test_no_notes_fallback_and_semantic_duplicates(self):
        self.assertEqual(self.turn("我今年23岁，我爱吃火锅。"), ["我今年23岁", "我爱吃火锅"])
        self.turn("我喜欢蓝色和绿色")
        self.turn("我23岁了，我喜欢吃火锅")
        self.turn("我喜欢绿色和蓝色")
        items = self.data()["items"]
        self.assertEqual([i["mentions"] for i in items], [2, 2, 2])
        for query, expected in (("我几岁啦", "我今年23岁"), ("我喜欢什么颜色", "我喜欢蓝色和绿色"),
                                ("我有什么喜好", "我爱吃火锅")):
            self.assertIn(expected, str(recall(items, query, today=DAY)))

    def test_new_age_and_compound_changes_do_not_send_conflicts(self):
        self.turn("我今年23岁，我喜欢蓝色和绿色。")
        old = self.data()
        for before, now in (("我今年23岁", "我今年24岁"), ("我喜欢蓝色和绿色", "我不喜欢绿色了")):
            self.assertEqual(filter_turns([{"user": before}], old, now), [])
            self.assertNotIn(before, str(recall(old["items"], now, today=DAY)))
        self.turn("我今年24岁")
        self.assertEqual(self.turn("我不喜欢绿色了"), ["我今年24岁", "我不喜欢绿色了"])
        self.assertNotIn("23岁", str(self.data()["items"]))
        self.assertNotIn("喜欢蓝色和绿色", str(recall(self.data()["items"], "喜欢绿色吗", today=DAY)))

    def test_time_qualifiers_and_later_corrections_do_not_pollute_current_preferences(self):
        self.turn("以前，我喜欢猫", hint("以前，我喜欢猫", "基础"))
        self.assertIn("ended", self.data()["items"][0])
        self.assertEqual(self.turn("我爱吃火锅"), ["我爱吃火锅"])
        self.assertEqual(self.turn("我后来不喜欢吃火锅了"), ["我后来不喜欢吃火锅了"])

    def test_manual_records_and_disabled_modes_win(self):
        long_term.save_selected(self.path, "我喜欢蓝色和绿色")
        long_term.save_selected(self.path, "我今年23岁")
        before = self.path.read_bytes()
        self.turn("我讨厌蓝色，我今年25岁", hint("我讨厌蓝色"), hint("我今年25岁"))
        for mode in ("暂停", "手动"):
            data = dict(self.data(), mode=mode)
            text = "我喜欢打篮球"
            request, extract = prompt.build_request([dict(role="user", content=text)], data)
            self.assertFalse(extract)
            self.assertNotIn(prompt.MEMORY_MARKER, str(request))
            long_term.save_suggestions(self.path, data, text, [hint(text)], 4)
        self.assertEqual(before, self.path.read_bytes())

    def test_weak_or_rejected_statements_do_not_become_facts(self):
        for msg in ("今天又下雨了", "今天下雨，心情很好", "我听雨声很放松", "今天又去打篮球了", "我只是碰巧在下雨时来找你聊天",
                    "我喜欢滑雪，不过只是今天",
                    "我今天很开心", "妈妈喜欢橘子", "我今年23岁吗？", "他说我喜欢猫", "我有个问题"):
            with self.subTest(msg=msg):
                self.assertEqual(self.turn(msg, hint(msg, "基础", 5)), [])
        for kind, value in (("线索", 4), ("不记", 5), ("事件", 1)):
            self.assertEqual(self.turn("我爱吃火锅", hint("我爱吃火锅", kind, value)), [])
        self.assertFalse(self.path.exists())

    def test_no_substrings_hallucinations_or_earlier_versions(self):
        self.turn("以前，我喜欢蓝色", hint("我喜欢蓝色"))
        self.turn("并没有答应要一起去看海", hint("答应要一起去看海", "共同"))
        self.turn("明天见", hint("我和你决定每年一起过生日", "共同"))
        self.assertFalse(self.path.exists())
        self.assertEqual(self.turn("我喜欢蓝色\n不对，我爱吃火锅", hint("我喜欢蓝色")), ["我爱吃火锅"])

    def test_proposals_are_bounded_prioritized_and_in_speaker_order(self):
        a, b = "那趟车带我去了很远的地方", "奶奶是我最在乎的人"
        self.assertEqual(self.turn("我爱吃火锅。" + a + "。" + b, hint(b, "情感"), hint(a)), [a, b])
        self.turn("我今年23岁，我喜欢猫", hint("我今年23岁，我喜欢猫", "基础"))
        self.assertEqual([i["text"] for i in self.data()["items"][2:]], ["我今年23岁", "我喜欢猫"])

    def test_grouped_note_cannot_override_a_manual_profile_or_a_veto(self):
        long_term.save_selected(self.path, "我叫小林")
        text = "我叫小周，上周我办了画展"
        self.assertEqual(self.turn(text, hint(text)), ["我叫小林"])
        text = "我爱吃火锅，我喜欢蓝色"
        self.assertEqual(self.turn(text, hint(text), hint("我爱吃火锅", "不记")), ["我叫小林", "我喜欢蓝色"])

    def test_bounded_scoring_repetition_and_decay(self):
        a, b = "独自坐火车去了拉萨", "独自坐火车去了杭州"
        self.turn(a + "。" + b, hint(b, importance=5), hint(a, importance=2))
        low, high = self.data()["items"]
        self.assertLess(strength(low, DAY), strength(high, DAY))
        self.assertLess(strength(high, date(2027, 12, 21)), strength(high, DAY))
        self.turn(a, hint(a), hint(a))
        self.assertEqual(self.data()["items"][0]["mentions"], 2)

    def test_invalid_notes_do_not_add_unverified_events(self):
        msg = "上周我在海边捡到了贝壳"
        for invalid in (hint(msg, importance=True), hint(msg, importance=99), hint(msg, kind=[]),
                        dict(hint(msg), overwrite=True), {"kind": "事件", "text": 7}, [], None):
            self.assertEqual(self.turn(msg, invalid), [])
        self.assertEqual(self.turn(msg, hint(msg), hint(msg, "线索")), [])

    def test_opt_out_cannot_be_lost_during_correction_or_follow_up(self):
        for text in ("我喜欢吉他，这句别往记忆里写", "这件事不要保存\n不对，我喜欢吉他"):
            self.assertFalse(long_term.can_extract(text))
            self.assertFalse(prompt.idea_mode(text, self.data(), True, ""))
            self.assertEqual(topics.detect({}, text), [])
            now = datetime.fromisoformat("2026-12-21T12:00:00+08:00")
            turn = dict(user=text, assistant="嗯。", pos=0, replied_at=now.isoformat())
            self.assertFalse(lifecycle.can_follow(turn, now))
            self.assertEqual(self.turn(text, hint("我喜欢吉他")), [])

    def test_marker_layout_only_accepts_complete_json_and_keeps_chat_clean(self):
        notes = [hint("独自坐火车去了拉萨")]
        packed = json.dumps(notes, ensure_ascii=False)
        fence = chr(96) * 3
        for extra in ("：" + packed, packed + "</DORO_MEMORY>", fence + "json\n" + packed + "\n" + fence):
            text = "好呀\n<DORO_MEMORY>" + extra
            self.assertEqual(prompt.unpack_reply(text, True)[:2], ("好呀", notes))
        for extra in (">" + packed[:-1], " " + packed, ">" + packed + "多余文字"):
            self.assertEqual(prompt.unpack_reply("好呀\n<DORO_MEMORY" + extra, True)[:2], ("好呀", []))

    def test_live_response_variants_are_accepted_but_never_echo_a_receipt(self):
        notes = [hint("我今年23岁", "自述资料", 3), hint("我爱吃火锅", "偏好", 3)]
        marker = "\n<DORO_MEMORY>" + json.dumps(notes, ensure_ascii=False)
        reply, proposals, _ = prompt.unpack_reply("好呀，记住了，你最喜欢哪种锅底呀？" + marker, True)
        self.assertEqual(reply, "你最喜欢哪种锅底呀？")
        with diagnostics.session(self.root):
            self.turn("我今年23岁，我爱吃火锅。", *proposals)
            self.assertIn("模型建议 2 条", diagnostics.summary(self.root))
        self.assertEqual([i["kind"] for i in self.data()["items"]], ["基础", "基础"])
        for phrase in ("我记住了那天的晚霞。", "我还记得。", "记住了！"):
            self.assertEqual(prompt.unpack_reply(phrase + marker, True)[0], phrase)

    def test_failed_quote_and_opt_out_diagnostics_do_not_repeat_the_input(self):
        with diagnostics.session(self.root):
            msg = "独自坐火车去了拉萨"
            for suggestions, reason in (([], "没有找到可确认的内容"), ([hint("独自坐火车")], "原话或格式"),
                                        ([hint(msg, "不记")], "线索或不保存")):
                self.turn(msg, *suggestions)
                report = diagnostics.summary(self.root)
                self.assertIn(reason, report)
                self.assertNotIn("火车", report)
        self.assertFalse(self.path.exists())

    def test_full_chat_makes_one_call_no_private_text_in_diagnostics(self):
        self.enterContext(patch.object(chat, "HISTORY_FILE", self.root / storage.HISTORY))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / storage.USAGE_STATS))
        self.enterContext(patch.object(chat, "get_current_price", return_value=(None, "", None, "")))
        client = Mock()
        msg = "从小陪我长大的那只猫叫栗子"
        raw = "栗子呀！\n<DORO_MEMORY>" + json.dumps([hint(msg, "情感")], ensure_ascii=False)
        client.chat.completions.create.return_value = response(reply=raw)
        with diagnostics.session(self.root), redirect_stdout(io.StringIO()) as screen:
            with patch("builtins.input", side_effect=[msg, "再见"]):
                chat.chat(client)
            report = diagnostics.summary(self.root)
        client.chat.completions.create.assert_called_once()
        self.assertIn("模型建议 1 条", report)
        self.assertNotIn("从小陪我", report)
        self.assertNotIn(prompt.MEMORY_MARKER, screen.getvalue() + str(chat.load_history()))
        self.assertEqual(self.data()["items"][0]["text"], msg)
