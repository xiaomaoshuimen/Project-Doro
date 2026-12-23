"""只读测试曲库和程序生成的样本，版本查询不下载、不新建索引。"""
from dataclasses import replace
import os
from unittest import TestCase
from unittest.mock import patch

from services import douyin_outro, music_experience, music_library, song_import, song_link_cache
from services.song_origin import describe
from services.song_sources import LocalLibrary, Song
from tests import test_douyin_outro, test_song_import


class SongOriginTests(TestCase):
    setUp = test_song_import.SongImportTests.setUp
    wav = test_song_import.SongImportTests.wav
    video = test_douyin_outro.OutroTests.video

    def song(self, media):
        track = media.track
        return Song(LocalLibrary(), track.title, track.artist, path=track.path,
                    seconds=track.seconds, file_stamp=media.stamp)

    def test_no_index_and_no_filename_guess(self):
        song = self.song(song_import.import_media(self.wav("抖音 - 洛雪.wav"), self.cancel))
        self.assertEqual(describe(song, self.cancel), ("本地", song.seconds))
        self.assertFalse((self.home / music_library.DB_NAME).exists())
        online = replace(song, source=type("Provider", (), {"name": "ccMixter"})(), path=None)
        self.assertEqual(describe(online, self.cancel), ("ccMixter", song.seconds))

    def test_origin_uses_stamped_track_info_without_hashing_unrelated_audio(self):
        song = self.song(song_import.import_media(self.wav(), self.cancel))
        db = self.home / music_library.DB_NAME
        for source, label in (("lx:本地", "洛雪"), ("Jamendo", "Jamendo"),
                              ("Wikimedia Commons", "维基共享资源"), ("未知来源", "本地")):
            self.assertTrue(music_experience.remember_track(song.path, song.file_stamp, source, 0))
            before = db.read_bytes()
            with patch.object(song_link_cache, "_digest", side_effect=AssertionError):
                self.assertEqual(describe(song, self.cancel), (label, song.seconds))
            self.assertEqual(db.read_bytes(), before)
        self.assertTrue(music_experience.remember_track(song.path, song.file_stamp, "lx:本地", 0))
        song.path.write_bytes(bytes(64))
        self.assertEqual(describe(song, self.cancel), ("本地", song.seconds))
        self.assertEqual(describe(replace(song, file_stamp=()), self.cancel), ("本地", song.seconds))

    def test_new_and_legacy_douyin_audio(self):
        with patch.object(douyin_outro, "retained", return_value=None):
            old = song_import.import_media(self.video(), self.cancel)
        new = song_import.import_media(self.video(), self.cancel)
        for i, media in enumerate((old, new)):
            self.assertTrue(song_link_cache.remember((f"https://v.douyin.com/test{i}/",), media, self.cancel))
        self.assertGreater(old.track.seconds, new.track.seconds + 2)
        db = self.home / music_library.DB_NAME
        before = db.read_bytes()
        for media in (old, new):
            label, seconds = describe(self.song(media), self.cancel)
            self.assertEqual(label, "抖音")
            self.assertAlmostEqual(seconds, new.track.seconds, delta=.05)
        self.assertEqual(db.read_bytes(), before)
        song = self.song(old)
        stat = song.path.stat()
        data = song.path.read_bytes()
        song.path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        os.utime(song.path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        with patch.object(douyin_outro, "retained", side_effect=AssertionError):
            self.assertEqual(describe(song, self.cancel), ("本地", song.seconds))

    def test_cancel_is_preserved_and_damaged_index_is_not_repaired(self):
        media = song_import.import_media(self.video(), self.cancel)
        self.assertTrue(song_link_cache.remember(("https://v.douyin.com/test123/",), media, self.cancel))
        song = self.song(media)
        with patch.object(song_link_cache, "_digest", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                describe(song, self.cancel)
        db = self.home / music_library.DB_NAME
        db.write_bytes(b"invalid")
        self.assertEqual(describe(song, self.cancel), ("本地", song.seconds))
        self.assertEqual(db.read_bytes(), b"invalid")
        self.cancel.set()
        with self.assertRaises(InterruptedError):
            describe(song, self.cancel)
