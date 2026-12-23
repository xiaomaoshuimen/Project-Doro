"""合成音视频的离线链接缓存测试。"""
from contextlib import closing
from dataclasses import replace
import os
import sqlite3
from unittest import TestCase
from unittest.mock import patch

from services import music_library, song_import, song_link_cache as cache
from tests import test_song_import


SHORT = "https://v.douyin.com/abc123/"
VIDEO = "https://www.douyin.com/video/7000000000000000001"
OTHER = "https://www.douyin.com/video/7000000000000000002"


class LinkCacheTests(TestCase):
    wav = test_song_import.SongImportTests.wav
    video = test_song_import.SongImportTests.video

    def setUp(self):
        test_song_import.SongImportTests.setUp(self)
        self.media = song_import.import_media(self.video(), self.cancel)
        self.path = self.media.track.path
        self.db = self.home / music_library.DB_NAME

    def test_short_and_video_share_one_library_track_with_no_raw_url(self):
        self.assertIsNone(cache.lookup(SHORT, self.cancel))
        self.assertTrue(cache.remember((SHORT, VIDEO), self.media, self.cancel))
        for url in (SHORT, VIDEO):
            cached = cache.lookup(url, self.cancel)
            self.assertEqual(cached.track.path, self.path)
            self.assertEqual((cached.track.title, cached.track.artist), ("清晨", "小雨"))
            self.assertAlmostEqual(cached.track.seconds, self.media.track.seconds, places=3)
            self.assertTrue(cached.duplicate and cached.video)
            self.assertEqual(cached.stamp, self.media.stamp)
        self.assertIsNone(cache.lookup(OTHER, self.cancel))
        self.assertEqual(list(self.songs.iterdir()), [self.path])
        for text in ("douyin.com", "abc123", "7000000000000000001", str(self.home)):
            self.assertNotIn(text.encode(), self.db.read_bytes())
        self.assertTrue(music_library.refresh(self.cancel)[1])

    def test_change_even_with_unchanged_size_and_mtime_or_missing_is_a_miss(self):
        self.assertTrue(cache.remember((VIDEO,), self.media, self.cancel))
        info = self.path.stat()
        data = self.path.read_bytes()
        self.path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        os.utime(self.path, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.assertIsNone(cache.lookup(VIDEO, self.cancel))
        self.path.unlink()
        self.assertIsNone(cache.lookup(VIDEO, self.cancel))
        self.assertFalse(cache.remember((VIDEO,), self.media, self.cancel))
        newer = song_import.import_media(self.wav(), self.cancel)
        self.assertTrue(cache.remember((VIDEO,), newer, self.cancel))
        self.assertEqual(cache.lookup(VIDEO, self.cancel).track, newer.track)

    def test_malformed_url_or_track_cannot_poison_cache(self):
        for url in (SHORT + "?param=1", "https://example.org/", "https://v.douyin.com/../../"):
            self.assertFalse(cache.remember((VIDEO, url), self.media, self.cancel))
            self.assertIsNone(cache.lookup(url, self.cancel))
        self.assertIsNone(cache.lookup(VIDEO, self.cancel))
        outside = self.root / self.path.name
        self.path.rename(outside)
        track = replace(self.media.track, path=outside)
        self.assertFalse(cache.remember((VIDEO,), replace(self.media, track=track), self.cancel))
        outside.rename(self.path)
        self.assertTrue(cache.remember((VIDEO,), self.media, self.cancel))
        for bad in ("../other.flac", r"..\other.flac", str(self.path), "a:n.flac", b"data.flac"):
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("UPDATE song_links SET filename=?", (bad,))
            with patch.object(song_import, "stamp", side_effect=AssertionError):
                self.assertIsNone(cache.lookup(VIDEO, self.cancel))

    def test_hardlinked_audio_or_database_is_ignored(self):
        self.assertTrue(cache.remember((SHORT,), self.media, self.cancel))
        link = self.root / "other.flac"
        link.hardlink_to(self.path)
        self.assertIsNone(cache.lookup(SHORT, self.cancel))
        link.unlink()
        (self.root / "db").hardlink_to(self.db)
        self.assertIsNone(cache.lookup(SHORT, self.cancel))
        self.assertFalse(cache.remember((SHORT,), self.media, self.cancel))

    def test_corrupt_index_does_not_damage_original_song(self):
        content = self.path.read_bytes()
        self.db.write_bytes(b"broken")
        self.assertFalse(cache.remember((SHORT,), self.media, self.cancel))
        self.assertIsNone(cache.lookup(SHORT, self.cancel))
        self.assertEqual(content, self.path.read_bytes())

    def test_cancellation_rolls_back_all_aliases(self):
        real_digest = cache._digest
        def cancel_after_read(*args):
            value = real_digest(*args)
            self.cancel.set()
            return value
        with patch.object(cache, "_digest", side_effect=cancel_after_read):
            with self.assertRaises(InterruptedError):
                cache.remember((SHORT, VIDEO), self.media, self.cancel)
        with self.assertRaises(InterruptedError):
            cache.lookup(SHORT, self.cancel)
        self.cancel.clear()
        for url in (SHORT, VIDEO):
            self.assertIsNone(cache.lookup(url, self.cancel))
