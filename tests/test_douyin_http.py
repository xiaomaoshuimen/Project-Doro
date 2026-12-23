"""仅用模拟 HTTP 响应和保留地址验证抖音访问边界，绝不连接互联网。"""
from io import BytesIO
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import MagicMock, patch

from services import douyin_http as http

SHORT = "https://v.douyin.com/abc123/"
PAGE = "https://www.iesdouyin.com/share/video/123/"
VIDEO = "https://www.douyin.com/video/123"
MEDIA = "https://v11.douyinvod.com/part/clip.mp4?token=redacted"
BODY = b"\x00\x00\x00\x18ftypisom" + b"test" * 32


def response(data=b"", mime="text/html", *, status=200, redirect="", chunked=False, headers=None):
    obj = MagicMock()
    obj.__enter__.return_value = obj
    obj.headers = {"Content-Type": mime}
    if redirect:
        status = 302
        obj.headers["Location"] = redirect
    if not chunked:
        obj.headers["Content-Length"] = str(len(data))
    obj.headers.update(headers or {})
    obj.status = status
    obj.chunked = chunked
    obj.read1.side_effect = BytesIO(data).read1
    return obj


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.target = Path(self.enterContext(TemporaryDirectory())) / "song.mp4"
        self.cancel = Event()
        self.connect = self.enterContext(patch.object(http, "HTTPSConnection"))
        self.dns = self.enterContext(patch.object(socket, "getaddrinfo"))
        self.dial = self.enterContext(patch.object(socket, "create_connection"))
        self.replies = self.connect.return_value.getresponse

    def test_expand_strips_tracking_and_stops_before_work_page(self):
        redir = response(redirect=PAGE + "?from=social&share=token#x")
        self.replies.return_value = redir
        self.assertEqual(http.expand(SHORT, self.cancel), VIDEO)
        self.connect.assert_called_once()
        self.assertEqual(self.connect.call_args.args[0], "v.douyin.com")
        req = self.connect.return_value.request.call_args
        self.assertEqual(req.args, ("GET", "/abc123/"))
        self.assertNotIn("Cookie", req.kwargs["headers"])
        self.assertNotIn("Authorization", req.kwargs["headers"])
        redir.read1.assert_not_called()
        self.connect.return_value.close.assert_called_once()

    def test_page_redirect_keeps_video_identity(self):
        self.replies.side_effect = [response(redirect=VIDEO + "?track=ignored"),
                                    response(b"document", mime="text/html; charset=UTF-8")]
        self.assertEqual(http.page(PAGE, self.cancel), b"document")
        calls = self.connect.return_value.request.call_args_list
        self.assertIn("Mobile", calls[0].kwargs["headers"]["User-Agent"])
        self.assertNotIn("Mobile", calls[1].kwargs["headers"]["User-Agent"])
        self.assertEqual(self.connect.return_value.request.call_args.args, ("GET", "/video/123"))
        self.replies.side_effect = [response(redirect=VIDEO + "9")]
        with self.assertRaises(ValueError):
            http.page(PAGE, self.cancel)

    def test_reject_untrusted_initial_and_redirect_targets(self):
        for bad in ("http://www.iesdouyin.com/share/video/123/",
                    "https://v.douyin.com@127.0.0.1/abc/", "https://douyin.com:9090/video/123",
                    "https://www.douyin.com.fake.com/video/123", "https://bad.host/video/123",
                    "https://www.douyin.com\\@localhost/video/123", "https://[::1]/video/123"):
            with self.subTest(bad=bad):
                self.connect.reset_mock()
                for op in (http.page, http.expand):
                    with self.assertRaises(ValueError):
                        op(bad, self.cancel)
                self.connect.assert_not_called()
                self.replies.return_value = response(redirect=bad)
                with self.assertRaises(ValueError):
                    http.expand(SHORT, self.cancel)
                self.connect.assert_called_once()
        for bad in ("https://evildouyinvod.com/download", "http://v.douyinvod.com/song",
                    "https://aweme.snssdk.com/aweme/v1/play/", "https://evil.snssdk.com/aweme/v1/playwm/",
                    "https://127.0.0.1/song", "file:///a.mp4", "//v.douyinvod.com.evil.net/dy.mp4"):
            with self.subTest(bad=bad):
                self.connect.reset_mock()
                self.replies.return_value = response(redirect=bad)
                with self.assertRaises(ValueError):
                    http.download(MEDIA, self.target, self.cancel)
                self.connect.assert_called_once()
                self.assertFalse(self.target.exists())

    def test_limit_redirects_and_reject_html_instead_of_short_redirect(self):
        self.replies.return_value = response(redirect=SHORT)
        with self.assertRaises(ValueError):
            http.expand(SHORT, self.cancel)
        self.assertLessEqual(self.connect.call_count, 5)
        self.replies.return_value = response(b"<html>browser only</html>")
        with self.assertRaises(ValueError):
            http.expand(SHORT, self.cancel)

    def test_pin_public_addresses_and_never_send_to_local_destinations(self):
        def address(ip):
            return (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))
        self.dns.return_value = list(map(address, [
            "127.0.0.1", "192.168.1.1", "::1", "169.254.169.254", "fd00::5",
            "::ffff:192.168.1.1", "100.64.0.1", "224.0.0.1", "198.18.0.1",
        ]))
        args = (self.cancel, http.monotonic() + 20, ("www.douyin.com", 443), 5, None)
        with self.assertRaises(ValueError):
            http._connect(*args)
        self.dial.assert_not_called()
        self.dns.return_value.append(address("203.208.32.1"))
        http._connect(*args)
        self.dial.assert_called_once_with(("203.208.32.1", 443), 5, None)

    def test_mp4_only_and_no_overwrite(self):
        vid = response(BODY, "video/mp4", chunked=True)
        vid.read1.side_effect = [BODY[:3], BODY[3:7], BODY[7:], b""]
        self.replies.side_effect = [response(redirect=MEDIA), vid]
        http.download("https://aweme.snssdk.com/aweme/v1/playwm/?video_id=123", self.target, self.cancel)
        self.assertEqual(self.connect.return_value.request.call_args_list[0].args,
                         ("GET", "/aweme/v1/playwm/?video_id=123"))
        self.assertEqual(self.target.read_bytes(), BODY)
        self.assertEqual(self.connect.return_value.request.call_args.args, ("GET", "/part/clip.mp4?token=redacted"))
        with self.assertRaises(ValueError):
            http.download(MEDIA, self.target, self.cancel)
        self.assertEqual(self.target.read_bytes(), BODY)
        self.assertEqual(self.connect.call_count, 2)

    def test_size_mime_and_truncation(self):
        with patch.object(http, "_PAGE_LIMIT", 16), patch.object(http, "_VIDEO_LIMIT", len(BODY)):
            self.replies.return_value = response(b"a" * 17, chunked=True)
            with self.assertRaises(ValueError):
                http.page(VIDEO, self.cancel)
            for invalid in (response(BODY), response(b"<html>signin</html>", "video/mp4"),
                            response(BODY + b"X", "video/mp4", chunked=True),
                            response(BODY * 2, "video/mp4"), response(BODY, "video/mp4", status=206),
                            response(BODY[:-5], "video/mp4", headers={"Content-Length": str(len(BODY))}),
                            response(BODY, "video/mp4", headers={"Content-Encoding": "gzip"})):
                self.replies.return_value = invalid
                with self.assertRaises(ValueError):
                    http.download(MEDIA, self.target, self.cancel)
                self.assertFalse(self.target.exists())

    def test_cancel_timeout_and_http_error_leave_no_partial_or_url(self):
        self.cancel.set()
        with self.assertRaises(InterruptedError):
            http.download(MEDIA, self.target, self.cancel)
        self.connect.assert_not_called()
        self.cancel.clear()
        video = response(BODY, "video/mp4")
        video.read1.side_effect = lambda n: self.cancel.set() or BODY
        self.replies.return_value = video
        with self.assertRaises(InterruptedError):
            http.download(MEDIA, self.target, self.cancel)
        self.assertFalse(self.target.exists())
        self.cancel.clear()
        with patch.object(http, "monotonic", side_effect=[0, 1, 200]):
            with self.assertRaisesRegex(ValueError, "超时"):
                http.download(MEDIA, self.target, self.cancel)
        self.assertFalse(self.target.exists())
        self.replies.side_effect = OSError(MEDIA)
        with self.assertRaises(ValueError) as error:
            http.download(MEDIA, self.target, self.cancel)
        self.assertNotIn("redacted", str(error.exception))
        self.assertFalse(self.target.exists())
