"""走实际的交接流程，但只操作临时音轨与模拟任务。"""
import unittest
from unittest.mock import patch

from services import lx_automation as desktop, lx_files, lx_music, music_experience as db, open_song
from tests import test_lx_files as fixtures


SOURCES = ("小秋音乐", "小芸音乐", "聚合大会")


def ticket(index=0, **values):
    return desktop.Ticket("春天", "小雨", platform=SOURCES[index], platforms=SOURCES,
                          **({"album": "四季", "quality": "320K", "seconds": 180} | values))


class Failover(unittest.TestCase):
    configure = fixtures.LXFilesTests.configure
    wav = fixtures.LXFilesTests.wav

    def setUp(self):
        fixtures.LXFilesTests.setUp(self)
        self.enterContext(patch.dict(lx_music._unresolved, clear=True))
        self.configure()
        self.download = self.enterContext(patch.object(desktop, "download", return_value=ticket()))
        self.state = self.enterContext(patch.object(desktop, "task_status"))
        self.retry = self.enterContext(patch.object(desktop, "retry", return_value=True))
        self.read = self.enterContext(patch.object(lx_files, "wait_import"))
        self.fallback = self.enterContext(patch.object(open_song, "find", return_value=None))

    def order(self):
        return lx_music.import_song(("春天", "小雨"), self.cancel)

    def test_retry_then_switch_and_prefer_working_source(self):
        first, second = ticket(), ticket(1)
        self.download.side_effect = [first, second]
        self.read.side_effect = [lx_files.WaitTimeout, lx_files.WaitTimeout, object()]
        self.state.side_effect = ["failed", "failed"]
        with patch.object(lx_music, "_remember", side_effect=lambda m, name: m) as remember:
            self.order()
        self.retry.assert_called_once_with(first, self.cancel)
        self.assertEqual(self.download.call_count, 2)
        self.assertIs(self.download.call_args.kwargs["previous"], first)
        self.assertEqual(self.download.call_args.kwargs["platform"], SOURCES[1])
        self.assertEqual(remember.call_args.args[1], "lx:" + SOURCES[1])
        self.assertEqual(db.rank(["lx:" + p for p in SOURCES])[0], "lx:" + SOURCES[1])
        self.fallback.assert_not_called()

    def test_missing_and_exhausted_with_version(self):
        self.download.side_effect = [ticket(), desktop.AutomationError(
            "missing", platform=SOURCES[1], platforms=SOURCES)]
        self.read.side_effect = lx_files.WaitTimeout
        self.state.return_value = "blocked"
        self.fallback.return_value = object()
        self.assertIs(self.order(), self.fallback.return_value)
        self.fallback.assert_called_once_with("春天", "小雨", self.cancel, seconds=180, album="四季", quality="320K")
        self.retry.assert_not_called()
        self.assertEqual(self.download.call_count, 2)

    def test_empty_platforms_do_not_penalize_healthy_services(self):
        self.download.side_effect = [desktop.AutomationError("missing", platform=p, platforms=SOURCES)
                                     for p in SOURCES[:2]]
        with patch.object(db, "record") as record, self.assertRaisesRegex(ValueError, "原曲"):
            self.order()
        record.assert_not_called()
        self.assertEqual(self.download.call_count, 2)
        self.fallback.assert_called_once()

    def test_no_switch_for_pause_unknown_or_user_interference(self):
        self.read.side_effect = lx_files.WaitTimeout
        self.state.side_effect = ["pending", "unknown", "paused"]
        with self.assertRaisesRegex(ValueError, "暂停"):
            self.order()
        self.download.assert_called_once()
        self.retry.assert_not_called()
        self.fallback.assert_not_called()
        self.state.side_effect = ["paused"]
        with self.assertRaisesRegex(ValueError, "同名任务"):
            self.order()
        self.download.assert_called_once()
        self.retry.return_value = False
        self.state.side_effect = ["failed", "failed"]
        with self.assertRaisesRegex(ValueError, "不确定"):
            self.order()
        self.assertEqual(self.download.call_count, 2)
        self.fallback.assert_not_called()

    def test_done_without_valid_file_never_overwrites(self):
        self.read.side_effect = lx_files.WaitTimeout
        self.state.return_value = "done"
        with self.assertRaisesRegex(ValueError, "核对"):
            self.order()
        self.download.assert_called_once()
        self.retry.assert_not_called()
        self.fallback.assert_not_called()

    def test_cancel_during_status(self):
        self.read.side_effect = lx_files.WaitTimeout
        def stop(*args):
            self.cancel.set()
            return "failed"
        self.state.side_effect = stop
        with self.assertRaises(InterruptedError):
            self.order()
        self.retry.assert_not_called()
        self.fallback.assert_not_called()

    def test_ambiguous_recording_stops(self):
        self.download.return_value = ticket(album="")
        self.read.side_effect = lx_files.WaitTimeout
        self.state.return_value = "corrupt"
        with self.assertRaisesRegex(ValueError, "录音"):
            self.order()
        self.download.assert_called_once()
        self.fallback.assert_not_called()

    def test_half_written_file_blocks_new_submission(self):
        self.wav("春天 - 小雨.mp3.part")
        with self.assertRaisesRegex(ValueError, "同名文件"):
            self.order()
        self.download.assert_not_called()

    def test_late_file_blocks_retry(self):
        self.read.side_effect = lx_files.WaitTimeout
        def arrive(*args):
            self.wav()
            return "failed"
        self.state.side_effect = arrive
        with self.assertRaisesRegex(ValueError, "同名文件"):
            self.order()
        self.download.assert_called_once()
        self.retry.assert_not_called()
        self.fallback.assert_not_called()

    def test_only_stamped_track_reused_when_lx_file_moved(self):
        path = self.wav()
        result = self.order()
        path.rename(self.folder / "改名.wav")
        info = db.get_track_info(result.track.path, result.stamp)
        self.assertGreater(info["bitrate"], 0)
        self.assertEqual(self.order().track.path, result.track.path)
        self.download.assert_not_called()

    def test_wrong_duration_or_codec_cannot_enter_library(self):
        self.wav()
        for t in (ticket(), ticket(quality="FLAC", seconds=0)):
            self.assertIsNone(lx_files._find(self.library, "春天", "小雨", self.cancel, {}, None, t))
        self.assertIsNotNone(lx_files._find(self.library, "春天", "小雨", self.cancel, {}, None))
