"""只用模拟的公开作品响应和临时音频，验证自动入库授权、版本和质量。"""
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

import av

from services import (ccmixter, cover, jamendo, music_experience, open_song,
                      openverse, song_sources)
from tests import test_openverse


def mp3(bitrate):
    output = BytesIO()
    with av.open(output, "w", format="mp3") as dest:
        stream = dest.add_stream("libmp3lame", rate=44100)
        stream.codec_context.layout = "mono"
        stream.codec_context.bit_rate = bitrate
        frame = av.AudioFrame(format="s16", layout="mono", samples=44100)
        frame.sample_rate = 44100
        frame.planes[0].update((b"\x02\x10" * 25 + b"\x02\xf0" * 25) * 882)
        dest.mux(stream.encode(frame))
        dest.mux(stream.encode())
    return output.getvalue()


class OpenSongTests(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(cover, "HOME", self.home))
        self.cancel = Event()
        self.title = "Twinkle Twinkle Little Star - sung with full lyrics"
        self.artist = "Artist"
        self.data = test_openverse.audio()
        self.page = test_openverse.page(self.data)
        self.commons = openverse.WikimediaCommons()
        self.jamendo = jamendo.Jamendo("fake")
        self.sources = self.enterContext(patch.object(song_sources, "sources", return_value=(self.commons,)))
        self.request = self.enterContext(patch.object(openverse, "build_opener")).return_value.open
        self.enterContext(patch.object(openverse._Pace, "wait"))
        self.jamendo_query = self.enterContext(patch.object(self.jamendo, "_query", return_value=[]))
        self.jamendo_read = self.enterContext(patch.object(jamendo, "_read"))

    def find(self, **options):
        return open_song.find(self.title, self.artist, self.cancel, **options)

    def test_cc0_rechecks_then_imports_and_cleans_up(self):
        self.request.side_effect = [test_openverse.wiki(self.page), test_openverse.wiki(self.page),
                                    test_openverse.response(self.data, "audio/wav")]
        item = self.find(seconds=1, quality="320K")
        self.assertEqual(item.track.artist, self.artist)
        self.assertEqual(item.track.title, self.title)
        self.assertEqual(item.track.path.read_bytes(), self.data)
        self.assertEqual(self.request.call_count, 3)
        self.assertFalse(list((self.home / "temp").iterdir()))
        self.assertEqual(music_experience.get_track_info(item.track.path, item.stamp),
                         dict(source="Wikimedia Commons", bitrate=256000))

    def test_license_changed_without_download_and_no_temporary_files(self):
        other = test_openverse.page(self.data, LicenseShortName="CC BY 4.0",
                                   LicenseUrl="https://creativecommons.org/licenses/by/4.0/")
        self.request.side_effect = [test_openverse.wiki(self.page), test_openverse.wiki(other)]
        self.assertIsNone(self.find())
        self.assertEqual(self.request.call_count, 2)
        self.assertFalse(list((self.home / "temp").iterdir()))
        self.assertFalse((self.home / "songs").exists())

    def test_disallows_unverified_or_ambiguous_songs_before_download(self):
        base = self.commons._track(self.page, self.title)
        with patch.object(self.commons, "search") as search, patch.object(self.commons, "prepare") as prepare:
            for changes in (dict(title="Different"), dict(artist="Other"), dict(album="Another"),
                            dict(license=open_song._CC0 + ".invalid"), dict(discovery_only=True),
                            dict(fuzzy=True), dict(duration="3:10"), dict(license="https://creativecommons.org/licenses/by/4.0/")):
                search.return_value = [replace(replace(base, album="Expected"), **changes)]
                with self.subTest(changes):
                    self.assertIsNone(self.find(seconds=1, album="Expected"))
            search.return_value = [base, replace(base, page="https://example.invalid/alternate")]
            self.assertIsNone(self.find())
            prepare.assert_not_called()

    def test_rejects_missing_singer_and_does_not_contact_discovery_sources(self):
        ov, mix = openverse.Openverse(), ccmixter.CCMixter()
        self.sources.return_value = (ov, mix)
        with patch.object(mix, "search") as search_mix, patch.object(ov, "search") as search_ov:
            self.assertIsNone(self.find())
            search_ov.assert_not_called()
            search_mix.assert_not_called()
        self.sources.return_value = (self.commons,)
        self.assertIsNone(open_song.find("歌名", "", self.cancel))
        self.assertIsNone(open_song.find("D:/private.wav", self.artist, self.cancel))
        self.assertIsNone(self.find(quality="unknown"))
        self.assertIsNone(self.find(quality="320K", seconds=float("nan")))
        self.request.assert_not_called()

    def test_cancelled_search_exits_immediately(self):
        self.sources.return_value = self.commons, self.jamendo

        def interrupt(*_):
            self.cancel.set()
            raise TimeoutError

        with patch.object(self.commons, "search", side_effect=interrupt), patch.object(music_experience, "record") as record:
            with self.assertRaises(InterruptedError):
                self.find()
            record.assert_not_called()
        self.jamendo_query.assert_not_called()

    def test_ranked_jamendo_rechecks_and_honors_required_bitrate(self):
        if "libmp3lame" not in av.codecs_available:
            self.skipTest("需要 MP3 编码器")
        self.sources.return_value = self.commons, self.jamendo
        music_experience.record("Jamendo", "success", 5)
        row = dict(id="123", name=self.title, artist_name=self.artist, license_ccurl=open_song._CC0 + "/",
                   duration=1, musicinfo={"vocalinstrumental": "vocal"}, album_name="Shared Album",
                   audiodownload_allowed=True, audiodownload="https://prod-1.storage.jamendo.com/download/track/123/mp32/")
        self.jamendo_query.return_value = [row]
        with patch.object(self.commons, "search", return_value=[]) as search_commons:
            low = mp3(128000)
            self.jamendo_read.side_effect = lambda url, cancel, out: out.write(low)
            self.assertIsNone(self.find(quality="320K", album="Shared Album"))
            self.assertEqual(self.jamendo_query.call_count, 2)
            self.assertFalse((self.home / "songs").exists())
            search_commons.assert_called_once()
            search_commons.reset_mock()
            high = mp3(320000)
            self.jamendo_read.side_effect = lambda url, cancel, out: out.write(high)
            item = self.find(quality="320K", album="Shared Album")
            search_commons.assert_not_called()
            self.assertEqual(item.track.path.read_bytes(), high)
            self.assertEqual(music_experience.get_track_info(item.track.path, item.stamp),
                             dict(source="Jamendo", bitrate=320000))
            self.assertFalse(list((self.home / "temp").iterdir()))
