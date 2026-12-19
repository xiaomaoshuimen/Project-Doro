"""只使用虚构窗口和模拟系统调用，不读取测试机的前台。"""
import unittest
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from unittest.mock import Mock, patch

from memory import topics
from services import foreground
from services.foreground import Sample, classify


class ClassifyTests(unittest.TestCase):
    def test_programs_are_exact_matches_and_only_categories_leave_the_function(self):
        result = classify(r"C:\Example\CoDe.EXE", "mock.py - Example", 31, True)
        self.assertEqual(result, Sample("开发", "工作", "编程", 31, True, 0.85))
        with self.assertRaises(FrozenInstanceError):
            result.topic = "Example"
        self.assertEqual(classify("unknown-code.exe", "Python教程"), Sample())
        self.assertEqual(classify("pythonw.exe", "Doro"), Sample())
        self.assertEqual(classify("Doro.exe", "游戏"), Sample("Doro"))
        self.assertEqual(classify("msedge.exe", "新标签页"), Sample("浏览器"))
        self.assertEqual(classify("EXCEL.EXE", "工作簿").activity, "工作")

    def test_subject_and_course_outweigh_video_site(self):
        for executable in ("chrome.exe", "bilibili.exe", "vlc.exe"):
            with self.subTest(executable=executable):
                lesson = classify(executable, "Python 入门课程 - 哔哩哔哩", fullscreen=True)
                game = classify(executable, "游戏实况 - 哔哩哔哩")
                video = classify(executable, "示例视频 - 哔哩哔哩")
                self.assertEqual((lesson.activity, lesson.topic), ("学习", "编程"))
                self.assertEqual((game.activity, game.topic), ("娱乐", "游戏"))
                self.assertEqual(video.activity, "娱乐")
                self.assertGreater(lesson.confidence, video.confidence)
                self.assertGreater(game.confidence, video.confidence)
        self.assertEqual(classify("wps.exe", "毕业论文.docx").topic, "论文")
        self.assertEqual(classify("firefox.exe", "游戏开发教程").topic, "编程")
        self.assertEqual(classify("firefox.exe", "游戏教学 - 哔哩哔哩").activity, "娱乐")
        self.assertEqual(classify("cs2.exe").topic, "游戏")

    def test_subject_without_explicit_lesson_on_video_site(self):
        for title in ("Python 编程 - 哔哩哔哩", "Python代码 - YouTube"):
            result = classify("msedge.exe", title)
            self.assertEqual((result.activity, result.topic), ("学习", "编程"))
            self.assertLess(result.confidence, classify("msedge.exe", "Python 教程").confidence)
        self.assertEqual(classify("vlc.exe", "数学.mp4").activity, "学习")

    def test_music_player_does_not_need_a_title_hint(self):
        for program in ("CloudMusic.exe", "QQMusic.exe", "Spotify.exe"):
            self.assertEqual(classify(program, "示例甲"), Sample("影音", "娱乐", "音乐", 0, False, 0.85))
            self.assertEqual(classify(program).topic, "音乐")
            self.assertEqual(classify(program, "账号登录"), Sample())

    def test_sensitive_and_overlong_titles_are_ignored(self):
        for marker in ("无痕", "隐身", "InPrivate", "Incognito", "Private Browsing", "密码",
                       "登录", "验证码", "邮箱", "a@example.org", "聊天", "银行", "病历",
                       "不要记录", "x" * 1024):
            with self.subTest(marker=marker[:20]):
                self.assertEqual(classify("chrome.exe", "数学教程 - " + marker, 5, True),
                                 Sample(idle_seconds=5, fullscreen=True))
        self.assertEqual(classify("code.exe", ".env - Example"), Sample())

    def test_no_arbitrary_topic_or_title_in_result(self):
        for title in ("音乐 - 示例甲", "电影 - 示例乙", "示例丙", "物理网课 - 示例丁"):
            result = classify("firefox.exe", title)
            self.assertTrue(not result.topic or topics.valid_name(result.topic))
            self.assertNotIn("示例", repr(result))
            self.assertNotIn("firefox", repr(result))
            self.assertTrue(0 <= result.confidence <= 1)


