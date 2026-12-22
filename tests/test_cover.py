"""桌面翻唱的点歌、任务边界、离线处理和导出。不会读取真实歌曲或调用显卡。"""
import hashlib
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from services import cover
from tools.cover_engine import sing

try:
    import numpy as np
    import soundfile as sf
    from tools.cover_engine import mix
except ModuleNotFoundError as exc:
    if exc.name not in {"numpy", "soundfile", "scipy", "imageio_ffmpeg"}:
        raise
    mix = None


class LocalRequestTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(cover, "HOME", self.home))

    def test_request(self):
        for text in ("Doro，唱一首《夏天的风》！", "唱《夏天的风》", "我想听你唱夏天的风",
                     "Doro，今天想听你唱《夏天的风》。", "点歌 夏天的风", "翻唱 夏天的风"):
            self.assertEqual(cover.song_request(text), "夏天的风", text)
        for text in ("你唱歌好听吗", "Doro，唱歌好听吗", "我昨天唱了一首歌", "我喜欢听歌",
                     "你觉得《夏天的风》好听吗", "唱《夏天的风》是谁的主意", "不许唱歌"):
            self.assertIsNone(cover.song_request(text), text)
        self.assertEqual(cover.song_request("本地翻唱"), "")
        self.assertEqual(cover.song_request("点歌《夏天的风》"), "夏天的风")
        self.assertEqual(cover.song_request("Doro，唱 ccMixter #60494"), "ccMixter #60494")
        self.assertIsNone(cover.song_request("点歌《夏天的风》怎么样"))

    def test_dedicated_library(self):
        songs = self.home / "songs"
        songs.mkdir()
        track = songs / "夏天的风.mp3"
        track.touch()
        self.assertEqual(cover.find_song("夏天的风"), track)
        self.assertIsNone(cover.find_song("../歌曲"))
        self.assertIsNone(cover.find_song("夏天"))
        (songs / "夏天的风.m4a").touch()
        self.assertIsNone(cover.find_song("夏天的风"))

    def test_command_isolated(self):
        self.assertTrue(cover.environment_error())
        with patch.object(cover, "environment_error", return_value=""):
            file = self.home / "A & B.mp3"
            file.touch()
            command = cover.cover_command(file)
            self.assertEqual(command[-1], str(file))
            self.assertIn("-I", command)
            for invalid in ("https://example.org/m.mp3", "//host/music/file.mp3", "unknown.wav"):
                with self.assertRaises(ValueError):
                    cover.cover_command(invalid)

    def test_unknown_output_ignored(self):
        for line in ("not json", "DORO_COVER [", "DORO_COVER null",
                     'DORO_COVER {"kind":"progress","message":"ok","percent":true}',
                     'DORO_COVER {"kind":"done","message":"ok","percent":100}'):
            self.assertEqual(cover.parse_event(line), {})

    def test_exclusive_lock_releases(self):
        with sing.one_job(self.home):
            with self.assertRaises(sing.CoverError):
                with sing.one_job(self.home):
                    self.fail("不能重复启动")
        with sing.one_job(self.home):
            pass

    def test_profile_pins_model_and_config(self):
        run = self.home / "training" / "trial"
        run.mkdir(parents=True)
        (run / "local.yml").write_bytes(b"ok")
        (run / "dataset.json").write_text('{"reference_sha256":"a"}')
        (run / "checkpoints.json").write_text('[{"step":2000,"sha256":"b"}]')
        profile = dict(run="training/trial", reference_sha256="a", checkpoint_sha256="b",
                       config_sha256=hashlib.sha256(b"ok").hexdigest())
        path = self.home / "cover-profile.json"
        path.write_text(json.dumps(profile))
        self.assertEqual(sing.read_profile(self.home), (run, "b"))
        for overrides in ({"run": "../other"}, {"checkpoint_sha256":"c"},
                          {"reference_sha256":"other"}, {"config_sha256":"y"}):
            path.write_text(json.dumps(profile | overrides))
            with self.assertRaises(sing.CoverError):
                sing.read_profile(self.home)


@unittest.skipIf(mix is None, "使用独立语音环境运行混音测试。")
class ExportTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(cover, "HOME", self.home))
        (self.home / "temp").mkdir()
        t = np.arange(mix.RATE + 77) / mix.RATE
        self.voice = (.14 * np.sin(2*np.pi*293*t)).astype("f")
        self.second = (.14 * np.sin(2*np.pi*440*t)).astype("f")
        self.band = np.zeros((len(t), 2), np.float32)

    def export(self):
        return mix.export(self.home, "测试", self.band, self.voice, None, None,
                          {}, lambda *_: None, time.monotonic())

    def test_no_skew_or_duplicate(self):
        a = self.export()
        b = self.export()
        self.assertNotEqual(a["folder"], b["folder"])
        line = cover.EVENT_MARK + json.dumps(dict(kind="done", percent=100, message="ok", **a))
        self.assertEqual(cover.parse_event(line)["audio"], a["audio"])
        for key, channels in (("audio", 2), ("dry", 1)):
            info = sf.info(a[key])
            self.assertEqual((info.frames, info.channels), (len(self.voice), channels))
        self.assertEqual(cover.parse_event(line.replace("Doro-", "missing-")), {})

    def test_layer_only_in_active_section(self):
        amount = np.zeros_like(self.voice)
        amount[15000:25000] = .4
        dry, _ = mix.combine(self.band, self.voice, self.second, amount)
        np.testing.assert_array_equal(dry[amount == 0], self.voice[amount == 0])
        self.assertGreater(mix.rms(dry-self.voice), .01)
        for extra in (self.second[:-1], np.zeros_like(self.voice), self.second * np.nan):
            with self.assertRaises(ValueError):
                mix.combine(self.band, self.voice, extra, amount)

    def test_no_finished_directory_on_export_error(self):
        with patch.object(mix, "_mp3", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.export()
        self.assertFalse(any((self.home / "output").iterdir()))
        self.assertFalse(any((self.home / "temp").iterdir()))

    def test_silence_rejected(self):
        with self.assertRaises(ValueError):
            mix.combine(self.band, np.zeros_like(self.voice), None, None)
