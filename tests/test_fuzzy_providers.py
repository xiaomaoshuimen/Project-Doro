"""仅用离线候选验证相似曲名不会跳过授权、来源和人声检查。"""
from dataclasses import replace
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from services import ccmixter, netease, openverse
from services.song_catalog import requires_choice
from services.song_requests import Order
from tests.test_netease import track
from tests.test_openverse import OV_RECORD, page
from tests.test_song_sources import TRACK


class FuzzyProviderTests(TestCase):
    def setUp(self):
        self.cancel = Event()
        for provider in (ccmixter, netease, openverse):
            self.enterContext(patch.object(provider, "build_opener", side_effect=AssertionError("不应联网")))

    def test_netease_proposes_but_does_not_look_up_lyrics(self):
        data = {"result": {"songs": [track("夏天的风"), track("月亮", track_id=71)]}}
        with patch.object(netease, "_query", return_value=data) as query:
            song, = netease.Netease().search("夏天的凤", self.cancel)
        self.assertTrue(song.discovery_only and song.fuzzy)
        self.assertEqual((song.track_id, song.title), (42, "夏天的风"))
        query.assert_called_once()
        self.assertEqual(query.call_args.kwargs["s"], "夏天的凤")

    def test_netease_exact_outranks_similar_in_already_queried_artist_page(self):
        rows = [track("夏天的凤"), track("夏天的风", artist="小云", artist_id=2, track_id=1)]
        replies = [{"result": {"songs": rows}}, {"songs": [track("夏天的风", track_id=2)]}]
        with patch.object(netease, "_query", side_effect=replies) as query:
            song, = netease.Netease().search("夏天的风", self.cancel, "小雨")
        self.assertFalse(song.fuzzy)
        self.assertEqual(song.track_id, 2)
        self.assertEqual(query.call_count, 2)

    def test_ccmixter_details_still_checked_and_id_lookup_unchanged(self):
        row = TRACK | dict(upload_name="What Is Love")
        title = "What Is Lovee"
        provider = ccmixter.CCMixter()
        with patch.object(ccmixter, "_query", side_effect=[[row], [row], [row]]) as query:
            song, = provider.search(title, self.cancel)
            self.assertTrue(song.fuzzy)
            self.assertTrue(requires_choice(song, Order(title)))
            by_id, = provider.search("ccMixter 42", self.cancel)
            self.assertFalse(by_id.fuzzy)
            self.assertEqual(query.call_count, 3)
        for bad in ({"upload_tags": "instrumental,vocals"}, {"upload_name": "Different"},
                    {"files": []}, {"license_url": "https://creativecommons.org/licenses/by-nd/4.0/"}):
            with patch.object(ccmixter, "_query", side_effect=[[row], [row | bad]]), self.assertRaises(ValueError):
                provider.search(title, self.cancel)

    def test_ccmixter_keeps_exact_id_in_single_bounded_details_request(self):
        near = [dict(upload_id=i, upload_name="What-Is-Love") for i in range(1, 25)]
        exact = TRACK | dict(upload_name="What Is Love")
        with patch.object(ccmixter, "_query", side_effect=[near + [exact], [exact]]) as query:
            song, = ccmixter.CCMixter().search("What Is Love", self.cancel)
        self.assertFalse(song.fuzzy)
        ids = query.call_args.kwargs["ids"].split(",")
        self.assertEqual(ids[0], "42")
        self.assertLessEqual(len(ids), 20)
        self.assertEqual(query.call_count, 2)

    def test_openverse_only_suggests_licensed_vocals_as_metadata(self):
        rows = [OV_RECORD, OV_RECORD | dict(license="by-nc", foreign_landing_url="https://www.jamendo.com/track/7"),
                OV_RECORD | dict(tags=[], foreign_landing_url="https://www.jamendo.com/track/9")]
        with patch.object(openverse, "_fetch", return_value=dict(results=rows)) as fetch:
            song, = openverse.Openverse().search("What-Is-Love", self.cancel)
        self.assertTrue(song.fuzzy and song.discovery_only)
        self.assertFalse(song.url)
        fetch.assert_called_once()

    def test_commons_suggestion_requires_choice_and_revalidation(self):
        title = "Twinkle Twinkle Little Starr"
        record = page(b"data")
        rows = [record, page(b"data", LicenseShortName="CC BY-ND 4.0"), page(b"data", Restrictions="restricted")]
        source = openverse.WikimediaCommons()
        with patch.object(openverse, "_wiki", side_effect=[rows, [record]]) as lookup:
            song, = source.search(title, self.cancel)
            self.assertTrue(song.fuzzy)
            self.assertTrue(requires_choice(song, Order(title)))
            with self.assertRaises(ValueError):
                source.prepare(replace(song, title=title), None, self.cancel)
            self.assertEqual(lookup.call_count, 2)
