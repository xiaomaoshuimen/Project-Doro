"""只模拟 winmm，不连接音频设备。"""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from services import song_player


class SongPlayerTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "月 光 & 风.MP3"
        self.path.touch()
        dll = self.enterContext(patch.object(song_player.ct, "WinDLL", create=True))
        self.send = dll.return_value.mciSendStringW
        self.send.return_value = 0
        self.player = song_player.Player()

    def commands(self):
        return [call.args[0] for call in self.send.call_args_list]

    def test_unicode_async_and_end(self):
        self.assertTrue(self.player.play(self.path))
        alias = self.commands()[0].split()[-1]
        self.assertEqual(self.commands(), [f'open "{self.path}" type mpegvideo alias {alias}',
                                           f"play {alias}"])
        modes = iter(["playing", "stopped"])

        def respond(command, result, size, callback):
            if command.startswith("status "):
                self.assertEqual(command, f"status {alias} mode")
                result.value = next(modes)
            return 0

        self.send.side_effect = respond
        self.assertTrue(self.player.playing())
        self.assertFalse(self.player.playing())
        self.player.stop()
        self.assertFalse(self.player.playing())
        self.assertEqual(self.commands()[4:], [f"stop {alias}", f"close {alias}"])

    def test_pause_resume_reuses_device_and_does_not_restart_track(self):
        self.assertFalse(self.player.pause())
        self.assertFalse(self.player.resume())
        self.send.assert_not_called()
        self.assertTrue(self.player.play(self.path))
        alias = self.commands()[0].split()[-1]
        modes = iter(["paused", "playing"])

        def respond(command, result, size, callback):
            if command.startswith("status "):
                result.value = next(modes)
            return 0

        self.send.side_effect = respond
        self.assertTrue(self.player.pause())
        self.assertFalse(self.player.playing())
        self.assertTrue(self.player.resume())
        self.assertTrue(self.player.playing())
        self.assertEqual(self.commands()[2:], [f"pause {alias}", f"status {alias} mode",
                                               f"resume {alias}", f"status {alias} mode"])
        self.player.stop()
        self.assertFalse(self.player.resume())

    def test_progress_uses_open_device_milliseconds_only(self):
        self.assertIsNone(self.player.played_seconds())
        self.assertIsNone(self.player.total_seconds())
        self.send.assert_not_called()
        self.assertTrue(self.player.play(self.path))
        alias = self.commands()[0].split()[-1]

        def respond(command, result, size, callback):
            result.value = {f"status {alias} length": " 182567 ", f"status {alias} position": "4532"}[command]
            return 0

        self.send.side_effect = respond
        self.assertEqual(self.player.total_seconds(), 182.567)
        self.assertEqual(self.player.played_seconds(), 4.532)
        self.send.side_effect = None
        self.player.stop()
        self.send.reset_mock()
        self.assertIsNone(self.player.played_seconds())
        self.assertIsNone(self.player.total_seconds())
        self.send.assert_not_called()

    def test_bad_progress_never_stops_playback(self):
        self.assertTrue(self.player.play(self.path))
        answers = iter(["", "-5", "00:00:07", "playing", "0", "playing"])

        def respond(command, result, size, callback):
            result.value = next(answers)
            return 0

        self.send.side_effect = [1, OSError]
        self.assertIsNone(self.player.total_seconds())
        self.assertIsNone(self.player.played_seconds())
        self.send.side_effect = respond
        for _ in range(4):
            self.assertIsNone(self.player.played_seconds())
        self.assertEqual(self.player.played_seconds(), 0)
        self.assertTrue(self.player.playing())
        self.assertFalse(any(cmd.startswith(("stop ", "close ")) for cmd in self.commands()))

    def test_failed_controls_do_not_discard_the_open_track(self):
        self.assertTrue(self.player.play(self.path))
        self.send.side_effect = [1, 0, OSError, 0, 0, 0]
        self.assertFalse(self.player.pause())
        self.assertTrue(self.player.pause())
        self.assertFalse(self.player.resume())
        self.assertTrue(self.player.resume())
        self.player.stop()
        self.assertEqual([cmd.split()[0] for cmd in self.commands()],
                         ["open", "play", "pause", "pause", "resume", "resume", "stop", "close"])

    def test_replay_only_stops_own_device(self):
        other = song_player.Player()
        self.assertTrue(other.play(self.path))
        self.assertTrue(self.player.play(self.path))
        first, second = (self.commands()[i].split()[-1] for i in (0, 2))
        self.assertNotEqual(first, second)
        self.assertTrue(self.player.play(self.path))
        self.assertEqual(self.commands()[4:6], [f"stop {second}", f"close {second}"])
        self.player.stop()
        self.assertNotIn(f"close {first}", self.commands())
        other.stop()

    def test_bad_input_and_unavailable_driver(self):
        for path in (Path("a.mp3"), Path("//host/share/a.mp3"), self.path.with_suffix(".wav"),
                     self.path.with_name("missing.mp3")):
            self.assertFalse(self.player.play(path))
        self.send.assert_not_called()
        song_player.ct.WinDLL.side_effect = OSError
        self.assertFalse(self.player.play(self.path))
        self.assertFalse(self.player.playing())

    def test_failed_open_play_and_poll(self):
        self.send.return_value = 1
        self.assertFalse(self.player.play(self.path))
        self.assertEqual(len(self.commands()), 1)
        self.send.side_effect = [0, 1, 1, 0]
        self.assertFalse(self.player.play(self.path))
        self.assertTrue(self.commands()[-1].startswith("close "))
        self.send.side_effect = [0, 0, OSError, 0, 0]
        self.assertTrue(self.player.play(self.path))
        self.assertFalse(self.player.playing())
        self.assertTrue(self.commands()[-1].startswith("close "))
