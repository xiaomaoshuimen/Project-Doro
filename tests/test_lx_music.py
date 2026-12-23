"""洛雪交接测试。不调用真实客户端，所有音频都在临时目录中生成。"""
import os
import subprocess
from threading import Event
import unittest
from unittest.mock import Mock, patch

from services import lx_automation as desktop, lx_files, lx_music
from tests import test_lx_files


class LXHandoff(unittest.TestCase):
    setUp = test_lx_files.LXFilesTests.setUp
    wav = test_lx_files.LXFilesTests.wav
    flac = test_lx_files.LXFilesTests.flac
    configure = test_lx_files.LXFilesTests.configure

    def test_new_song_matching_artist_then_reuse(self):
        self.configure()
        original = self.wav("另一个歌名 - 小雨.wav").read_bytes()

        def introduce(title, artist, cancel):
            self.assertEqual((title, artist), ("春天", ""))
            self.wav("春天 - 小雪.wav", hz=600)
            self.flac("春天 - 小雨.flac", "春天", "小雨")
            return "春天", "小雨"

        with patch.object(desktop, "download", side_effect=introduce) as download:
            media = lx_music.import_song(("春天", ""), self.cancel)
            self.assertFalse(media.duplicate)
            self.assertEqual(media.track.artist, "小雨")
            self.assertEqual(media.track.path.read_bytes(), (self.folder / "春天 - 小雨.flac").read_bytes())
            self.assertEqual((self.folder / "另一个歌名 - 小雨.wav").read_bytes(), original)
            self.assertTrue(lx_music.import_song(("春天", "小雨"), self.cancel).duplicate)
            download.assert_called_once()
            with self.assertRaisesRegex(ValueError, "指定歌手"):
                lx_music.import_song(("春天", ""), self.cancel)
            download.assert_called_once()

    def test_cancelled_or_busy_cannot_start_another_task(self):
        self.configure()

        def interrupted(title, artist, cancel):
            cancel.set()
            return title, artist

        with patch.object(desktop, "download", side_effect=interrupted) as start, \
                patch.object(lx_files, "wait_import") as read:
            with lx_music._active, self.assertRaisesRegex(ValueError, "上一首"):
                lx_music.import_song(("春天", ""), self.cancel)
            start.assert_not_called()
            with self.assertRaises(InterruptedError):
                lx_music.import_song(("春天", ""), self.cancel)
            with self.assertRaises(InterruptedError):
                lx_music.import_song(("春天", ""), self.cancel)
            start.assert_called_once()
            read.assert_not_called()

    def test_existing_unreadable_target_blocks_download(self):
        self.configure()
        path = self.folder / "春天 - 小雨.mp3"
        path.write_bytes(b"in progress")
        with patch.object(desktop, "download") as start, self.assertRaisesRegex(ValueError, "同名文件"):
            lx_music.import_song(("春天", "小雨"), self.cancel)
        start.assert_not_called()
        self.assertEqual(path.read_bytes(), b"in progress")

    def test_no_fallback_on_error(self):
        with patch.object(desktop, "download", side_effect=ValueError("窗口变了")) as start, \
                patch.object(lx_files, "wait_import") as read:
            with self.assertRaisesRegex(ValueError, "下载设置"):
                lx_music.import_song(("春天", ""), self.cancel)
            with self.assertRaisesRegex(ValueError, "现场"):
                lx_music.import_song(("春天 (Live)", "小雨"), self.cancel)
            start.assert_not_called()
            self.configure()
            with self.assertRaisesRegex(ValueError, "窗口变了"):
                lx_music.import_song(("春天", ""), self.cancel)
            read.assert_not_called()


