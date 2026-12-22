"""临时目录内生成独立音频。测试不访问个人曲库、不播放、不联网。"""
from array import array
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
import wave

import av

from services.music_features import extract, listen


def tone(hz, volume=12000, duration=1, rate=16000):
    return array("h", (round(volume * math.sin(2 * math.pi * hz * i / rate))
                       for i in range(round(duration * rate)))).tobytes()


class MusicFeatureTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "合成.wav"

    def wav(self, data, rate=16000):
        with wave.open(str(self.path), "wb") as out:
            out.setparams((1, 2, rate, 0, "NONE", ""))
            out.writeframes(data)
        return self.path

    def test_high_tone_is_brighter_and_rate_is_normalized(self):
        dark, middle, bright = [extract(self.wav(tone(f) * 5)) for f in (200, 550, 2300)]
        self.assertLess(dark["brightness"] + 15, middle["brightness"])
        self.assertLess(middle["brightness"] + 25, bright["brightness"])
        at_44100 = extract(self.wav(tone(550, rate=44100) * 5, rate=44100))
        self.assertAlmostEqual(middle["brightness"], at_44100["brightness"], delta=2)
        for result in (dark, middle, bright, at_44100):
            self.assertEqual(set(result), {"brightness", "pulse", "dynamics"})
            self.assertTrue(all(type(v) is int and 0 <= v <= 100 for v in result.values()))
            self.assertLessEqual(result["pulse"], 2)
            self.assertLessEqual(result["dynamics"], 2)

    def test_beats_and_loud_soft_sections_have_different_signatures(self):
        beat = tone(450, duration=.08) + tone(450, 1800, .42)
        beats = extract(self.wav(beat * 16))
        contrast = extract(self.wav((tone(450) * 2 + tone(450, 1500) * 2) * 2))
        moderate = extract(self.wav((tone(450) * 2 + tone(450, 6000) * 2) * 2))
        self.assertGreater(beats["pulse"], contrast["pulse"] + 30)
        self.assertGreater(contrast["dynamics"], moderate["dynamics"] + 30)
        self.assertLess(contrast["pulse"], 15)

    def test_opening_and_response_come_from_disjoint_frames(self):
        path = self.wav(tone(200) * 6 + tone(2300) * 6)
        sig, first, last = listen(path, 12)
        self.assertGreater(last["brightness"] - first["brightness"], 40)
        self.assertEqual(listen(path, 5), (sig, first, None))
        self.assertIsNone(listen(self.wav(bytes(32000 * 6) + tone(200) * 6), 12))

    def test_volume_gain_and_padding_do_not_change_scores(self):
        def rhythm(volume):
            return (tone(500, volume, .1) + tone(1050, volume // 4, .4)) * 12
        original = extract(self.wav(rhythm(14000)))
        soft = extract(self.wav(rhythm(1400)))
        padded = extract(self.wav(bytes(32000) + rhythm(14000) + bytes(32000)))
        for key in original:
            self.assertAlmostEqual(original[key], soft[key], delta=2)
            self.assertAlmostEqual(original[key], padded[key], delta=2)

    def test_only_heard_prefix_can_influence_the_result_and_max_is_24_seconds(self):
        path = self.wav(tone(200) * 5 + tone(2300) * 19 + tone(440) * 10)
        prefix = extract(path, seconds=5)
        full = extract(path, seconds=24)
        self.assertEqual(extract(path, seconds=30), full)
        self.assertEqual(extract(path), full)
        self.assertLess(prefix["brightness"] + 30, full["brightness"])
        self.assertEqual(prefix, extract(self.wav(tone(200) * 5)))
        self.assertEqual(full, extract(self.wav(tone(200) * 5 + tone(2300) * 19)))
        self.assertIsNone(extract(self.wav(bytes(5 * 32000) + tone(440) * 8), seconds=5))
        self.assertIsNotNone(extract(self.path, seconds=13))

    def test_invalid_duration_silence_dc_short_or_mostly_silent_do_not_teach(self):
        path = self.wav(tone(440) * 5)
        for seconds in (0, -1, 3.99, None, "10", float("nan"), float("inf")):
            self.assertIsNone(extract(path, seconds=seconds))
        for data in (bytes(32000 * 7), tone(440) * 3, tone(440, 10) * 6,
                     b"\x22\x33" * 16000 * 6, bytes(32000 * 7) + tone(440, duration=.2)):
            self.assertIsNone(extract(self.wav(data)))

    def test_malformed_and_truncated_wav_or_playlist_are_not_learned(self):
        path = self.wav(tone(440) * 7)
        path.write_bytes(path.read_bytes()[:-32000])
        self.assertIsNone(extract(path))
        for suffix in (".mp3", ".wav", ".m4a", ".m3u8"):
            fake = self.path.with_suffix(suffix)
            fake.write_bytes(b"#EXTM3U\n#EXTINF:12,\nhttps://media.invalid/song.mp3\n")
            self.assertIsNone(extract(fake))

    def test_external_protocols_disabled_and_unsafe_paths_rejected_before_decode(self):
        path = self.wav(tone(440) * 5)
        with patch.object(av, "open", wraps=av.open) as opened:
            self.assertIsNotNone(extract(path))
            self.assertEqual(opened.call_args.kwargs["container_options"]["protocol_whitelist"], "none")
            with self.assertRaises(ValueError):
                opened.call_args.kwargs["io_open"]("https://media.invalid/audio.mp3")
            opened.reset_mock()
            for invalid in (Path("relative.mp3"), Path("//server.invalid/music/song.wav"), self.root,
                            self.root / ".." / self.root.name / path.name, self.root / "bad.mp3"):
                self.assertIsNone(extract(invalid))
            with patch.object(Path, "is_symlink", return_value=True):
                self.assertIsNone(extract(path))
            opened.assert_not_called()

    def test_mp3_audio_and_corrupt_frame(self):
        path = self.path.with_suffix(".mp3")
        with av.open(str(path), "w", format="mp3") as output:
            audio = output.add_stream("mp3", rate=16000)
            audio.codec_context.layout = "mono"
            frame = av.AudioFrame(format="s16", layout="mono", samples=16000)
            frame.sample_rate = 16000
            frame.planes[0].update(tone(400))
            for _ in range(6):
                output.mux(audio.encode(frame))
            output.mux(audio.encode())
        result = extract(path)
        self.assertIsNotNone(result)
        self.assertGreater(result["brightness"], 20)
        with patch.object(av, "open") as opened:
            source = opened.return_value.__enter__.return_value
            source.streams.audio = [object()]
            source.streams.video = []
            source.decode.return_value = iter([Mock(is_corrupt=True)])
            self.assertIsNone(extract(path))

    def test_decoder_stops_at_the_time_limit(self):
        frame = av.AudioFrame(format="s16", layout="mono", samples=16000)
        frame.sample_rate = 16000
        frame.planes[0].update(tone(440))
        path = self.wav(tone(440) * 5)
        with patch.object(av, "open") as opened:
            source = opened.return_value.__enter__.return_value
            source.streams.audio = [object()]
            source.streams.video = []
            for seconds, limit in ((5, 5), (24, 24), (200, 24)):
                rest = Mock(is_corrupt=True)
                data = iter([frame] * limit + [rest])
                source.decode.return_value = data
                self.assertIsNotNone(extract(path, seconds=seconds))
                self.assertIs(next(data), rest)
            source.streams.audio = []
            self.assertIsNone(extract(path))
