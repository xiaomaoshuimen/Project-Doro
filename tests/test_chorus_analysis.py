"""只在临时目录生成合成音符、测试时间轴。"""
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from threading import Event
import json
import unittest
import wave

from services import chorus_analysis as chorus
from services.song_clips import parse_lrc
from tests.test_song_clips import tone


class ChorusAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.song = Path(self.enterContext(TemporaryDirectory())) / "测试.wav"
        self.cancel = Event()

    def audio(self, *parts):
        with wave.open(str(self.song), "wb") as f:
            f.setparams((1, 2, 8000, 0, "NONE", ""))
            for data in parts:
                f.writeframesraw(data)

    def test_phrase_repetitions_and_tail_over_a_musical_break(self):
        # 8句副歌重复三次，中段末尾有一段间奏，另有8句主歌仅重复两次。
        rows = []
        for start in (6, 86, 154):
            rows.extend((start + k*3., f"测试唱句{k}", False) for k in range(8))
        for start in (38, 62):
            rows.extend((start + k*3., f"另一段主歌{k}", False) for k in range(8))
        rows.extend([(32.7, "进入主歌", False), (180.7, "结束", False)])
        self.audio(tone(320) * (2*215))
        result = chorus.analyze(self.song, sorted(rows), self.cancel)
        self.assertEqual([r["start"] for r in result], [5.68, 85.68, 153.68])
        self.assertEqual(max(result, key=lambda r: r["score"]), result[1])
        self.assertAlmostEqual(result[1]["end"], 112.8, delta=.2)
        self.assertTrue(all(0 <= item["score"] <= 1 for item in result))
        self.assertEqual(set(result[1]["features"]), set(chorus._WEIGHTS))
        self.assertNotIn("测试唱句", json.dumps(result, ensure_ascii=False))
        self.assertEqual(result[1]["method"], "按重复歌词估计副歌")

    def test_prefer_explicit_mark_over_auto_detection(self):
        self.audio(tone(440) * 140)
        lrc = parse_lrc("[00:01][00:15]相同第一句\n[00:03][00:18]相同第二句\n"
                        "[00:33]副歌\n[00:37]另一些话\n[00:58]最后一行")
        result = chorus.analyze(self.song, lrc, self.cancel)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["method"], "歌词标注的副歌")
        self.assertEqual((result[0]["start"], result[0]["end"]), (32.68, 58))
        self.assertNotIn("melody", result[0]["features"])
        self.assertGreater(result[0]["score"], .8)

    def test_audio_only_returns_both_motifs(self):
        motif = b"".join(tone(200 + 70 * i) for i in (0, 2, 3, 1, 5, 1, 4, 6, 2, 3, 4, 1))
        self.audio(tone(110, 2000)*8, motif, tone(550, 4000)*10, motif, tone(220, 2000)*6)
        result = chorus.analyze(self.song, [], self.cancel)
        self.assertEqual(len(result), 2)
        for row, start in zip(result, [4., 15.]):
            self.assertEqual(row["method"], "按重复乐段估计副歌")
            self.assertNotIn("lyrics", row["features"])
            self.assertAlmostEqual(row["start"], start, delta=.6)
            self.assertAlmostEqual(row["end"], start + 6., delta=.6)

    def test_no_reliable_hook_or_cancel(self):
        for part in (tone(300) * 40, Random(8).randbytes(20 * 8000 * 2)):
            self.audio(part)
            self.assertEqual(chorus.analyze(self.song, [], self.cancel), [])
        self.audio(tone(0)*20)
        with self.assertRaises(ValueError):
            chorus.analyze(self.song, [], self.cancel)
        self.cancel.set()
        with self.assertRaises(InterruptedError):
            chorus.analyze(self.song, [], self.cancel)

    def test_short_clip_and_dense_lyrics(self):
        self.audio(tone(450)*6)
        self.assertEqual(chorus.analyze(self.song, [], self.cancel), [])
        self.audio(tone(500)*150)
        rows = [(i/100, "只重复这个短句", False) for i in range(6000)]
        self.assertEqual(chorus.analyze(self.song, rows, self.cancel), [])
        rows = parse_lrc("[00:05][00:30]同一套话\n[00:06][00:31]两句而已\n"
                         "[00:07]下一个词\n[00:32]另一个词")
        self.assertEqual(chorus.analyze(self.song, rows, self.cancel), [])

    def test_close_previous_line_reduces_preroll(self):
        self.audio(tone(400)*100)
        rows = parse_lrc("[00:11.4]紧挨着\n[00:12]副歌\n[00:38]主歌")
        result = chorus.analyze(self.song, rows, self.cancel)
        self.assertAlmostEqual(result[0]["start"], 11.88)
        self.assertEqual(result[0]["end"], 38)
