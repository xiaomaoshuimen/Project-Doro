"""气泡决策仅用模拟的短句、时段和评分。"""
import unittest
from types import SimpleNamespace

from character.bubble_policy import BubblePolicy


def message(**changes):
    values = dict(text="今天心情真好！", preview="今天心情真好！", importance=40,
                  desire=50, interest=50, mood="平静", expects_reply=False, idea=False)
    return SimpleNamespace(**dict(values, **changes))


def idea(**changes):
    return message(idea=True, preview="想到一个小点子～", text="一起给歌曲画个封面吧。", **changes)


class BubblePolicyTests(unittest.TestCase):
    def setUp(self):
        self.policy = BubblePolicy()

    def choose(self, hints, *, hour=20, busy=False, in_chat=False, **options):
        return self.policy.choose(hints, hour=hour, busy=busy, in_chat=in_chat, **options)

    def test_kinds_and_lifetimes_in_seconds(self):
        cases = ((message(), "casual", 3, 5), (message(mood="好奇"), "curious", 10, 30),
                 (idea(), "share", 60, 180), (message(importance=80), "important", 360, 1440))
        for hints, kind, low, high in cases:
            with self.subTest(kind=kind):
                self.assertEqual(self.policy.kind(hints), kind)
                ttl = self.policy.lifetime(kind, hints)
                self.assertLessEqual(low * 60, ttl)
                self.assertLessEqual(ttl, high * 60)
                self.assertEqual(self.choose(hints, age=ttl), "silent")
                self.assertEqual(self.choose(hints, age=-1), "silent")
        self.assertTrue(300 <= self.policy.lifetime("operation") <= 600)
        base = self.policy.lifetime("share", idea())
        for change in (dict(importance=75), dict(interest=85), dict(desire=80), dict(mood="开心")):
            self.assertGreater(self.policy.lifetime("share", idea(**change)), base)

    def test_only_approved_preview_can_appear_on_desktop(self):
        self.assertEqual(self.choose(message()), "bubble")
        self.assertEqual(self.choose(idea()), "bubble")
        for preview in ("", "  ", "字" * 25):
            self.assertEqual(self.choose(message(preview=preview, text="不在桌面展示的内容")), "chat")
        self.assertEqual(self.choose(message(expects_reply=True)), "chat")
        self.assertEqual(self.choose(message(importance=95)), "chat")
        self.assertEqual(self.choose(message(), in_chat=True), "chat")
        self.assertEqual(self.choose(message(importance=10, desire=0, interest=20)), "silent")

    def test_wait_for_free_time_and_reconsider_without_repeating(self):
        note = idea(desire=75, importance=70, interest=70)
        self.assertEqual(self.choose(note, busy=True), "wait")
        self.assertEqual(self.choose(note, age=30), "bubble")
        self.assertEqual(self.choose(note, shown=True, age=60), "wait")
        self.assertEqual(self.choose(note, shown=True, age=301), "chat")
        self.assertEqual(self.choose(note, shown=True, age=301, busy=True), "wait")
        self.assertEqual(self.choose(note, shown=True, age=301, desire=0), "silent")
        self.assertEqual(self.choose(note, shown=True, age=301, mood="难过"), "wait")
        self.assertEqual(self.choose(note, shown=True, age=5000), "silent")
        self.assertEqual(self.choose(message(), shown=True, age=10), "silent")
        self.assertEqual(self.choose(message(idea=True), shown=True, age=30), "silent")

    def test_repeated_interest_is_specific_to_kind_hour_and_availability(self):
        note = idea(importance=70, desire=75, interest=70)
        self.assertEqual(self.choose(note), "bubble")
        for _ in range(3):
            self.policy.observe("casual", hour=20, busy=False, outcome="asked")
            self.policy.observe("share", hour=20, busy=True, outcome="asked")
        self.assertEqual(self.choose(note), "bubble")
        for result in ("clicked", "asked", "replied"):
            self.policy.observe("share", hour=19, busy=False, outcome=result)
        self.assertEqual(self.choose(note), "chat")
        self.assertEqual(self.choose(note, hour=8), "bubble")
        self.policy.observe("share", hour=20, busy=False, outcome="declined")
        self.assertEqual(self.choose(note), "bubble")

    def test_one_missed_bubble_is_not_rejection_and_no_text_is_retained(self):
        note = message()
        for count in range(1, 11):
            self.policy.observe("casual", hour=9, busy=True, outcome="ignored")
            if count == 1:
                self.assertEqual(self.choose(note, busy=True, hour=9), "wait")
        self.assertEqual(self.choose(note, busy=True, hour=9), "silent")
        self.assertEqual(self.choose(note, busy=True, hour=20), "wait")
        self.assertEqual(self.choose(note, hour=9), "bubble")
        self.policy.observe("private info", hour=9, busy=True, outcome="ignored")
        self.assertNotIn("private info", str(vars(self.policy)))
        self.assertNotIn(note.text, str(vars(self.policy)))
        self.assertEqual(BubblePolicy().choose(note, hour=9, busy=True, in_chat=False), "wait")
