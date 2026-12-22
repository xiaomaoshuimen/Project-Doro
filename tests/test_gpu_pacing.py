"""用可控时钟测试限速。无须显卡、音频库或等待真实的五秒钟。"""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tools.cover_engine import gpu_pacing as gpu


class LoadPolicyTests(unittest.TestCase):
    def setUp(self):
        self.p = gpu.LoadPolicy()
        self.t = 0

    def feed(self, sample, n=1):
        for _ in range(n):
            self.t += 1
            self.p.update(sample, self.t)
        return self.p.target

    def test_start_idle_then_user_returns_then_heavy(self):
        self.assertEqual(self.p.target, 50)
        self.assertEqual(self.feed((6, 12, 80), 5), 50)
        self.assertEqual(self.feed((6, 12, 85)), 70)
        self.assertEqual(self.feed((6, 12, 91), 6), 100)
        self.assertEqual(self.feed((6, 12, 0)), 70)
        self.assertEqual(self.feed((26, 12, 0)), 50)
        self.assertEqual(self.feed((75, 12, 0)), 30)
        self.assertEqual(self.feed((38, 12, 1), 10), 30)
        self.assertEqual(self.feed((5, 5, 2), 6), 50)

    def test_input_alone_cannot_trigger_unlimited(self):
        self.assertEqual(self.feed((6, 17, 1), 20), 70)
        self.assertEqual(self.feed((6, 61, 140)), 50)
        self.assertEqual(self.feed((55, 10, 180), 10), 30)
        self.assertEqual(self.feed((1, 88, 200), 10), 30)

    def test_invalid_or_interrupted_samples_do_not_cause_acceleration(self):
        self.feed((2, 4, 67), 5)
        self.t += 30
        self.assertEqual(self.feed((2, 4, 90)), 50)
        self.assertEqual(self.feed((2, 4, 91), 4), 50)
        self.assertEqual(self.feed(None), 50)
        self.assertEqual(self.feed((2, 5, 1), 5), 50)
        self.assertEqual(self.feed((2, 5, 1)), 70)
        self.assertEqual(self.feed(None), 50)

    def test_hysteresis_at_boundaries(self):
        self.assertEqual(self.feed((17, 10, 1), 10), 50)
        self.assertEqual(self.feed((14, 10, 1), 6), 70)
        self.assertEqual(self.feed((17, 10, 1), 10), 70)
        self.assertEqual(self.feed((22, 10, 1)), 50)


class HookTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.
        self.events = []
        self.clock = self.enterContext(patch.object(gpu, "monotonic", side_effect=lambda: self.now))
        self.sleep = self.enterContext(patch.object(gpu, "sleep", side_effect=self.advance))
        self.meter = self.enterContext(patch.object(gpu, "WindowsLoad"))
        self.sync = Mock()
        self.p = gpu.GpuPacer(self.events.append)
        self.addCleanup(self.p.close)
        self.layers = [Mock() for _ in range(8)]
        self.est = Mock(transformer=SimpleNamespace(layers=self.layers))
        self.model = SimpleNamespace(length_regulator=Mock(), cfm=SimpleNamespace(estimator=self.est))
        self.vocoder = Mock(resblocks=[SimpleNamespace(convs1=[Mock()], convs2=[Mock()])])

    def advance(self, seconds):
        self.now += seconds

    def bind(self):
        self.p.attach(self.sync, self.model, None, self.vocoder)
        self.p.begin_window()
        self.hook = self.est.register_forward_hook.call_args.args[0]

    def step(self, seconds):
        self.advance(seconds)
        self.assertIsNone(self.hook(None, None, "unchanged"))
        self.sync.assert_called()

    def test_cpu_time_already_counts_as_a_gpu_break(self):
        self.meter.return_value.running_seconds.side_effect = [None, .10, .15, None]
        self.bind()
        self.step(.20)
        self.sleep.assert_not_called()
        self.step(.20)
        self.assertAlmostEqual(self.now, 100.50)
        self.step(.20)
        report = self.p.report()
        self.assertEqual(report["actual_rest_seconds"], .3)
        self.assertEqual(report["measured_gpu_seconds"], .25)
        self.assertEqual(report["fallback_intervals"], 1)

    def test_absent_meter_limits_at_half_and_caps_cold_start_pause(self):
        self.meter.side_effect = OSError()
        self.bind()
        self.step(.25)
        self.sleep.assert_called_once_with(.25)
        self.advance(30)
        self.p.begin_window()
        self.step(.25)
        self.assertAlmostEqual(self.p.report()["scheduled_rest_seconds"], .5)
        self.step(120)
        self.assertLessEqual(self.sleep.call_args.args[0], 2.)
        self.assertEqual(self.events, [50])
        self.assertEqual(self.p.report()["load_samples"], 0)

    def test_drop_immediately_then_fallback_then_recover_and_keep_polling(self):
        self.meter.return_value.sample.side_effect = [
            (80, 15, 5), (75, 10, 5), OSError(), *([(5, 7, 100)] * 15),
            (62, 7, 0), (59, 8, 0)]
        self.bind()
        self.step(1.)
        self.assertEqual(self.events, [50, 30])
        self.step(1.)
        self.assertEqual(self.events[-1], 50)
        for _ in range(15):
            self.step(1.)
        self.assertEqual(self.events, [50, 30, 50, 70, 100])
        self.step(.95)
        self.assertEqual(self.events[-1], 30)
        self.assertEqual(self.p.report()["missing_samples"], 1)
        self.assertEqual(self.p.report()["targets_used"], [30, 50, 70, 100])

    def test_waiting_desktop_does_not_push_job_into_lowest_tier(self):
        self.meter.return_value.sample.side_effect = [(95, 12, 1), (6, 9, 1)]
        self.bind()
        self.step(1.)
        self.assertEqual(self.events, [50])
        self.assertEqual(self.meter.return_value.sample.call_count, 2)
        self.assertAlmostEqual(self.now, 102.)
        self.assertEqual(self.p.report()["scheduled_rest_seconds"], 1.)

    def test_quiet_probe_retains_cpu_load_and_tolerates_missing_reading(self):
        self.meter.return_value.sample.side_effect = [
            (91, 87, 95), (3, 5, 95), (60, 55, 90), None]
        self.bind()
        self.step(1.)
        self.step(1.)
        self.assertEqual(self.events, [50, 30, 50])
        self.assertEqual(self.p.report()["missing_samples"], 1)

    def test_hook_lifetime_and_monitor_cleanup(self):
        self.bind()
        self.p.close()
        self.p.close()
        self.meter.return_value.close.assert_called_once()
        for layer in (self.est, self.layers[3], self.layers[7], self.model.length_regulator,
                      self.vocoder, self.vocoder.resblocks[0].convs1[0],
                      self.vocoder.resblocks[0].convs2[0]):
            layer.register_forward_hook.return_value.remove.assert_called_once()

    def test_real_inference_failure_is_not_hidden(self):
        self.bind()
        self.sync.side_effect = RuntimeError("GPU error")
        with self.assertRaisesRegex(RuntimeError, "GPU error"):
            self.step(.1)
