"""合成片段和模拟聊天，不访问私人记录、音频设备或外部服务。"""
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import datetime, timedelta
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
import wave

from character import growth, music_taste as taste
from core import chat
from memory import topics
from memory.long_term import load_memory
from services import billing, storage
from tests.test_memory import response
from tests.test_music_features import tone
from time_system.network_clock import BEIJING, clock

NOW = datetime(2028, 3, 12, 14, tzinfo=BEIJING)
DAY = NOW.date().toordinal()


def features(light=46, beat=34, contrast=38):
    return dict(brightness=light, pulse=beat, dynamics=contrast)


def archive(rule):
    rows = []
    for d in range(9):
        for light in (True, False):
            for beat in (True, False):
                num = len(rows) + 1
                label = "yes" if rule(light, beat, d) else "no"
                stamp = DAY - 8 + d
                rows.append(dict(day=stamp, last=stamp, days=1, opening=features(
                    76 if light else 25, 70 if beat else 10), track=f"{num:064x}",
                    audio=f"{num+100:064x}", status=label, feeling=label))
    return rows


class TasteTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.now = self.enterContext(patch.object(clock, "now", return_value=NOW))
        self.path = self.root / storage.MUSIC_TASTE
        self.memory = self.root / storage.MEMORIES
        self.music = self.root / "私有录音.wav"
        with wave.open(str(self.music), "wb") as out:
            out.setparams((1, 2, 16000, 0, "NONE", ""))
            out.writeframes(tone(200) * 6 + tone(2000) * 6)
        self.ticket = taste.begin(self.root, self.music, "只在本机的歌")
        self.assertIsNotNone(self.ticket)

    def save(self, rows):
        storage.save_json(self.path, dict(version=1, songs=rows))

    def change(self, mode):
        data = load_memory(self.memory, notify=False)
        storage.save_json(self.memory, dict(data, mode=mode))

    def test_real_decode_replay_dedup_and_privacy(self):
        self.assertFalse(self.path.exists())
        taste._collect(self.ticket, 5)
        self.assertIn("片段", str(taste.snapshot(self.root)))
        taste._collect(self.ticket, 12)
        stored = self.path.read_bytes()
        taste._collect(self.ticket, 12)
        self.assertEqual(stored, self.path.read_bytes())
        other = taste.begin(self.root, self.music, "另一歌名")
        taste._collect(replace(other, day=NOW.date() + timedelta(days=1)), 12)
        rows = taste._load(self.root)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["days"], 2)
        self.assertEqual(rows[0]["status"], "no")
        text = self.path.read_text(encoding="utf-8")
        for word in ("只在本机的歌", "私有录音", "另一歌名", str(self.root), "开心"):
            self.assertNotIn(word, text)
        self.assertFalse((self.root / storage.HISTORY).exists())
        self.assertFalse(self.memory.exists())

    def test_user_play_counts_and_renamed_versions_do_not_create_extra_votes(self):
        rows = []
        for d in range(12):
            ticket = taste.begin(self.root, self.music, "只在本机的歌（现场版）")
            self.assertEqual(ticket.title_id, self.ticket.title_id)
            ticket = replace(ticket, day=NOW.date() - timedelta(days=12-d))
            item = taste._impression(ticket, (f"{d:064x}", features(), features()))
            taste._merge(rows, item)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["days"], 12)
        self.assertEqual(taste._study(rows, DAY)[1], [])
        later_disagreement = taste._impression(self.ticket, ("f" * 64, features(), features(98, 90)))
        taste._merge(rows, later_disagreement)
        self.assertEqual(rows[0]["status"], "mixed")
        self.assertEqual(taste._study(rows, DAY)[0], [])

    def test_skip_context_ambiguous_mood_and_too_short(self):
        high = replace(self.ticket, energy=1.)
        state_dependent = taste._impression(high, ("a" * 64, features(), features(66, 77, 56)))
        self.assertEqual(state_dependent["status"], "mood")
        self.assertEqual(state_dependent["feeling"], "yes")
        brief = taste._impression(high, ("b" * 64, features(), None))
        self.assertEqual(brief["status"], "brief")
        self.assertEqual(taste._study([state_dependent, brief], DAY), ([], []))
        taste._collect(self.ticket, 3.99)
        self.assertFalse(self.path.exists())

    def test_mode_changes_clear_and_song_replacement_cancel_pending_work(self):
        for mode in ("手动", "暂停"):
            self.change(mode)
            self.assertIsNone(taste.begin(self.root, self.music, "另一首"))
            self.assertEqual(taste.snapshot(self.root)["items"], [])
        self.change("自动")
        with patch.object(taste.music_features, "listen") as decode:
            taste._collect(self.ticket, 12)
            pending = taste.begin(self.root, self.music, "另一首")
            self.assertTrue(taste.reset(self.root))
            taste._collect(pending, 12)
            pending = taste.begin(self.root, self.music, "下一首")
            self.music.write_bytes(b"changed")
            taste._collect(pending, 12)
            decode.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_reset_during_decode_wins_and_corrupt_file_stays_intact(self):
        def clear_during_decode(*_):
            taste.reset(self.root)
            return "a" * 64, features(), features()

        with patch.object(taste.music_features, "listen", side_effect=clear_during_decode):
            taste._collect(self.ticket, 12)
        self.assertFalse(self.path.exists())
        pending = taste.begin(self.root, self.music, "听听")
        for data in (b"!", b'{"version": 1, "songs": [false]}'):
            self.path.write_bytes(data)
            taste._collect(pending, 12)
            self.assertEqual(self.path.read_bytes(), data)
            self.assertIsNone(taste.snapshot(self.root))

    def test_feedback_comes_from_later_segment_and_no_prediction_feeds_itself(self):
        good = ("a" * 64, features(10), features())
        bad = ("a" * 64, features(10), features(95, 95))
        self.assertEqual(taste._impression(self.ticket, good)["status"], "yes")
        self.assertEqual(taste._impression(self.ticket, bad)["status"], "no")
        self.save(archive(lambda a, b, d: a))
        self.assertEqual(taste._impression(self.ticket, good)["status"], "yes")

    def test_single_interaction_conflict_age_and_holdout_reversal(self):
        eligible, single = taste._study(archive(lambda a, b, d: a), DAY)
        self.assertEqual(len(eligible), 36)
        self.assertEqual([len(f.labels) for f in single], [1])
        rows = archive(lambda a, b, d: a != b)
        self.save(rows)
        pair, = taste._study(rows, DAY)[1]
        self.assertEqual(len(pair.labels), 2)
        self.assertIn("组合观察", str(taste.snapshot(self.root)))
        self.assertFalse(taste._study(rows, DAY + 181)[0])
        self.assertFalse(taste._study(archive(lambda a, b, d: a if d < 6 else not a), DAY)[1])
        self.assertFalse(taste._study(rows[:12], DAY)[1])
        self.assertFalse(taste._study(archive(lambda a, b, d: True), DAY)[1])

    def test_knn_uses_previous_days_and_distinct_songs_only(self):
        rows = archive(lambda a, b, d: a and b)
        self.assertTrue(taste._neighbors(rows, rows[-4]).prediction)
        self.assertFalse(taste._neighbors(rows, rows[-1]).prediction)
        self.assertEqual(taste._neighbors(rows, rows[0]).count, 0)
        self.assertEqual(taste._neighbors(rows, rows[-1]).count, 7)
        mixed = archive(lambda a, b, d: bool(d % 2))
        self.assertIsNone(taste._neighbors(mixed, mixed[-1]).prediction)

    def test_music_block_stops_learning_and_recall(self):
        data = growth.load(self.root)
        topics.update(data["topics"], ["音乐"], NOW, "别再聊音乐了")
        self.assertTrue(topics.blocked(data["topics"], "音乐"))
        growth.save(self.root, data)
        self.assertIsNone(taste.begin(self.root, self.music, "音乐"))
        taste._collect(self.ticket, 12)
        self.assertFalse(self.path.exists())
        self.assertEqual(taste.snapshot(self.root)["items"], [])

    def test_explicit_chat_request_uses_only_aggregate_and_reset_requires_confirmation(self):
        self.save(archive(lambda a, b, d: a and b))
        for text in ("我想给你听一首我喜欢的歌", "你觉得我喜欢什么歌", "我跟你说我喜欢听歌"):
            self.assertEqual(taste.hint(self.root, text, NOW), "")
        before = self.path.read_bytes()
        client = Mock()
        client.chat.completions.create.return_value = response(reply="我还蛮喜欢这样的开头呀。")
        self.enterContext(patch.object(chat, "HISTORY_FILE", self.root / storage.HISTORY))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / storage.USAGE_STATS))
        self.enterContext(patch.object(chat, "get_current_price", return_value=(None, "", None, "")))

        def run(*lines):
            with redirect_stdout(io.StringIO()) as output, patch("builtins.input", side_effect=[*lines, "再见"]):
                chat.chat(client, show_help=False)
            return output.getvalue()

        self.assertIn("组合观察", run("查看音乐审美"))
        self.assertIn("已取消", run("清空兴趣和话题", "取消"))
        self.assertEqual(self.path.read_bytes(), before)
        client.chat.completions.create.assert_not_called()
        run("你喜欢听什么样的歌呀？", "我喜欢听歌")
        calls = client.chat.completions.create.call_args_list
        self.assertEqual(len(calls), 2)
        prompt = calls[0].kwargs["messages"][0]["content"]
        self.assertIn("初步音乐印象", prompt)
        self.assertNotIn("初步音乐印象", calls[1].kwargs["messages"][0]["content"])
        for field in ("brightness", "私有录音", "0000000000000", "music_taste.json"):
            self.assertNotIn(field, prompt)
        self.assertIn("音乐审美已清空", run("清空兴趣和话题", "确认删除"))
        self.assertEqual(taste.snapshot(self.root)["items"], [])
        self.assertTrue(self.music.exists())
