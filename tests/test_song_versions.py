"""只使用临时曲库和虚构的播放情况。"""
from dataclasses import replace
from hashlib import sha256
from unittest import TestCase
from unittest.mock import patch

from character import music_taste
from memory import long_term, song_preferences
from services import song_recommend, song_requests, song_sources, song_versions as versions, storage
from tests import test_song_recommend


class EditionTests(TestCase):
    track = test_song_recommend.RecommendTests.track
    memory = test_song_recommend.RecommendTests.memory

    def setUp(self):
        test_song_recommend.RecommendTests.setUp(self)
        self.short = self.track("云水谣").rename(self.folder / "云水谣.wav")
        self.full = self.track("云水谣", upbeat=True).rename(self.folder / "en (王翊恩) - 云水谣.wav")
        self.enterContext(patch("services.song_sources.lookup", side_effect=AssertionError("不应查在线音源")))
        self.enterContext(patch("services.song_origin.describe", side_effect=lambda song, _:
                                ("抖音", 28.) if song.path == self.short else ("本地", 241.)))
        self.order = song_requests.parse("唱《云水谣》")
        self.songs = song_sources.search(self.order, self.cancel)
        self.assertEqual({s.path for s in self.songs}, {self.full, self.short})
        self.file = self.root / storage.SONG_VERSIONS

    def ranked(self, selector=""):
        return versions.rank(self.songs, replace(self.order, edition=selector), self.root, self.cancel)

    def find(self, selector):
        values = versions.selected(self.ranked(), selector)
        self.assertEqual(len(values), 1)
        return values[0]

    def test_profile_and_actual_last_are_separate(self):
        short, full = self.find("douyin"), self.find("full")
        self.assertFalse(self.file.exists())
        for _ in range(3):
            versions.played(self.root, short)
        versions.played(self.root, full)
        self.assertEqual(self.ranked()[0].path, self.short)
        self.assertEqual(self.find("previous").path, self.full)
        self.assertEqual(self.find("frequent").path, self.short)
        self.assertEqual(versions.selected(self.ranked(), "favorite"), [])
        versions.played(self.root, short, replay=True)
        self.assertEqual(self.find("previous").edition.count, 3)
        self.memory("我更喜欢《云水谣》的完整版")
        self.assertEqual(self.ranked()[0].path, self.full)
        self.assertEqual(self.find("favorite").path, self.full)
        self.assertEqual(self.ranked("previous")[0].path, self.short)
        self.assertEqual(self.ranked("short")[0].path, self.short)
        for word in ("云水谣", "王翊恩", ".wav", "抖音", "喜欢", str(self.root)):
            self.assertNotIn(word, self.file.read_text(encoding="utf-8"))
        self.memory()
        self.assertEqual(versions.selected(self.ranked(), "favorite"), [])
        music_taste.reset(self.root)
        self.assertFalse(versions.selected(self.ranked(), "previous"))

    def test_declared_dislike_is_version_specific_for_surprise(self):
        self.memory("我不喜欢听王翊恩的《云水谣》")
        self.assertEqual(self.find("full").edition.preference, -1)
        self.assertEqual(self.find("short").edition.preference, 0)
        picked = song_recommend.choose("any", self.cancel, root=self.root)
        self.assertEqual(picked.path, self.short)

    def test_replaying_restored_card_resolves_by_output_and_never_counts_twice(self):
        full, short = self.find("full"), self.find("short")
        ref = {"folder": "private-source", "sha256": "a"*64}
        versions.played(self.root, full, recording=ref)
        versions.played(self.root, short)
        restored = song_sources.Song(song_sources.LocalLibrary(), "云水谣")
        versions.played(self.root, restored, replay=True, recording=dict(ref, sha256="b"*64))
        self.assertEqual(self.find("previous").path, self.short)
        versions.played(self.root, restored, replay=True, recording=ref)
        self.assertEqual(self.find("previous").path, self.full)
        self.assertEqual(self.find("previous").edition.count, 1)
        self.assertNotIn("private-source", self.file.read_text(encoding="utf-8"))

    def test_alias_does_not_expand_into_other_singers(self):
        order = song_requests.parse("唱王翊恩的《云水谣》")
        found = song_sources.search(order, self.cancel)
        self.assertEqual([song.path for song in found], [self.full])
        self.assertTrue(found[0].fuzzy)
        for text in ("王翊恩", "王翊恩那版", "就听王翊恩的那版"):
            self.assertEqual(versions.reply(text, self.ranked()), ("artist:王翊恩", ""))
        for text in ("不想听完整版", "我更喜欢这版", "好", "完整版吗", "王翊", "抖音那版？"):
            self.assertIsNone(versions.reply(text, self.ranked()))
        for text in ("唱上次那首《云水谣》", "我想听之前那个《云水谣》"):
            self.assertEqual(song_requests.parse(text).edition, "previous")

    def test_reference_only_for_identifiable_version(self):
        full = self.find("full")
        ref = full.edition.reference
        fact = song_preferences.contextual("我更喜欢这版", ref)
        self.assertEqual(song_preferences.parse(fact), ("云水谣", "full", True))
        path = self.root / storage.MEMORIES
        long_term.save_suggestions(path, long_term.load_memory(path), fact, [], 0, today="2026-01-01")
        self.assertEqual(self.find("favorite").path, self.full)
        self.assertIsNone(song_preferences.contextual("我喜欢这版吗？", ref))
        self.assertIsNone(song_preferences.contextual("我喜欢这版，别记录", ref))
        self.songs.append(replace(full, path=self.track("云水谣"), file_stamp=()))
        self.assertEqual(len(versions.selected(self.ranked(), "full")), 2)
        self.assertFalse(self.ranked()[0].edition.reference)

    def test_doro_taste_is_not_a_user_preference(self):
        with patch.object(versions, "_listen", side_effect=lambda s, *_: 10 if s.path == self.full else -5):
            self.assertEqual(self.ranked()[0].edition.reason, "我更想唱这版")
            self.assertEqual(versions.selected(self.ranked(), "favorite"), [])
            self.memory("我更喜欢《云水谣》的短版")
            self.assertEqual(self.ranked()[0].path, self.short)
        obs = [dict(track=sha256("云水谣".encode()).hexdigest(), audio="a", status="yes")]
        with patch.object(music_taste, "_feeling", return_value="unsure"), \
                patch.object(music_taste, "_neighbors") as neighbors:
            neighbors.return_value.prediction = None
            self.assertEqual(song_recommend._affinity("云水谣", obs, ("b", {}, {}), 0, 2, match_title=False), 0)
            self.assertEqual(song_recommend._affinity("云水谣", obs, ("a", {}, {}), 0, 2, match_title=False), 12)

    def test_changed_or_missing_source_is_not_previous(self):
        short, full = self.find("short"), self.find("full")
        versions.played(self.root, short)
        versions.played(self.root, full)
        self.full.write_bytes(b"different")
        self.assertFalse(versions.selected(self.ranked(), "previous"))
        with self.assertRaises(ValueError):
            full.check_import()

    def test_privacy_and_corrupt_data(self):
        full = self.find("full")
        for mode in ("手动", "暂停"):
            self.memory("我更喜欢《云水谣》的完整版", mode=mode)
            versions.played(self.root, full)
            self.assertFalse(self.file.exists())
            self.assertFalse(versions.selected(self.ranked(), "favorite"))
            self.assertFalse(self.find("short").edition.reference)
        self.memory()
        self.file.write_text("broken", encoding="utf-8")
        versions.played(self.root, full)
        self.assertEqual(self.file.read_text(encoding="utf-8"), "broken")
        self.assertFalse(versions.selected(self.ranked(), "previous"))
        self.cancel.set()
        with self.assertRaises(InterruptedError):
            self.ranked()

    def test_filename_suffix_is_a_hint_not_proof_of_platform(self):
        from services.song_catalog import base_title
        for name in ("云水谣（短版）", "云水谣 - 长版", "云水谣短版", "云水谣 (完整版)", "云水谣 (Live)"):
            self.assertEqual(base_title(name), "云水谣")
        song = replace(self.find("full"), title="云水谣（抖音版）")
        self.assertFalse(versions.matches(song, "douyin"))
