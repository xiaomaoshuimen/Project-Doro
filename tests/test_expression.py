"""表达欲的各项影响都在本地计算，无需真实请求、用户数据或系统时钟。"""
import unittest
from datetime import datetime, timedelta

from character import expression, growth, personality
from character.emotions import BASELINE
from time_system.network_clock import BEIJING


NOW = datetime(2028, 1, 2, 12, tzinfo=BEIJING)
EXCITED = dict(BASELINE, 开心=95, 好奇=90, 期待=85)
PROFILE = {"topics": {}, "interests": {"音乐": {"liking": 80, "dislike": 0}}}


def score(text="音乐", *, now=NOW, mood=None, profile=PROFILE, rows=(), focus=None, **options):
    return expression.assess(text, now, rows, mood, profile, focus or growth.Focus(), **options)


class ExpressionTests(unittest.TestCase):
    def test_independent_preferences_attention_and_mood(self):
        base = score(profile=None)
        self.assertLessEqual(base, 40)
        self.assertGreater(score(), base)
        self.assertGreater(score(mood=EXCITED), score())
        self.assertLess(score(mood={"难过": 80}), score())
        self.assertGreater(score(focus=growth.Focus(importance=90)), score())
        self.assertGreater(score(tendency=5), score(tendency=-5))
        self.assertGreater(score(pending=True), score())
        self.assertGreater(score("音乐真有意思"), score())
        self.assertGreater(score("今天心情真好"), score("嗯"))

    def test_long_response_needs_enthusiasm_not_just_a_keyword(self):
        ordinary = score(focus=growth.assess(PROFILE, "音乐", NOW))
        eager = score("音乐真有意思", mood=EXCITED, pending=True)
        self.assertLess(ordinary, 60)
        self.assertTrue(80 < eager <= 100)
        guide = expression.hint(eager, "音乐真有意思")
        self.assertIn("可以自然聊上一大段", guide)
        self.assertNotIn(str(eager), guide)
        self.assertNotIn("一两句短话", guide)

    def test_boundaries_take_precedence(self):
        for text in ("太累了", "先不聊了", "说重点", "音乐以后再说，想静静", "不需要详细解释",
                     "今天好难过", "嗯", "好吧"):
            with self.subTest(text=text):
                self.assertLessEqual(score(text, mood=EXCITED, pending=True), 20)
        self.assertLessEqual(score(focus=growth.Focus(avoid=True), pending=True), 20)
        for text in ("猜猜我去哪了", "你好呀"):
            self.assertEqual(expression.hint(score(text, mood=EXCITED), text), personality.CHAT_LENGTH)
        self.assertIn("讲完整", expression.hint(10, "我很累，还是想听你详细解释一下"))
        self.assertIn("简短", expression.hint(99, "不用展开"))

    def test_release_decay_and_topic_change(self):
        short = expression.released(90, "好呀", NOW, "音乐")
        long = expression.released(90, "长" * 200, NOW, "音乐")
        self.assertLess(long["score"], short["score"])
        self.assertLess(score(previous=long), score(previous=short))
        self.assertGreater(score(previous=short), score(previous=short, now=NOW + timedelta(minutes=20)))
        self.assertEqual(score(previous=short, now=NOW + timedelta(hours=3)), score())
        self.assertEqual(score(previous=short, now=NOW - timedelta(seconds=1)), score())
        self.assertEqual(score("摄影", previous=short), score("摄影"))
        self.assertNotIn("原话", str(expression.released(10, "原话", NOW, "用户原话")))

    def test_recent_long_output_will_not_silence_future_chats(self):
        rows = [{"assistant": "话" * 200, "replied_at": NOW.isoformat()}]
        self.assertLess(score(rows=rows), score())
        self.assertEqual(score(rows=rows, now=NOW + timedelta(hours=3)), score())
        self.assertEqual(score(rows=[{"assistant": "话" * 200}]), score())
        self.assertEqual(score(rows=rows * 2, mood={"难过": 100}, tendency=-5), 0)

    def test_style_preserved_across_all_ranges(self):
        hints = {expression.hint(value, "音乐") for value in (12, 30, 50, 70, 90)}
        self.assertEqual(len(hints), 5)
        self.assertTrue(all(personality.REPLY_RULES in cue for cue in hints))
