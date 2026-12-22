"""仅使用内存中的公开曲目结构和合成音轨，不联网、不播放。"""
from dataclasses import replace
from email.message import Message
import hashlib
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
import wave

import av

from services import openverse as ov
from services.song_sources import Song


OV_RECORD = dict(
    title="What Is Love", category="music", creator="Melanie Ungar",
    foreign_landing_url="https://www.jamendo.com/track/1204669",
    duration=212000, source="jamendo", license="by", license_version="3.0",
    license_url="https://creativecommons.org/licenses/by/3.0/", tags=[{"name": "vocal"}],
    url="https://example.invalid/preview.mp3", mature=False,
)


def audio():
    stream = BytesIO()
    with wave.open(stream, "wb") as sink:
        sink.setparams((1, 2, 16000, 0, "NONE", ""))
        sink.writeframes((b"\x02\x10" * 16 + b"\x02\xf0" * 16) * 500)
    return stream.getvalue()


def page(data, ext="wav", **fields):
    values = dict(
        Artist='<a href="/wiki/User:Artist">Artist</a>', LicenseShortName="CC0",
        LicenseUrl="http://creativecommons.org/publicdomain/zero/1.0/deed.en",
        Categories="CC-Zero|Audio files of a cappella music", Restrictions="",
        ImageDescription="Sung version of the song.",
    )
    name = f"Twinkle Twinkle Little Star - sung with full lyrics.{ext}"
    info = dict(
        size=len(data), duration=1, mime="audio/wav" if ext == "wav" else "application/ogg",
        url=ov._FILES + "4/4f/" + name.replace(" ", "_") + "?utm_source=commons.wikimedia.org",
        sha1=hashlib.sha1(data, usedforsecurity=False).hexdigest(),
        extmetadata={k: {"value": v} for k, v in (values | fields).items()},
    )
    return dict(ns=6, title="File:" + name, imageinfo=[info])


def response(data, mime="application/json"):
    stream = BytesIO(data if isinstance(data, bytes) else json.dumps(data).encode())
    stream.status = 200
    stream.headers = Message()
    stream.headers["Content-Type"] = mime
    return stream


def wiki(row):
    return response({"query": {"pages": [row]}})


