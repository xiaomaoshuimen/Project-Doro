"""公开发现使用匿名固定请求。所有单测用虚构内容，不连接外站。"""
import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from services import public_feed as feed


class Response(io.BytesIO):
    status = 200
    headers = {}


BVID = "BV1abcdef234"
VIDEO = "https://www.bilibili.com/video/" + BVID + "/"
ARTICLE = "https://www.ithome.com/1/045/414.htm"
BACKUP = "https://www.ifanr.com/1703201"
CLIP = dict(bvid=BVID, title="夜晚的钢琴", desc="在雨中弹琴", owner={"name": "小鱼"}, tname="演奏")


def video(*rows):
    return json.dumps({"code": 0, "data": {"list": rows}}).encode("utf-8")


def rss(url=ARTICLE, description="文章摘要", extras=""):
    return f"""<rss xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><item>
    <title>艺术与生活</title><link>{url}</link>
    <description><![CDATA[{description}]]></description>{extras}
    </item></channel></rss>""".encode()


class PublicFeedTests(unittest.TestCase):
    def setUp(self):
        self.opener = self.enterContext(patch.object(feed, "build_opener"))
        self.request = self.opener.return_value.open

    def test_combined_anonymous_fixed_requests(self):
        self.request.side_effect = [Response(video(CLIP)), Response(rss())]
        rows, notices = feed.fetch_items()
        self.assertEqual(notices, [])
        self.assertEqual(rows, [
            dict(source="bili", title="夜晚的钢琴", summary="在雨中弹琴",
                 url=VIDEO, author="小鱼", category="演奏"),
            dict(source="article", title="艺术与生活", summary="文章摘要",
                 url=ARTICLE, author="IT之家", category=""),
        ])
        self.assertEqual([c.args[0].full_url for c in self.request.call_args_list], [feed.POPULAR, feed.ITHOME])
        for call in self.request.call_args_list:
            request = call.args[0]
            self.assertEqual(request.get_method(), "GET")
            self.assertIsNone(request.data)
            self.assertEqual(set(request.headers), {"User-agent", "Accept-encoding"})
            self.assertTrue(0 < call.kwargs["timeout"] <= feed.TIMEOUT)
        self.assertIsNone(self.opener.call_args.args[0].redirect_request(None, None, 302, "", {}, "https://x.invalid"))

    def test_bad_url_rejected_including_during_reopen(self):
        self.assertTrue(feed.valid_url("bili", VIDEO))
        self.assertTrue(feed.valid_url("bili", VIDEO.rstrip("/")))
        self.assertTrue(feed.valid_url("article", ARTICLE))
        self.assertTrue(feed.valid_url("article", BACKUP))
        for source, link in (
            ("bili", ARTICLE), ("article", VIDEO), ("bili", VIDEO + "?foo=1"),
            ("bili", VIDEO + "../../"), ("bili", VIDEO + "\n"),
            ("bili", VIDEO.replace("www.", "user@www.")),
            ("bili", VIDEO.replace("com/", "com.invalid/")),
            ("bili", VIDEO.replace("com/", "com:8000/")),
            ("bili", VIDEO.replace("https://", "http://")),
            ("article", ARTICLE + "#a"), ("article", BACKUP + "%2Fredirect"),
            ("article", "file:///test"), ("article", "https://127.0.0.1/1/045/414.htm"),
            ("bili", None), ([], VIDEO), ("anything", BACKUP),
        ):
            with self.subTest(source=source, link=link):
                self.assertFalse(feed.valid_url(source, link))
        self.assertFalse(feed.fetch_items("https://untrusted.invalid")[0])
        with self.assertRaises(ValueError):
            feed._read("https://127.0.0.1/", 1000000)
        self.request.assert_not_called()

    def test_bili_bad_rows_no_fake_caption_and_stable_identity(self):
        data = video(None, {}, dict(CLIP, bvid="../../a"), dict(CLIP, bvid="BV0abcdefghh", title=None),
                     dict(CLIP, desc="-", owner=None, short_link_v2="https://bad.invalid/"),
                     CLIP, dict(CLIP, bvid="BV1234567890", desc="暂无简介"))
        self.request.return_value = Response(data)
        rows, notices = feed.fetch_items("bili")
        self.assertFalse(notices)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["url"], VIDEO)
        self.assertEqual(rows[0]["author"], "")
        self.assertTrue(all(r["summary"] == "" for r in rows))
        self.assertEqual(self.request.call_count, 1)

    def test_rss_fallback_strips_tracking_and_markup(self):
        second = rss(BACKUP + "?utm_source=rss&amp;utm_medium=rss",
                     "<b>一</b><br>二<script>bad</script><style>url(evil)</style>"
                     "<img src='https://invalid/'> https://invalid/abc <p>#欢迎关注爱范儿公众号</p>",
                     "<dc:creator>作者</dc:creator><category>创意</category>")
        self.request.side_effect = [Response(rss("https://unknown.invalid/")), Response(second)]
        rows, notices = feed.fetch_items("article")
        self.assertFalse(notices)
        self.assertEqual(rows, [dict(source="article", title="艺术与生活", url=BACKUP,
                                     summary="一 二", author="作者", category="创意")])
        self.assertEqual([c.args[0].full_url for c in self.request.call_args_list], [feed.ITHOME, feed.IFANR])

    def test_bounded_plain_text_controls_and_links(self):
        row = dict(CLIP, title="\u202e\u0000  夜晚 &amp; 星星 &lt;b&gt;\n",
                   desc="<div>伴奏</div><iframe>no</iframe> b23.tv/test " + "琴" * 400,
                   owner={"name": "<b>鱼</b>"})
        self.request.return_value = Response(video(row))
        item = feed.fetch_items("bili")[0][0]
        self.assertEqual(item["title"], "夜晚 & 星星 ＜b＞")
        self.assertEqual(item["author"], "鱼")
        self.assertEqual(item["summary"], "伴奏 " + "琴" * 216 + "…")

    def test_partial_failure_returns_other_source_and_safe_message(self):
        self.request.side_effect = [HTTPError(feed.POPULAR, 403, "private", {}, io.BytesIO()), Response(rss())]
        rows, notices = feed.fetch_items()
        self.assertEqual([r["url"] for r in rows], [ARTICLE])
        self.assertEqual(len(notices), 1)
        self.assertIn("B 站", notices[0])
        self.assertNotIn("private", notices[0])
        self.request.side_effect = [Response(video(CLIP)), TimeoutError("private"), URLError("private")]
        rows, notices = feed.fetch_items()
        self.assertEqual([r["url"] for r in rows], [VIDEO])
        self.assertEqual(len(notices), 1)
        self.assertIn("订阅", notices[0])
        self.assertNotIn("private", notices[0])

    def test_deadline_no_more_network_and_oversize(self):
        with patch.object(feed.time, "monotonic", side_effect=[0, 9, 9, 9]):
            rows, notices = feed.fetch_items()
        self.request.assert_not_called()
        self.assertEqual(rows, [])
        self.assertEqual(len(notices), 2)
        self.assertIn("超时", notices[0])
        compressed = Response(video(CLIP))
        compressed.headers = {"Content-Encoding": "gzip"}
        for invalid in (Response(video(CLIP) + b" " * feed.LIMIT), compressed):
            self.request.return_value = invalid
            rows, notices = feed.fetch_items("bili")
            self.assertFalse(rows)
            self.assertTrue(notices)
            self.assertTrue(invalid.closed)

    def test_empty_bad_json_and_untrusted_xml(self):
        for raw in (b"null", b"{}", b'{"code":-352,"message":"private"}',
                    b'{"code":0,"data":{"list":{}}}', b"\xff", b"[" * 1200):
            self.request.return_value = Response(raw)
            rows, notices = feed.fetch_items("bili")
            self.assertFalse(rows)
            self.assertTrue(notices)
            self.assertNotIn("private", notices[0])
        bad = b'<!DOCTYPE rss [<!ENTITY x "hidden">]>' + rss()
        self.request.side_effect = [Response(bad), Response(b"<rss>")]
        rows, notices = feed.fetch_items("article")
        self.assertFalse(rows)
        self.assertTrue(notices)


if __name__ == "__main__":
    unittest.main()
