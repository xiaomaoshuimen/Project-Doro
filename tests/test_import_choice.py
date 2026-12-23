"""只在明确选择范围后，导入的原曲才能进入翻唱。"""
import unittest

from services.song_clips import Clip
from services.song_requests import import_choice


class ImportChoiceTests(unittest.TestCase):
    def test_whole_song(self):
        for text in ("整首", "唱整首吧", "Doro，给我唱整首歌～", "来完整版", "我要整首",
                     "我想听你唱整首", "整首都唱", "我选整首", "就整首", "唱完整首歌"):
            self.assertEqual(import_choice(text), "whole", text)

    def test_explicit_clip(self):
        for text, clip in (
            ("就副歌", Clip("chorus")),
            ("我只想听副歌", Clip("chorus")),
            ("先听副歌吧", Clip("chorus")),
            ("先唱一小段", Clip("excerpt")),
            ("给我唱副歌30秒", Clip("chorus", 30)),
            ("只唱副歌部分就好", Clip("chorus")),
            ("来一小段吧", Clip("excerpt")),
            ("片段", Clip("excerpt")),
            ("唱一段十五秒", Clip("excerpt", 15)),
            ("前30秒", Clip("range", 30)),
            ("从第十秒开始唱20秒", Clip("range", 20, 10)),
            ("00:45-01:15", Clip("range", 30, 45)),
            ("Doro，唱 00：45 到 01：15 吧", Clip("range", 30, 45)),
            ("从「我学着」开始唱十秒", Clip("lyric", 10, lyric="我学着")),
        ):
            self.assertEqual(import_choice(text), clip, text)

    def test_cancel_and_status(self):
        for text in ("只存", "只入库", "只存入曲库", "保存到本地曲库就好", "仅加入曲库"):
            self.assertEqual(import_choice(text), "store", text)
        for text in ("先不唱了", "算了", "不唱", "不用唱了", "取消", "取消导入", "取消翻唱"):
            self.assertEqual(import_choice(text), "cancel", text)
        for text in ("查一下导入进度", "导入好了吗？", "翻唱进度", "准备好了吗", "进度"):
            self.assertEqual(import_choice(text), "status", text)

    def test_other_messages_do_not_order_the_imported_song(self):
        for text in ("", "嗯", "可以", "好", "唱吧", "第一首", "我喜欢副歌", "不要唱整首",
                     "整首要多少钱", "副歌是什么", "副歌还是整首？", "00:00-00:30\n整首",
                     "就这首", "我不想听副歌", "暂停播放", "继续播放", "搜歌 副歌",
                     "给我唱《浪人琵琶》的副歌", "唱夏天的风副歌", "https://example.org/整首",
                     "1", "0-5", "3月15日", "12-17", "1:2", "12:00", "继续聊天吧", "这个视频有多长？",
                     "整首？", "副歌？", "整首歌吗", "你想听副歌吗"):
            self.assertIsNone(import_choice(text), text)

    def test_malformed_range_never_becomes_whole(self):
        for text in ("前0秒", "00:70-01:20", "唱01:15-00:45", "09:55-10:15", "副歌1000秒"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                import_choice(text)
