"""歌曲首选使用已有的长期记忆和隐私开关。所有读写均在临时目录。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from memory import long_term as store
from memory.song_preferences import parse


FULL = "我更喜欢《云水谣》的完整版"
DOUYIN = "我喜欢听《云水谣》的抖音版"
NOT_DOUYIN = "我不喜欢听《云水谣》的抖音版"
ARTIST = "我喜欢听王翊恩的《云水谣》"
DAY = "2026-01-01"


class SongPreferences(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "memories.json"

    def read(self):
        return store.load_memory(self.path, notify=False)

    def save(self, text, hints=None):
        store.save_suggestions(self.path, self.read(), text, hints or [], 6, today=DAY)

    def active(self):
        return [item["text"] for item in self.read()["items"] if not item.get("ended")]

    def test_direct_claims_keep_song_and_artist_spelling(self):
        for text, result in (
            (FULL, ("云水谣", "full", True)),
            (DOUYIN, ("云水谣", "douyin", True)),
            (NOT_DOUYIN, ("云水谣", "douyin", False)),
            (ARTIST, ("云水谣", "artist:王翊恩", True)),
            ("我特别喜欢听王翊恩唱的《云水谣》呀！", ("云水谣", "artist:王翊恩", True)),
            ("我喜欢听A Bee的《Summer Rain》", ("Summer Rain", "artist:A Bee", True)),
            ("我爱听《云水谣》的短版", ("云水谣", "short", True)),
            ("我不再喜欢听《云水谣》的洛雪版了", ("云水谣", "lx", False)),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse(text), result)
                self.save(text)
                self.assertIn(result, [parse(item) for item in self.active()])

    def test_no_inference_or_ambiguous_subject(self):
        for text in (
            "再唱一遍《云水谣》的完整版", "我听了三遍《云水谣》的完整版", "我喜欢听《云水谣》",
            "我喜欢听这首的完整版", "我喜欢听你的《云水谣》", "我喜欢听之前的《云水谣》",
            "我喜欢听的《云水谣》", "我喜欢听翻唱的《云水谣》", "她喜欢《云水谣》的完整版",
            "我不一定喜欢《云水谣》的完整版", "我不是说我喜欢《云水谣》的完整版",
            "我没说过" + FULL, "如果" + FULL, FULL + "吗？", FULL + "？", FULL + "，对吗？",
            "我以前喜欢听《云水谣》的完整版", "我更喜欢《云水谣》的完整版还是短版",
            "我喜欢听《云水谣》的抖音版和完整版", "我喜欢《密码》的完整版", "我喜欢听《12345678》的短版",
            FULL + "，别记下来", FULL + "，仅限本次", "别记录，" + FULL,
        ):
            with self.subTest(text=text):
                self.assertIsNone(parse(text))
                self.save(text, [{"text": FULL, "kind": "偏好"}])
                self.assertEqual(self.active(), [])

    def test_repeats_changes_and_deletion_do_not_revive_old_choice(self):
        self.save(FULL)
        self.save("我最喜欢听《云 水 谣》的完整版")
        self.assertEqual(self.read()["items"][0]["mentions"], 2)
        self.save(DOUYIN)
        self.assertEqual(self.active(), [DOUYIN])
        self.assertEqual(self.read()["items"][0]["ended"], DAY)
        self.save(NOT_DOUYIN)
        self.assertEqual(self.active(), [NOT_DOUYIN])
        self.save(ARTIST)
        self.assertEqual(self.active(), [NOT_DOUYIN, ARTIST])
        self.save(DOUYIN)
        self.assertEqual(self.active(), [DOUYIN])
        data = self.read()
        data["items"].pop()
        store.save_memory(self.path, data)
        self.assertEqual(self.active(), [])

    def test_manual_choice_other_songs_and_unrelated_facts_remain(self):
        other = "我喜欢《夏天的风》的片段版"
        self.save("我喜欢听雨声")
        self.save(other)
        data = self.read()
        store.remember(data, FULL, 0, today=DAY)
        store.save_memory(self.path, data)
        self.save(DOUYIN)
        self.assertEqual(self.active(), ["我喜欢听雨声", other, FULL])

    def test_manual_and_paused_mode_and_explicit_no_save(self):
        self.save(FULL, [{"kind": "不记", "text": FULL}])
        self.assertEqual(self.active(), [])
        for mode in ("手动", "暂停"):
            data = self.read()
            data["mode"] = mode
            store.save_memory(self.path, data)
            self.save(FULL)
            self.assertEqual(self.active(), [])

    def test_combined_model_quote_preserves_separate_versions(self):
        text = FULL + "，" + NOT_DOUYIN
        self.save(text, [{"kind": "偏好", "text": text}])
        self.assertEqual(self.active(), [FULL, NOT_DOUYIN])
