"""歌曲查询、时间轴、分析缓存与选段的集成。使用虚构曲目，不发送任何请求。"""
from dataclasses import replace
import unittest
from unittest.mock import patch
import wave

from services import (chorus, chorus_analysis, cover, netease, song_clips as clips,
                      song_requests as requests, song_sources as sources)
from tests import test_song_clips as fixture


class SmartChorus(unittest.TestCase):
    song_file = fixture.SongClipTests.song_file

    def setUp(self):
        fixture.SongClipTests.setUp(self)
        self.enterContext(patch.object(cover, "HOME", self.song.parent))
        self.song_file(fixture.tone(335) * 100)
        self.record = sources.Song(sources.LocalLibrary(), "星空", "小雨", path=self.song, seconds=50,
                                   clip=clips.Clip("chorus"), lyric_query=("星空", ""))
        self.net = self.enterContext(patch.object(netease.Netease, "search"))
        self.candidate = sources.Song(netease.Netease(), "星空", "小雨", track_id=1,
                                      discovery_only=True, seconds=50)
        self.net.return_value = [self.candidate]
        self.lrc = self.enterContext(patch.object(netease.Netease, "lyric", return_value="[00:12]星光"))
        self.analyze = self.enterContext(patch.object(chorus_analysis, "analyze", return_value=[
            {"start": start, "end": start + 7., "score": score, "method": "按重复歌词估计副歌"}
            for start, score in ((4., .63), (16., .9), (38., .78))
        ]))

    def pick(self, text="副歌", **changes):
        return chorus.select(self.song, requests.import_choice(text), self.cancel, song=replace(self.record, **changes))

    def test_time_and_ordinal_grammar(self):
        for text, seconds, n, natural in [
                ("唱胡66的《浪人琵琶》副歌", 25, 0, True),
                ("唱《浪人琵琶》的最后一段副歌", 25, -1, True),
                ("唱浪人琵琶的第二段副歌", 25, 2, True),
                ("唱《浪人琵琶》的第一段副歌25秒", 25, 1, False),
                ("唱30秒的《浪人琵琶》副歌", 30, 0, False),
                ("用洛雪唱胡66的《浪人琵琶》的最后一段副歌", 25, -1, True)]:
            order = requests.parse(text)
            self.assertEqual(order.title, "浪人琵琶")
            self.assertEqual((order.clip.seconds, order.clip.occurrence, order.clip.natural), (seconds, n, natural))

    def test_cache_is_shared_between_passes_without_resending_tags(self):
        self.assertEqual(self.pick()[:2], (16., 7.))
        self.assertEqual(self.pick("我想听最后一段副歌")[:2], (38., 7.))
        self.assertEqual(self.pick("第二段副歌25秒")[:2], (16., 25.))
        self.assertEqual(self.pick("第一段副歌")[:2], (4., 7.))
        with self.assertRaisesRegex(ValueError, "3 段"):
            self.pick("第四段副歌")
        self.net.assert_called_once_with("星空", self.cancel, "")
        self.lrc.assert_called_once()
        self.analyze.assert_called_once()
        self.assertEqual(self.analyze.call_args.args[1][0][0], 12)

    def test_version_and_timeline_invalidation(self):
        self.pick()
        for stamp in (3, 5):
            self.lyrics.write_text(f"[00:0{stamp}]新词", encoding="utf8")
            self.pick()
            self.assertEqual(self.analyze.call_args.args[1][0][0], stamp)
        self.song_file(fixture.tone(420)*102)
        self.pick()
        self.assertEqual(self.analyze.call_count, 4)
        self.net.assert_called_once()

    def test_reject_wrong_singer_duration_and_ambiguous_versions(self):
        for alternatives in ([replace(self.candidate, artist="别人")], [replace(self.candidate, seconds=45)],
                             [self.candidate, replace(self.candidate, track_id=2)]):
            self.net.return_value = alternatives
            self.pick()
        self.lrc.assert_not_called()
        self.assertEqual(self.analyze.call_args.args[1], [])

    def test_dragged_and_fuzzy_sources_stay_local(self):
        self.pick(lyric_query=None)
        self.pick(fuzzy=True)
        self.pick(lyric_query=("别的歌", ""))
        self.net.assert_not_called()
        self.assertEqual(self.analyze.call_args.args[1], [])

    def test_network_offline_then_recovers(self):
        self.net.side_effect = ValueError("offline")
        self.pick()
        self.assertEqual(self.analyze.call_args.args[1], [])
        self.net.side_effect = None
        self.pick()
        self.assertEqual(self.analyze.call_args.args[1], [(12., "星光", False)])

    def test_stop_early_and_do_not_prepare_full_track(self):
        self.analyze.return_value = []
        with self.assertRaisesRegex(ValueError, "起止时间"):
            sources.prepare(self.record, self.cancel)
        self.assertFalse(list((cover.HOME / "temp").iterdir()))
        self.cancel.set()
        with self.assertRaises(InterruptedError):
            self.pick()

    def test_natural_length_fade_and_no_temporary_files(self):
        prepared = sources.prepare(self.record, self.cancel)
        try:
            self.assertEqual(prepared.section[:2], (16., 7.))
            with wave.open(str(prepared.path)) as wav:
                samples = memoryview(wav.readframes(wav.getnframes())).cast("h")
                self.assertEqual(samples[0], 0)
                self.assertEqual(samples[-1], 0)
                self.assertGreater(max(samples), 10000)
        finally:
            prepared.close()
        self.assertFalse(prepared.path.exists())
