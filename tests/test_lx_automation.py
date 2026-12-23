"""洛雪的替身控件与脚本边界。测试不搜索、不切换真实窗口、不操作下载。"""
import json
import os
import subprocess
from threading import Event
import unittest
from unittest.mock import Mock, patch

from services import lx_automation as lx


def ticket():
    return lx.Ticket("春天", "小雨", album="春日", seconds=224, quality="320K",
                     token="123:456:789", platform="小秋音乐", platforms=("小秋音乐", "小芸音乐", "小蜗音乐"))


class AutomationTests(unittest.TestCase):
    def setUp(self):
        self.cancel = Event()
        self.execute = self.enterContext(patch.object(lx, "_run"))

    def test_ranking_picks_only_available_tabs_and_records_the_actual_selection(self):
        tabs = ["小秋音乐", "小芸音乐", "聚合大会", "陌生页面"]
        self.execute.side_effect = [
            {"platforms": tabs},
            {"title": "春天", "artist": "小雨", "album": "春日", "seconds": 224, "quality": "320K",
             "options": ["高清音质 320K"], "platform": "小芸音乐", "platforms": ["小芸音乐", "小秋音乐"]},
        ]
        with patch("services.music_experience.rank", side_effect=lambda sources: sources[::-1]) as rank:
            result = lx.download("春天", "", self.cancel)
        rank.assert_called_once_with(["lx:小秋音乐", "lx:小芸音乐"])
        self.assertEqual(self.execute.call_args.kwargs["platform"], "小芸音乐")
        self.assertEqual(self.execute.call_args.kwargs["observed"], "小秋音乐")
        self.assertEqual((result.platform, result.seconds, result.album), ("小芸音乐", 224, "春日"))
        self.assertEqual(result, ("春天", "小雨"))
        with self.assertRaises(lx.AutomationError):
            lx.download("春天", "小雨", self.cancel, platform="聚合大会")
        self.assertEqual(self.execute.call_count, 2)

    def test_no_retry_or_fallback_on_pending_and_unknown(self):
        t = ticket()
        for state in ("unknown", "paused", "done", "pending"):
            with self.subTest(state):
                self.execute.return_value = {"status": state, "row": "1,42,-3"}
                self.assertEqual(lx.task_status(t, self.cancel), state)
                self.assertFalse(lx.retry(t, self.cancel))
                with self.assertRaises(lx.AutomationError):
                    lx.download(*t, self.cancel, platform="小芸音乐", previous=t)
        self.assertEqual(self.execute.call_count, 4)

    def test_task_replaced_or_window_lost(self):
        t = ticket()
        self.execute.side_effect = [{"status": "pending", "row": "1,42,-3"},
                                    {"status": "failed", "row": "1,88,9"}, lx.AutomationError("closed")]
        self.assertEqual(lx.task_status(t, self.cancel), "pending")
        self.assertEqual(lx.task_status(t, self.cancel), "unknown")
        self.assertEqual(lx.task_status(t, self.cancel), "unknown")
        self.assertFalse(lx.retry(t, self.cancel))

    def test_retry_once_then_revalidate_before_switching(self):
        t = ticket()
        failed = {"status": "failed", "row": "1,42,-3"}
        self.execute.side_effect = [failed, {"retried": True}, failed,
                                    lx.AutomationError("missing", platform="小芸音乐", platforms=t.platforms),
                                    {"title": "春天", "artist": "小雨", "album": "春日", "seconds": 224,
                                     "token": t.token, "quality": "320K", "options": ["高清音质 320K"],
                                     "platform": "小蜗音乐", "platforms": list(t.platforms)}]
        self.assertEqual(lx.task_status(t, self.cancel), "failed")
        self.assertTrue(lx.retry(t, self.cancel))
        self.assertIn(lx._RETRY, self.execute.call_args.args[0])
        self.assertNotIn(lx._SUBMIT, self.execute.call_args.args[0])
        self.assertFalse(lx.retry(t, self.cancel))
        with self.assertRaises(lx.AutomationError):
            lx.download(*t, self.cancel, platform="小芸音乐", previous=t)
        self.assertEqual(lx.task_status(t, self.cancel), "failed")
        self.assertFalse(lx.retry(t, self.cancel))
        with self.assertRaises(lx.AutomationError) as failure:
            lx.download(*t, self.cancel, platform="小芸音乐", previous=t)
        self.assertEqual(failure.exception.code, "missing")
        loaded = lx.download(*t, self.cancel, platform="小蜗音乐", previous=t)
        self.assertEqual(loaded.platform, "小蜗音乐")
        self.assertIn(lx._VERIFY + lx._SEARCH, self.execute.call_args.args[0])
        with self.assertRaises(lx.AutomationError):
            lx.download(*t, self.cancel, platform="小芸音乐", previous=t)
        self.assertEqual(self.execute.call_count, 5)

    def test_no_second_task_for_wrong_artist_or_ambiguous_previous_version(self):
        t = ticket()
        self.execute.return_value = {"status": "blocked", "row": "1,-2,3"}
        self.assertEqual(lx.task_status(t, self.cancel), "blocked")
        self.assertFalse(lx.retry(t, self.cancel))
        with self.assertRaises(lx.AutomationError):
            lx.download("春天", "别人", self.cancel, platform="小芸音乐", previous=t)
        t.seconds = 0
        with self.assertRaises(lx.AutomationError):
            lx.download(*t, self.cancel, platform="小芸音乐", previous=t)
        self.execute.assert_called_once()


