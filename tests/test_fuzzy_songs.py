"""只用临时曲库和虚构音源，检查点歌容错及自动翻唱边界。"""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase, mock

from services import cover, song_catalog as catalog, song_sources as sources
from services.song_requests import Clip, Order


class TitleScoreTests(TestCase):
    def test_exact_typo_homophone_partial_and_edition(self):
        score = catalog.title_score
        self.assertEqual(score("What IS LOVE!!", "what is love"), 1)
        for title, request in (
            ("浪人琵琶", "浪人琵"), ("浪人琵琶", "浪人枇杷"), ("浪人琵琶", "浪人琵笆"),
            ("浪人琵琶", "琵琶"), ("夏天的风", "夏天风"), ("夏天的风", "夏天的峰"),
            ("浪人琵琶", "胡66的浪人琵琶"), ("夏天的风", "温岚的夏天的风"),
            ("夏天的风", "夏天风的"), ("夏天的风", "夏犬的风"), ("夏 天 的 风", "夏天的风"),
            ("What Is Love", "What-Is-Love"), ("What Is Love", "What Is Lovee"),
            ("What Is Love", "whatislove"), ("Don't Stop", "dont stop"),
            ("星光 (Live)", "星光"), ("星光【现场版】", "星光"), ("夏天的风 - 伴奏", "夏天的风"),
        ):
            with self.subTest(title=title, request=request):
                self.assertTrue(0 < score(title, request) < 1)
        self.assertGreater(score("浪人琵琶", "浪人枇杷"), score("浪人琵琶", "琵琶"))

    def test_short_common_unrelated_and_numeric_queries_are_not_guesses(self):
        for title, request in (
            ("浪人琵琶", "浪人情歌"), ("星光下", "星光"), ("小星星", "星星"),
            ("星光", "星空"), ("夏天的风", "风"), ("风", "夏天的风"), ("What Is Love", "is"),
            ("无关", ""), ("", ""), (None, "无关"), ("2002", "2003"), ("月光2", "月光"),
        ):
            with self.subTest(title=title, request=request):
                self.assertEqual(catalog.title_score(title, request), 0)

    def test_original_matches_beat_fuzzy_and_keep_versions(self):
        original = sources.Song(mock.Mock(), "夏天的风")
        live = replace(original, title="夏天的风（Live）")
        near = replace(original, title="夏天的凤")
        result = catalog.ordered_candidates([near, live, original], "夏天的风")
        self.assertEqual([s.title for s in result], [original.title, live.title])
        self.assertEqual([s.fuzzy for s in result], [False, True])
        similar = [replace(near, artist=str(i)) for i in range(7)]
        self.assertEqual(len(catalog.ordered_candidates(similar, original.title)), 5)


