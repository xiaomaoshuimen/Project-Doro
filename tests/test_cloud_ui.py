"""离屏测试点歌入口。替换云端服务、音源检索和播放器，不读取真实凭据。"""
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, current_thread
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from services import cloud_cover, cover, song_sources
from ui.cover_ui import CoverDialog


class CloudUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(cover, "HOME", self.root))
        self.track = self.root / "songs" / "测试.mp3"
        self.track.parent.mkdir()
        self.track.touch()
        (self.root / "cover-profile.json").touch()
        self.output = dict(folder=str(self.root), kind="done", percent=100,
                           message="完成", card="4090")
        for key, name in (("dry", "dry.wav"), ("audio", "mix.wav"), ("mp3", "mix.mp3")):
            (self.root / name).touch()
            self.output[key] = str(self.root / name)
        self.enterContext(patch.object(cloud_cover, "enabled", return_value=True))
        self.run_cloud = self.enterContext(patch.object(cloud_cover, "run", return_value=self.output))
        self.local = self.enterContext(patch.object(cover, "cover_command", side_effect=ValueError("本地测试")))
        self.env = self.enterContext(patch.object(cover, "environment_error", return_value=""))
        self.enterContext(patch("services.ccmixter.CCMixter.search", return_value=[]))
        for provider in ("openverse.Openverse", "openverse.WikimediaCommons", "song_catalog.MusicBrainz", "netease.Netease"):
            self.enterContext(patch(f"services.{provider}.search", return_value=[]))
        self.player = self.enterContext(patch("ui.cover_ui.Player")).return_value
        self.player.play.return_value = self.player.playing.return_value = True
        self.pet = QWidget()
        self.pet.notify = Mock()
        self.pet.show()
        self.dialog = CoverDialog(self.pet)
        self.addCleanup(self.dispose)

    def dispose(self):
        self.dialog.stop()
        self.pet.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def wait(self, check):
        until = time.monotonic() + 5
        while time.monotonic() < until:
            QTest.qWait(10)
            if check():
                return
        self.fail("等待云端翻唱界面更新超时")

    def test_direct_request_selects_cloud_and_replays_without_rental(self):
        d = self.dialog
        d.present()
        self.assertTrue(d.cloud.isChecked())
        self.assertIn("计费", d.cloud.text())
        for note in ("上传", "3090", "4090", "自动关机"):
            self.assertIn(note, d.hint.text())
        self.run_cloud.assert_not_called()
        d.present("测试")
        self.wait(lambda: not d.busy)
        self.assertIn("4090", d.status.text())
        self.assertIn("已关机", d.status.text())
        self.player.play.assert_called_once_with(self.root / "mix.mp3")
        d.present("测试")
        self.wait(lambda: not d.busy)
        self.assertEqual(self.player.play.call_count, 2)
        self.run_cloud.assert_called_once()
        self.assertEqual(self.run_cloud.call_args.args[0], self.track)
        self.env.assert_not_called()
        self.local.assert_not_called()
        d.cloud.click()
        d.present("测试")
        self.wait(lambda: not d.busy)
        self.local.assert_called_once_with(self.track)
        self.run_cloud.assert_called_once()

    def test_background_progress_then_shutdown_failure_after_cancel(self):
        d = self.dialog
        cancelled, finish = Event(), Event()
        self.addCleanup(finish.set)

        def run(source, cancel, progress):
            progress(28, "上传中")
            if cancel.wait(4):
                cancelled.set()
            finish.wait(4)
            raise ValueError("未能确认关机，请检查优云智算。")

        self.run_cloud.side_effect = run
        d.present()
        d._select(self.track)
        self.run_cloud.assert_not_called()
        d.start.click()
        self.wait(lambda: d.progress.value() == 28)
        self.assertFalse(d.cloud.isEnabled())
        d.close()
        d.present("不要重复启动")
        self.assertIn("上传中", d.status.text())
        d.cancel.click()
        self.wait(cancelled.is_set)
        self.assertTrue(d.busy)
        self.assertFalse(d.cancel.isEnabled())
        d.close()
        finish.set()
        self.wait(lambda: not d.busy)
        self.assertIn("未能确认关机", d.status.text())
        self.assertIn("未能确认关机", self.pet.notify.call_args.args[0])
        self.run_cloud.assert_called_once()
        self.player.play.assert_not_called()
        self.local.assert_not_called()

    def test_confirmed_cancel_leaves_manual_song_ready_to_retry(self):
        d = self.dialog
        started = Event()

        def run(source, cancel, progress):
            started.set()
            cancel.wait(4)
            raise InterruptedError

        self.run_cloud.side_effect = run
        d.present()
        d._select(self.track)
        d.start.click()
        self.wait(started.is_set)
        d.cancel.click()
        self.wait(lambda: not d.busy)
        self.assertTrue(d.start.isEnabled())
        self.assertEqual(d.source, self.track)
        self.assertIn("已取消", d.status.text())
        self.player.play.assert_not_called()
        self.local.assert_not_called()

    def test_stop_cancels_but_keeps_download_until_worker_finishes(self):
        d = self.dialog
        started, finish = Event(), Event()
        self.addCleanup(finish.set)
        checks = []
        temp = TemporaryDirectory(dir=self.root)
        track = Path(temp.name) / "download.mp3"
        track.touch()

        def run(source, cancel, progress):
            checks.append(current_thread().daemon)
            started.set()
            cancel.wait(4)
            finish.wait(4)
            checks.append(cancel.is_set() and source.is_file())
            return self.output

        self.run_cloud.side_effect = run
        d.present()
        d.song = song_sources.Song(Mock(), "下载", page="https://example.org/song")
        d.pending = Event()
        d._resolved(d.pending, song_sources.Prepared(track, temp), "")
        self.wait(started.is_set)
        d.stop()
        self.assertTrue(track.exists())
        finish.set()
        self.wait(lambda: not d.busy)
        self.assertFalse(track.exists())
        self.assertEqual(checks, [False, True])
        self.assertIsNone(d.output)
        self.player.play.assert_not_called()
        self.pet.notify.assert_not_called()

    def test_worker_error_never_displays_secrets_or_falls_back_to_local(self):
        self.run_cloud.side_effect = RuntimeError("secret")
        d = self.dialog
        d.present("测试")
        self.wait(lambda: not d.busy)
        self.assertNotIn("secret", d.status.text())
        self.assertIn("关机", d.status.text())
        self.assertTrue(d.start.isEnabled())
        self.local.assert_not_called()
        self.player.play.assert_not_called()

    def test_cloud_still_selectable_when_local_environment_missing(self):
        self.env.return_value = "缺少本地程序"
        d = self.dialog
        d.cloud.click()
        d.present("测试")
        self.assertFalse(d.pick.isEnabled())
        self.assertTrue(d.cloud.isEnabled())
        d.cloud.click()
        self.assertTrue(d.pick.isEnabled())
        self.assertNotIn("缺少本地程序", d.status.text())
        self.run_cloud.assert_not_called()
