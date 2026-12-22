"""只在临时目录生成测试录音，不读取本机曲库，也不启动播放器。"""
import hashlib
import json
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from services import cover, song_catalog, song_recordings as recordings
from tests.test_song_audio import encode


def recording(home, title="试音", stamp="20261222-201200", card="", *, seconds=2., trial=False):
    """生成一份只有 MP3 和质检报告的临时成品，供重听测试复用。"""
    name = "Doro-" + title
    if trial:
        name += "-试唱"
    machine = "-" + str(card) if card else ""
    folder = Path(home) / "output" / f"{name}{machine}-{stamp}-deadbeef"
    folder.mkdir(parents=True)
    mp3 = folder / (name + ".mp3")
    frames = round(seconds * 44100)
    raw = encode(samples=frames)
    mp3.write_bytes(raw)
    report = dict(rate=44100, seconds=seconds, mp3=dict(
        file=mp3.name, frames=frames, sha256=hashlib.sha256(raw).hexdigest()))
    if trial:
        report.update(kind="trial", title=title)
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

    def test_imported_trial_is_visible_and_only_opened_on_resolve(self):
        trial = recording(self.home, "浪人琵琶", seconds=7.2, trial=True)
        ref = recordings.capture(trial)
        self.assertEqual(ref["mp3"], "Doro-浪人琵琶-试唱.mp3")
        expected = dict(title="浪人琵琶", detail="试唱 · 7.2 秒", ref=ref)
        with patch.object(hashlib, "file_digest", side_effect=AssertionError), \
                patch.object(recordings.song_audio, "check_download", side_effect=AssertionError):
            self.assertIn(expected, recordings.catalog())
            self.assertEqual(recordings.find_recordings("浪人琵琶", Event()), [expected])
            self.assertTrue(recordings.available(ref))
        self.assertEqual(recordings.resolve(ref)["mp3"], trial["mp3"])

    def test_report_cannot_relabel_another_song_as_trial(self):
        trial = recording(self.home, "原曲", trial=True)
        target = Path(trial["folder"]) / "质检.json"
        report = json.loads(target.read_text("utf8"))
        ref = recordings.capture(trial)
        for wrong in ("另一首", "", " 原曲", None, ["原曲"]):
            with self.subTest(wrong=wrong):
                target.write_text(json.dumps(report | {"title": wrong}), "utf8")
                self.assertFalse(recordings.available(ref))
                self.assertFalse(recordings.find_recordings("另一首", Event()))
                self.assertEqual([row["title"] for row in recordings.catalog()], ["试音"])
        normal = json.loads(self.report.read_text("utf8"))
        self.report.write_text(json.dumps(normal | {"title": "另一首"}), "utf8")
        self.assertFalse(recordings.find_recordings("另一首", Event()))
        self.assertEqual(recordings.catalog()[0]["title"], "试音")
        self.report.write_text(json.dumps(normal | {"title": "试音", "kind": "trial"}), "utf8")
        self.assertFalse(recordings.catalog())

    def test_same_singer_and_full_recording_first_then_latest_clips(self):
        full = recording(self.home, "甲 - 夏天的风", stamp="20261201-121314")
        early = recording(self.home, "甲-夏天的风-片段", stamp="20261206-123000")
        late = recording(self.home, "片段-甲 - 夏天的风", stamp="20261207-123000", card=3090)
        recording(self.home, "乙 - 夏天的风", stamp="20261221-090000")
        recording(self.home, "夏天的风", trial=True)
        rows = recordings.find_recordings("夏天的风", Event(), "甲")
        self.assertEqual([row["ref"] for row in rows], list(map(recordings.capture, [full, late, early])))
        self.assertTrue(all(row["artist"] == "甲" and row["title"] == "夏天的风" for row in rows))
        self.assertEqual([row["detail"] for row in rows], ["旧录音 · 00:02", "片段 · 00:02", "片段 · 00:02"])
        self.assertEqual(recordings.find_recordings("夏天的风", Event())[0]["artist"], "乙")
        self.assertEqual(recordings.find_recordings("夏天的枫", Event(), "甲")[0], rows[0])
        self.assertEqual(recordings.find_recordings("完全不同", Event()), [])

    def test_exact_match_beats_similar_title_and_preserves_hyphens(self):
        recording(self.home, "日光-月光")
        recording(self.home, "日光-月光", trial=True)
        recording(self.home, "歌手 - 日光-夕阳（副歌）")
        def score(name, requested):
            self.assertEqual(requested, "日光-月光")
            return {"日光-月光": 1., "日光-夕阳": .8}.get(name, 0)

        with patch.object(song_catalog, "title_score", side_effect=score):
            rows = recordings.find_recordings("日光-月光", Event())
        self.assertEqual([row["title"] for row in rows], ["日光-月光", "日光-月光", "日光-夕阳"])
        self.assertNotIn("artist", rows[0])
        self.assertEqual(rows[-1]["artist"], "歌手")
        self.assertEqual(rows[1]["detail"], "试唱 · 2.0 秒")

    def test_version_suffix_is_not_a_singer_and_missing_library_yields_no_candidate(self):
        recording(self.home, "晚风-Live")
        result, = recordings.find_recordings("晚风", Event())
        self.assertEqual(result["title"], "晚风-Live")
        self.assertNotIn("artist", result)
        with patch.object(cover, "HOME", self.home / "empty"):
            self.assertEqual(recordings.find_recordings("晚风", Event()), [])

    def test_cancel_before_and_during_catalog(self):
        cancel = Event()
        cancel.set()
        with patch.object(recordings, "_root", side_effect=AssertionError), self.assertRaises(InterruptedError):
            recordings.find_recordings("试音", cancel)
        cancel.clear()
        recording(self.home, "另一首")
        read = recordings._entry

        def first_only(*args):
            cancel.set()
            return read(*args)

        with patch.object(recordings, "_entry", side_effect=first_only) as check, self.assertRaises(InterruptedError):
            recordings.find_recordings("试音", cancel)
        check.assert_called_once()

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
            recordings.find_recordings("试音", Event())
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