class FuzzySearchTests(TestCase):
    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(mock.patch.object(cover, "HOME", home))
        self.library = home / "songs"
        self.library.mkdir()
        self.local = sources.LocalLibrary()
        self.remote = mock.Mock()
        self.remote.name = "虚构曲库"
        self.remote.search.return_value = []
        self.enterContext(mock.patch.object(sources, "sources", return_value=(self.local, self.remote)))
        self.cancel = Event()

    def add(self, *names):
        for name in names:
            (self.library / name).touch()

    def test_local_formats_remain_distinct_and_exact_match_prevents_network(self):
        self.add("晴天.mp3", "晴天.wav", "歌手 - 晴天.flac", "歌手_晴天.mp3", "情天.aac")
        exact = sources.search("晴天", self.cancel)
        self.assertEqual([s.path.name for s in exact], ["晴天.mp3", "晴天.wav"])
        song, = sources.search(Order("晴天", "歌手"), self.cancel)
        self.assertFalse(catalog.requires_choice(song, Order("晴天", "歌手")))
        self.assertEqual(song.path.name, "歌手 - 晴天.flac")
        self.remote.search.assert_not_called()

    def test_only_one_candidate_per_file_and_all_nonstandard_names_need_choice(self):
        for filename in ("温岚-夏天的风", "01. 温岚_夏天的风（Live）", "温岚 — 夏天的风",
                         "夏天的风 - 温岚", "夏天的风（温岚）", "温岚 夏天的风",
                         "温岚《夏天的风》", "【温岚】夏天的风"):
            self.add(filename + ".mp3")
        order = Order("夏天的风", "温岚")
        songs = self.local.search(order.title, self.cancel, order.artist, all_versions=True)
        self.assertEqual(len({s.path for s in songs}), 8)
        self.assertEqual(len(songs), 8)
        for song in songs:
            self.assertEqual(song.artist, order.artist)
            self.assertTrue(song.fuzzy)
            self.assertTrue(catalog.requires_choice(song, order))

    def test_versions_and_instrumentals_never_start_automatically(self):
        self.add("夏天的风 - 伴奏.mp3", "纯音乐 - 夏天的风.wav", "Live - 夏天的风.mp3",
                 "温岚（现场版） - 夏天的风.flac", "夏天的风 (Instrumental).mp3")
        result = sources.search("夏天的风", self.cancel)
        self.assertEqual(len(result), 5)
        for song in result:
            self.assertTrue(song.fuzzy)
            self.assertTrue(catalog.requires_choice(song, Order("夏天的风")))
        for name in ("夏天的风（伴奏）", "夏天的风 纯音乐"):
            self.assertTrue(catalog.requires_choice(sources.Song(self.remote, name), Order(name)))

    def test_remote_exact_first_and_query_never_contains_local_metadata_or_lyrics(self):
        self.add("本地歌手_浪人琵琶.mp3")
        clip = Clip("lyric", lyric="只留在本机")
        order = Order("浪人琵", clip=clip)
        self.remote.search.return_value = [sources.Song(self.remote, "浪人琵", url="audio")]
        result = sources.search(order, self.cancel)
        self.remote.search.assert_called_once_with("浪人琵", self.cancel)
        self.assertEqual([s.fuzzy for s in result], [False, True])
        self.assertEqual(result[0].url, "audio")
        self.assertTrue(all(s.clip == clip for s in result))
        self.assertTrue(catalog.requires_choice(result[1], order))

    def test_remote_error_or_metadata_keeps_local_audio_and_cancel_still_interrupts(self):
        self.add("浪人琵琶.wav")
        self.remote.search.return_value = [sources.Song(self.remote, "浪人枇杷", discovery_only=True)]
        for error in (None, OSError("offline"), ValueError("未找到")):
            self.remote.search.side_effect = error
            song, = sources.search("浪人枇杷", self.cancel)
            self.assertTrue(song.path)
            self.assertTrue(song.fuzzy)
            self.assertFalse(song.discovery_only)
        self.remote.search.side_effect = InterruptedError
        with self.assertRaises(InterruptedError):
            sources.search("浪人枇杷", self.cancel)

    def test_online_fuzzy_dedup_audio_and_discovery_stay_separate(self):
        second = mock.Mock()
        second.name = "另一曲库"
        song = sources.Song(self.remote, "浪人琵琶", url="shared")
        info = sources.Song(second, "浪人枇杷", discovery_only=True)
        second.search.return_value = [info, replace(song, source=second)]
        self.remote.search.return_value = [song, replace(song, title="浪人情歌", url="unrelated")]
        match, = catalog.lookup([self.remote, second], "浪人枇杷", self.cancel)
        self.assertTrue(match.fuzzy)
        self.assertFalse(match.discovery_only)
        self.assertIs(match.source, self.remote)
        second.search.return_value = [replace(song, source=second, title="浪人枇杷")]
        exact, = catalog.lookup([self.remote, second], "浪人枇杷", self.cancel)
        self.assertFalse(exact.fuzzy)
        self.assertIs(exact.source, second)
        self.remote.search.return_value = [info]
        item, = sources.search("浪人琵琶", self.cancel)
        self.assertTrue(item.fuzzy and item.discovery_only)
