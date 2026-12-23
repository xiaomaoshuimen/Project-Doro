"""版本提示只用于本地筛选，和演唱范围、授权分别处理。"""
import unittest

from services.song_clips import Clip
from services.song_requests import Order, parse


class SongEditionRequests(unittest.TestCase):
    def test_selector_is_local_and_always_needs_confirmation(self):
        for text, edition in (
            ("唱《云水谣》完整版", "full"),
            ("我想听云水谣完整版", "full"),
            ("Doro，唱一首短版的《云水谣》吧", "short"),
            ("我想听抖音那版《云水谣》", "douyin"),
            ("给我唱云水谣的抖音版", "douyin"),
            ("我想听洛雪那版云水谣", "lx"),
            ("唱《云水谣》的落雪音乐版", "lx"),
            ("唱之前那版《云水谣》", "previous"),
            ("我想听之前那个版本的云水谣", "previous"),
            ("唱《云水谣》上次你唱过的那版", "previous"),
            ("给我唱我最喜欢的那版《云水谣》", "favorite"),
            ("我想听云水谣我喜欢的版本", "favorite"),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse(text), Order("云水谣", natural=True, edition=edition))

    def test_clip_and_source_are_independent(self):
        for text, clip, edition in (
            ("给我唱《云水谣》抖音版的副歌", Clip("chorus"), "douyin"),
            ("我想听云水谣完整版的副歌", Clip("chorus"), "full"),
            ("唱《云水谣》短版前20秒", Clip("range", 20), "short"),
            ("唱一段抖音版的《云水谣》", Clip("excerpt"), "douyin"),
            ("唱整首抖音那版《云水谣》", None, "douyin"),
            ("我想听《云水谣》洛雪版的整首", None, "lx"),
            ("唱《云水谣》的完整版从「短版」开始", Clip("lyric", lyric="短版"), "full"),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse(text), Order("云水谣", clip=clip, natural=True, edition=edition))
        self.assertEqual(parse("唱小明的《云水谣》完整版"),
                         Order("云水谣", "小明", natural=True, edition="full"))
        self.assertEqual(parse("搜歌 云水谣短版"),
                         Order("云水谣", search_only=True, natural=True, edition="short"))
        self.assertEqual(parse("唱《云水谣》的副歌"), Order("云水谣", clip=Clip("chorus")))
        self.assertEqual(parse("唱《完整版》"), Order("完整版"))

    def test_no_order_for_reactions_denials_or_missing_title(self):
        for text in ("我更喜欢这版", "我喜欢抖音那版《云水谣》", "我不想听云水谣完整版",
                     "不要唱《云水谣》完整版", "唱《云水谣》短版就算了",
                     "唱抖音那版《云水谣》会收费吗", "你觉得《云水谣》完整版怎么样",
                     "我想听之前那版", "我想听完整版", "唱之前那版", "唱短版的副歌",
                     "我想听完整版的故事", "唱《云水谣》短版还是完整版", "唱《密码123》短版"):
            with self.subTest(text=text):
                self.assertIsNone(parse(text))
