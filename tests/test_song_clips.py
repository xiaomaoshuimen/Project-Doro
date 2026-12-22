"""在临时目录用合成的音频、视频与时间轴校验截取，不联网、不播放。"""
from array import array
import math
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock
import wave

import av

from services.song_clips import Clip, chorus_start, duration, extract, parse_lrc


def tone(hz, volume=15000, rate=8000):
    return array("h", (int(volume * math.sin(2 * math.pi * hz * i / rate))
                       for i in range(rate // 2))).tobytes()


class SongClipTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.song = root / "试音.wav"
        self.lyrics = self.song.with_suffix(".lrc")
        self.target = root / "剪辑.wav"
        self.cancel = Event()

    def song_file(self, *sections):
        with wave.open(str(self.song), "wb") as stream:
            stream.setparams((1, 2, 8000, 0, "NONE", ""))
            for section in sections:
                stream.writeframesraw(section)

    def cut(self, kind="range", **params):
        return extract(self.song, self.target, Clip(kind, **params), self.cancel)

    def test_sample_accurate_range_and_stereo_wav(self):
        self.song_file(tone(200)*2, tone(400)*3)
        start, length, method = self.cut(start=1.09, seconds=1.25)
        self.assertEqual((start, length, method), (1.09, 1.25, "指定时间"))
        with wave.open(str(self.target)) as wav:
            self.assertEqual((wav.getnchannels(), wav.getsampwidth(), wav.getframerate()), (2, 2, 44100))
            self.assertEqual(wav.getnframes(), 55125)
            pcm = memoryview(wav.readframes(44100)).cast("h")[::2]
            self.assertAlmostEqual(sum(a < 0 <= b for a, b in zip(pcm, pcm[1:])), 400, delta=1)

    def test_video_audio_track_and_truncated_end(self):
        self.song = self.song.with_suffix(".mp4")
        with av.open(str(self.song), "w", format="mp4") as mp4:
            video = mp4.add_stream("mpeg4", rate=1)
            video.codec_context.width = video.codec_context.height = 16
            audio = mp4.add_stream("aac", rate=44100)
            audio.codec_context.layout = "mono"
            for _ in range(2):
                image = av.VideoFrame(16, 16, "yuv420p")
                for plane in image.planes:
                    plane.update(bytes(plane.buffer_size))
                mp4.mux(video.encode(image))
                frame = av.AudioFrame(format="s16", layout="mono", samples=44100)
                frame.sample_rate = 44100
                frame.planes[0].update(tone(250, rate=44100)*2)
                mp4.mux(audio.encode(frame))
            mp4.mux(video.encode())
            mp4.mux(audio.encode())
        start, duration, _ = self.cut(start=.5, seconds=2)
        self.assertEqual(start, .5)
        self.assertAlmostEqual(duration, 1.5, delta=.03)

    def test_marks_offset_and_cross_line_lyric(self):
        self.song_file(tone(300)*16)
        self.lyrics.write_text("[offset:+500]\n[00:01.05]第一句\n[Chorus]\n"
                               "[00:03.40][00:06.00]夏日里\n[00:04.600]海边的微风\n", "utf-8-sig")
        self.assertEqual(self.cut("chorus", seconds=3), (2.9, 3., "歌词标注的副歌"))
        self.target.unlink()
        self.assertEqual(self.cut("lyric", lyric="里，海边的微风", seconds=3), (2.9, 3., "按歌词定位"))
        self.target.unlink()
        self.lyrics.write_text("[offset:-300]\n[00:01.2]副歌\n", "gb18030")
        self.assertEqual(self.cut("chorus", seconds=1), (1.5, 1., "歌词标注的副歌"))

    def test_repeated_lyrics(self):
        self.song_file(tone(300)*36)
        self.lyrics.write_text("[00:00]开头\n[00:04][00:13]同一句歌词\n[00:06][00:15]同一个地点", "utf-8")
        self.assertEqual(self.cut("chorus", seconds=2), (4., 2., "按重复歌词估计副歌"))

    def test_timeline_checks_marks_repeats_and_limits(self):
        rows = parse_lrc("\ufeff[Chorus]\n[00:01.12]小雨，你好呀！\n[offset:120]")
        self.assertEqual(rows, [(1., "小雨你好呀", True)])
        self.assertEqual(chorus_start(rows), 1.)
        repeated = "[00:04][00:13]同一句歌词\n[00:06][00:15]同一个地点"
        self.assertEqual(chorus_start(parse_lrc(repeated)), 4.)
        self.assertIsNone(chorus_start(parse_lrc("[00:00]只有一句")))
        self.assertEqual(parse_lrc("[00:01]你好\n" * 6001), [])
        self.assertEqual(parse_lrc("[00:01]你好\n" + "x" * (512 * 1024)), [])

    def test_read_duration_does_not_modify_source_or_decode_invalid_input(self):
        self.assertEqual(duration(self.song), 0.)
        self.assertEqual(duration(Path("试音.wav")), 0.)
        self.song.write_bytes(b"broken")
        self.assertEqual(duration(self.song), 0.)
        self.song_file(tone(400) * 5)
        before = self.song.read_bytes()
        self.assertAlmostEqual(duration(self.song), 2.5)
        self.assertEqual(self.song.read_bytes(), before)

    def test_online_lyrics_in_memory_and_precise_selection(self):
        self.song_file(tone(300) * 10)
        original = self.song.read_bytes()
        timeline = "[00:01.3]副歌\n[00:02.05]海边的\n[00:03.00]微风"
        for clip, expected in ((Clip("chorus", 1), 1.3), (Clip("lyric", 1, lyric="海边的微风"), 2.05)):
            start, length, method = extract(self.song, self.target, clip, self.cancel, online_lrc=timeline)
            self.assertEqual((start, length), (expected, 1.))
            self.assertIn("网易云", method)
            self.assertEqual(set(self.song.parent.iterdir()), {self.target, self.song})
            self.target.unlink()
        self.assertEqual(self.song.read_bytes(), original)
        with self.assertRaisesRegex(ValueError, "查歌词"):
            self.cut("lyric", lyric="海边的微风")
        self.assertFalse(self.target.exists())

    def test_online_lyrics_never_override_sidecar(self):
        self.song_file(tone(300) * 10)
        self.lyrics.write_text("[00:02.5]副歌\n[00:03.0]另一句", encoding="utf-8")
        before = self.lyrics.read_bytes()
        timeline = "[00:00.0]副歌\n[00:00.1]海边的风"
        self.assertEqual(extract(self.song, self.target, Clip("chorus", 1), self.cancel,
                                 online_lrc=timeline), (2.5, 1., "歌词标注的副歌"))
        self.target.unlink()
        with self.assertRaisesRegex(ValueError, ".lrc"):
            extract(self.song, self.target, Clip("lyric", 1, lyric="海边的风"), self.cancel, online_lrc=timeline)
        self.assertFalse(self.target.exists())
        self.assertEqual(self.lyrics.read_bytes(), before)

    def test_unmatched_online_lyrics_never_use_wrong_source_label(self):
        self.song_file(tone(300) * 6)
        with self.assertRaisesRegex(ValueError, "网易云"):
            extract(self.song, self.target, Clip("lyric", 1, lyric="没找到"), self.cancel,
                    online_lrc="[00:00]另一句")
        self.assertFalse(self.target.exists())
        _, _, label = extract(self.song, self.target, Clip("excerpt", 1), self.cancel,
                              online_lrc="[00:00]另一句")
        self.assertNotIn("网易云", label)
        self.assertFalse(self.lyrics.exists())

    def test_repeated_audio_section(self):
        motif = b"".join(tone(200 + 70 * i) for i in (0, 2, 3, 1, 5, 1, 4, 6, 2, 3, 4, 1))
        self.song_file(tone(110, 2000)*8, motif, tone(550, 4000)*10, motif, tone(220, 2000)*6)
        start, duration, method = self.cut("chorus", seconds=6)
        self.assertAlmostEqual(start, 4, delta=.5)
        self.assertEqual(duration, 6)
        self.assertIn("估计", method)

    def test_short_excerpt_and_reject_uncertain_chorus(self):
        for static in (tone(300) * 40, Random(7).randbytes(20 * 8000 * 2)):
            self.song_file(static)
            with self.assertRaisesRegex(ValueError, "起止时间"):
                self.cut("chorus", seconds=5)
        self.song_file(tone(0)*8, tone(300)*8, tone(0)*8)
        self.assertEqual(self.cut("excerpt", seconds=4)[:2], (4., 4.))
        self.target.unlink()
        self.song_file(tone(300)*5)
        self.assertEqual(self.cut("excerpt")[:2], (0., 2.5))

    def test_failures_and_cleanup(self):
        self.song_file(tone(0)*4, tone(300)*6)
        for params in (dict(start=0, seconds=1), dict(start=-1), dict(start=6),
                       dict(seconds=.2), dict(seconds=601), dict(start=4.6), dict(kind="unknown"),
                       dict(kind="lyric", lyric="不存在的词"), dict(seconds=float("nan"))):
            with self.subTest(params), self.assertRaises(ValueError):
                self.cut(**params)
            self.assertFalse(self.target.exists())
        self.song.write_bytes(b"not an audio")
        with self.assertRaises(ValueError):
            self.cut()
        self.assertFalse(self.target.exists())

    def test_never_overwrite_or_leave_cancelled_file(self):
        self.song_file(tone(300)*18)
        self.target.write_bytes(b"keep")
        with self.assertRaises(ValueError):
            self.cut()
        self.assertEqual(self.target.read_bytes(), b"keep")
        self.target.unlink()
        self.cancel = Mock()
        self.cancel.is_set.side_effect = [False, False, False, False, True]
        with self.assertRaises(InterruptedError):
            self.cut()
        self.assertFalse(self.target.exists())
