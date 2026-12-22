"""云端入口集成。用生成的样本和模拟云端检查音频、停止顺序及危险的失败路径。"""
import hashlib
import json
from pathlib import Path
import tarfile
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch
import wave

from services import cloud_cover, cover
from services.cloud_cover import audio, provider, payload, transport
from tests.test_song_audio import encode


def wav(path, channels, width, rate=44100, content=b"\x40"):
    with wave.open(str(path), "wb") as file:
        file.setparams((channels, width, rate, 0, "NONE", ""))
        file.writeframes(content * (width * channels * rate))


class CloudJobTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(cover, "HOME", self.home))
        self.enterContext(patch("services.compshare._credentials", side_effect=AssertionError("禁止联网")))
        (self.home / "cloud").mkdir()
        self.source = self.home / "原文件.wav"
        wav(self.source, 1, 2, 22050)
        self.cancel = Event()
        self.vm = Mock(card="3090", cleanup_pending=False, lease={"owned": True})
        self.choose = self.enterContext(patch.object(provider, "choose", return_value=self.vm))
        self.enterContext(patch.object(payload, "prepare", return_value=Mock(model_sha256="test")))
        self.transfer = self.enterContext(patch.object(transport, "execute"))
        self.transfer.side_effect = self.respond

    def perform(self):
        return cloud_cover.run(self.source, self.cancel, lambda *_: None)

    def respond(self, machine, bundle, home, source, dest, check, progress):
        machine.start.assert_called_once()
        machine.stop.assert_not_called()
        self.assertEqual(source.name, "song.wav")
        with wave.open(str(source)) as src:
            self.assertEqual(src.getparams()[:4], (2, 2, 44100, 44100))
        data = dict(rate=44100, seconds=1, gpu="NVIDIA 3090", diffusion_steps=15, model_step=2000,
                    model_sha256="test", source_sha256=hashlib.sha256(source.read_bytes()).hexdigest())
        with tarfile.open(dest / "result.tar", "w") as archive:
            for name, field, channels in [("dry.wav", "dry", 1), ("result.wav", "mix", 2),
                                           ("result.mp3", "mp3", 0)]:
                file = dest / name
                if channels:
                    wav(file, channels, 3)
                else:
                    file.write_bytes(encode())
                data[field] = dict(sha256=audio.digest(file), frames=44100)
                archive.add(file, arcname=name)
            meta = dest / "report.json"
            meta.write_text(json.dumps(data), encoding="utf-8")
            archive.add(meta, arcname="report.json")

    def test_anonymous_audio_and_stop_before_publishing(self):
        original = audio.save

        def after_stop(*args):
            self.vm.stop.assert_called_once()
            return original(*args)

        with patch.object(audio, "save", side_effect=after_stop):
            out = self.perform()
        self.assertTrue(Path(out["mp3"]).is_file())
        self.assertIn(self.source.stem, Path(out["audio"]).name)
        self.assertEqual(out["card"], "3090")
        self.assertTrue(self.source.exists())
        self.assertFalse(list((self.home / "temp").iterdir()))

    def test_no_cloud_for_silence_or_early_cancel(self):
        wav(self.source, 1, 2, content=b"\x00")
        with self.assertRaises(provider.Problem):
            self.perform()
        self.cancel.set()
        with self.assertRaises(InterruptedError):
            self.perform()
        self.choose.assert_not_called()
        self.vm.start.assert_not_called()

    def test_stop_on_progress_exception_transfer_error_and_cancel(self):
        for exc in [InterruptedError(), RuntimeError("private"), transport.TransferError("传输中断")]:
            self.vm.reset_mock()
            self.transfer.side_effect = exc
            with self.assertRaises((provider.Problem, InterruptedError)) as caught:
                self.perform()
            self.assertNotIn("private", str(caught.exception))
            self.vm.stop.assert_called_once()
            self.assertFalse(list((self.home / "output").iterdir()))

        def faulty(percent, status):
            if percent == 93:
                raise LookupError
        self.vm.reset_mock()
        with self.assertRaises(provider.Problem):
            cloud_cover.run(self.source, self.cancel, faulty)
        self.vm.stop.assert_called_once()

    def test_stop_failure_takes_precedence_over_cancel(self):
        self.transfer.side_effect = InterruptedError
        self.vm.stop.side_effect = provider.Problem(provider.ALERT)
        with self.assertRaisesRegex(provider.Problem, "还没确认云端关机"):
            self.perform()
        self.assertFalse(list((self.home / "output").iterdir()))

    def test_corrupt_or_unsafe_archive_cannot_publish(self):
        def bad(*args):
            self.respond(*args)
            with tarfile.open(args[4] / "result.tar", "a") as package:
                package.add(self.source, arcname="../../a.wav")
        self.transfer.side_effect = bad
        with self.assertRaises(provider.Problem):
            self.perform()
        self.vm.stop.assert_called_once()
        self.assertFalse((self.home / "a.wav").exists())
        self.assertFalse(list((self.home / "output").iterdir()))

    def test_no_duplicate_boot_for_a_second_request(self):
        with cloud_cover._exclusive(self.home):
            with self.assertRaises(provider.Problem):
                self.perform()
        self.choose.assert_not_called()
