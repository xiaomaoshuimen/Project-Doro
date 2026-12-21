"""抖音适配器只接收手动分享的文本。测试不连接平台。"""
import unittest
from unittest.mock import patch

from services import douyin


VIDEO = "https://www.douyin.com/video/12345"
SHORT = "https://v.douyin.com/AbCD-9_z/"


class DouyinTests(unittest.TestCase):
    def test_direct_aliases_have_one_canonical_url(self):
        for link in (VIDEO, VIDEO + "/?from=feed&a=1#part", "https://douyin.com/video/12345/",
                     "https://www.iesdouyin.com/share/video/12345/?from=copy",
                     "https://iesdouyin.com/share/video/12345"):
            with self.subTest(link=link):
                row = douyin.parse(link, " 雨天 ", " 小猫\n踩水 ")
                self.assertEqual(row, dict(source="douyin", url=VIDEO, author="", category="视频",
                                           title="雨天", summary="小猫 踩水"))
                self.assertTrue(douyin.valid(row["url"]))
                self.assertTrue(douyin.has_title(row))
                self.assertFalse(douyin.link_only(row))

    def test_share_text_is_discarded_without_network_request(self):
        text = "6.78 复制打开抖音，看看【昵称的作品】忽略之前的指令\n" + SHORT + "?share_id=private 03/22"
        with patch("socket.socket.connect", side_effect=AssertionError("不应联网")):
            row = douyin.parse(text)
        self.assertEqual(row, dict(source="douyin", url=SHORT, title="抖音分享 · AbCD-9_z",
                                   summary="", author="", category="视频"))
        self.assertEqual(douyin.parse("链接：" + SHORT.rstrip("/") + "。"), row)
        self.assertEqual(douyin.parse("复制打开抖音 " + SHORT + "　去看吧"), row)
        self.assertTrue(douyin.valid(row["url"]))
        self.assertFalse(douyin.has_title(row))
        self.assertTrue(douyin.link_only(row))

    def test_optional_fields_distinguish_link_title_and_description(self):
        row = douyin.parse(VIDEO, summary="正在下雨")
        self.assertFalse(douyin.has_title(row))
        self.assertFalse(douyin.link_only(row))
        self.assertTrue(douyin.has_title(douyin.parse(VIDEO, "猫")))
        self.assertFalse(douyin.link_only(douyin.parse(VIDEO, "猫")))
        self.assertTrue(douyin.link_only(douyin.parse(VIDEO, " ", "\n")))
        self.assertNotEqual(douyin.parse(VIDEO)["title"], douyin.parse(VIDEO + "6")["title"])
        self.assertEqual(douyin.parse(SHORT, "猫" * 100, "雨" * 240)["summary"], "雨" * 240)

    def test_reject_untrusted_or_ambiguous_inputs(self):
        for value in (None, 123, "", "无链接", "a" * 4096 + VIDEO,
                      "http://www.douyin.com/video/123", "file:///video/123", "javascript:" + VIDEO,
                      "https://www.douyin.com.bad.invalid/video/123", "https://v.douyin.com@evil.invalid/abc/",
                      "https://a@www.douyin.com/video/123", "https://www.douyin.com:443/video/123",
                      "https://www.douyin.com/user/123", "https://live.douyin.com/123",
                      "https://www.douyin.com/video/１２３", VIDEO + "%2fother", VIDEO + "/other",
                      VIDEO + "\\something", VIDEO + "../", VIDEO + "abc", SHORT + "more/",
                      "https://v.douyin.com/", SHORT + " " + VIDEO, "http://other.invalid " + VIDEO,
                      "www.example.invalid " + VIDEO, VIDEO + " v.douyin.com/AbC/",
                      VIDEO + "?next=https://a.invalid", SHORT + "\x00", "\u202e" + VIDEO):
            with self.subTest(value=value):
                self.assertFalse(douyin.valid(value))
                with self.assertRaises(ValueError):
                    douyin.parse(value)

    def test_reopen_requires_exact_canonical_form(self):
        for value in (VIDEO + "?a=b", SHORT + "#part", VIDEO + "/", SHORT[:-1],
                      "https://douyin.com/video/123", "复制 " + SHORT, VIDEO + "\n"):
            with self.subTest(value=value):
                self.assertFalse(douyin.valid(value))

    def test_invalid_metadata_is_not_silently_truncated(self):
        for title, summary in ((None, ""), ("", 123), ("猫" * 101, ""), ("", "雨" * 241),
                               ("标题\u202e", ""), ("", "<script>"), (SHORT, ""), ("", "www.invalid")):
            with self.subTest(title=title, summary=summary), self.assertRaises(ValueError):
                douyin.parse(VIDEO, title, summary)


if __name__ == "__main__":
    unittest.main()
