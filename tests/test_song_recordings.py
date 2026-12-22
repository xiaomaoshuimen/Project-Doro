"""只在临时目录生成测试录音，不读取本机曲库，也不启动播放器。"""
import hashlib
import json
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from services import cover, song_recordings as recordings
from tests.test_song_audio import encode


def recording(home, title="试音", stamp="20261222-201200", card=""):
    """生成一份只有 MP3 和质检报告的两秒成品，供重听测试复用。"""
    name = "Doro-" + title
    machine = "-" + str(card) if card else ""
    folder = Path(home) / "output" / f"{name}{machine}-{stamp}-deadbeef"
    folder.mkdir(parents=True)
    mp3 = folder / (name + ".mp3")
    raw = encode(samples=88200)
    mp3.write_bytes(raw)
    report = dict(rate=44100, seconds=2., mp3=dict(
        file=mp3.name, frames=88200, sha256=hashlib.sha256(raw).hexdigest()))
    (folder / "质检.json").write_text(json.dumps(report, ensure_ascii=False), "utf-8")
    return dict(folder=str(folder), mp3=str(mp3), audio=str(mp3.with_suffix(".wav")),
                dry=str(folder / (name + "-清唱.wav")))


class RecordingTests(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(cover, "HOME", self.home))
        self.output = recording(self.home)
        self.folder = Path(self.output["folder"])
        self.report = self.folder / "质检.json"
        self.mp3 = Path(self.output["mp3"])
        self.ref = recordings.capture(self.output)

    def test_catalog_and_available_never_open_audio(self):
        recording(self.home, title="曲名-3090", stamp="20261221-125000")
        cloud = recording(self.home, title="片段-试音", stamp="20270101-090200", card="4090")
        opened = []
        original = Path.open
        def observed(path, *args, **kwargs):
            opened.append(path.name)
            return original(path, *args, **kwargs)
        with patch.object(Path, "open", observed):
            items = recordings.catalog()
            self.assertTrue(recordings.available(self.ref))
            self.assertEqual(recordings.capture(cloud), items[0]["ref"])
        self.assertEqual({*opened}, {"质检.json"})
        self.assertEqual([s["title"] for s in items], ["片段-试音", "试音", "曲名-3090"])
        self.assertEqual(items[0]["detail"], "01/01 09:02 · 00:02")
        self.assertEqual(recordings.resolve(items[0]["ref"])["mp3"], cloud["mp3"])
        self.assertEqual(items[1]["ref"], self.ref)

    def test_round_trip_and_wav_fallback(self):
        ref = json.loads(json.dumps(self.ref))
        self.assertEqual(set(ref), {"folder", "mp3", "sha256"})
        self.assertEqual(ref["folder"], self.folder.name)
        self.assertEqual(ref["mp3"], self.mp3.name)
        files = recordings.resolve(ref)
        self.assertEqual(files["mp3"], files["audio"])
        self.assertEqual(files["mp3"], files["dry"])
        for key in ("audio", "dry"):
            Path(self.output[key]).write_bytes(b"local companion track")
        self.assertEqual(recordings.resolve(ref), self.output)

    def test_changed_or_missing_file_cannot_play(self):
        original = self.mp3.read_bytes()
        self.mp3.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        self.assertTrue(recordings.available(self.ref))
        with self.assertRaises(ValueError):
            recordings.resolve(self.ref)
        self.mp3.unlink()
        self.assertFalse(recordings.available(self.ref))
        self.assertFalse(recordings.catalog())
        with self.assertRaises(ValueError):
            recordings.capture(self.output)

    def test_digest_alone_cannot_pass_as_an_mp3(self):
        self.mp3.write_bytes(b"not music")
        report = json.loads(self.report.read_text("utf8"))
        report["mp3"]["sha256"] = hashlib.sha256(b"not music").hexdigest()
        self.report.write_text(json.dumps(report), "utf8")
        self.assertFalse(recordings.available(self.ref))
        with self.assertRaises(ValueError):
            recordings.resolve(recordings.capture(self.output))

    def test_reject_forged_refs_and_outputs(self):
        for ref in (None, [], {}, self.ref | {"url": "ignored"}, self.ref | {"sha256": []},
                    self.ref | {"folder": ".."}, self.ref | {"folder": str(self.folder)},
                    self.ref | {"folder": "Doro-../test-20261222-201200-deadbeef"},
                    self.ref | {"folder": r"\\share\output"}, self.ref | {"mp3": str(self.mp3)},
                    self.ref | {"mp3": "../secret.mp3"}, self.ref | {"mp3": "Doro-试音.mp3:data"}):
            with self.subTest(ref=ref):
                self.assertFalse(recordings.available(ref))
                with self.assertRaises(ValueError):
                    recordings.resolve(ref)
        for output in (None, {}, self.output | {"folder": self.home},
                       self.output | {"mp3": self.home / "unrelated.mp3"}):
            with self.assertRaises(ValueError):
                recordings.capture(output)

    def test_catalog_ignores_invalid_report_and_bad_folders(self):
        recording(self.home, "保留", card=3090)
        recording(self.home, "非法日期", stamp="20260231-201200")
        (self.folder.parent / "Doro-误选").mkdir()
        report = json.loads(self.report.read_text("utf8"))
        for change in (None, {"rate": 1}, {"seconds": float("nan")}, {"mp3": []},
                       {"mp3": report["mp3"] | {"frames": 1}},
                       {"mp3": report["mp3"] | {"file": "../其他.mp3"}},
                       {"mp3": report["mp3"] | {"sha256": "xyz"}}):
            self.report.write_text(json.dumps(report | change) if change else "{", "utf8")
            self.assertEqual([s["title"] for s in recordings.catalog()], ["保留"])
            self.assertFalse(recordings.available(self.ref))
        self.report.write_bytes(b" " * (512 * 1024) + json.dumps(report).encode())
        with self.assertRaises(ValueError):
            recordings.resolve(self.ref)

    def test_linked_file_not_playable(self):
        duplicate = self.home / "another.mp3"
        try:
            duplicate.hardlink_to(self.mp3)
        except OSError as exc:
            self.skipTest(str(exc))
        self.assertFalse(recordings.available(self.ref))
        self.assertFalse(recordings.catalog())
        with self.assertRaises(ValueError):
            recordings.resolve(self.ref)

    def test_reparse_points_are_rejected_before_reading(self):
        # 模拟 Windows 目录联接和文件链接，测试无需创建链接的系统权限。
        original = Path.lstat
        def attributes(path):
            if path == linked:
                return SimpleNamespace(st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return original(path)
        for linked in (self.home, self.folder.parent, self.folder, self.report, self.mp3):
            with self.subTest(linked=linked), patch.object(Path, "lstat", attributes):
                self.assertFalse(recordings.catalog())
                self.assertFalse(recordings.available(self.ref))
                with self.assertRaises(ValueError):
                    recordings.resolve(self.ref)