@unittest.skipUnless(os.name == "nt", "Windows PowerShell")
class ScriptTests(unittest.TestCase):
    def invoke(self, source):
        cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
               "$ErrorActionPreference='Stop'\n" + source]
        self.assertLess(len(subprocess.list2cmdline(cmd)), 32000)
        return subprocess.run(cmd, check=True, creationflags=subprocess.CREATE_NO_WINDOW,
                              capture_output=True, timeout=12).stdout.decode().splitlines()

    def test_complete_scripts_parse_with_no_side_effects(self):
        for script in (lx._LIST, lx._PROBE + lx._SUBMIT, lx._COMMON + lx._WINDOW + lx._TASK + lx._RETRY,
                       lx._COMMON + lx._WINDOW + lx._TASK + lx._VERIFY + lx._SEARCH + lx._SUBMIT):
            self.assertEqual(self.invoke("if ($false) {\n" + script + lx._REPORT + "\n}"), [])

    def test_error_preserves_verified_platform_and_filters_unrelated_labels(self):
        proc = Mock(returncode=1)
        error = {"code": "missing", "platform": "小秋音乐", "platforms": ["小秋音乐", "外部输入", "小芸音乐"]}
        proc.communicate.return_value = (json.dumps(error).encode(), None)
        with patch.object(subprocess, "Popen", return_value=proc), self.assertRaises(lx.AutomationError) as raised:
            lx.download("春天", "小雨", Event(), platform="小秋音乐")
        self.assertEqual((raised.exception.code, raised.exception.platform), ("missing", "小秋音乐"))
        self.assertEqual(raised.exception.platforms, ("小秋音乐", "小芸音乐"))

    def test_lx_terminal_labels_and_progress(self):
        script = lx._TASK.split("function Get-DownloadTab")[0] + """
        Read-Status @('0%','获取音乐链接失败','320K')
        Read-Status @('暂停','获取音乐链接失败')
        Read-Status @('下载中','获取音乐链接失败')
        Read-Status @('下载完成','320K')
        Read-Status @('需要会员')
        Read-Status @('音频损坏')
        Read-Status @('无法判断')
        """
        self.assertEqual(self.invoke(script), ["failed", "paused", "pending", "done", "blocked", "corrupt", "unknown"])

    def test_reject_wrong_album_and_duration_for_other_source(self):
        part = lx._SEARCH.split("    $choices = @(Get-Rows)")[1].split("$signature =")[0]
        key = lx._COMMON.split("function Key")[1].split("function Find-By")[0]
        script = "function Key" + key + """
        $env:DORO_LX_OWNER='123:456:789'
        $env:DORO_LX_SECONDS='224'
        $env:DORO_LX_ALBUM='春天'
        $choices=@(
            @{Album='春天';Seconds=223},@{Album='春天';Seconds=202},
            @{Album='秋天';Seconds=224},@{Album='';Seconds=224}
        )
        """ + part + "\n$choices.Count\n$choices[0].Seconds"
        self.assertEqual(self.invoke(script), ["1", "223"])

    def test_only_one_row_with_matching_quality_and_status_is_accepted(self):
        fixture = r"""
        function Find-By { $names }
        function Is-Selected { return $true }
        function Fail($reason) { throw $reason }
        function Key([string]$s) { return $s.Trim() }
        function New-Cell($kind, $name) {
            return @{Current=@{ControlType=$kind; Name=$name; IsEnabled=$true; IsOffscreen=$false}}
        }
        $title='春天'
        $artist='小雨'
        $priorQuery='春天'
        $value=@{Current=@{Value=$priorQuery}}
        $type=[Windows.Automation.ControlType]
        $env:DORO_LX_QUALITY='320K'
        $nameCell=New-Cell $type::Text '春天 - 小雨'
        $names=@($nameCell)
        $button=New-Cell $type::Button '开始任务'
        $labels=@($nameCell, (New-Cell $type::Text '获取音乐链接失败'), (New-Cell $type::Text '320K'), $button)
        $item=[pscustomobject]@{ Current=@{ClassName='list-item'} }
        $item|Add-Member ScriptMethod FindAll { return $labels }
        $item|Add-Member ScriptMethod GetRuntimeId { return @(9,8,7) }
        $walker=[pscustomobject]@{}
        $walker|Add-Member ScriptMethod GetParent {
            if ($args[0] -eq $item) {return @{Current=@{ClassName='scroll'}}}
            return $item
        }
        (Get-Task).status
        $env:DORO_LX_QUALITY='128K'
        try { (Get-Task).status } catch { 'wrong-quality' }
        $env:DORO_LX_QUALITY='320K'
        $names=@($nameCell,$nameCell)
        try { (Get-Task).status } catch { 'duplicated' }
        $names=@(New-Cell $type::Text '春天 - 小风')
        try { (Get-Task).status } catch { 'wrong-artist' }
        """
        script = "Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes\n"
        script += "$ae=[Windows.Automation.AutomationElement]\n$tree=[Windows.Automation.TreeScope]\n"
        script += lx._TASK.split("$priorQuery =")[0] + fixture
        self.assertEqual(self.invoke(script), ["failed", "wrong-quality", "duplicated", "wrong-artist"])
