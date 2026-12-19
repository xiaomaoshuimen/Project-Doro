"""只用固定输入和独立随机数生成器验证选择，不启动桌宠。"""
import random
import unittest
from unittest.mock import Mock

from character import decision_policy as policy
from character.emotions import BASELINE
from character.needs import INITIAL


class DecisionPolicyTests(unittest.TestCase):
    def scores(self, *, values=None, mood=None, available=policy.ACTIVITIES, **kwargs):
        return policy.choose(values, mood, available=available, rng=random.Random(19), **kwargs)[1]

    def test_availability_is_a_hard_boundary(self):
        allowed = ("发呆", "安静陪伴")
        rng = random.Random(52)
        for _ in range(20):
            name, scores, reason = policy.choose(
                {"社交": 100}, BASELINE, available=allowed, current="主动交流", focus=100,
                intentions={"主动交流": 100}, feedback={"主动交流": 1}, rng=rng)
            self.assertIn(name, allowed)
            self.assertEqual(set(scores), set(allowed))
            self.assertTrue(reason)
        with self.assertRaises(ValueError):
            policy.choose(INITIAL, None, available=("未知行为",))

    def test_seed_replays_even_if_the_candidate_order_changes(self):
        def replay(activities):
            rng = random.Random(42)
            return [policy.choose(INITIAL, BASELINE, available=activities, rng=rng) for _ in range(50)]

        run = replay(policy.ACTIVITIES)
        self.assertEqual(run, replay(set(policy.ACTIVITIES)))
        self.assertEqual(run, replay(policy.ACTIVITIES[::-1]))
        self.assertGreater(len({name for name, _, _ in run}), 1)
        self.assertTrue(any(scores[name] < max(scores.values()) for name, scores, _ in run))

    def test_exhaustion_overrides_even_a_strong_plan(self):
        rng = Mock()
        chosen, scores, _ = policy.choose(
            {"休息": 90, "探索": 100}, {"好奇": 100}, available=policy.ACTIVITIES, rng=rng,
            current="自主探索", focus=100, intentions={"自主探索": 100}, recent=["休息"] * 3)
        self.assertEqual(chosen, "休息")
        self.assertEqual(scores[chosen], 100)
        self.assertLess(scores["自主探索"], scores[chosen])
        name, scores, _ = policy.choose({"休息": 100}, None, available=["发呆"], rng=rng)
        self.assertEqual(name, "发呆")
        self.assertEqual(list(scores), ["发呆"])
        rng.random.assert_not_called()

    def test_inertia_intentions_and_feedback_have_limited_effects(self):
        action = "自主思考"
        base = self.scores()[action]
        self.assertGreater(self.scores(current=action, focus=80)[action], base)
        self.assertEqual(self.scores(current=action, focus=0)[action], base)
        self.assertGreater(self.scores(intentions={action: 90})[action], base)
        self.assertGreater(self.scores(feedback={action: .8})[action], base)
        self.assertLess(self.scores(feedback={action: -.8})[action], base)
        self.assertGreater(base, self.scores(recent=[action])[action])
        self.assertGreater(self.scores(recent=[action])[action], self.scores(recent=[action] * 3)[action])
        self.assertEqual(base, self.scores(recent=[action, "休息", "安静陪伴", "发呆"])[action])

    def test_exploration_and_creativity_can_motivate_thinking(self):
        available = ["自主思考", "安静陪伴"]
        for need in ("创造", "探索"):
            scores = self.scores(values={need: 95}, available=available)
            self.assertGreater(scores["自主思考"], self.scores(available=available)["自主思考"])
            self.assertGreater(scores["自主思考"], self.scores(values={need: 95})["自主思考"])
        self.assertGreater(self.scores(affinity=90)["自主思考"], self.scores(affinity=10)["自主思考"])

    def test_mood_and_learned_style_adjust_social_preference(self):
        normal = self.scores()["主动交流"]
        self.assertGreater(self.scores(mood={"开心": 90})["主动交流"], normal)
        self.assertLess(self.scores(mood={"害羞": 60})["主动交流"], normal)
        self.assertGreater(self.scores(tendency=5)["主动交流"], self.scores(tendency=-5)["主动交流"])
        self.assertLess(self.scores(values={"独处": 90})["主动交流"], normal)

    def test_mood_habits_and_urgency_change_variation_at_identical_scores(self):
        # 固定分数差，只比较选中较低分选项的次数。
        def draws(values=None, mood=None, tendency=0, pair=("安静陪伴", "回忆往事")):
            rng = random.Random(85)
            names = []
            for _ in range(400):
                name, scores, _ = policy.choose(values, mood, available=pair,
                                                tendency=tendency, rng=rng)
                names.append(name)
            return scores, names.count(min(scores, key=scores.get))

        base, frequency = draws()
        curious, more = draws(mood={"好奇": 100, "期待": 95, "开心": 100})
        urgent, less = draws(values={"探索": 99})
        self.assertEqual(base, curious)
        self.assertEqual(base, urgent)
        self.assertGreater(more, frequency)
        self.assertLess(less, frequency)
        self.assertLess(draws(mood={"担心": 100})[1], frequency)
        self.assertLess(draws(values={"休息": 65})[1], frequency)
        pair = ("自主思考", "回忆往事")
        quiet, low = draws(tendency=-5, pair=pair)
        lively, high = draws(tendency=5, pair=pair)
        self.assertEqual(quiet, lively)
        self.assertLess(low, high)

    def test_opposing_extremes_do_not_overflow_or_mutate_inputs(self):
        v = dict.fromkeys(INITIAL, 100)
        mood = dict.fromkeys(BASELINE, 100)
        inputs = v.copy(), mood.copy()
        scores = self.scores(values=v, mood=mood, current="主动交流", focus=100,
                             intentions=dict.fromkeys(policy.ACTIVITIES, 100),
                             feedback=dict.fromkeys(policy.ACTIVITIES, 1), tendency=5, affinity=100)
        self.assertEqual((v, mood), inputs)
        self.assertEqual(set(scores), set(policy.ACTIVITIES))
        self.assertEqual(list(scores.values()), sorted(scores.values(), reverse=True))
        self.assertTrue(all(type(n) is int and 0 <= n <= 100 for n in scores.values()))
