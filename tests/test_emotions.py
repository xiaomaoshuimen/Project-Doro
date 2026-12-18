import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from character import emotions
from services import storage
from time_system.network_clock import BEIJING


class EmotionEventTests(unittest.TestCase):
    def test_only_direct_increases_spread(self):
        before = emotions.BASELINE.copy()
        after = emotions.apply_event(before, {"好奇": 20})
        self.assertEqual(after, {**before, "好奇": 50, "期待": 24, "无聊": 2})
        self.assertEqual(before, emotions.BASELINE)
        self.assertEqual(emotions.apply_event(after, {"好奇": -20}), {**after, "好奇": 30})

    def test_simultaneous_events_and_limits(self):
        state = {**emotions.BASELINE, "开心": 95, "难过": 10}
        a = emotions.apply_event(state, {"开心": 25, "难过": 10})
        b = emotions.apply_event(state, {"难过": 10, "开心": 25})
        self.assertEqual(a, b)
        # 开心实际只能上升 5 点，联动后再受难过影响。
        self.assertEqual(a, {**state, "开心": 97, "难过": 18, "担心": 2, "期待": 19, "无聊": 10.5})
        capped = emotions.apply_event(state, {"好奇": 25, "期待": 25})
        self.assertEqual(capped["无聊"], 0)
        self.assertEqual(capped["开心"], 100)

    def test_context_and_custom_weights(self):
        state = emotions.BASELINE
        shy = {"害羞": 20}
        self.assertEqual(emotions.apply_event(state, shy)["开心"], 35)
        self.assertEqual(emotions.apply_event(state, shy, praised=True)["开心"], 39)
        weights = {"好奇": {"期待": 0.8}}
        custom = emotions.apply_event(state, {"好奇": 10}, weights=weights)
        self.assertEqual(custom, {**state, "好奇": 40, "期待": 26})
        self.assertEqual(emotions.apply_event(state, {"好奇": 10})["期待"], 21)


class EmotionStorageTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / storage.EMOTIONS
        self.now = datetime(2026, 12, 20, 10, tzinfo=BEIJING)

    def test_baseline_is_smooth_and_bounded_without_file(self):
        before = emotions.read_state(self.root, self.now)
        for step in range(1, 145):
            state = emotions.read_state(self.root, self.now + timedelta(minutes=10 * step))
            for key, value in state.items():
                self.assertLess(abs(value - before[key]), 0.5)
                self.assertLessEqual(abs(value - emotions.BASELINE[key]), 3)
                if key not in ("开心", "好奇", "期待"):
                    self.assertEqual(value, emotions.BASELINE[key])
            before = state
        emotions.record_event(self.root, self.now, {})
        self.assertFalse(self.path.exists())

    def test_saved_reaction_can_use_custom_weights(self):
        before = emotions.read_state(self.root, self.now)
        emotions.record_event(self.root, self.now, {"害羞": 10}, praised=True,
                              weights={"害羞": {"开心": 0.5}})
        after = emotions.read_state(self.root, self.now)
        self.assertEqual(after["开心"], before["开心"] + 5)

    def test_decay_uses_elapsed_time_only(self):
        later = self.now + timedelta(hours=2)
        base = emotions.read_state(self.root, later)
        emotions.record_event(self.root, self.now, {"好奇": 20})
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(set(saved), {"state", "updated_at"})
        self.assertEqual(emotions.read_state(self.root, self.now - timedelta(hours=1)), saved["state"])
        expected = {**base, "好奇": base["好奇"] + 10, "期待": base["期待"] + 3, "无聊": 7}
        for key, value in emotions.read_state(self.root, later).items():
            self.assertAlmostEqual(value, expected[key])
        for step in range(1, 121):
            now = self.now + timedelta(minutes=step)
            emotions.save_state(self.root, emotions.read_state(self.root, now), now)
        for key, value in emotions.read_state(self.root, later).items():
            self.assertAlmostEqual(value, expected[key])

    @patch("character.emotions.diagnostics.record")
    def test_invalid_files_are_preserved(self, record):
        def snapshot(value):
            state = {**emotions.BASELINE, "开心": value}
            return json.dumps({"state": state, "updated_at": self.now.isoformat()})

        for text in ("{", "[]", snapshot(False), snapshot(float("nan")), snapshot(101), snapshot(-1)):
            self.path.write_text(text, encoding="utf-8")
            with self.assertRaises(ValueError):
                emotions.read_state(self.root, self.now)
            emotions.record_event(self.root, self.now, {"生气": 20})
            self.assertEqual(record.call_args.args[0], "emotion")
            self.assertEqual(self.path.read_text(encoding="utf-8"), text)

    @patch("character.emotions.diagnostics.record")
    @patch("character.emotions.storage.save_json", side_effect=PermissionError)
    def test_failed_write_is_nonfatal(self, save, record):
        emotions.record_event(self.root, self.now, {"开心": 5})
        save.assert_called_once()
        record.assert_called_once()
        self.assertEqual(record.call_args.args[0], "emotion")
