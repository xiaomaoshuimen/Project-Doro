import json
import unittest
from copy import deepcopy
from datetime import datetime, timedelta
from unittest.mock import patch

from character import interests
from time_system.network_clock import BEIJING


class InterestTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 20, 21, tzinfo=BEIJING)
        self.state = interests.initial()

    def test_original_ranges_survive_reload_and_reset(self):
        original = deepcopy(self.state)
        self.assertEqual(self.state.keys(), interests.PRESETS.keys())
        for name, (low, high) in interests.PRESETS.items():
            self.assertTrue(low <= interests.affinity(self.state, name) <= high)
        with patch("character.interests.random.randint", side_effect=AssertionError):
            interests.update(self.state, ["音乐", "编程"], self.now, 0.2)
            restored = json.loads(json.dumps(self.state))
            self.assertTrue(interests.validate(restored))
            interests.reset(restored)
            self.assertEqual(original, restored)

    def test_duplicate_mentions_reload_and_backwards_clock(self):
        interests.update(self.state, ["游戏"], self.now, 0.4, 0.6)
        expected = deepcopy(self.state)
        restored = json.loads(json.dumps(self.state))
        for _ in range(100):
            interests.update(restored, ["游戏", "游戏"], self.now, 0.4, 0.5)
        interests.update(restored, ["游戏"], self.now - timedelta(days=1), 1, 1)
        self.assertEqual(restored, expected)
        interests.update(restored, ["游戏"], self.now, 1, 0.6)
        self.assertGreater(restored["游戏"]["liking"], expected["游戏"]["liking"])
        self.assertEqual(restored["游戏"]["dislike"], expected["游戏"]["dislike"])
        self.assertEqual(restored["游戏"]["feeling_days"], 1)

    def test_frequent_mentions_alone_only_make_topic_familiar(self):
        original = self.state["音乐"]["liking"]
        for i in range(15):
            interests.update(self.state, ["音乐", "天文学"], self.now + timedelta(days=i))
        self.assertGreater(self.state["音乐"]["familiarity"], 60)
        self.assertEqual(self.state["音乐"]["liking"], original)
        self.assertNotIn("天文学", interests.describe(self.state))
        self.assertEqual(interests.hint(self.state, ["天文学"]), "")
        self.assertEqual(interests.affinity(self.state, "天文学"), 50)

    def test_new_interest_needs_days_and_repeated_feelings(self):
        for i in range(3):
            interests.update(self.state, ["天文学"], self.now + timedelta(days=i), int(i == 0))
        self.assertNotIn("天文学", interests.describe(self.state))
        self.assertIn("接触中", interests.describe(self.state, "天文学"))
        interests.update(self.state, ["天文学"], self.now + timedelta(days=3), 1)
        self.assertIn("天文学", interests.describe(self.state))
        self.assertIn("好奇", interests.describe(self.state, "天文学"))
        self.assertGreater(interests.affinity(self.state, "天文学"), 50)
        hint = interests.hint(self.state, ["天文学"])
        self.assertIn("天文学", hint)
        self.assertNotIn("音乐", hint)
        self.assertNotRegex(hint, r"\d")

    def test_ambivalence_stays_bounded_and_independent(self):
        topic = "探索新事物"
        for i in range(3):
            interests.update(self.state, [topic], self.now + timedelta(days=i), 1, 1)
        self.assertIn("又喜欢又有点抵触", interests.hint(self.state, [topic]))
        for i in range(3, 2000):
            interests.update(self.state, [topic], self.now + timedelta(days=i), 1, 1)
        self.assertTrue(interests.validate(self.state))
        self.assertGreater(self.state[topic]["dislike"], 80)
        self.assertGreater(self.state[topic]["liking"], 90)
        self.assertTrue(0 <= interests.affinity(self.state, topic) <= 100)

    def test_related_interests_grow_independently(self):
        before = deepcopy(self.state["音乐"])
        self.assertEqual(interests.affinity(self.state, "钢琴"), before["liking"])
        self.assertEqual(interests.hint(self.state, ["钢琴"]), "")
        self.assertEqual(interests.hint(self.state, ["音乐", "钢琴"]).count("音乐"), 1)
        for i in range(3):
            interests.update(self.state, ["钢琴"], self.now + timedelta(days=i), 1)
        self.assertGreater(interests.affinity(self.state, "钢琴"), before["liking"])
        self.assertEqual(self.state["音乐"], before)

    def test_skip_obligations_raw_text_and_invalid_scores(self):
        before = deepcopy(self.state)
        interests.update(self.state, ["考试", "我最喜欢听钢琴曲", 42], self.now, 1)
        for invalid in (True, -1, 2, float("nan"), "abc"):
            interests.update(self.state, ["音乐"], self.now, invalid)
        self.assertEqual(self.state, before)

    def test_invalid_profiles_are_rejected(self):
        for value in (None, [], {}, {"陌生内容": "原话"}, {**self.state, "音乐": []},
                      {**self.state, "任意原文": self.state["游戏"]}):
            self.assertFalse(interests.validate(value))
        for field, value in (("days", -2), ("liking", True), ("dislike", float("nan")),
                             ("extra", "原文"), ("start", 1), ("negative", 1.1)):
            state = deepcopy(self.state)
            state["音乐"][field] = value
            self.assertFalse(interests.validate(state))
