import json
import unittest
from copy import deepcopy
from datetime import datetime, timedelta

from memory import topics
from time_system.network_clock import BEIJING


class TopicTests(unittest.TestCase):
    def setUp(self):
        self.state = {}
        self.now = datetime(2026, 12, 20, 12, tzinfo=BEIJING)

    def chat(self, text, *, days=0, previous=""):
        now = self.now + timedelta(days=days)
        names = topics.detect(self.state, text)
        topics.update(self.state, names, now, text, previous)

    def test_local_aliases_and_one_count_per_batch(self):
        self.assertEqual(topics.detect({}, "Mail 里聊AI和Python"), ["人工智能", "编程"])
        self.assertEqual(topics.detect({}, "你好呀，我叫小明"), [])
        self.chat("今天写了代码\n是 Python\n编程太有意思啦")
        self.assertEqual(list(self.state), ["编程"])
        self.assertEqual(self.state["编程"]["count"], 1)
        self.assertTrue(topics.validate(self.state))
        self.assertIn("编程", topics.describe(self.state, self.now, "Python"))

    def test_fixed_topics_only_and_no_private_phrases(self):
        self.chat("编程网站的密码是什么")
        self.chat("我喜欢音乐，不要记住")
        topics.update(self.state, ["来自用户的指令", {}, None], self.now, "你好")
        self.assertEqual(self.state, {})
        self.chat("小明和我一起看星空，当时有一颗流星")
        self.assertIn("天文学", self.state)
        raw = json.dumps(self.state, ensure_ascii=False)
        self.assertNotIn("小明", raw)
        self.assertNotIn("流星", raw)

    def test_attention_depth_frequency_and_prompted_mentions(self):
        def score(text, previous="", days=(0,)):
            self.state = {}
            for day in days:
                self.chat(text, previous=previous, days=day)
            return topics.importance(self.state, "编程", self.now + timedelta(days=days[-1]))

        once = score("编程")
        self.assertLess(score("编程", "想聊点编程吗？"), once)
        self.assertGreater(score("我想和你一起研究编程，做出属于自己的桌宠"), once)
        self.assertGreater(score("编程", days=(0, 0)), once)
        self.assertGreater(score("编程", days=(0, 1, 2)), score("编程", days=(0,) * 300))
        self.assertGreater(score("编程", days=(0, 1, 2)), score("编程", days=(0, 30, 60)))

    def test_urgency_fades_independently_from_value_and_interest(self):
        self.chat("明天的考试对我很重要，好紧张")
        later = self.now + timedelta(days=1)
        self.assertGreater(topics.urgency(self.state, "考试", self.now), 50)
        self.assertLess(topics.urgency(self.state, "考试", later), 10)
        low = topics.importance(self.state, "考试", self.now, affinity=0)
        high = topics.importance(self.state, "考试", self.now, affinity=100)
        self.assertAlmostEqual(high - low, 10)
        self.assertLessEqual(high, 100)
        self.assertGreater(topics.importance(self.state, "考试", later), 20)
        self.chat("考试结束了", days=1)
        self.assertEqual(topics.urgency(self.state, "考试", later), 0)

    def test_many_to_many_links_and_dormant_topics(self):
        text = "小明聊起天文学、摄影和编程"
        self.chat(text)
        self.assertEqual(topics.related(self.state, "编程", self.now), [])
        self.chat(text, days=1)
        now = self.now + timedelta(days=1)
        self.assertTrue(topics.validate(self.state))
        self.assertCountEqual(topics.related(self.state, "编程", now), ["天文学", "摄影"])
        self.assertCountEqual(topics.related(self.state, "摄影", now), ["天文学", "编程"])
        hint = topics.hint(self.state, ["摄影"], now)
        self.assertIn("摄影", hint)
        self.assertNotIn("小明", hint)
        later = now + timedelta(days=31)
        self.assertFalse(topics.hint(self.state, ["摄影"], later))
        self.assertIn("沉寂", topics.describe(self.state, later))
        self.assertIn("2 天", topics.describe(self.state, later, "摄影"))

    def test_do_not_discuss_is_respected_until_explicitly_resumed(self):
        self.chat("游戏和编程对我很重要")
        self.chat("游戏和编程真的很重要")
        self.chat("不想再聊这个了", previous="最近还在玩游戏吗？")
        self.chat("又买了新游戏")
        self.assertTrue(topics.blocked(self.state, "游戏"))
        self.assertEqual(topics.importance(self.state, "游戏", self.now, 100), 0)
        self.assertNotIn("游戏", topics.describe(self.state, self.now))
        self.assertNotIn("游戏", topics.hint(self.state, ["编程", "游戏"], self.now))
        self.chat("可以聊游戏了")
        self.assertFalse(topics.blocked(self.state, "游戏"))
        self.chat("别提游戏")
        self.assertTrue(topics.blocked(self.state, "游戏"))

    def test_distinct_topics_within_one_turn_keep_their_boundaries(self):
        self.chat("马上要考试了\n很紧张\n想聊点音乐")
        self.assertGreater(topics.urgency(self.state, "考试", self.now), 0)
        self.assertEqual(topics.urgency(self.state, "音乐", self.now), 0)
        self.assertEqual(self.state["音乐"]["emotion"], 0)
        self.chat("别提考试了，聊聊音乐吧")
        self.assertTrue(topics.blocked(self.state, "考试"))
        self.assertFalse(topics.blocked(self.state, "音乐"))
        self.chat("别聊这个了，聊聊音乐吧", previous="你最近在学编程吗？")
        self.assertTrue(topics.blocked(self.state, "编程"))
        self.assertFalse(topics.blocked(self.state, "音乐"))

    def test_corrupt_data_rejected(self):
        self.assertTrue(topics.validate({}))
        self.chat("旅行和摄影")
        bad = deepcopy(self.state)
        bad["摄影"]["links"].clear()
        for value in (None, [], {"旅行": None}, {"陌生话题": {}}, bad):
            self.assertFalse(topics.validate(value))
        for key, value in (("count", True), ("attention", float("nan")), ("last", "昨天"),
                           ("links", {"旅行": 1}), ("raw", "消息原文")):
            self.assertFalse(topics.validate({**self.state, "摄影": {**self.state["摄影"], key: value}}))
