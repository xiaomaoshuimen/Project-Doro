"""从聊天入口检查实际发出的消息。所有数据、时间与模型回复均为模拟值。"""
import io
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from character import personality
from core import chat, initiative
from memory import conversations
from services import billing, config, pricing, storage
from tests.test_memory import response
from time_system.network_clock import BEIJING, clock


GUESS = "猜猜我去哪了！"
ANSWER = "我猜你去蓝鲸书店了？"
NAG = "那猜你去哪儿的事还继续不，到底是哪儿啊？"


class LifecycleFlowTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.history = self.root / storage.HISTORY
        self.now = self.enterContext(patch.object(clock, "now", return_value=datetime(
            2028, 1, 3, 10, tzinfo=BEIJING)))
        self.enterContext(patch.object(chat, "HISTORY_FILE", self.history))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / storage.USAGE_STATS))
        self.enterContext(patch.object(pricing, "CACHE_FILE", self.root / storage.PRICES_CACHE))
        self.client = Mock()
        self.replies = self.client.chat.completions.create
        self.greetings = self.client.with_options.return_value.chat.completions.create
        self.greetings.return_value = response(reply='{"speak":true,"message":"今天怎么样？"}')

    def run_chat(self, *lines):
        with patch("builtins.input", side_effect=[*lines, "再见"]), redirect_stdout(io.StringIO()):
            chat.chat(self.client, show_help=False)

    def ask(self, line, reply="嗯嗯。"):
        before = self.replies.call_count
        self.replies.return_value = response(reply=reply)
        self.run_chat(line)
        self.assertEqual(self.replies.call_count, before + 1, line)
        return "\n".join(m["content"] for m in self.replies.call_args.kwargs["messages"])

    def assert_guess_absent(self, prompt):
        for phrase in ("猜猜我去哪", "蓝鲸书店", "猜你去哪儿的事"):
            self.assertNotIn(phrase, prompt)

    def test_greeting_days_later_keeps_facts_but_not_guess(self):
        self.run_chat("记住 我叫小明")
        before = (self.root / storage.MEMORIES).read_bytes()
        self.ask(GUESS, ANSWER)
        self.now.return_value += timedelta(days=2)
        prompt = self.ask("你好呀")
        self.assert_guess_absent(prompt)
        self.assertIn("小明", prompt)
        self.assertEqual((self.root / storage.MEMORIES).read_bytes(), before)
        self.assertEqual([r["content"] for r in chat.load_history()[:2]], [GUESS, ANSWER])

    def test_legacy_undated_turns_dont_remind_the_model_to_nag(self):
        storage.save_json(self.history, [
            {"role": "user", "content": GUESS},
            {"role": "assistant", "content": ANSWER},
            {"role": "user", "content": "你好呀"},
            {"role": "assistant", "content": NAG},
        ])
        self.assert_guess_absent(self.ask("你好呀"))
        self.assertEqual(chat.load_history()[3]["content"], NAG)

    def test_old_assistant_question_does_not_refresh_guess(self):
        book = conversations.load_book(self.history)
        for pos, days, question, answer in ((0, 3, GUESS, ANSWER), (2, 0, "你好呀", NAG)):
            when = self.now.return_value - timedelta(days=days, minutes=1)
            conversations.append_turn(self.history, book, question, answer, pos,
                                      sent_at=when, replied_at=when)
        self.assert_guess_absent(self.ask("今天好累啊"))

    def test_immediate_follow_up_stays_coherent_then_user_changes_subject(self):
        self.ask(GUESS, ANSWER)
        self.now.return_value += timedelta(seconds=20)
        prompt = self.ask("不对", "那我再猜一个，榕树咖啡馆！")
        self.assertIn(GUESS, prompt)
        self.assertIn(ANSWER, prompt)
        prompt = self.ask("今天好累啊")
        self.assert_guess_absent(prompt)
        self.assertNotIn("榕树咖啡馆", prompt)

    def test_explicit_endings_cross_restart(self):
        for ending in ("不猜了", "这只是个测试", "算了"):
            with self.subTest(ending=ending):
                self.run_chat("新建对话")
                self.ask(GUESS, ANSWER)
                self.replies.return_value = response(reply="好呀。")
                self.run_chat(ending)
                self.assert_guess_absent(self.ask("晚上吃什么好？"))

    def test_archived_topic_waits_until_user_reopens(self):
        self.ask("最近想聊游戏，我卡在月影城堡了。", "你试过右边的楼梯吗？")
        self.replies.return_value = response(reply="好。")
        self.run_chat("以后不要再提游戏了")
        self.assertNotIn("月影城堡", self.ask("今天天气怎么样？"))
        prompt = self.ask("可以再聊游戏了，之前说到哪里了？")
        self.assertIn("月影城堡", prompt)

    def test_explicit_stop_prevents_exam_follow_up_after_restart(self):
        config.update_option(self.root, "initiative", "enabled", True)
        self.ask("我明天有一场很重要的考试", "明天加油！")
        self.run_chat("算了")
        self.now.return_value += timedelta(days=1)
        self.assertIsNone(initiative.check(self.client, self.root, lambda: False))
        self.greetings.assert_not_called()

    def test_proactive_guess_suppressed_but_upcoming_exam_eligible(self):
        config.update_option(self.root, "initiative", "enabled", True)
        self.ask(GUESS, ANSWER)
        self.now.return_value += timedelta(hours=4)
        self.assertIsNone(initiative.check(self.client, self.root, lambda: False))
        self.greetings.assert_not_called()
        self.ask("我明天有一场很重要的考试", "祝你发挥顺利！")
        self.now.return_value += timedelta(days=1)
        self.assertIsNotNone(initiative.check(self.client, self.root, lambda: False))
        self.greetings.assert_called_once()
        prompt = str(self.greetings.call_args.kwargs["messages"])
        self.assertIn("考试", prompt)
        self.assert_guess_absent(prompt)


    def test_optional_model_decision_saved_once_without_altering_transcript(self):
        self.ask("马上要去面试", "加油！")
        self.ask("暂时没什么需要准备的了", '好啊。\n<DORO_TOPIC>{"state":"结束"}')
        self.assertEqual(chat.load_history()[-1]["content"], "好啊。")
        self.assertEqual(self.replies.call_count, 2)
        self.assertEqual(billing.load_stats()["rounds"], 2)
        self.assertNotIn("马上要去面试", self.ask("晚上吃什么好"))
        self.assertIn("马上要去面试", self.ask("继续聊面试吧"))

    def test_status_query_local_and_no_duplicate_user_control(self):
        self.ask(GUESS, ANSWER)
        self.now.return_value += timedelta(minutes=6)
        with patch("builtins.input", side_effect=["查看话题状态", "算了", "查看话题状态", "再见"]), \
             redirect_stdout(io.StringIO()) as output:
            chat.chat(self.client, show_help=False)
        self.assertIn("淡化", output.getvalue())
        self.assertIn("结束", output.getvalue())
        self.assertEqual(self.replies.call_count, 1)
        self.assertEqual(len(chat.load_history()), 2)

    def test_closed_test_cannot_reappear_in_facts_or_model_side_effects(self):
        self.ask("这只是个测试，我在练钢琴",
                 '好呀。\n<DORO_MEMORY>[{"kind":"事件","text":"我在练钢琴"}]\n<DORO_TOPIC>{"state":"跟进"}')
        self.assertFalse((self.root / storage.MEMORIES).exists())
        self.assertNotIn("钢琴", self.ask("你还记得我说过什么吗？"))

    def test_old_guess_never_survives_delete_or_new_session(self):
        self.ask(GUESS, ANSWER)
        self.run_chat("新建对话")
        self.assert_guess_absent(self.ask("接着猜"))
        self.run_chat("切换对话 1", "清空当前对话", "确认删除")
        self.assert_guess_absent(self.ask("再猜猜"))

    def test_comfort_takes_time_and_recent_words_into_account(self):
        first = self.ask("我今天好累啊", "辛苦啦，过来抱抱。")
        self.assertIn("温柔、可爱、活泼", first)
        self.assertIn("先歇会儿，我陪你", first)
        self.assertNotIn("今晚就别为难自己", first)
        self.ask("累坏了")
        system = self.replies.call_args.kwargs["messages"][0]["content"]
        self.assertIn("不重复安慰", system)
        self.assertNotIn("过来抱抱", system)
        self.run_chat("新建对话")
        self.now.return_value += timedelta(hours=10)
        night = self.ask("我今天写论文好累啊")
        self.assertIn("今晚就别为难自己了", night)
        self.assertNotIn("今晚就别为难自己了", str(chat.load_history()))

    def test_kaomoji_cooldown_does_not_reopen_old_topic(self):
        with patch("character.personality.random.random", return_value=0):
            self.assertIn(personality.KAOMOJI, self.ask("嘿嘿，终于搞定了！", "真棒呀 (≧▽≦)"))
            for text in ("我回来了", "早呀", "你好呀"):
                prompt = self.ask(text)
                self.assertIn(personality.PLAIN, prompt)
                self.assertNotIn("真棒呀", prompt)
                self.assertNotIn(personality.KAOMOJI, prompt)
            self.assertIn(personality.KAOMOJI, self.ask("今天心情真好"))
        with patch("character.personality.random.random", return_value=0.99):
            self.assertNotIn(personality.KAOMOJI, self.ask("今天真不错"))

    def test_current_tone_wins_over_earlier_stiff_reply_and_hidden_notes(self):
        self.ask("刚忙完", "请问还有什么可以帮您的吗？")
        self.now.return_value += timedelta(hours=10)
        self.ask("今天好累啊")
        messages = self.replies.call_args.kwargs["messages"]
        system = messages[0]["content"]
        sample = "辛苦啦，过来抱抱。\n今晚就别为难自己了嘛。"
        self.assertIn("旧回复只用于理解前文", system)
        self.assertGreater(system.index(sample), system.index(personality.REPLY_RULES))
        self.assertNotIn("以后喜欢的歌", system)
        self.assertNotIn(sample, str(messages[1:]))
        self.assertNotIn("今晚就别为难自己", str(chat.load_history()))
        self.assertEqual(self.replies.call_count, 2)

    def test_playfulness_respects_boundaries_and_serious_requests(self):
        with patch("character.personality.random.random", return_value=0):
            for text in ("不用安慰我，我想静静", "帮我分析这个报错", "先不聊了", "今天我好难过"):
                with self.subTest(text=text):
                    self.ask(text)
                    system = self.replies.call_args.kwargs["messages"][0]["content"]
                    self.assertIn(personality.PLAIN, system)
                    self.assertNotIn(personality.KAOMOJI, system)
                    self.assertNotIn("过来抱抱", system)
            self.assertIn("一起庆祝", self.ask("代码终于搞定了！"))
            self.assertNotIn("一起庆祝", self.ask("已经解决了，先不聊了"))

    def test_serious_chat_keeps_her_voice_and_independent_judgment(self):
        with patch("character.personality.random.random", return_value=0):
            prompt = self.ask("我们认真聊聊，你觉得我的方案怎么样？")
            self.assertIn(personality.CORE, prompt)
            self.assertIn(personality.WORDING, prompt)
            self.assertIn(personality.DISCUSSION_TONE, prompt)
            self.assertIn(personality.KAOMOJI, prompt)
            technical = self.ask("帮我看看这个报错")
            self.assertIn(personality.DISCUSSION_TONE, technical)
            self.assertIn("聊正事时也保留亲近可爱", technical)
            self.assertIn(personality.PLAIN, technical)
            self.assertNotIn(personality.KAOMOJI, technical)
            self.assertNotIn(personality.WORDING, str(chat.load_history()))
