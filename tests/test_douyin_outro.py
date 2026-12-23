"""只用合成信号检验片尾检测、导入和旧缓存。"""
from array import array
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

import av

from services import cover, douyin_outro, song_clips, song_import, song_link_cache, song_sources
from tests.test_music_features import tone


def _burst(rate, scale=500):
    # 两个正弦波叠加，每 40 ms 换频，用合成音近似指纹，不需要任何真实录音。
    data = array("h")
    for i, (low, high, a, b) in enumerate((
        (275, 1275, 8, 6), (275, 700, 7, 7), (275, 675, 8, 5),
        (250, 500, 9, 4), (250, 300, 7, 7), (325, 3000, 9, 3),
        (350, 3075, 9, 3), (250, 375, 3, 9), (300, 375, 3, 9), (325, 400, 5, 8),
    )):
        length = .04 if i else .05
        left = array("h", tone(low, scale * a, length, rate))
        right = array("h", tone(high, scale * b, length, rate))
        data.extend(x + y for x, y in zip(left, right))
    return data.tobytes()


def _audio(rate, *, scale=500, gap=1.1, end=1.53, burst=None):
    return (tone(440, duration=3, rate=rate) + bytes(2 * round(rate * gap))
            + (_burst(rate, scale) if burst is None else burst) + bytes(2 * round(rate * end)))


class OutroTests(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(cover, "HOME", self.home))
        self.cancel = Event()

    def cut(self, **kwargs):
        samples = array("h", _audio(8000, **kwargs))
        return douyin_outro._cut(samples[-32000:], len(samples) / 8000)

    def test_only_cut_isolated_matching_burst(self):
        for scale in (50, 500, 1500):
            self.assertAlmostEqual(self.cut(scale=scale), 3.23, places=2)
        for options in (dict(gap=.1), dict(end=.2), dict(end=2.1),
                        dict(burst=tone(410, duration=.41, rate=8000)),
                        dict(burst=bytes(6560)), dict(gap=0, burst=tone(440, duration=1.5, rate=8000))):
            self.assertIsNone(self.cut(**options))
        self.assertIsNone(douyin_outro._cut(array("h", tone(440, duration=4, rate=8000)), 4))

    def video(self):
        source = self.home / "example.mp4"
        with av.open(str(source), "w", format="mp4") as out:
            stream = out.add_stream("aac", rate=44100)
            stream.codec_context.layout = "mono"
            data = _audio(44100)
            frame = av.AudioFrame(format="s16", layout="mono", samples=len(data) // 2)
            frame.sample_rate = 44100
            frame.planes[0].update(data)
            out.mux(stream.encode(frame))
            out.mux(stream.encode())
        return source

    def test_new_video_trims_only_the_staged_flac(self):
        video = self.video()
        before = video.read_bytes()
        item = song_import.import_media(video, self.cancel, labels=("示例", "演唱"))
        self.assertTrue(item.video)
        self.assertAlmostEqual(item.track.seconds, 3.23, delta=.05)
        self.assertAlmostEqual(song_clips.duration(item.track.path), item.track.seconds)
        with av.open(str(item.track.path)) as media:
            self.assertEqual(media.metadata["title"], "示例")
            self.assertEqual(media.metadata["artist"], "演唱")
        self.assertEqual(video.read_bytes(), before)
        self.assertIsNone(douyin_outro.retained(item.track.path, self.cancel))
        self.assertFalse(list(item.track.path.parent.glob("*.part")))

    def test_old_link_only_changes_temporary_inputs(self):
        with patch.object(douyin_outro, "retained", return_value=None):
            old = song_import.import_media(self.video(), self.cancel)
        link = "https://v.douyin.com/abc123/"
        path = old.track.path
        original = path.read_bytes()
        song = song_sources.Song(song_sources.LocalLibrary(), "示例", path=path)
        self.assertEqual(song_sources.prepare(song, self.cancel).path, path)
        self.assertTrue(song_link_cache.remember((link,), old, self.cancel))
        self.assertAlmostEqual(song_link_cache.lookup(link, self.cancel).track.seconds, 3.23, delta=.05)
        for clip in (None, song_clips.Clip("range", start=2, seconds=3)):
            prepared = song_sources.prepare(replace(song, clip=clip), self.cancel)
            try:
                self.assertAlmostEqual(song_clips.duration(prepared.path), 1.23 if clip else 3.23, delta=.05)
            finally:
                prepared.close()
            self.assertFalse(prepared.path.exists())
        with self.assertRaisesRegex(ValueError, "片尾"):
            song_sources.prepare(replace(song, clip=song_clips.Clip("range", start=4)), self.cancel)
        self.assertEqual(song_link_cache.lookup(link, self.cancel).stamp, old.stamp)
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse(list((self.home / "temp").iterdir()))
        path.write_bytes(original + b" ")
        self.assertIsNone(song_link_cache.video_end(path, self.cancel))

    def test_cancel_and_unreadable_input(self):
        track = self.home / "unreadable.flac"
        track.write_bytes(b"bad input")
        self.assertIsNone(douyin_outro.retained(track, self.cancel))
        self.cancel.set()
        with self.assertRaises(InterruptedError):
            douyin_outro.retained(track, self.cancel)
        self.cancel.clear()
        with patch.object(douyin_outro, "retained", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                song_import.import_media(self.video(), self.cancel)
        self.assertFalse(list((self.home / "songs").iterdir()))
