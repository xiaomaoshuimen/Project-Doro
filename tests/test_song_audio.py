"""内存中生成测试音频，不联网，也不依赖本机曲库。"""
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

import av

from services.song_audio import check_download


def encode(codec="mp3", samples=44100, cover=False, tags=True):
    buffer = BytesIO()
    options = {} if tags else {"id3v2_version": "0"}
    with av.open(buffer, "w", format=codec, container_options=options) as output:
        audio = output.add_stream(codec, rate=44100)
        audio.codec_context.layout = "mono"
        if cover:
            video = output.add_stream("png", rate=1)
            video.disposition = av.stream.Disposition.attached_pic
            video.codec_context.width = video.codec_context.height = 8
            video.codec_context.pix_fmt = "rgb24"
            image = av.VideoFrame(8, 8, "rgb24")
            image.planes[0].update(bytes(image.planes[0].buffer_size))
            output.mux(video.encode(image))
            output.mux(video.encode())
        frame = av.AudioFrame(format="s16", layout="mono", samples=samples)
        frame.sample_rate = 44100
        frame.planes[0].update(bytes(2 * samples))
        output.mux(audio.encode(frame))
        output.mux(audio.encode())
    return buffer.getvalue()


class SongAudioTests(unittest.TestCase):
    def check(self, data):
        path = Path("下载.part")
        with (patch.object(Path, "open", return_value=BytesIO(data)),
              patch.object(Path, "is_file", return_value=True)):
            return check_download(path)

    def test_mp3_with_and_without_id3_or_cover(self):
        for song in (encode(), encode(tags=False), encode(cover=True)):
            self.assertIsNone(self.check(song))

    def test_fake_damaged_short_or_other_codec(self):
        data = encode()
        for index, bad in enumerate((b"", b"ID3", data[:64], b"<html>" + data,
                                     b"#EXTM3U\nhttps://invalid.test/song.mp3\n" + data,
                                     encode(samples=8000), encode("mp2"))):
            with self.subTest(index=index), self.assertRaises(ValueError):
                self.check(bad)

    @patch("services.song_audio.av.open")
    def test_time_limits_and_only_first_frame(self, open_audio):
        source = open_audio.return_value.__enter__.return_value
        stream = Mock(duration=None, time_base=None)
        stream.codec_context.name = "mp3"
        source.streams.audio = [stream]
        for duration in (None, 699999, 600000001):
            source.duration = duration
            with self.subTest(duration=duration), self.assertRaises(ValueError):
                self.check(b"ID3")
        source.decode.assert_not_called()
        for duration in (700000, 600000000):
            source.duration = duration
            frames = iter([Mock(samples=100, is_corrupt=False), "second"])
            source.decode.return_value = frames
            self.assertIsNone(self.check(b"ID3"))
            self.assertEqual(next(frames), "second")

    @patch("services.song_audio.av.open")
    def test_missing_or_corrupt_audio(self, open_audio):
        source = open_audio.return_value.__enter__.return_value
        source.streams.audio = []
        with self.assertRaises(ValueError):
            self.check(b"ID3")
        stream = Mock(duration=44100, time_base=1 / 44100)
        stream.codec_context.name = "mp3float"
        source.streams.audio = [stream]
        for frames in ([], [Mock(samples=0, is_corrupt=False)], [Mock(samples=1152, is_corrupt=True)]):
            source.decode.return_value = iter(frames)
            with self.assertRaises(ValueError):
                self.check(b"ID3")