@unittest.skipUnless(os.name == "nt", "Windows 洛雪桌面版")
class LXAutomation(unittest.TestCase):
    def test_menu_avoids_old_menu_and_artist_without_focusing_search(self):
        script = desktop._PROBE
        self.assertNotIn(".SetFocus()", script)
        picker = script[script.index("function Get-RowX"):script.index("function Check-Query")]
        fixture = r"""
        function Fail($reason) { throw $reason }
        $r = @{Left=803; Width=1020}
        $singer = @{Left=1207; Right=1242}
        $old = @{Left=1417; Right=1494}
        Get-RowX $r @($singer, $old)
        Get-RowX $r @($singer, @{Left=1346; Right=1423})
        try { Get-RowX $r @(@{Left=803; Right=1823}) } catch { 'blocked' }
        """
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", picker + fixture],
            capture_output=True, timeout=12, creationflags=subprocess.CREATE_NO_WINDOW, check=True,
        )
        self.assertEqual(result.stdout.splitlines(), [b"1344", b"1303", b"blocked"])

    def test_input_is_data_and_dry_run_omits_submission(self):
        proc = Mock(returncode=0)
        proc.communicate.return_value = (b'{"title":"Test","artist":"A","options":["320K"]}', None)
        title = 'Test $(Get-Date) " & '
        with patch.object(subprocess, "Popen", return_value=proc) as launch, \
                patch.dict(os.environ, {"DEEPSEEK_API_KEY": "dummy"}):
            result = desktop._invoke(title, "", Event(), inspect_only=True)
            self.assertEqual(result["artist"], "A")
            args, kwargs = launch.call_args
            self.assertNotIn(title, args[0][-1])
            self.assertNotIn(desktop._SUBMIT, args[0][-1])
            self.assertEqual(kwargs["env"]["DORO_LX_TITLE"], title)
            self.assertNotIn("DEEPSEEK_API_KEY", kwargs["env"])
            self.assertEqual(desktop.download(title, "A", Event()), ("Test", "A"))
            self.assertIn(desktop._SUBMIT, launch.call_args.args[0][-1])

    def test_only_the_helper_is_stopped_when_cancelled(self):
        cancel = Event()
        proc = Mock()
        proc.poll.return_value = None

        def waiting(**kwargs):
            if kwargs:
                cancel.set()
                raise subprocess.TimeoutExpired("helper", .15)
        proc.communicate.side_effect = waiting
        with patch.object(subprocess, "Popen", return_value=proc), self.assertRaises(InterruptedError):
            desktop.download("春天", "", cancel)
        proc.kill.assert_called_once()

    def test_ambiguous_or_unexpected_output(self):
        proc = Mock(returncode=1)
        with patch.object(subprocess, "Popen", return_value=proc):
            proc.communicate.return_value = (b"ambiguous", None)
            with self.assertRaisesRegex(ValueError, "不同歌手"):
                desktop.download("春天", "", Event())
            proc.communicate.return_value = (b"untrusted details", None)
            with self.assertRaisesRegex(ValueError, "没能操作"):
                desktop.download("春天", "", Event())

    def test_quality_selection_with_fake_buttons_only(self):
        # 只运行音质决策这一段。整个模拟环境没有窗口、搜索或网络接口。
        fixture = r"""
        $ErrorActionPreference = 'Stop'
        function Fail($reason) { throw $reason }
        function Check-Query {}
        function Get-Header($button) { return 'verified' }
        function New-TestButton($name) {
            $b = [pscustomobject]@{Current=@{Name=$name; IsEnabled=$true; IsOffscreen=$false}}
            $b | Add-Member -MemberType ScriptMethod -Name GetCurrentPattern -Value { return $this }
            $b | Add-Member -MemberType ScriptMethod -Name Invoke -Value { [Console]::WriteLine($this.Current.Name) }
            return $b
        }
        $buttons = @('普通音质 128K','无损音质 FLAC','高清音质 320K') | ForEach-Object { New-TestButton $_ }
        $result = @{options=@($buttons | ForEach-Object {$_.Current.Name})}
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
        """
        submit = desktop._SUBMIT.replace("[Windows.Automation.InvokePattern]::Pattern", "$null")
        for expected in ("verified", "other"):
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                 fixture + "\n$expected='" + expected + "'\n" + submit],
                capture_output=True, timeout=12, creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if expected == "verified":
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.decode().strip(), "高清音质 320K")
            else:
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, b"")
