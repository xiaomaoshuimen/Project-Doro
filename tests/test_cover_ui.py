"""离屏操作真实桌宠入口，用短命 Python 子进程模拟输出，不启动任何模型或播放器。"""
import json
import os
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QProcess
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from services import cover
from tests.look_fixtures import make_look_pack
from ui import desktop
from ui.pet_worker import ChatWorker


def event(kind, message, percent, **data):
    return cover.EVENT_MARK + json.dumps(dict(kind=kind, message=message, percent=percent, **data),
                                         ensure_ascii=False)


class CoverUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(desktop, "ASSETS", self.root / "assets"))
        self.enterContext(patch.object(cover, "HOME", self.root))
        self.env = self.enterContext(patch.object(cover, "environment_error", return_value=""))
        self.command = self.enterContext(patch.object(cover, "cover_command"))
        self.launch = self.enterContext(patch("ui.cover_ui.QDesktopServices.openUrl", return_value=True))
        self.track = self.root / "songs" / "夏天的风.mp3"
        self.track.parent.mkdir()
        self.track.touch()
        make_look_pack(self.root)
        self.pet = desktop.Pet(ChatWorker(), self.root / "settings.json")
        self.addCleanup(self.dispose)
        self.pet.show()
        self.panel = self.pet.panel
        self.panel.dialogue.answered("我在听")

    def dispose(self):
        self.pet.shutdown()
        self.pet.hide()
        self.panel.deleteLater()
        self.pet.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def wait(self, condition):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            QTest.qWait(10)
            if condition():
                return
        self.fail("等待翻唱界面更新超时")

    def run_job(self, code):
        self.command.return_value = [sys.executable, "-I", "-B", "-u", "-X", "utf8", "-c", code]
        self.pet.open_cover("夏天的风")
        dialog = self.pet.cover_dialog
        dialog.start.click()
        return dialog

    def test_local_request_and_both_menus_share_one_window_without_chat(self):
        menu = self.pet.make_menu()
        next(a for a in menu.actions() if a.text() == "本地翻唱").trigger()
        dialog = self.pet.cover_dialog
        self.assertTrue(dialog.isVisible())
        self.assertFalse(dialog.isModal())
        self.assertFalse(dialog.start.isEnabled())
        dialog.close()
        self.panel.entry.setText("还在写的草稿")
        self.panel.menu.items["本地翻唱"].click()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(self.panel.entry.text(), "还在写的草稿")
        dialog.close()
        self.panel.entry.setText("Doro，唱《夏天的风》")
        self.panel.submit()
        self.assertIs(dialog, self.pet.cover_dialog)
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.source, self.track)
        self.assertEqual(self.panel.entry.text(), "")
        self.assertTrue(self.panel.send("翻唱 另一首"))
        self.assertIsNone(dialog.source)
        self.assertFalse(dialog.start.isEnabled())
        with patch("ui.cover_ui.QFileDialog.getOpenFileName", return_value=(str(self.track), "")):
            dialog.pick.click()
        self.assertEqual(dialog.source, self.track)
        self.assertTrue(dialog.start.isEnabled())
        self.assertTrue(self.pet.worker.inbox.empty())
        self.assertFalse(self.panel.dialogue.messages)
        self.command.assert_not_called()

    def test_background_progress_reopen_manual_play_and_no_api_key(self):
        folder = self.root / "output" / "试听"
        folder.mkdir(parents=True)
        files = dict(audio="翻唱.wav", dry="人声.wav", mp3="翻唱.mp3")
        for name in files.values():
            (folder / name).touch()
        progress = event("progress", "分离人声", 38).encode()
        done = event("done", "完成", 100, folder=str(folder), **{k: str(folder / v) for k, v in files.items()})
        with patch.dict(os.environ, {"DO_NOT_PASS_TEST_KEY": "local-test"}):
            dialog = self.run_job(
                "import sys, time, os\n"
                "assert 'DO_NOT_PASS_TEST_KEY' not in os.environ\n"
                "print('模型日志')\n"
                f"sys.stdout.buffer.write({progress[:8]!r})\ntime.sleep(.02)\n"
                f"sys.stdout.buffer.write({progress[8:]!r} + b'\\n')\n"
                f"time.sleep(.25)\nprint({done!r}, end='')"
            )
        self.wait(lambda: dialog.progress.value() == 38)
        self.assertIn("分离人声", dialog.status.text())
        dialog.close()
        self.assertTrue(dialog.busy)
        self.wait(lambda: not dialog.busy)
        self.assertFalse(dialog.isVisible())
        self.assertFalse(dialog.timer.isActive())
        self.launch.assert_not_called()
        self.pet.open_cover("夏天的风")
        self.command.assert_called_once_with(self.track)
        self.assertTrue(dialog.play.isVisible())
        self.assertIn("唱好啦", self.pet.hint)
        dialog.play.click()
        dialog.folder.click()
        self.assertEqual([Path(call.args[0].toLocalFile()) for call in self.launch.call_args_list],
                         [folder / files["audio"], folder])

    def test_cancel_after_backgrounding_keeps_current_track(self):
        dialog = self.run_job(f"import time\nprint({event('progress', '载入音色', 26)!r})\ntime.sleep(30)")
        self.wait(lambda: dialog.progress.value() == 26)
        self.assertIn("首段", dialog.status.text())
        dialog.close()
        self.wait(lambda: dialog.elapsed.text() != "已用时 00:00")
        self.pet.open_cover("另一首歌")
        self.assertTrue(dialog.elapsed.isVisible())
        self.assertRegex(dialog.elapsed.text(), r"已用时 00:0[1-9]")
        self.assertEqual(dialog.progress.value(), 26)
        self.assertEqual(dialog.source, self.track)
        self.command.assert_called_once_with(self.track)
        dialog.cancel.click()
        self.assertFalse(dialog.timer.isActive())
        self.wait(lambda: not dialog.busy)
        self.assertFalse(dialog.elapsed.isVisible())
        self.assertIn("已取消", dialog.status.text())
        self.assertTrue(dialog.start.isEnabled())
        self.assertFalse(dialog.play.isVisible())
        self.launch.assert_not_called()

    def test_auto_gpu_target_keeps_task_progress_and_clears_on_cancel(self):
        events = [event("progress", "主唱准备中", 26, gpu_target=t) for t in (50, 70, 100, 30)]
        dialog = self.run_job("import time\n" + "".join(
            f"print({s!r})\ntime.sleep(.35)\n" for s in events) + "time.sleep(10)")
        for label in ("目标 50%", "目标 70%", "不限速", "目标 30%"):
            self.wait(lambda: label in dialog.hint.text())
            self.assertTrue(dialog.busy)
            self.assertEqual(dialog.progress.value(), 26)
            self.assertIn("主唱准备中", dialog.status.text())
        dialog.cancel.click()
        self.wait(lambda: not dialog.busy)
        self.assertNotIn("目标", dialog.hint.text())
        self.assertIn("自动调节", dialog.hint.text())

    def test_missing_setup_and_errors_can_retry_without_playback(self):
        self.env.return_value = "缺少环境"
        self.pet.open_cover("夏天的风")
        dialog = self.pet.cover_dialog
        self.assertFalse(dialog.start.isEnabled())
        self.assertEqual(dialog.status.text(), "缺少环境")
        self.env.return_value = ""
        self.command.return_value = [str(self.root / "missing.exe")]
        self.pet.open_cover()
        self.assertNotIn("缺少环境", dialog.status.text())
        dialog.start.click()
        self.wait(lambda: not dialog.busy)
        self.assertIn("没能启动", dialog.status.text())
        self.assertFalse(dialog.timer.isActive())
        self.run_job(f"print({event('error', '找不到人声', 17)!r})\nraise SystemExit(1)")
        self.wait(lambda: not dialog.busy)
        self.assertEqual(dialog.status.text(), "找不到人声")
        self.run_job("print('无结果')")
        self.wait(lambda: not dialog.busy)
        self.assertIn("没能完整唱完", dialog.status.text())
        self.assertFalse(dialog.play.isVisible())
        self.launch.assert_not_called()
