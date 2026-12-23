"""下载经验与副歌缓存只访问测试临时曲库。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from services import cover, music_experience as experience, music_library, song_import


class MusicExperienceTests(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(cover, "HOME", self.home))
        self.db = self.home / music_library.DB_NAME
        self.track = self.home / "songs" / "歌手 - 曲名.mp3"
        self.track.parent.mkdir()
        self.track.write_bytes(bytes(200))
        self.stamp = song_import.stamp(self.track)
        self.now = 1_800_000_000
        self.enterContext(patch.object(experience, "time", lambda: self.now))
        self.row = dict(start=85.45, end=112.75, score=.95, method="按重复歌词估计副歌",
                        features=dict(melody=.85, lyrics=1.))

    def test_neutral_order_and_outcomes(self):
        order = ["lx:小秋音乐", "lx:小蜜音乐", "lx:小狗音乐"]
        for status in ("cancelled", "missing", "login", "unsupported", "ambiguous"):
            self.assertFalse(experience.record(order[0], status, 9))
        self.assertEqual(experience.rank(order), order)
        for name, seconds in zip(order, (30, 6, 20)):
            self.assertTrue(experience.record(name, "success", seconds))
        self.assertEqual(experience.rank(order), [order[1], order[2], order[0]])
        self.assertTrue(experience.record(order[1], "timeout", 60))
        self.assertEqual(experience.rank(order), [order[2], order[0], order[1]])
        # 只给减少后的可用范围排序。
        self.assertEqual(experience.rank(order[:2]), order[:2])
        self.assertEqual(order, ["lx:小秋音乐", "lx:小蜜音乐", "lx:小狗音乐"])

    def test_recency_cooldown_and_recovery(self):
        for _ in range(8):
            experience.record("A", "success", 5)
        experience.record("B", "success", 20)
        experience.record("A", "failure", 2)
        self.assertEqual(experience.rank(["A", "B"]), ["B", "A"])
        for _ in range(4):
            experience.record("A", "success", 5)
        self.assertEqual(experience.rank(["B", "A"]), ["A", "B"])
        self.now += 2 * 86400
        experience.record("B", "success", 3)
        experience.record("A", "corrupt", 20)
        self.assertEqual(experience.rank(["A", "B"]), ["B", "A"])
        self.now += 8 * 86400
        self.assertEqual(experience.rank(["A", "B"]), ["A", "B"])

    def test_cache_order_timeline_and_version(self):
        save, get = experience.save_choruses, experience.get_choruses
        original = [self.row, dict(self.row, start=5.47, end=32.9)]
        ordered = list(reversed(original))
        for timeline in ("netease:abc", "lrc:abc", "audio:v1"):
            self.assertTrue(save(self.track, self.stamp, timeline, original))
        self.assertIsNone(get(self.track, self.stamp, "lrc:modified"))
        self.assertEqual(get(self.track, self.stamp, "netease:abc"), ordered)
        self.now += 30 * 86400
        self.assertIsNone(get(self.track, self.stamp, "netease:abc"))
        self.assertEqual(get(self.track, self.stamp, "audio:v1"), ordered)
        self.assertEqual(get(self.track, self.stamp, "lrc:abc"), ordered)
        with patch.object(experience, "_ALGORITHM", "v2"):
            self.assertIsNone(get(self.track, self.stamp, "lrc:abc"))
        self.track.write_bytes(bytes(300))
        for stamp in (self.stamp, song_import.stamp(self.track)):
            self.assertIsNone(get(self.track, stamp, "lrc:abc"))
        self.assertFalse(save(self.track, self.stamp, "lrc:abc", original))

    def test_ignore_malformed_or_modified_cache(self):
        for bad in (dict(score=float("nan")), dict(start=-1), dict(end=81), dict(method=""),
                    dict(method="https://example.org"), dict(start="1"), dict(end=float("inf"))):
            with self.subTest(bad):
                self.assertFalse(experience.save_choruses(self.track, self.stamp, "audio:v1", [self.row | bad]))
        self.assertTrue(experience.save_choruses(self.track, self.stamp, "audio:v1", [self.row]))
        with music_library._open() as db:
            db.execute("UPDATE chorus_cache SET candidates='[{}]'")
        self.assertIsNone(experience.get_choruses(self.track, self.stamp, "audio:v1"))

    def test_private_data_is_excluded_and_channel_info_is_per_version(self):
        self.assertFalse(experience.record("https://example.org/API_TOKEN", "success", 1))
        self.assertTrue(experience.record("lx:小秋音乐", "success", 1))
        self.assertTrue(experience.remember_track(self.track, self.stamp, "lx:小秋音乐", 320000))
        self.assertEqual(experience.get_track_info(self.track, self.stamp),
                         {"source": "lx:小秋音乐", "bitrate": 320000})
        row = dict(self.row, extra="PRIVATE_CHAT", features={"raw": "PRIVATE_LYRIC", "lyrics": .7})
        self.assertTrue(experience.save_choruses(self.track, self.stamp, "netease:PRIVATE_ID", [row]))
        for private in ("PRIVATE_", "example.org", str(self.home), self.track.name):
            self.assertNotIn(private.encode("utf-8"), self.db.read_bytes())
        self.track.unlink()
        self.assertIsNone(experience.get_track_info(self.track, self.stamp))

    def test_big_file_ids_and_capacity_limits(self):
        with patch.object(experience, "_MAX_EVENTS", 2), patch.object(experience, "_MAX_CHORUSES", 2), \
                patch.object(experience, "_MAX_TRACKS", 2), patch.object(song_import, "stamp") as stamp:
            for i in range(5):
                file_stamp = (1, 2**100 + i, 200, self.now)
                stamp.return_value = file_stamp
                self.assertTrue(experience.record("source", "success", i))
                self.assertTrue(experience.remember_track(self.track, file_stamp, "source", i))
                self.assertTrue(experience.save_choruses(self.track, file_stamp, "audio:v1", [self.row]))
                self.assertEqual(experience.get_track_info(self.track, file_stamp)["bitrate"], i)
            with music_library._open() as db:
                for table in ("source_events", "chorus_cache", "track_info"):
                    self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 2)
            self.now += 31 * 86400
            experience.record("other", "timeout", 60)
            with music_library._open() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM source_events").fetchone()[0], 1)

    def test_catalogue_remains_searchable_even_if_index_corrupt(self):
        with patch.object(music_library, "_inspect", return_value=("曲名", "歌手", 12)):
            self.assertTrue(music_library.refresh(Event())[1])
            experience.record("source", "success", 10)
            experience.save_choruses(self.track, self.stamp, "audio:v1", [self.row])
            items, indexed = music_library.refresh(Event())
            self.assertTrue(indexed)
            self.assertEqual(items[0].title, "曲名")
            self.db.write_bytes(b"broken")
            self.assertFalse(experience.record("source", "success", 1))
            self.assertEqual(experience.rank(["A", "B"]), ["A", "B"])
            self.assertIsNone(experience.get_choruses(self.track, self.stamp, "audio:v1"))
            self.assertFalse(experience.save_choruses(self.track, self.stamp, "audio:v1", [self.row]))
            self.assertFalse(experience.remember_track(self.track, self.stamp, "source", 123))
            self.assertIsNone(experience.get_track_info(self.track, self.stamp))
            self.assertEqual(music_library.refresh(Event()), (items, False))
            self.assertEqual(self.db.read_bytes(), b"broken")