class AudioPlatformTests(unittest.TestCase):
    def setUp(self):
        self.cancel = Event()
        self.commons = ov.WikimediaCommons()
        self.openverse = ov.Openverse()
        self.title = "Twinkle Twinkle Little Star"
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.request = self.enterContext(patch.object(ov, "build_opener")).return_value.open
        self.enterContext(patch.object(ov._Pace, "wait"))
        self.data = audio()

    def test_openverse_links_only_exact_and_vocal_variants(self):
        row = OV_RECORD
        alt = row | dict(source="freesound", foreign_landing_url="https://freesound.org/people/A/sounds/9/",
                         tags=[], title="What Is Love (acapella)", license="cc0",
                         license_url="https://creativecommons.org/publicdomain/zero/1.0/")
        self.request.return_value = response({"results": [row, alt, row, row | dict(title="Whatever")]})
        matches = self.openverse.search("what is love", self.cancel)
        self.assertEqual([r.title for r in matches], [row["title"], alt["title"]])
        self.assertEqual(matches[0].duration, "3:32")
        self.assertTrue(all(s.discovery_only and not s.url for s in matches))
        request = urlsplit(self.request.call_args.args[0].full_url)
        self.assertEqual(request.netloc, "api.openverse.org")
        params = parse_qs(request.query)
        self.assertEqual(params["title"], ["what is love"])
        self.assertEqual(params["license"], ["by,cc0"])
        with self.assertRaises(ValueError):
            self.openverse.prepare(matches[0], self.folder, self.cancel)
        self.request.assert_called_once()

    def test_openverse_filters_non_music_and_untrusted_metadata(self):
        bad = [dict(source="unknown"), dict(foreign_landing_url="https://www.jamendo.com.evil/track/9"),
               dict(duration=None), dict(duration=601000), dict(category="podcast"), dict(mature=True),
               dict(tags=[]), dict(tags=[{"name": "instrumental"}, {"name": "vocal"}]),
               dict(license="by-nc"), dict(license_url="https://creativecommons.org/licenses/by-nd/3.0/"),
               dict(creator=""), dict(license_version="4.0")]
        self.request.return_value = response({"results": [OV_RECORD | change for change in bad]})
        self.assertFalse(self.openverse.search(OV_RECORD["title"], self.cancel))

    def test_commons_search_recheck_and_download(self):
        record = page(self.data)
        self.request.side_effect = [wiki(record), wiki(record), response(self.data, "audio/x-wav")]
        song, = self.commons.search(self.title, self.cancel)
        self.assertIn("sung with full lyrics", song.title)
        self.assertIn("Artist", song.credit())
        self.assertNotIn("utm_source", song.url)
        self.assertFalse(song.discovery_only)
        path = self.commons.prepare(song, self.folder, self.cancel)
        self.assertEqual(path.read_bytes(), self.data)
        search, verify, audio_url = [urlsplit(call.args[0].full_url) for call in self.request.call_args_list]
        self.assertEqual(search.netloc, "commons.wikimedia.org")
        self.assertEqual(parse_qs(verify.query)["titles"], [record["title"].replace(" ", "_")])
        self.assertEqual(audio_url.netloc, "upload.wikimedia.org")
        self.assertFalse(audio_url.query)

    def test_commons_ogg_and_cc_by_accepted_with_matching_origin(self):
        track = self.commons._track(page(self.data, "ogg", LicenseShortName="CC BY 4.0",
                                         LicenseUrl="https://creativecommons.org/licenses/by/4.0/"), self.title)
        self.assertIsInstance(track, Song)
        self.assertIn("by/4.0/", track.license)
        self.assertTrue(track.url.endswith(".ogg"))

    def test_verified_ogg_decodes_offline(self):
        if "libopus" not in av.codecs_available:
            self.skipTest("本机没有 Opus 编码器")
        buffer = BytesIO()
        with av.open(buffer, "w", format="ogg") as dest:
            output = dest.add_stream("libopus", rate=48000)
            output.codec_context.layout = "mono"
            for i in range(50):
                frame = av.AudioFrame(format="s16", layout="mono", samples=960)
                frame.sample_rate = 48000
                frame.pts = 960 * i
                frame.planes[0].update((b"\x02\x10" * 24 + b"\x02\xf0" * 24) * 20)
                dest.mux(output.encode(frame))
            dest.mux(output.encode())
        data = buffer.getvalue()
        record = page(data, "ogg")
        song = self.commons._track(record, self.title)
        self.request.side_effect = [wiki(record), response(data, "application/ogg")]
        path = self.commons.prepare(song, self.folder, self.cancel)
        self.assertEqual(path.suffix, ".ogg")
        self.assertEqual(path.read_bytes(), data)

    def test_commons_rejects_licensing_and_instrumental_conflicts(self):
        for change in [dict(LicenseShortName="CC BY-SA 4.0"), dict(Artist=""),
                       dict(LicenseUrl="https://creativecommons.org.evil/publicdomain/zero/1.0/"),
                       dict(ImageDescription="instrumental"), dict(Restrictions="trademark")]:
            self.assertIsNone(self.commons._track(page(self.data, **change), self.title))
        for change in [dict(url="https://upload.wikimedia.org.fake/4/4f/song.wav"),
                       dict(url=ov._FILES + "4/4f/%2e%2e%2fsong.wav"), dict(url=ov._FILES + "4/4f/other.wav"),
                       dict(mime="text/html"), dict(size=True), dict(duration=601), dict(sha1="")]:
            record = page(self.data)
            record["imageinfo"][0].update(change)
            self.assertIsNone(self.commons._track(record, self.title))
        self.request.assert_not_called()

    def test_commons_revalidates_author_and_license_before_fetch(self):
        song = self.commons._track(page(self.data), self.title)
        self.request.side_effect = [wiki(page(self.data, Artist="B")), wiki(page(self.data, LicenseUrl=""))]
        with self.assertRaises(ValueError):
            self.commons.prepare(replace(song, url=song.url + "?bad=1"), self.folder, self.cancel)
        for _ in range(2):
            with self.assertRaises(ValueError):
                self.commons.prepare(song, self.folder, self.cancel)
        self.assertEqual(self.request.call_count, 2)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_bad_audio_never_reaches_cover(self):
        for payload, given in [(self.data, self.data[:-1]), (self.data, b"x" * len(self.data)),
                               (b"not audio", b"not audio")]:
            record = page(payload)
            song = self.commons._track(record, self.title)
            self.request.side_effect = [wiki(record), response(given, "audio/wav")]
            with self.assertRaises(ValueError):
                self.commons.prepare(song, self.folder, self.cancel)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_cancellation_and_rate_limit(self):
        self.cancel.set()
        for service in self.openverse, self.commons:
            with self.assertRaises(InterruptedError):
                service.search("song", self.cancel)
        self.request.assert_not_called()
        self.cancel.clear()
        self.request.side_effect = HTTPError(ov._OPENVERSE, 429, "slow down", {"Retry-After": "50"}, BytesIO())
        with patch.object(ov._OV_PACE, "defer") as later, self.assertRaises(ValueError):
            self.openverse.search("song", self.cancel)
        later.assert_called_once_with("50")
        self.request.assert_called_once()
        self.assertIsNone(ov._NoRedirect().redirect_request(None))
