"""本地生成三段纯色视频。测试不需要网络、字幕模型、真实视频或 API。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import av
from PySide6.QtGui import QImage

from services import video_media as media


def make_clip(path, sound):
    with av.open(str(path), "w") as out:
        video = out.add_stream("mpeg4", rate=8)
        video.codec_context.width, video.codec_context.height = 800, 450
        if sound:
            track = out.add_stream("pcm_s16le", rate=48_000)
            track.codec_context.layout = "stereo"
        for index in range(24):
            image = av.VideoFrame(800, 450, "rgb24")
            image.planes[0].update(bytes.fromhex(("ff0000", "00ff00", "0000ff")[index // 8]) * (800 * 450))
            image.pts = index
            out.mux(video.encode(image))
            if sound:
                block = av.AudioFrame(format="s16", layout="stereo", samples=6000)
                block.pts = index * 6000
                block.sample_rate = 48_000
                level = (0, 20_000, -20_000)[index // 8]
                block.planes[0].update(level.to_bytes(2, "little", signed=True) * 12_000)
                out.mux(track.encode(block))
        out.mux(video.encode())
        if sound:
            out.mux(track.encode())


class MediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.video, cls.silent = root / "有声.mkv", root / "无声.mp4"
        make_clip(cls.video, True)
        make_clip(cls.silent, False)

    def test_duration_scene_dedup_jpeg_and_bounds(self):
        for path in [self.video, self.silent]:
            with self.subTest(path=path):
                self.assertAlmostEqual(media.probe(path), 3, places=2)
                frames = media.sample(path, 0, 2, 8)
                self.assertEqual([stamp for stamp, _ in frames], [0, 1])
                for channel, (_, data) in enumerate(frames):
                    self.assertTrue(data.startswith(b"\xff\xd8"))
                    image = QImage.fromData(data)
                    self.assertEqual((image.width(), image.height()), (640, 360))
                    self.assertGreater(image.pixelColor(300, 200).getRgb()[channel], 240)
                frames = media.sample(path, 1.25, 3, 10)
                self.assertEqual([stamp for stamp, _ in frames], [1.25, 2])
                self.assertEqual(len(media.sample(path, 0, 3, 1)), 1)
                self.assertEqual(len(media.sample(path, 0, .1, 1)), 1)

    def test_audio_16k_pcm_trims_fractional_frames(self):
        self.assertEqual(media.audio(self.silent, .5, 1.5), b"")
        self.assertEqual(media.audio(self.video, .061, 1), bytes(939 * 32))
        pcm = media.audio(self.video, 1.01, 1.93)
        self.assertEqual(len(pcm), 920 * 32)
        self.assertTrue(all(n > 19_900 for n in memoryview(pcm).cast("h")))
        pcm = media.audio(self.video, 2, 3)
        self.assertTrue(pcm)
        self.assertTrue(all(n < -19_900 for n in memoryview(pcm).cast("h")))

    def test_aac_separate_track_and_planar_audio(self):
        path = self.video.parent / "声音.m4a"
        with av.open(str(path), "w") as container:
            track = container.add_stream("aac", rate=44100)
            track.codec_context.layout = "mono"
            block = av.AudioFrame(format="s16", layout="mono", samples=44_100)
            block.sample_rate = 44_100
            block.planes[0].update(bytes(88_200))
            container.mux(track.encode(block))
            container.mux(track.encode())
        self.assertEqual(len(media.audio(path, .02, .12)), 3200)
        with self.assertRaises(ValueError):
            media.probe(path)

    def test_bad_media_and_limits(self):
        for name in ["playlist.mp4", "playlist.m3u8", "fake.mkv"]:
            path = self.video.parent / name
            path.write_text("#EXTM3U\nhttps://invalid.test/chunk.ts\n")
            with self.assertRaises(ValueError):
                media.probe(path)
        for start, end, limit in [(-1, 2, 1), (1, 1, 1), (0, float("inf"), 1), (0, 1, 0)]:
            with self.assertRaises(ValueError):
                media.sample(self.video, start, end, limit)

    def test_can_cancel_during_decode(self):
        with self.assertRaises(InterruptedError):
            media.sample(self.video, 0, 2, 3, Mock(side_effect=[False, False, True]))
        with self.assertRaises(InterruptedError):
            media.audio(self.video, 0, 2, Mock(side_effect=[False, False, True]))
