"""固定时钟验证需求的演变、反馈、持久化和安全降级。"""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from character import emotions, needs
from services import storage
from time_system import session
from time_system.network_clock import BEIJING


NOW = datetime(2026, 12, 19, 9, tzinfo=BEIJING)


class NeedsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / storage.NEEDS
        self.state = needs.initial(NOW)

    def test_clock_uses_one_existing_timer_and_catches_suspend(self):
        hook = Mock()
        timer = session.TimeSession(self.root / storage.TIME_STATS, online=False, on_tick=hook)
        timer.wake.wait = Mock(side_effect=[None, None, StopIteration])
        with timer, patch.object(timer, "checkpoint"), patch.object(
                session.time, "monotonic", side_effect=[0, 60, 60, 750, 750]), patch.object(
                session.time, "time", side_effect=[0, 60, 60, 750, 750]):
            with self.assertRaises(StopIteration):
                timer.run()
        self.assertEqual([call.kwargs.get("offline") for call in hook.call_args_list],
                         [True, False, True, None])

    def test_clock_steps_do_not_repeat_or_reverse(self):
        after = NOW + timedelta(hours=5)
        needs.advance(self.state, after)
        before = deepcopy(self.state)
        needs.advance(self.state, after)
        needs.advance(self.state, NOW)
        self.assertEqual(self.state, before)
        fine = needs.initial(NOW)
        for minute in range(1, 301):
            needs.advance(fine, NOW + timedelta(minutes=minute))
        for name in needs.INITIAL:
            self.assertAlmostEqual(fine["values"][name], self.state["values"][name], delta=.2)

    def test_unmet_social_need_levels_out_and_recovers(self):
        observed = []
        for hours in (0, 5, 10, 24, 720):
            needs.advance(self.state, NOW + timedelta(hours=hours))
            observed.append((needs.stage(self.state, "社交"), self.state["values"]["社交"]))
        self.assertEqual([s for s, _ in observed], ["正常", "渴望", "受挫", "适应", "适应"])
        self.assertLess(observed[-1][1], observed[2][1])
        needs.apply_activity(self.state, "聊天")
        self.assertEqual(needs.stage(self.state, "社交"), "正常")
        self.assertEqual(self.state["unmet_hours"]["社交"], 0)

    def test_real_time_thresholds_and_display_agree(self):
        self.state["values"]["社交"] = 59.9
        storage.save_json(self.path, self.state)
        row = next(i for i in needs.snapshot(self.root, NOW)["items"] if i["name"] == "社交")
        self.assertLess(row["value"], needs.WANT)
        self.assertEqual(row["stage"], "正常")
        self.state["values"]["社交"] = 70
        for minute in range(1, 721):
            needs.advance(self.state, NOW + timedelta(minutes=minute))
            if minute in (179, 180, 719, 720):
                self.assertEqual(needs.stage(self.state, "社交"),
                                 {179: "渴望", 180: "受挫", 719: "受挫", 720: "适应"}[minute])

    def test_restart_and_long_absence_only_restore_numbers(self):
        self.state["values"].update(休息=94, 独处=83, 社交=82)
        self.state["unmet_hours"]["社交"] = 5
        storage.save_json(self.path, self.state)
        later = NOW + timedelta(days=45)
        with patch.object(needs, "apply_activity") as activity, patch.object(needs, "_step", wraps=needs._step) as step:
            restored = needs.tick(self.root, later, offline=True)
            self.assertEqual(restored, needs.tick(self.root, later, offline=True))
            activity.assert_not_called()
            step.assert_called_once()
        self.assertEqual(restored["values"], needs.OFFLINE)
        self.assertEqual(restored["feedback"], self.state["feedback"])
        self.assertEqual(needs.stage(restored, "社交"), "正常")

    def test_short_restart_does_not_turn_adaptation_into_frustration(self):
        needs.advance(self.state, NOW + timedelta(days=1))
        needs.advance(self.state, NOW + timedelta(days=1, seconds=5), offline=True)
        self.assertEqual(needs.stage(self.state, "社交"), "适应")

    def test_mood_and_exploration_affect_other_needs(self):
        other = deepcopy(self.state)
        other["values"]["探索"] = 92
        curious = deepcopy(self.state)
        for record in (self.state, other, curious):
            needs.advance(record, NOW + timedelta(hours=2), mood={"好奇": 90} if record is curious else None)
        self.assertGreater(other["values"]["创造"], self.state["values"]["创造"])
        self.assertGreater(curious["values"]["探索"], self.state["values"]["探索"])

    def test_interest_habits_and_stored_idea_affect_same_chat(self):
        familiar = deepcopy(self.state)
        idea = deepcopy(self.state)
        needs.apply_activity(self.state, "聊天")
        needs.apply_activity(familiar, "聊天", affinity=85, tendency=4)
        needs.apply_activity(idea, "聊天", affinity=85, tendency=4, new_idea=True)
        self.assertLess(familiar["values"]["社交"], self.state["values"]["社交"])
        self.assertLess(familiar["values"]["独处"], self.state["values"]["独处"])
        self.assertGreater(familiar["values"]["探索"], self.state["values"]["探索"])
        self.assertLess(idea["values"]["创造"], familiar["values"]["创造"])
        self.assertEqual(idea["values"]["社交"], familiar["values"]["社交"])

    def test_feedback_shrinks_with_time_and_alternatives_only_help_when_needed(self):
        self.assertEqual(needs.satisfaction({}), .5)
        self.assertLess(needs.satisfaction({"担心": 8}), needs.satisfaction({"开心": 8}))
        needs.apply_activity(self.state, "思考", satisfaction=1)
        self.assertGreater(self.state["values"]["社交"], needs.INITIAL["社交"])
        self.state["values"]["社交"] = 80
        self.state["unmet_hours"]["社交"] = 6
        needs.apply_activity(self.state, "思考", satisfaction=1)
        self.assertLess(self.state["values"]["社交"], 80)
        learned = self.state["feedback"]["思考"]
        self.assertGreater(learned, 0)
        needs.advance(self.state, NOW + timedelta(days=30), offline=True)
        self.assertAlmostEqual(self.state["feedback"]["思考"], learned / 2)

    def test_many_actions_cannot_run_out_of_range(self):
        for action in needs.EFFECTS:
            for _ in range(200):
                needs.apply_activity(self.state, action, satisfaction=1, affinity=100, tendency=5)
                needs._validate(self.state)
        for bad in (True, -1, 1.1, float("nan")):
            with self.assertRaises(ValueError):
                needs.apply_activity(self.state, "聊天", satisfaction=bad)

    def test_short_lived_mood_and_quiet_do_not_overwrite_emotion_file(self):
        emotions.save_state(self.root, emotions.BASELINE, NOW)
        path = self.root / storage.EMOTIONS
        raw = path.read_bytes()
        self.state["values"]["社交"] = 83
        self.state["unmet_hours"]["社交"] = 6
        storage.save_json(self.path, self.state)
        self.assertGreater(needs.expression_bias(self.root, NOW), 0)
        self.assertGreater(needs.current_mood(self.root, NOW)["无聊"], emotions.BASELINE["无聊"])
        self.state["unmet_hours"]["社交"] = 12
        self.state["values"]["独处"] = 90
        storage.save_json(self.path, self.state)
        self.assertEqual(needs.current_mood(self.root, NOW), emotions.BASELINE)
        self.assertLess(needs.expression_bias(self.root, NOW), 0)
        self.assertTrue(needs.wants_quiet(self.root, NOW))
        self.assertEqual(raw, path.read_bytes())

    def test_bad_state_and_write_failure_are_non_destructive(self):
        for bad in (dict(self.state, version=True), dict(self.state, extra="test"),
                    dict(self.state, updated_at=""), dict(self.state, values={}),
                    dict(self.state, feedback=dict(self.state["feedback"], 分享=2))):
            storage.save_json(self.path, bad)
            raw = self.path.read_bytes()
            self.assertIsNone(needs.record(self.root, NOW, "聊天"))
            self.assertFalse(needs.wants_quiet(self.root, NOW))
            self.assertEqual(raw, self.path.read_bytes())
        storage.save_json(self.path, self.state)
        with patch.object(storage, "save_json", side_effect=OSError("full")):
            self.assertIsNone(needs.record(self.root, NOW, "分享"))
        self.assertEqual(needs.tick(self.root, NOW), self.state)

    def test_simultaneous_writes_do_not_lose_an_event(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            updates = list(pool.map(lambda _: needs.record(self.root, NOW, "聊天"), range(8)))
        for result in updates:
            self.assertIsNotNone(result)
            needs.apply_activity(self.state, "聊天")
        self.assertEqual(needs.tick(self.root, NOW), self.state)
        before = self.path.read_bytes()
        needs.snapshot(self.root, NOW + timedelta(minutes=1))
        self.assertEqual(self.path.read_bytes(), before)
