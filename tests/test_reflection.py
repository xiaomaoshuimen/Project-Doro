import json
import unittest
from copy import deepcopy
from datetime import datetime, timedelta

from character import interests, reflection
from memory import topics
from time_system.network_clock import BEIJING


class ReflectionTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 19, 14, tzinfo=BEIJING)
        self.state = reflection.new_state()
        self.profile = {"interests": interests.initial(), "topics": {}}

    def apply(self, source, emotion="开心", topic="音乐", grounded=True):
        return reflection.apply(self.state, self.profile, self.now, f"{source:024x}", topic,
                                emotion, grounded=grounded)

    def test_revisiting_an_event_weakens_it_not_all_matching_emotions(self):
        self.assertEqual(self.apply(1), {"开心": 3})
        first = deepcopy(self.profile)
        self.state = json.loads(json.dumps(self.state))
        self.assertEqual(self.apply(1), {"开心": 1.5})
        self.assertEqual(self.apply(1, "好奇"), {"好奇": 0.75})
        self.assertEqual(self.apply(1), {})
        self.assertEqual(self.profile, first)
        self.assertEqual(self.apply(2), {"开心": 3})
        self.now += timedelta(days=1)
        self.assertEqual(self.apply(1), {})

    def test_effect_limit_clock_rollback_and_neutral_feelings(self):
        self.assertEqual(self.apply(1, "平静"), {})
        for n in range(4):
            self.assertTrue(self.apply(n, "担心"))
        self.assertEqual(self.apply(4), {})
        self.now -= timedelta(days=1)
        self.assertEqual(self.apply(5), {})
        self.now += timedelta(days=2)
        self.assertEqual(self.apply(4), {"开心": 3})
        self.assertEqual(self.state["count"], 1)

    def test_interest_changes_do_not_create_evidence(self):
        graph, likes = self.profile["topics"], self.profile["interests"]
        topics.update(graph, ["音乐"], self.now, "在听音乐")
        interests.update(likes, ["天文学", "音乐"], self.now)
        expected = deepcopy(self.profile)
        self.apply(1, topic="天文学")  # 尚未形成稳定兴趣
        self.apply(2, topic="绘画", emotion="难过")
        self.apply(3, topic="论文")
        self.assertEqual(self.profile, expected)
        self.apply(4, emotion="好奇")
        item = expected["interests"]["音乐"]
        for key in ("liking", "curiosity"):
            new = likes["音乐"][key]
            self.assertTrue(0 < new - item[key] < 0.25)
            item[key] = new
        self.assertEqual(self.profile, expected)
        self.assertTrue(interests.validate(likes))

    def test_ungrounded_old_or_repeated_sources_never_shift_style(self):
        graph = self.profile["topics"]
        before = deepcopy(self.profile["interests"]["音乐"])
        for n in range(14):
            topics.update(graph, ["音乐"], self.now, "在听音乐")
            self.apply(n, grounded=False)
            self.now += timedelta(days=1)
        self.assertEqual(reflection.tendency(self.state), 0)
        self.assertEqual(self.profile["interests"]["音乐"]["liking"], before["liking"])
        self.assertGreater(self.profile["interests"]["音乐"]["curiosity"], before["curiosity"])
        for n in range(15):
            self.apply(20)
            self.now += timedelta(days=1)
        for n in range(20):
            self.apply(100 + n)
            self.now += timedelta(days=1)
        self.assertEqual(reflection.hint(self.state), "")
        topics.update(graph, ["音乐"], self.now, "别再聊音乐")
        self.assertEqual(self.apply(999), {})

    def test_shifts_take_separate_days_and_stay_bounded(self):
        for emotion, direction in (("开心", 1), ("害羞", -1)):
            self.state = reflection.new_state()
            for day in range(45):
                topics.update(self.profile["topics"], ["音乐"], self.now, "在听音乐")
                for n in range(4):
                    self.apply(day * 4 + n, emotion)
                expected = min(5, (day + 1) // 7) * direction
                self.assertEqual(reflection.tendency(self.state), expected)
                self.assertEqual(bool(reflection.hint(self.state)), bool(expected))
                self.now += timedelta(days=1)
            self.assertTrue(reflection.valid(self.state))
            self.assertLessEqual(len(self.state["seen"]), reflection.MAX_SOURCES)
            self.assertNotIn("音乐", json.dumps(self.state, ensure_ascii=False))

    def test_rejects_invalid_state_source_or_topic(self):
        self.assertFalse(reflection.valid(None))
        for bad in ({"tendency": 6}, {"seen": {"原话": 1}}, {"count": True},
                    {"extra": "原话"}, {"seen": {"a" * 24: 4}}):
            self.assertFalse(reflection.valid({**self.state, **bad}))
        self.assertEqual(self.apply(1, topic="任意原文"), {})
        self.assertEqual(reflection.apply(self.state, self.profile, self.now,
                                          "任意原文", "音乐", "开心"), {})
        self.assertEqual(self.state, reflection.new_state())
