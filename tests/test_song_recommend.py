"""只用临时曲库、合成音频和虚构档案，不联网、不提交播放。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
import wave

from character import music_taste
from services import cover, song_recommend as recommend, storage
from tests.test_music_features import tone


class RecommendTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.folder = self.home / "songs"
        self.folder.mkdir()
        self.root = self.home / "data"
        self.root.mkdir()
        self.enterContext(patch.object(cover, "HOME", self.home))
        self.enterContext(patch("socket.getaddrinfo", side_effect=AssertionError("unexpected network")))
        self.cancel = Event()

    def track(self, name, *, upbeat=False, seconds=12):
        path = self.folder / f"小雨 - {name}.wav"
        pulse = tone(2400, 13000, .08) + tone(2200, 1300, .42) if upbeat else tone(440, duration=.5)
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", ""))
            audio.writeframes(pulse * (2 * seconds))
        return path

    def memory(self, *lines, mode="自动"):
        items = [dict(text=line, id=i+1, source="手动", kind="手记", date="2026-01-01")
                 for i, line in enumerate(lines)]
        storage.save_json(self.root / storage.MEMORIES, dict(mode=mode, items=items, start=0, next_id=len(items)+1))

    def test_local_only_decodes_and_binds_file(self):
        calm = self.track("轻快之歌")
        fast = self.track("摇篮曲", upbeat=True)
        self.assertEqual(recommend.choose("happy", self.cancel).path, fast)
        result = recommend.choose("comfort", self.cancel)
        self.assertEqual(result.path, calm)
        self.assertEqual(result.artist, "小雨")
        self.assertIsNone(result.lyric_query)
        self.assertFalse(result.url)
        self.assertEqual(recommend.choose("calm", self.cancel, root=self.root).path, calm)
        self.assertFalse(list(self.root.iterdir()))
        result.check_import()
        calm.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            result.check_import()

    def test_unavailable_or_not_a_vocal_song(self):
        self.assertIsNone(recommend.choose("any", self.cancel))
        self.track("星空（伴奏）")
        self.track("夏天", seconds=7)
        self.track("纯音乐")
        (self.folder / "损坏.mp3").write_bytes(bytes(180))
        self.assertIsNone(recommend.choose("happy", self.cancel))

    def test_change_song_excludes_versions_and_honors_actual_dislike(self):
        self.track("风声")
        self.track("星空 (Live)")
        self.track("星空")
        self.assertEqual(recommend.choose("any", self.cancel, exclude="星空").title, "风声")
        self.memory("我不喜欢听《风声》")
        self.assertIsNone(recommend.choose("any", self.cancel, root=self.root, exclude="星空"))
        self.assertEqual(recommend.choose("any", self.cancel, exclude="星空").title, "风声")

    def test_preferences_require_music_context_and_active_memory(self):
        self.track("星空")
        self.track("雨天")
        self.memory("我喜欢听《星空》", "我喜欢雨天")
        self.assertEqual(recommend.choose("any", self.cancel, root=self.root).title, "星空")
        self.memory("我最喜欢听雨天。", "我不喜欢听星空")
        self.assertEqual(recommend.choose("any", self.cancel, root=self.root).title, "雨天")
        self.memory("我不喜欢听星空", mode="暂停")
        with patch.object(music_taste, "_load", side_effect=AssertionError("disabled")):
            result = recommend.choose("any", self.cancel, root=self.root, exclude="雨天")
        self.assertEqual(result.title, "星空")

    def test_listening_profile_is_not_rewritten_by_recommending(self):
        self.track("轻风")
        self.track("远山")
        now = recommend.beijing_now().date().toordinal()
        ticket = music_taste.begin(self.root, self.folder / "小雨 - 远山.wav", "远山")
        row = dict(track=ticket.title_id, audio="d" * 64, status="yes", feeling="yes", day=now,
                   last=now, days=1, opening=dict(brightness=42, pulse=25, dynamics=32))
        file = self.root / storage.MUSIC_TASTE
        storage.save_json(file, dict(version=1, songs=[row]))
        original = file.read_bytes()
        self.assertEqual(recommend.choose("any", self.cancel, root=self.root).title, "远山")
        self.assertEqual(file.read_bytes(), original)
        file.write_bytes(b"broken")
        self.assertIsNotNone(recommend.choose("any", self.cancel, root=self.root))
        self.assertEqual(file.read_bytes(), b"broken")

    def test_cancel_does_not_result_in_an_offer(self):
        self.track("第一首")
        def interrupt(*args):
            self.cancel.set()
        with patch.object(recommend.music_features, "listen", side_effect=interrupt):
            with self.assertRaises(InterruptedError):
                recommend.choose("happy", self.cancel)
        with self.assertRaises(InterruptedError):
            recommend.choose("any", self.cancel)

    def test_tags_are_only_weak_hints(self):
        self.track("第一首")
        self.track("第二首")
        with patch.object(recommend, "_tags", side_effect=lambda p: {"happy"} if "第一" in p.stem else {"平静"}):
            self.assertEqual(recommend.choose("happy", self.cancel).title, "第一首")
            self.assertEqual(recommend.choose("calm", self.cancel).title, "第二首")
