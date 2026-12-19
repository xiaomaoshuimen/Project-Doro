"""本地模拟校时线程、网络时间和通知，不访问真实时间源。"""
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock, patch

from time_system import session
from time_system.network_clock import BEIJING, Clock
from time_system.time_chat import local_answer


NOW = datetime(2028, 1, 3, 10, tzinfo=BEIJING)


class ManualSyncTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "time_stats.json"
        self.clock = Clock()
        self.clock.sync = Mock(return_value=True)
        self.enterContext(patch.object(session, "clock", self.clock))
        self.enterContext(patch.object(session, "beijing_now", return_value=NOW))
        self.notify = Mock()
        self.timer = session.TimeSession(self.path, on_sync_result=self.notify)

    def run_once(self):
        with patch.object(self.timer.wake, "wait", side_effect=lambda _: self.timer.__exit__()):
            self.timer.run()

    def test_terminal_and_old_sessions_keep_original_output(self):
        for timer in (session.TimeSession(self.path), SimpleNamespace(online=True, wake=Event())):
            self.assertIn("后台", local_answer("同步时间", timer, {}))
            self.assertTrue(timer.wake.is_set())
            timer.online = False
            self.assertIn("未启用", local_answer("校准时间", timer, {}))
        self.clock.sync.assert_not_called()

    def test_disabled_reports_unavailable_without_waking_the_clock(self):
        for kwargs in ({"online": False}, {"sync_settings": {"online_sync": False, "sync_interval_hours": 2}}):
            timer = session.TimeSession(self.path, on_sync_result=self.notify, **kwargs)
            self.assertEqual(local_answer("Doro，校准时间！", timer, {}), "")
            self.notify.assert_called_once_with("sync_disabled")
            self.notify.reset_mock()
            self.assertFalse(timer.wake.is_set())
        self.clock.sync.assert_not_called()

    def test_startup_and_automatic_failure_are_silent(self):
        self.run_once()
        self.timer = session.TimeSession(self.path, on_sync_result=self.notify)
        self.clock.sync.return_value = False
        self.run_once()
        self.assertEqual(self.clock.sync.call_count, 2)
        self.notify.assert_not_called()

    def test_many_clicks_during_startup_share_one_real_result(self):
        entered = Event()
        release = Event()
        waiting = Event()
        original_wait = self.timer.wake.wait

        def sync():
            entered.set()
            return release.wait(3)

        def wait(timeout):
            waiting.set()
            return original_wait(timeout)

        self.clock.sync.side_effect = sync
        self.timer.wake.wait = wait
        worker = Thread(target=self.timer.run, daemon=True)
        worker.start()
        try:
            self.assertTrue(entered.wait(3))
            for query in ("校准时间", "同步时间", "请问同步时间"):
                self.assertEqual(local_answer(query, self.timer, {}), "")
            self.notify.assert_not_called()
            release.set()
            self.assertTrue(waiting.wait(3))
            self.notify.assert_called_once_with("sync_ok")
            self.assertFalse(self.timer.wake.is_set())
        finally:
            self.timer.__exit__()
            release.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.clock.sync.assert_called_once()

    def test_after_auto_sync_manual_request_wakes_sleeping_worker(self):
        waiting = Event()
        received = Event()
        original_wait = self.timer.wake.wait

        def wait(timeout):
            waiting.set()
            return original_wait(timeout)

        def sync():
            if self.clock.anchor is None:
                self.clock.anchor = (NOW.timestamp(), 100)
            else:
                # 网络查询用了 4 秒，实际校正仅有 0.5 秒。
                self.clock.anchor = (NOW.timestamp() + 4.5, 104)
            return True

        self.clock.sync.side_effect = sync
        self.timer.wake.wait = wait
        self.notify.side_effect = lambda _: received.set()
        worker = Thread(target=self.timer.run, daemon=True)
        worker.start()
        try:
            self.assertTrue(waiting.wait(3))
            self.notify.assert_not_called()
            self.assertEqual(local_answer("同步时间", self.timer, {}), "")
            self.assertTrue(received.wait(3))
            self.notify.assert_called_once_with("sync_accurate")
        finally:
            self.timer.__exit__()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(self.clock.sync.call_count, 2)

    def test_correction_uses_verified_difference_and_errors_are_not_success(self):
        for result, delta, expected in ((True, 15, "sync_ok"), (False, 0, "sync_failed"),
                                        (TimeoutError(), 0, "sync_failed")):
            with self.subTest(result=result):
                self.timer = session.TimeSession(self.path, on_sync_result=self.notify)
                self.clock.anchor = (NOW.timestamp(), 100)

                def sync():
                    if isinstance(result, Exception):
                        raise result
                    if result:
                        self.clock.anchor = (NOW.timestamp() + delta + 1, 101)
                    return result

                self.clock.sync.side_effect = sync
                self.assertEqual(local_answer("同步时间", self.timer, {}), "")
                self.notify.assert_not_called()
                self.run_once()
                self.notify.assert_called_once_with(expected)
                self.notify.reset_mock()

    def test_shutdown_during_request_never_delivers_a_late_result(self):
        self.clock.sync.side_effect = lambda: self.timer.__exit__() or True
        self.assertEqual(local_answer("同步时间", self.timer, {}), "")
        self.timer.run()
        self.assertTrue(self.timer.closed)
        self.assertEqual(local_answer("同步时间", self.timer, {}), "")
        self.notify.assert_not_called()
        self.clock.sync.assert_called_once()
