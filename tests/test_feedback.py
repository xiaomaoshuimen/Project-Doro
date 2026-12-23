"""桌宠操作反馈只依赖事件、数值心情、模拟时间和独立随机源。"""
import random
import unittest
from dataclasses import FrozenInstanceError
from unittest.mock import Mock

from character.feedback import COOLDOWN, Feedback


SYNC = ("sync_ok", "sync_accurate", "sync_disabled", "sync_failed")
SETTINGS = ("background", "larger", "smaller", "appearance", "motion_on", "motion_off")


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        self.now = Mock(return_value=0)
        self.feedback = Feedback(monotonic=self.now, rng=random.Random(12))

    def test_learning_lines_follow_mood_and_scope_and_do_not_repeat(self):
        for mood, pattern in (({"开心": 75}, "！"), ({"期待": 60}, "！"),
                              ({"好奇": 70}, "怎么唱|好奇"),
                              ({"害羞": 30, "开心": 80}, "偷偷|害羞|小声"),
                              ({"担心": 42, "好奇": 80}, "安静|慢慢|陪你"),
                              (None, "好呀|等会儿|嗯嗯")):
            previous = None
            for i in range(8):
                line = self.feedback.learning_line(mood, clip=i >= 4)
                self.assertIn("这段" if i >= 4 else "这首", line)
                self.assertRegex(line, pattern)
                wording = line.split(" (")[0].rstrip("。")
                self.assertNotEqual(wording, previous)
                previous = wording
        self.now.assert_not_called()

    def test_song_lines_remember_each_scope_and_space_out_faces(self):
        previous = {}
        last_face = -4
        for i in range(150):
            clip = bool(i % 2)
            line = self.feedback.song_line(clip=clip)
            self.assertTrue(line)
            self.assertLessEqual(len(line), 24)
            self.assertNotRegex(line, r"准备好啦|\n|[?？]")
            wording = line.split(" (")[0].rstrip("。")
            self.assertNotEqual(wording, previous.get(clip))
            previous[clip] = wording
            if "(" in line:
                self.assertGreater(i - last_face, 3)
                last_face = i
        self.assertGreaterEqual(last_face, 0)

    def test_song_tone_follows_mood_without_affecting_operation_feedback(self):
        rng = Mock()
        rng.choice.side_effect = lambda options: options[-1]
        rng.random.return_value = 0
        for clip in (True, False):
            feedback = Feedback(monotonic=self.now, rng=rng)
            quiet = feedback.song_line({"害羞": 24, "开心": 80}, clip=clip)
            lively = feedback.song_line({"开心": 80}, clip=clip)
            self.assertIn("〃", quiet)
            self.assertNotIn("！", quiet)
            self.assertIn("！", lively)
            self.assertNotIn("(", lively)
            self.now.assert_not_called()
            first = feedback.plan("appearance")
            self.assertEqual(first.recent, ())
            self.assertIn("(", first.fallback)
            self.assertTrue(feedback.song_line(clip=clip))
            self.assertIsNone(feedback.plan("larger"))
            self.assertEqual(feedback.observe("motion_on"), ("appearance", "larger"))
            self.now.reset_mock()

    def test_every_manual_result_is_distinct_even_during_cooldown(self):
        self.assertTrue(self.feedback.plan("larger"))
        results = {}
        for key, keywords in zip(SYNC, ("调好|对好|对上", "准|没差多少", "没开|关着", "没能|没对上")):
            lines = [self.feedback.plan(key).fallback for _ in range(50)]
            self.assertTrue(all(lines))
            for line in lines:
                self.assertRegex(line, keywords)
                self.assertNotIn("电脑时间", line)
                self.assertNotIn("\n", line)
                self.assertLessEqual(len(line), 24)
                self.assertNotIn(line, results)
                if key in ("sync_disabled", "sync_failed"):
                    self.assertNotIn("(", line)
            results.update(dict.fromkeys(lines, key))

    def test_first_real_setting_and_shared_cooldown(self):
        self.assertIsNone(self.feedback.plan("not_changed"))
        for event in SETTINGS:
            instance = Feedback(monotonic=self.now, rng=random.Random(9))
            self.assertTrue(instance.plan(event))
            self.now.return_value += COOLDOWN - .1
            for other in SETTINGS:
                self.assertIsNone(instance.plan(other))

    def test_quiet_roll_cannot_be_retried_in_a_burst(self):
        rng = Mock()
        rng.choice.side_effect = lambda choices: choices[0]
        rng.random.side_effect = [.9, .99, 0, .9]
        feedback = Feedback(monotonic=self.now, rng=rng)
        self.assertTrue(feedback.plan("appearance"))
        self.now.return_value += COOLDOWN
        self.assertIsNone(feedback.plan("larger"))
        self.assertIsNone(feedback.plan("motion_off"))
        self.now.return_value += COOLDOWN
        self.assertEqual(feedback.plan("motion_on").recent, ("appearance", "larger", "motion_off"))

    def test_manual_result_precedes_optional_setting_reaction(self):
        self.assertTrue(self.feedback.plan("sync_failed"))
        self.assertIsNone(self.feedback.plan("background"))
        self.now.return_value += COOLDOWN
        self.assertTrue(self.feedback.plan("background"))

    def test_only_five_preceding_known_events_survive_in_a_frozen_plan(self):
        for event in SETTINGS:
            self.feedback.observe(event)
        for unknown in ("私密消息", "D:/background.png", None, ["larger"]):
            self.assertIsNone(self.feedback.plan(unknown))
        plan = self.feedback.plan("sync_ok")
        self.assertEqual(plan.event, "sync_ok")
        self.assertEqual(plan.recent, SETTINGS[-5:])
        with self.assertRaises(FrozenInstanceError):
            plan.event = "changed"
        self.assertEqual(Feedback().plan("sync_ok").recent, ())

    def test_merge_and_busy_keep_event_order_without_starting_cooldown(self):
        self.assertEqual(self.feedback.observe("smaller"), ())
        self.assertIsNone(self.feedback.plan("smaller", busy=True))
        plan = self.feedback.plan("larger")
        self.assertEqual(plan.recent, ("smaller", "smaller"))
        self.assertIsNone(self.feedback.plan("motion_off"))
        for key in SYNC:
            self.assertTrue(self.feedback.plan(key, busy=True))
        self.assertEqual(plan.recent, ("smaller", "smaller"))

    def test_expiry_is_measured_per_event(self):
        self.feedback.observe("motion_on")
        self.now.return_value = 1
        self.feedback.observe("motion_off")
        self.now.return_value = 600
        self.assertEqual(self.feedback.plan("background").recent, ("motion_off",))
        self.now.return_value = 1201
        self.assertEqual(self.feedback.plan("sync_accurate").recent, ())

    def test_same_draw_is_sensitive_to_mood_repetition_and_reversals(self):
        def responds(draw, event, mood=None, prior=()):
            rng = Mock()
            rng.choice.side_effect = lambda choices: choices[0]
            rng.random.return_value = draw
            feedback = Feedback(monotonic=self.now, rng=rng)
            feedback.plan("appearance")
            self.now.return_value += COOLDOWN
            for previous in prior:
                feedback.observe(previous)
            return feedback.plan(event, mood) is not None

        self.assertTrue(responds(.5, "smaller", {"好奇": 66}))
        self.assertFalse(responds(.5, "smaller"))
        self.assertTrue(responds(.4, "smaller"))
        self.assertFalse(responds(.4, "smaller", {"难过": 24}))
        self.assertFalse(responds(.4, "smaller", prior=("smaller",)))
        self.assertTrue(responds(.5, "larger", prior=("smaller", "background")))
        self.assertTrue(responds(.5, "motion_on", prior=("motion_off",)))
        self.assertFalse(responds(.5, "motion_on", prior=("motion_off", "motion_on")))

    def test_distinct_wording_and_occasional_faces(self):
        previous = ""
        last_face = -4
        faces = 0
        for i in range(150):
            line = self.feedback.plan("sync_ok", {"开心": 85}).fallback
            wording = line.split(" (")[0].rstrip("。")
            self.assertNotEqual(wording, previous)
            previous = wording
            if "(" in line:
                self.assertGreater(i - last_face, 3)
                last_face = i
                faces += 1
        self.assertGreater(faces, 0)

    def test_same_random_choices_take_different_tones(self):
        rng = Mock()
        rng.choice.side_effect = lambda choices: choices[-1]
        rng.random.return_value = 0
        for key in SETTINGS + SYNC:
            def react(mood):
                return Feedback(monotonic=self.now, rng=rng).plan(key, mood).fallback

            quiet = react({"难过": 35, "好奇": 75})
            lively = react({"好奇": 75})
            self.assertNotEqual(quiet, lively)
            self.assertNotIn("！", quiet)
            self.assertNotIn("≧", quiet)
            self.assertEqual(lively, react({"开心": 75}))
            if key in SETTINGS:
                self.assertIn("〃", react({"害羞": 40}))
