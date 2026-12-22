"""多平台检索的边界。仅用假平台和临时曲库。"""
from dataclasses import replace
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase, mock, skipUnless
from urllib.parse import parse_qs, urlsplit

from services import cover, song_catalog as catalog, song_sources as sources
from services.song_requests import Order, Clip


def platform(name):
    source = mock.Mock()
    source.name = name
    source.search.return_value = []
    return source


class CatalogTests(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(mock.patch.object(cover, "HOME", self.home))
        (self.home / "cover-profile.json").touch()
        self.library = self.home / "songs"
        self.library.mkdir()
        self.cancel = Event()
        self.a, self.b, self.c = [platform(name) for name in ("A", "B", "C")]
        self.track = sources.Song(self.a, "星光", "小雨", url="https://example.org/star")

    def test_parallel_dedupe_priority_and_one_source_offline(self):
        done = Event()
        def first(title, cancel):
            if not done.wait(1):
                return []
            return [self.track, replace(self.track, title="无关", url="other")]
        def second(title, cancel):
            done.set()
            return [replace(self.track, source=self.b), replace(
                self.track, source=self.b, title="星光（翻唱版）", url="cover")]
        self.a.search.side_effect = first
        self.b.search.side_effect = second
        self.c.search.side_effect = OSError("offline")
        one, two = catalog.lookup([self.a, self.b, self.c], "星光", self.cancel)
        self.assertIs(one, self.track)
        self.assertEqual(two.url, "cover")
        self.assertFalse(catalog.requires_choice(one, Order("星光")))
        for order in [Order("星光", artist="别人"), Order("星光", shared=True), Order("星光", search_only=True)]:
            self.assertTrue(catalog.requires_choice(one, order))
        self.assertTrue(catalog.requires_choice(two, Order("星光")))

    def test_only_title_sent_and_info_never_prepared(self):
        self.a.search.return_value = [replace(self.track, discovery_only=True, url="")]
        order = Order("星光", "小雨", Clip("lyric", lyric="本地定位"))
        with mock.patch.object(sources, "sources", return_value=(sources.LocalLibrary(), self.a, self.b)):
            song, = sources.search(order, self.cancel)
        for item in (self.a, self.b):
            item.search.assert_called_once_with("星光", mock.ANY)
        self.assertEqual(song.clip, order.clip)
        with self.assertRaisesRegex(ValueError, "曲目信息"):
            sources.prepare(song, self.cancel)
        self.a.prepare.assert_not_called()

    def test_cancel_marks_all_running_providers_and_discards_results(self):
        def stop(title, cancel):
            self.cancel.set()
            return [self.track]
        self.a.search.side_effect = stop
        with self.assertRaises(InterruptedError):
            catalog.lookup([self.a, self.b], "星光", self.cancel)
        self.assertTrue(self.a.search.call_args.args[1].is_set())

    def test_local_version_search_artist_and_lyrics_cache(self):
        for stem in ("星光", "小雨 - 星光", "小云 - 星光", "星光 (Live)"):
            (self.library / (stem + ".wav")).touch()
        with mock.patch.object(sources, "lookup") as online:
            self.assertEqual(len(sources.search(Order("星光", search_only=True), self.cancel)), 4)
            track, = sources.search(Order("星光", "小云"), self.cancel)
            self.assertEqual(track.artist, "小云")
            online.assert_not_called()
        clip = replace(track, clip=Clip("chorus"))
        before = clip.cache_key()
        self.assertNotEqual(before, track.cache_key())
        self.assertNotEqual(before, replace(track, clip=Clip("range", 25, 42)).cache_key())
        track.path.with_suffix(".lrc").write_text("[00:42.00]副歌", encoding="utf8")
        self.assertNotEqual(before, clip.cache_key())

    def test_online_timeline_requires_compatible_local_recording(self):
        path = self.library / "星光.wav"
        path.touch()
        recording = replace(self.track, path=path, clip=Clip("chorus"))
        metadata = replace(self.track, track_id=12, seconds=30, discovery_only=True)
        sheet = sources.Lyrics(metadata, "[00:11.00]第一行")
        with mock.patch("services.song_clips.duration", return_value=30.1) as seconds:
            self.assertTrue(sheet.matches(recording))
            self.assertTrue(sheet.matches(replace(recording, artist="")))
            self.assertFalse(sheet.matches(replace(recording, title="星光 (Live)")))
            self.assertFalse(sheet.matches(replace(recording, artist="另一个人")))
            self.assertFalse(sheet.matches(self.track))
            self.assertNotEqual(recording.cache_key(), replace(recording, timeline=sheet).cache_key())
            seconds.return_value = 66
            self.assertFalse(sheet.matches(recording))
            seconds.return_value = 0
            self.assertFalse(sheet.matches(recording))
            seconds.return_value = 30
            path.with_suffix(".lrc").write_text("[00:12.00]本机时间", encoding="utf-8")
            self.assertFalse(sheet.matches(recording))
            self.assertEqual(recording.cache_key(), replace(recording, timeline=sheet).cache_key())

    @skipUnless(os.name == "nt", "Windows 简繁转换")
    def test_traditional_and_simplified_match(self):
        self.assertEqual(catalog.key("夏天的風"), catalog.key("夏天的风"))
        self.assertIn("夏天的風", catalog.variants("夏天的风"))

    def test_musicbrainz_canonical_page_only(self):
        uid = "aaaaaaaa-1111-1111-1111-aaaaaaaaaaaa"
        data = {"title": "星光", "artist-credit": [{"name": "小雨"}], "id": uid}
        records = [data, data | {"id": "../unsafe"}, data | {"title": "星光下"}]
        with mock.patch.object(catalog, "build_opener") as opener:
            http = opener.return_value.open
            http.return_value = BytesIO(json.dumps({"recordings": records}).encode())
            song, = catalog.MusicBrainz().search("星光", self.cancel)
            url = urlsplit(http.call_args.args[0].full_url)
            self.assertEqual(url.hostname, "musicbrainz.org")
            self.assertIn("星光", parse_qs(url.query)["query"][0])
        self.assertEqual(song.page, "https://musicbrainz.org/recording/" + uid)
        self.assertTrue(song.discovery_only)
        self.assertFalse(song.url)
