"""点歌消息解析完全离线，任何抖音分享都要另行确认。"""
import unittest

from services.song_clips import Clip
from services.song_requests import Order, parse, parse_manual


class SongRequestTests(unittest.TestCase):
    def test_netease_search_is_explicit_and_never_orders_a_cover(self):
        for parser in (parse, parse_manual):
            for text in ("网易云搜《夏天的风》", "网易云音乐搜索歌曲 夏天的风",
                         "Doro，帮我在网易云搜一下《夏天的风》吧～"):
                self.assertEqual(parser(text), Order("夏天的风", search_only=True, provider="netease"), text)
            for text in ("网易云搜歌 温岚 - 夏天的风", "在网易云搜温岚的《夏天的风》"):
                self.assertEqual(parser(text), Order("夏天的风", "温岚", search_only=True, provider="netease"), text)
            self.assertEqual(parser("搜歌 温岚 - 夏天的风"), Order("夏天的风", "温岚", search_only=True))

    def test_lyrics_by_artist_and_title(self):
        for parser in (parse, parse_manual):
            for text in ("查歌词 夏天的风", "查《夏天的风》的歌词", "查一下《夏天的风》歌词",
                         "Doro，能不能帮我在网易云音乐查《夏天的风》的歌词？"):
                self.assertEqual(parser(text), Order("夏天的风", search_only=True, provider="netease", lyrics=True), text)
            for text in ("查歌词 温岚 - 夏天的风", "查温岚的《夏天的风》歌词", "帮我查温岚的《夏天的风》的歌词吧"):
                self.assertEqual(parser(text), Order("夏天的风", "温岚", search_only=True,
                                                     provider="netease", lyrics=True), text)

    def test_explicit_id_only_for_lyrics(self):
        for text in ("网易云查歌词 298213", "查歌词 ID 298213", "查歌词 id：298213"):
            self.assertEqual(parse(text), Order("298213", search_only=True, provider="netease",
                                                 lyrics=True, track_id=298213), text)
        for text in ("查《1234》的歌词", "查歌词 1234", "网易云查歌词《1234》"):
            self.assertEqual(parse(text), Order("1234", search_only=True, provider="netease", lyrics=True), text)
        self.assertEqual(parse("网易云搜歌 1234"), Order("1234", search_only=True, provider="netease"))

    def test_explicit_lyrics_url_keeps_only_the_track_id(self):
        for url in ("https://music.163.com/song?id=298213", "https://music.163.com/#/song?id=298213",
                    "https://music.163.com/song?userid=12345678901&id=298213&tracking=private"):
            self.assertIsNone(parse(url))
            for parser in (parse, parse_manual):
                self.assertEqual(parser("查歌词 " + url), Order("298213", search_only=True,
                                 provider="netease", lyrics=True, track_id=298213))
        for url in ("https://music.163.com.fake/song?id=298213", "https://music.163.com@fake/song?id=298213",
                    "https://music.163.com/song?id=1&id=2", "https://music.163.com/song?id=abc",
                    "https://music.163.com/song?userid=298213", "https://music.163.com/album?id=29592"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                parse("查歌词 " + url)

    def test_netease_invalid_input_never_falls_through_to_chat(self):
        for text in ("查歌词", "网易云搜歌", "查歌词 温岚 - ", "查歌词 id:abc", "网易云查歌词 0",
                     "网易云搜《夏天的风》副歌", "查歌词《甲》《乙》", "查歌词 夏天的风\n第二行",
                     "查歌词 https://example.org/", "网易云搜歌 https://v.douyin.com/abcd/", "查歌词「我学着」",
                     "网易云搜歌《sk-private》", "查歌词 cookie=private", "网易云查歌词 12345678901",
                     "查歌词 D:\\songs\\test.mp3", "网易云搜歌 " + "a" * 500):
            for parser in (parse, parse_manual):
                with self.subTest(text=text), self.assertRaises(ValueError):
                    parser(text)

    def test_netease_discussion_stays_in_chat(self):
        for text in ("网易云搜歌怎么用", "查歌词需要登录吗", "我知道怎么查歌词了",
                     "帮我查一下天气", "查《夏天的风》歌词是什么意思", "歌词里说的夏天的风",
                     "你觉得网易云搜的歌词准吗", "我喜欢《夏天的风》的歌词"):
            self.assertIsNone(parse(text), text)

    def test_normal_requests(self):
        for text in ("Doro，给我唱一首《夏天的风》吧～", "我想听你唱夏天的风", "唱首夏天的风给我听听吧",
                     "我想听《夏天的风》", "点歌 夏天的风", "点歌《夏天的风》", "/cover 夏天的风"):
            self.assertEqual(parse(text), Order("夏天的风"), text)
        self.assertEqual(parse("Doro，唱 ccMixter #60494"), Order("ccMixter #60494"))
        self.assertEqual(parse("唱温岚的《夏天的风》"), Order("夏天的风", "温岚"))
        self.assertEqual(parse("唱《不要说话》"), Order("不要说话"))
        self.assertEqual(parse("Doro，唱首歌吧"), Order(""))
        self.assertEqual(parse("唱一小段歌吧"), Order("", clip=Clip("excerpt")))

    def test_search_and_manual(self):
        self.assertEqual(parse("搜歌 夏天的风"), Order("夏天的风", search_only=True))
        for text in ("请帮我找一下《夏天的风》", "Doro，搜索歌曲 夏天的风", "搜歌《夏天的风》"):
            self.assertEqual(parse(text), Order("夏天的风", search_only=True), text)
        for text in ("搜歌 温岚 - 夏天的风", "帮我找温岚的《夏天的风》"):
            self.assertEqual(parse(text), Order("夏天的风", "温岚", search_only=True), text)
        self.assertEqual(parse_manual("温岚 - 夏天的风 副歌 20秒"), Order("夏天的风", "温岚", Clip("chorus", 20)))
        self.assertEqual(parse_manual("So Hot"), Order("So Hot"))
        self.assertEqual(parse_manual("《夏天的风》"), Order("夏天的风"))
        self.assertEqual(parse_manual("夏天的风 00:15-00:40"), Order("夏天的风", clip=Clip("range", 25, 15)))
        self.assertTrue(parse_manual("搜歌 So Hot").search_only)

    def test_excerpt_and_chorus(self):
        for text in ("唱一小段夏天的风", "唱一段《夏天的风》", "我想听你唱《夏天的风》的一小段",
                     "我只想听一小段《夏天的风》"):
            self.assertEqual(parse(text), Order("夏天的风", clip=Clip("excerpt")), text)
        for text in ("唱《夏天的风》的副歌30秒", "唱《夏天的风》副歌前三十秒", "唱夏天的风的副歌30秒",
                     "给我唱30秒的《夏天的风》副歌", "我只想听《夏天的风》的副歌，30秒"):
            self.assertEqual(parse(text), Order("夏天的风", clip=Clip("chorus", 30)), text)
        self.assertEqual(parse("唱20秒《夏天的风》"), Order("夏天的风", clip=Clip("excerpt", 20)))
        self.assertEqual(parse("唱《夏天的风》前20秒"), Order("夏天的风", clip=Clip("range", 20)))

    def test_exact_time_and_lyric(self):
        for tail in ("00:45-01:15", "从0:45到1:15", "从第45秒到第75秒", "从45秒开始唱30秒",
                     "，从 0：45 至 1：15", "00:45.00 ～ 01:15.00", "从45秒唱到75秒", "从00:45开始，唱30秒"):
            self.assertEqual(parse("唱《夏天的风》" + tail), Order("夏天的风", clip=Clip("range", 30, 45)), tail)
        for tail in ("从「我学着」开始20秒", "从“我学着”这句开始，唱20秒", '歌词："我学着" 20秒'):
            self.assertEqual(parse("唱《自娱自乐》" + tail), Order("自娱自乐", clip=Clip("lyric", 20, lyric="我学着")), tail)

    def test_invalid_time_never_falls_back_to_whole_song(self):
        for tail in ("00:60-01:15", "01:15-00:45", "00:00-00:00.1", "01:15-01:15", "前0秒",
                     "副歌900秒", "00:15-99:00", "从09:40开始唱30秒", "前-5秒", "0:11-"):
            with self.subTest(tail=tail), self.assertRaises(ValueError):
                parse("唱《夏天的风》" + tail)

    def test_share_is_local_to_parser_and_needs_confirmation(self):
        url = "https://v.douyin.com/6Xn9gpA1LSE/"
        expected = Order("自娱自乐", clip=Clip("excerpt"), search_only=True, shared=True)
        for text in (
            f"2.82 :5pm 01/07 C@H.VL bAt:/ 《自娱自乐》doroの小曲，我学着一个人一整天都不失落！ # doro # 自娱自乐 {url} 复制此链接，打开Dou音搜索，直接观看视频！",
            f"{url} 给我唱一首《自娱自乐》",
            f"{url}，《自娱自乐》",
            f"歌名：自娱自乐 # doro {url}?tracking=test",
            "唱《自娱自乐》 https://www.douyin.com/video/123456789",
        ):
            for parser in (parse, parse_manual):
                self.assertEqual(parser(text), expected)
        for text in (url, f"看一下 {url}", f"《甲》和《乙》 {url}", f"《sk-secret》 {url}"):
            self.assertEqual(parse(text), Order("", search_only=True, shared=True))
        self.assertEqual(parse(f"《自娱自乐》的副歌20秒 {url}"),
                         Order("自娱自乐", clip=Clip("chorus", 20), search_only=True, shared=True))
        for caption in ("《自娱自乐》doroの小曲“我学着，一个人一整天，都不失落...” #自娱自乐",
                        "doroの小曲“我学着，一个人一整天，都不失落...” # 自娱自乐 # Doro",
                        "“我学着，一个人一整天，都不失落...” # 自娱自乐"):
            self.assertEqual(parse(f"{caption} {url}"), Order("自娱自乐", clip=Clip(
                "lyric", lyric="我学着，一个人一整天，都不失落"), search_only=True, shared=True))
        with self.assertRaises(ValueError):
            parse("唱《自娱自乐》 " + url + " " + url)

    def test_discussion_and_controls_stay_out_of_paid_flow(self):
        for text in ("我想听《夏天的风》吗", "你唱歌好听吗", "我想听《歌名》的原唱", "唱首什么好呢",
                     "我想听你说《歌名》", "我想听你讲《红楼梦》的故事", "我想听你讲《红楼梦》",
                     "我想听你讲个故事", "唱《夏天的风》的副歌好听吗", "不想听《夏天的风》的副歌",
                     "唱《夏天的风》前20秒是什么意思", "Doro，请不要唱《夏天的风》", "不要搜歌《夏天的风》",
                     "给我唱一首《夏天的风》\n先别唱", "《夏天的风》", "帮我找一下那份文档", "唱过《自娱自乐》吗",
                     "https://example.org/《夏天的风》", "算了", "再放一遍", "取消点歌", "唱好了吗"):
            self.assertIsNone(parse(text), text)