class SampleTests(unittest.TestCase):
    def setUp(self):
        self.user = user = Mock()
        self.kernel = kernel = Mock()
        self.enterContext(patch.object(foreground, "sys", SimpleNamespace(platform="win32")))
        self.enterContext(patch.object(foreground, "os", SimpleNamespace(getpid=lambda: 99)))
        self.api = self.enterContext(patch.object(foreground, "_api", return_value=(user, kernel)))
        self.pid = 42
        self.path = r"C:\Example\msedge.exe"
        self.title = "数学教程 - 哔哩哔哩"
        self.bottom = 1080

        def owner(window, pid):
            pid._obj.value = self.pid
            return 1

        def last_input(info):
            info._obj.dwTime = 2**32 - 3500
            return True

        def rect(window, output):
            output._obj.left = -1920
            output._obj.bottom = self.bottom
            return True

        def monitor(handle, output):
            output._obj.rcMonitor.left = -1920
            output._obj.rcMonitor.bottom = 1080
            return True

        def query(handle, flags, output, size):
            output.value = self.path
            return True

        def caption(window, output, size):
            output.value = self.title
            return len(self.title)

        user.GetForegroundWindow.return_value = 2**33
        user.IsWindowVisible.return_value = True
        user.IsIconic.return_value = False
        user.GetWindowThreadProcessId.side_effect = owner
        user.GetLastInputInfo.side_effect = last_input
        user.GetWindowRect.side_effect = rect
        user.GetMonitorInfoW.side_effect = monitor
        user.GetWindowTextW.side_effect = caption
        kernel.GetTickCount.return_value = 500
        kernel.OpenProcess.return_value = 2**34
        kernel.QueryFullProcessImageNameW.side_effect = query

    def test_wraparound_and_second_monitor(self):
        self.assertEqual(foreground.sample(), Sample("浏览器", "学习", "数学", 4, True, 0.9))
        self.kernel.OpenProcess.assert_called_once_with(0x1000, False, 42)
        self.kernel.CloseHandle.assert_called_once_with(2**34)
        self.bottom = 1040
        self.assertFalse(foreground.sample().fullscreen)

    def test_no_title_for_unknown_or_own_window(self):
        self.pid = 99
        self.assertEqual(foreground.sample(), Sample("Doro", idle_seconds=4, fullscreen=True))
        self.kernel.OpenProcess.assert_not_called()
        self.pid = 42
        self.path = "unlisted.exe"
        self.assertEqual(foreground.sample(), Sample(idle_seconds=4, fullscreen=True))
        self.user.GetWindowTextW.assert_not_called()

    def test_five_minutes_idle_skips_path_title_and_window_size(self):
        self.kernel.GetTickCount.return_value = 300_000 - 3500
        self.assertEqual(foreground.sample(), Sample(idle_seconds=300))
        self.assertEqual(classify("code.exe", "示例甲", 301, True), Sample(idle_seconds=301))
        self.kernel.OpenProcess.assert_not_called()
        self.kernel.QueryFullProcessImageNameW.assert_not_called()
        self.user.GetWindowTextW.assert_not_called()
        self.user.GetWindowRect.assert_not_called()
        self.kernel.GetTickCount.return_value -= 1
        self.assertEqual(foreground.sample(), Sample("浏览器", "学习", "数学", 299, True, 0.9))

    def test_missing_or_hidden_window_is_skipped(self):
        self.user.IsWindowVisible.return_value = False
        self.assertIsNone(foreground.sample())
        self.user.IsWindowVisible.return_value = True
        self.user.IsIconic.return_value = True
        self.assertIsNone(foreground.sample())
        self.user.GetForegroundWindow.return_value = 0
        self.assertIsNone(foreground.sample())
        self.kernel.OpenProcess.assert_not_called()

    def test_focus_changes_and_truncated_titles_are_discarded(self):
        self.user.GetForegroundWindow.side_effect = [1, 2]
        self.assertIsNone(foreground.sample())
        self.user.GetWindowTextW.assert_not_called()
        self.user.GetForegroundWindow.side_effect = [1, 1, 2]
        self.assertIsNone(foreground.sample())
        self.user.GetForegroundWindow.side_effect = None
        self.title = "x" * 1024
        self.assertIsNone(foreground.sample())

    def test_access_denied_and_unavailable_apis(self):
        self.kernel.QueryFullProcessImageNameW.side_effect = OSError("denied")
        self.assertIsNone(foreground.sample())
        self.kernel.CloseHandle.assert_called_once_with(2**34)
        self.user.GetWindowTextW.assert_not_called()
        self.user.GetLastInputInfo.side_effect = None
        self.user.GetLastInputInfo.return_value = False
        self.assertIsNone(foreground.sample())
        self.kernel.OpenProcess.assert_called_once()
        self.api.reset_mock()
        foreground.sys.platform = "linux"
        self.assertIsNone(foreground.sample())
        self.api.assert_not_called()
