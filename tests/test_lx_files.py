"""用临时目录和合成音频验证洛雪下载交接，不启动客户端。"""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
import wave

import av

from services import cover, lx_files as lx
from tests.test_music_features import tone


class LXFilesTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        home = root / "语音"
        home.mkdir()
        self.enterContext(patch.object(cover, "HOME", home))
        self.enterContext(patch.dict("os.environ", {"APPDATA": str(root)}))
        self.enterContext(patch.object(lx, "_STABLE", .03))
        self.enterContext(patch.object(lx, "_POLL", .01))
        self.config = root / "lx-music-desktop" / "LxDatas" / "config_v2.json"
        self.config.parent.mkdir(parents=True)
        self.folder = root / "下载"
        self.folder.mkdir()
        self.library = lx.Library(self.folder)
        self.cancel = Event()

    def configure(self, **updates):
        settings = {"download.enable": True, "download.savePath": str(self.folder),
                    "download.fileName": "歌名 - 歌手", "download.isSavePathGroupByListName": False,
                    "other": "不应出现"}
        self.config.write_text(json.dumps({"setting": settings | updates}), encoding="utf-8-sig")
        return lx.configured()

    def wav(self, name="春天 - 小雨.wav", hz=440):
        path = self.folder / name
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", ""))
            audio.writeframes(tone(hz))
        return path

    def flac(self, name, title, artist):
        with av.open(str(self.folder / name), "w", format="flac") as dest:
            dest.metadata.update(title=title, artist=artist)
            sound = dest.add_stream("flac", rate=16000)
            sound.codec_context.layout = "mono"
            frame = av.AudioFrame(format="s16", layout="mono", samples=16000)
            frame.sample_rate = 16000
            frame.planes[0].update(tone(440))
            dest.mux(sound.encode(frame))
            dest.mux(sound.encode())

    def test_settings(self):
        self.assertEqual(self.configure(), self.library)
        with self.assertRaisesRegex(ValueError, "开启下载"):
            self.configure(**{"download.enable": False})
        for folder in ("relative", "//host/share", str(self.folder / ".."), str(self.folder.anchor)):
            with self.subTest(folder=folder), self.assertRaisesRegex(ValueError, "本机下载目录"):
                self.configure(**{"download.savePath": folder})
        self.config.write_text("不应出现", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "^读不到洛雪的下载设置"):
            lx.configured()

    def test_exact_title_first_preserves_source_and_reuses_copy(self):
        path = self.wav()
        original = path.read_bytes()
        item = lx.lookup(self.library, "春天", "", self.cancel)
        self.assertEqual((item.track.title, item.track.artist), ("春天", "小雨"))
        self.assertEqual(item.track.path.name, "小雨 - 春天.wav")
        self.assertEqual(path.read_bytes(), original)
        self.assertTrue(lx.lookup(self.library, "春天", "小雨", self.cancel).duplicate)

    def test_artist_first_and_grouping(self):
        (self.folder / "歌单").mkdir()
        self.wav("歌单/小雨 - 春天.wav")
        self.assertIsNone(lx.lookup(self.library, "春天", "小雨", self.cancel))
        lib = self.configure(**{"download.fileName": "歌手 - 歌名", "download.isSavePathGroupByListName": True})
        self.assertEqual(lx.lookup(lib, "春天", "小雨", self.cancel).track.artist, "小雨")

    def test_title_only_and_conflicting_tags(self):
        self.flac("春天 - 小雨.flac", "春天 (Live)", "小雨")
        self.flac("春天 - 小秋.flac", "春天", "小风")
        self.assertIsNone(lx.lookup(self.library, "春天", "", self.cancel))
        self.flac("春天.flac", "春天", "小雨")
        self.assertIsNone(lx.lookup(self.library, "春天", "小雪", self.cancel))
        lib = self.configure(**{"download.fileName": "歌名"})
        self.assertEqual(lx.lookup(lib, "春天", "小雨", self.cancel).track.artist, "小雨")

    def test_versions_and_ambiguity(self):
        for name in ("春天 (Live) - 小雨.wav", "春天 - 小雨（伴奏）.wav", "春天里 - 小雨.wav", "春天 - 小雪.wav"):
            self.wav(name)
        self.assertIsNone(lx.lookup(self.library, "春天", "小雨", self.cancel))
        self.wav(hz=500)
        with self.assertRaisesRegex(ValueError, "指定歌手"):
            lx.lookup(self.library, "春天", "", self.cancel)
        self.assertEqual(lx.lookup(self.library, "春天", "小雨", self.cancel).track.artist, "小雨")

    def test_wait_for_stable_new_file_never_imports_existing_or_unrelated(self):
        old = self.wav("春天 - 小雪.wav")
        before = lx.snapshot(self.library, self.cancel)
        os.utime(old, (1_500_000_000, 1_500_000_000))
        self.wav("秋天 - 小雨.wav")
        self.wav("春天 - 小雪.tmp.wav")
        partial = self.wav("春天 - 小雨.wav.part")
        with self.assertRaisesRegex(ValueError, "还没等到"):
            lx.wait_import(self.library, before, "春天", "", self.cancel, timeout=.07)
        complete = self.folder / "春天 - 小雨.wav"
        content = partial.read_bytes()
        complete.write_bytes(content[:-400])
        with self.assertRaisesRegex(ValueError, "还没等到"):
            lx.wait_import(self.library, before, "春天", "", self.cancel, timeout=.07)
        complete.write_bytes(content)
        item = lx.wait_import(self.library, before, "春天", "", self.cancel, timeout=1)
        self.assertEqual(item.track.artist, "小雨")
        self.assertEqual(item.track.path.read_bytes(), content)

    def test_change_during_wait_starts_a_new_settling_period(self):
        path = self.wav()
        stable = {}
        now = 0
        with patch.object(lx, "monotonic", lambda: now):
            def poll():
                return lx._find(self.library, "春天", "", self.cancel, {}, stable)

            self.assertIsNone(poll())
            now = 1
            self.wav("春天 - 小雪.wav", hz=500)
            self.assertIsNone(poll())
            now = 2
            with self.assertRaisesRegex(ValueError, "指定歌手"):
                poll()
            self.assertTrue(path.exists())

    def test_does_not_read_links_or_files_being_written_on_windows(self):
        original = self.wav("别处.wav")
        (self.folder / "春天 - 小雨.wav").hardlink_to(original)
        self.assertIsNone(lx.lookup(self.library, "春天", "", self.cancel))
        if lx.os.name == "nt":
            with self.wav("春天 - 小雪.wav").open("ab"):
                self.assertIsNone(lx.lookup(self.library, "春天", "", self.cancel))

    def test_cancel(self):
        self.cancel.set()
        with self.assertRaises(InterruptedError):
            lx.lookup(self.library, "春天", "", self.cancel)
        with self.assertRaises(InterruptedError):
            lx.snapshot(self.library, self.cancel)
        with self.assertRaises(InterruptedError):
            lx.wait_import(self.library, {}, "春天", "", self.cancel)
