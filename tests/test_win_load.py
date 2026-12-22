"""模拟 Windows 计数器，不访问用户输入或 GPU。"""

import unittest
from unittest.mock import Mock, patch

from tools.cover_engine import win_load


GPU = "luid_0x0_0x101_phys_0"
OTHER = "luid_0x0_0x101_phys_01"
ENGINE = f"{GPU}_eng_3_engtype_compute 1"


class WindowsLoadTests(unittest.TestCase):
    def test_busy_time_uses_busiest_engine_and_rejects_counter_discontinuities(self):
        before = {"a": 5_000_000, "b": 10}
        self.assertEqual(win_load._running_delta(before, {"a": 7_500_000, "b": 1_000_010}), .25)
        for current in ({"a": 8_000_000}, {"a": 1, "b": 20}, {"a": float("nan"), "b": 10}):
            self.assertIsNone(win_load._running_delta(before, current))
        self.assertIsNone(win_load._running_delta({}, {}))

    def test_adapter_by_own_dedicated_memory_only(self):
        memory = {f"pid_123_{GPU}": 1800, f"pid_12_{OTHER}": 0}
        self.assertIsNone(win_load._adapter(memory, 12))
        memory[f"pid_12_{GPU}"] = 1400
        self.assertEqual(win_load._adapter(memory, 12), GPU)
        memory[f"pid_12_{OTHER}"] = 1400
        self.assertIsNone(win_load._adapter(memory, 12))
        memory[f"pid_12_{OTHER}"] = 1500
        self.assertEqual(win_load._adapter(memory, 12), OTHER)

    def test_sum_per_engine_excluding_self_and_other_cards(self):
        rows = {f"pid_12_{ENGINE}": 100, f"pid_123_{ENGINE}": 31, f"pid_5_{ENGINE}": 25,
                f"pid_4_{OTHER}_eng_3_engtype_compute 1": 97,
                f"pid_5_{GPU}_eng_0_engtype_3d": 53}
        self.assertEqual(win_load._other_gpu(rows, 12, GPU), 56)
        rows[f"pid_5_{ENGINE}"] = 93
        self.assertEqual(win_load._other_gpu(rows, 12, GPU), 100)
        rows[f"pid_5_{ENGINE}"] = float("nan")
        self.assertIsNone(win_load._other_gpu(rows, 12, GPU))
        self.assertIsNone(win_load._other_gpu({f"pid_5_{ENGINE}": 12}, 12, GPU))
        self.assertEqual(win_load._other_gpu({f"pid_12_{ENGINE}": 99}, 12, GPU), 0)

    def test_tick_count_wrap_and_future_timestamp(self):
        self.assertEqual(win_load._idle_seconds(0x100, 0xffffff00), .512)
        self.assertIsNone(win_load._idle_seconds(99, 100))

    def meter(self):
        meter = win_load.WindowsLoad.__new__(win_load.WindowsLoad)
        meter.pid, meter.query = 12, win_load._HANDLE(1)
        meter.cpu, meter.engines = "cpu", "engines"
        meter._take = Mock(return_value=GPU)
        meter.adapter, meter.at = GPU, -10
        meter._input = Mock(return_value=True)
        meter._ticks = Mock(return_value=2500)
        meter._close = Mock()
        meter.rows = {"cpu": {"_total": 40},
                      "engines": {f"pid_12_{ENGINE}": 90, f"pid_5_{ENGINE}": 7}}
        meter._read = meter.rows.get
        return meter

    def test_first_frame_and_adapter_switch_need_new_baseline(self):
        meter = self.meter()
        with patch.object(win_load.time, "monotonic", return_value=meter.at + .01):
            self.assertIsNone(meter.sample())
            meter._take.assert_not_called()
        meter.adapter = OTHER
        self.assertIsNone(meter.sample())
        self.assertEqual(meter.sample(), (7, 40, 2.5))
        meter._take.return_value = None
        self.assertIsNone(meter.sample())
        meter.close()
        meter.close()
        meter._close.assert_called_once()
        self.assertIsNone(meter.sample())

    def test_missing_or_bad_counters_do_not_look_idle(self):
        meter = self.meter()
        meter._input.return_value = False
        self.assertIsNone(meter.sample())
        meter._input.return_value = True
        for invalid in (None, -1, 101, float("nan")):
            meter.rows["cpu"]["_total"] = invalid
            self.assertIsNone(meter.sample())
        meter.rows["cpu"]["_total"] = 30
        meter.rows["engines"] = {}
        self.assertIsNone(meter.sample())

    def test_unavailable_platform(self):
        with patch.object(win_load.sys, "platform", "linux"):
            with self.assertRaises(OSError):
                win_load.WindowsLoad()
