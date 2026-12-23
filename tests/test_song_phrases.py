"""口语点歌只解析文字。联网、选曲和执行由聊天层另行确认。"""
import unittest

from services.song_clips import Clip
from services.song_requests import Order, parse, safe_title


class SongPhrases(unittest.TestCase):
    def test_names_without_book_title_marks_need_confirmation(self):
        for text in ("唱浪人琵琶", "我想听浪人琵琶", "今天有点想听你唱浪人琵琶了",
                     "今天有点累，给我唱首浪人琵琶吧", "Doro，我现在特别想听浪人琵琶啦",
                     "我想听你唱浪人琵琶了", "我今天突然想听《浪人琵琶》这首歌"):
            self.assertEqual(parse(text), Order("浪人琵琶", natural=True), text)

    def test_excerpt_intent_is_not_lost(self):
        for text in ("给我整一段浪人琵琶", "浪人琵琶来一段呗", "《浪人琵琶》，来一小段吧",
                     "我想听一段浪人琵琶", "能不能给我整一小段浪人琵琶", "哼两句浪人琵琶吧"):
            self.assertEqual(parse(text), Order("浪人琵琶", clip=Clip("excerpt"), natural=True), text)
        self.assertEqual(parse("胡66的《浪人琵琶》来一段呗"),
                         Order("浪人琵琶", "胡66", Clip("excerpt"), natural=True))

    def test_reuse_exact_segment_parser(self):
        self.assertEqual(parse("我想听周杰伦的《晴天》"), Order("晴天", "周杰伦", natural=True))
        self.assertEqual(parse("我想听夏天的风"), Order("夏天的风", natural=True))
        for text, clip in (("我想听浪人琵琶的副歌", Clip("chorus")),
                           ("浪人琵琶来个副歌吧", Clip("chorus")),
                           ("我想听浪人琵琶的最后一段副歌", Clip("chorus", occurrence=-1)),
                           ("我想听浪人琵琶 00:45-01:15", Clip("range", 30, 45)),
                           ("我想听浪人琵琶前20秒", Clip("range", 20))):
            self.assertEqual(parse(text), Order("浪人琵琶", clip=clip, natural=True), text)

    def test_keep_exact_orders_and_fuzzy_song_name_for_existing_search(self):
        self.assertEqual(parse("唱《浪人琵琶》"), Order("浪人琵琶"))
        self.assertEqual(parse("给我唱浪人枇杷"), Order("浪人枇杷"))
        self.assertEqual(parse("给我唱不要说话"), Order("不要说话"))
        self.assertEqual(parse("我想听浪人枇杷"), Order("浪人枇杷", natural=True))
        self.assertEqual(parse("搜歌 浪人琵琶"), Order("浪人琵琶", search_only=True))
        self.assertEqual(parse("用洛雪唱 胡66 - 浪人琵琶"), Order("浪人琵琶", "胡66", provider="lx"))

    def test_question_never_auto_starts_an_exact_match(self):
        for text in ("你唱《晴天》吗？", "唱《晴天》？", "我想听你唱《晴天》吗",
                     "唱晴天吗", "给我唱晴天吗", "给我唱《晴天》好不好", "能不能唱《晴天》"):
            self.assertEqual(parse(text), Order("晴天", natural=True), text)
        for text in ("你唱《晴天》的副歌吗", "唱晴天的副歌吗", "给我唱晴天的副歌？"):
            self.assertEqual(parse(text), Order("晴天", clip=Clip("chorus"), natural=True), text)
        self.assertEqual(parse("给我唱《你好吗》"), Order("你好吗"))
        self.assertEqual(parse("搜歌《晴天》？"), Order("晴天", search_only=True))
        self.assertIsNone(parse("洛雪下载《晴天》？"))

    def test_sensitive_data_is_not_a_music_query(self):
        for name in ("我的手机号123456789", "我的微信abcdefg", "我的名字叫张明", "用户ID1234567",
                     "我的 QQ 号", "１２３ ４５６７", "ＡＰＩ＿ＫＥＹ", "密 码123", "cookieabc"):
            self.assertFalse(safe_title(name), name)
            for text in ("我想听" + name, "唱" + name, f"唱《{name}》", f"唱{name}的《晴天》",
                         f"洛雪下载《{name}》"):
                self.assertIsNone(parse(text), text)
        for title in ("", " ", None, "a\nb", "C:\\music\\a.mp3", "https://example.org", "sk-secret"):
            self.assertFalse(safe_title(title), title)
        for title in ("我的名字", "不能说的秘密", "All I Want For Christmas Is You", "胡66", "1234"):
            self.assertTrue(safe_title(title), title)
            self.assertEqual(parse(f"唱《{title}》"), Order(title))

    def test_inverted_request_does_not_treat_denials_as_titles(self):
        for text in ("我没让你唱一段", "谁让你唱一段", "如果浪人琵琶来一段", "别让她唱一段",
                     "我真的不想唱一段", "你会唱一段吗", "你刚才唱一段", "那上一首就唱一段"):
            self.assertIsNone(parse(text), text)
        for title in ("如果这就是爱情", "不要说话", "你好"):
            self.assertEqual(parse(f"《{title}》来一段"), Order(title, clip=Clip("excerpt"), natural=True))

    def test_no_interpreting_a_mood_or_pronoun_as_a_title(self):
        for text in ("你挑一首", "刚才那首", "再给我唱刚才那首", "给我唱那首的副歌",
                     "唱首欢快的", "唱首舒缓点的歌", "我想听一首摇滚乐", "我想听你唱一首你喜欢的歌",
                     "我想听最后一段副歌", "我想听副歌前二十秒", "今天心情不太好，唱首歌哄哄我嘛"):
            self.assertIsNone(parse(text), text)
        self.assertEqual(parse("唱首歌吧"), Order(""))

    def test_declining_quoting_or_discussing_music_stays_in_chat(self):
        for text in ("不想听浪人琵琶", "我不想听浪人琵琶了", "请不要唱浪人琵琶",
                     "今天不想听，给我唱首浪人琵琶吧", "给我唱《浪人琵琶》\n其实算了",
                     "今天有点累，别唱了", "她说浪人琵琶来一段", "“给我整一段浪人琵琶”",
                     "我想听雨声", "我想听你讲话", "我想听你的故事", "我想听听你的建议",
                     "我想听听爸爸的近况", "我想听你弹钢琴", "给我来一首古诗", "我想听你唱几句",
                     "我想听一个笑话", "给我整一段舞蹈", "我想听你聊《浪人琵琶》",
                     "唱歌好难", "唱歌要收费吗", "唱歌的好处", "唱这首歌是什么意思",
                     "唱浪人琵琶会收费吗", "我想听《浪人琵琶》的歌词", "唱过浪人琵琶吗",
                     "我想听听你对这首歌的看法", "我想听浪人琵琶的原唱", "再放一遍", "暂停播放"):
            self.assertIsNone(parse(text), text)

    def test_untrusted_text_never_selects_external_services(self):
        for text in ("我想听洛雪下载 浪人琵琶", "我想听网易云搜歌 浪人琵琶", "我想听 https://example.com",
                     "我想听sk-secret", "我想听密码123456", "我想听 cookie=abc",
                     "给我整一段 C:\\music\\sample.mp3", "我想听12345678901", "我想听.mp3",
                     "Doro，今天好累，帮我用洛雪下载《浪人琵琶》", "我想听《歌名》这种说法对吗"):
            self.assertIsNone(parse(text), text)
        with self.assertRaises(ValueError):
            parse("我想听《sk-secret》")
