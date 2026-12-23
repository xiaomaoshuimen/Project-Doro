"""拖入歌曲的本机验证。只用临时目录和程序生成的音视频。"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
import wave

import av

from services import cover, music_library, song_import, song_sources
from tests.test_music_features import tone


class SongImportTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.home = self.root / "voice"
        self.home.mkdir()
        self.songs = self.home / "songs"
        self.enterContext(patch.object(cover, "HOME", self.home))
        self.cancel = Event()

    def wav(self, name="歌手 - 春天.wav", data=None, *, hz=440):
        path = self.root / name
        with wave.open(str(path), "wb") as file:
            file.setparams((1, 2, 16000, 0, "NONE", ""))
            file.writeframes(tone(hz) if data is None else data)
        return path

    def video(self, *, audio=True):
        path = self.root / "未命名.mp4"
        with av.open(str(path), "w", format="mp4") as dest:
            dest.metadata.update(title="清晨", artist="小雨")
            visual = dest.add_stream("mpeg4", rate=1)
            visual.codec_context.width = visual.codec_context.height = 16
            if audio:
                sound = dest.add_stream("aac", rate=44100)
                sound.codec_context.layout = "mono"
            frame = av.VideoFrame(16, 16, "yuv420p")
            for plane in frame.planes:
                plane.update(bytes(plane.buffer_size))
            dest.mux(visual.encode(frame))
            dest.mux(visual.encode())
            if audio:
                chunk = av.AudioFrame(format="s16", layout="mono", samples=44100)
                chunk.sample_rate = 44100
                chunk.planes[0].update(tone(430, rate=44100))
                dest.mux(sound.encode(chunk))
                dest.mux(sound.encode())
        return path

    def test_import_preserves_audio_and_indexes_the_copy(self):
        source = self.wav()
        original = source.read_bytes()
        item = song_import.import_media(source, self.cancel)
        self.assertFalse(item.video or item.duplicate)
        self.assertEqual(item.track.path, self.songs / source.name)
        self.assertEqual((item.track.title, item.track.artist), ("春天", "歌手"))
        self.assertEqual(item.track.seconds, 1)
        self.assertEqual(item.track.path.read_bytes(), original)
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(music_library.refresh(self.cancel), ([item.track], True))
        found = song_sources.LocalLibrary().search("春天", self.cancel)
        self.assertEqual([song.path for song in found], [item.track.path])

    def test_video_keeps_only_audio_and_labels(self):
        source = self.video()
        original = source.read_bytes()
        item = song_import.import_media(source, self.cancel)
        self.assertTrue(item.video)
        self.assertFalse(item.duplicate)
        self.assertEqual(item.track.path, self.songs / "小雨 - 清晨.flac")
        self.assertEqual((item.track.title, item.track.artist), ("清晨", "小雨"))
        self.assertAlmostEqual(item.track.seconds, 1., delta=.05)
        with av.open(str(item.track.path)) as media:
            self.assertFalse(media.streams.video)
            self.assertEqual(media.metadata["title"], "清晨")
            self.assertEqual(media.metadata["artist"], "小雨")
            frame = next(media.decode(audio=0))
            self.assertEqual(frame.layout.name, "stereo")
            self.assertEqual(frame.sample_rate, 44100)
        self.assertEqual(source.read_bytes(), original)
        self.assertTrue(song_import.import_media(source, self.cancel).duplicate)
        self.assertEqual(list(self.songs.iterdir()), [item.track.path])

    def test_stamp_pins_imported_track_through_later_file_changes(self):
        item = song_import.import_media(self.wav(), self.cancel)
        path = item.track.path
        info = path.stat()
        self.assertEqual(item.stamp, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns))
        self.assertEqual(song_import.stamp(path), item.stamp)
        path.write_bytes(path.read_bytes() + b"new")
        self.assertNotEqual(song_import.stamp(path), item.stamp)
        path.unlink()
        self.assertEqual(song_import.stamp(path), ())

    def test_same_bytes_reuse_but_same_name_never_overwrites(self):
        source = self.wav()
        first = song_import.import_media(source, self.cancel).track
        cloned = self.wav("改过名字.wav")
        for path in (source, cloned, first.path):
            duplicate = song_import.import_media(path, self.cancel)
            self.assertTrue(duplicate.duplicate)
            self.assertEqual(duplicate.track, first)
        second = song_import.import_media(self.wav(hz=500), self.cancel)
        self.assertFalse(second.duplicate)
        self.assertNotEqual(first.path, second.track.path)
        self.assertEqual(first.path.read_bytes(), cloned.read_bytes())
        self.assertEqual(second.track.path.read_bytes(), source.read_bytes())
        self.assertEqual(len(list(self.songs.iterdir())), 2)

    def test_simultaneous_import_does_not_duplicate(self):
        source = self.wav()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(song_import.import_media, (source, source), (Event(), Event())))
        self.assertEqual(sum(result.duplicate for result in results), 1)
        self.assertEqual(len(list(self.songs.iterdir())), 1)

    def test_rejects_unsupported_damaged_linked_or_inaccessible_files(self):
        too_short = self.wav("短.wav", tone(220, duration=.3))
        silent = self.wav("空白.wav", bytes(32000))
        bad = self.root / "损坏.mp3"
        bad.write_bytes(b"#EXTM3U\nhttps://example.invalid/music\n")
        directory = self.root / "目录.wav"
        directory.mkdir()
        link = self.root / "链接.wav"
        link.hardlink_to(self.wav())
        for path in (self.video(audio=False), silent, too_short, bad, link, directory,
                     self.root / "丢失.mp3", self.root / "a.txt", Path("relative.wav")):
            with self.subTest(name=path.name), self.assertRaises(ValueError) as error:
                song_import.import_media(path, self.cancel)
            self.assertNotIn(str(self.root), str(error.exception))
        self.assertEqual(song_import.stamp(link), ())
        self.assertEqual(list(self.songs.iterdir()), [])

    def test_cancel_during_processing_and_before_start_no_partial_file(self):
        source = self.video()
        self.cancel.set()
        with self.assertRaises(InterruptedError):
            song_import.import_media(source, self.cancel)
        self.assertFalse(self.songs.exists())
        self.cancel.clear()
        frames = song_import._frames

        def halfway(media, cancel):
            yield next(frames(media, cancel))
            cancel.set()

        with patch.object(song_import, "_frames", halfway), self.assertRaises(InterruptedError):
            song_import.import_media(source, self.cancel)
        self.assertEqual(list(self.songs.iterdir()), [])
        self.assertTrue(source.exists())

    def test_disguised_playlist_never_reaches_decoder_and_images_are_not_songs(self):
        fake = self.root / "播放列表.mp4"
        fake.write_bytes(b"\xef\xbb\xbf #EXTM3U\n#EXTINF:2,\nhttps://example.invalid/1.mp3\n")
        with patch.object(av, "open") as decode, self.assertRaisesRegex(ValueError, "播放列表"):
            song_import.import_media(fake, self.cancel)
        decode.assert_not_called()
        fake.write_bytes(b"GIF89a" + bytes(72))
        with self.assertRaises(ValueError):
            song_import.import_media(fake, self.cancel)
        self.assertEqual(list(self.songs.iterdir()), [])
