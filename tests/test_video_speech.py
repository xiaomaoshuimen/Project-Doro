"""只用合成的 PCM 和进程替身，不依赖本机的模型或密钥。"""
import io
import subprocess
import unittest
import wave
from unittest.mock import Mock, patch

from services import video_speech as speech


class SpeechTests(unittest.TestCase):
    def setUp(self):
        self.pcm = b"\x01\x02" * 16000
        self.ready = self.enterContext(patch.object(speech, "available", return_value=True))
        self.launch = self.enterContext(patch.object(speech.subprocess, "Popen"))
        self.process = self.launch.return_value.__enter__.return_value
        self.process.returncode = 0

    def test_invalid_silence_cancelled_and_missing_runtime(self):
        for data in (b"", b"1", bytes(32000), self.pcm * 121):
            self.assertEqual(speech.transcribe(data), "")
        self.assertEqual(speech.transcribe(self.pcm, lambda: True), "")
        self.ready.return_value = False
        self.assertEqual(speech.transcribe(self.pcm), "")
        self.launch.assert_not_called()

    def test_pipe_wav_once_and_continue_reading_after_poll_timeout(self):
        self.process.communicate.side_effect = [
            subprocess.TimeoutExpired("test", 0.2), ("  看见了\r\n一只猫\n".encode(), None)]
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "synthetic-key"}):
            self.assertEqual(speech.transcribe(self.pcm), "看见了 一只猫")
        first, second = self.process.communicate.call_args_list
        with wave.open(io.BytesIO(first.args[0])) as wav:
            self.assertEqual(wav.getparams()[:4], (1, 2, 16000, 16000))
            self.assertEqual(wav.readframes(16000), self.pcm)
        self.assertIsNone(second.args[0])
        self.assertNotIn("DEEPSEEK_API_KEY", self.launch.call_args.kwargs["env"])
        self.process.kill.assert_not_called()

    def test_cancel_in_progress_kills_and_reaps_only_child(self):
        self.process.communicate.side_effect = [
            subprocess.TimeoutExpired("test", 0.2), (b"discard", None)]
        self.assertEqual(speech.transcribe(self.pcm, Mock(side_effect=[False, False, True])), "")
        self.process.kill.assert_called_once()
        self.process.communicate.assert_called_with()

    def test_expired_deadline(self):
        with patch.object(speech, "TIMEOUT", 0):
            self.assertEqual(speech.transcribe(self.pcm), "")
        self.process.kill.assert_called_once()
        self.process.communicate.assert_called_with()

    def test_failure_never_uses_partial_transcript(self):
        self.process.returncode = 2
        self.process.communicate.return_value = (b"discard", None)
        self.assertEqual(speech.transcribe(self.pcm), "")
        self.launch.side_effect = OSError
        self.assertEqual(speech.transcribe(self.pcm), "")
