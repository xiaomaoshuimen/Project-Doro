"""短片目录与下载验证。只使用内存中的虚构响应。"""
import hashlib
import io
import unittest
from dataclasses import replace
from http.client import IncompleteRead
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError

from services import video_sources as clips


DATA = b"offline test media" * 5000


class Response(io.BytesIO):
    def __init__(self, data=DATA, status=200, **headers):
        super().__init__(data)
        self.status = status
        self.headers = {"Content-Type": "video/webm", **headers}


class VideoSourcesTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.opener = self.enterContext(patch.object(clips, "build_opener"))
        self.request = self.opener.return_value.open
        self.enterContext(patch.object(clips, "getproxies", return_value={"https": "http://me:secret@localhost"}))
        self.url = clips.catalog()[0]["url"]

    def use_sample(self):
        sample = replace(clips._BY_PAGE[self.url], size=len(DATA),
                         sha1=hashlib.sha1(DATA, usedforsecurity=False).hexdigest())
        self.enterContext(patch.dict(clips._BY_PAGE, {self.url: sample}))

    def test_catalog_is_fixed_and_only_exact_pages_are_accepted(self):
        items = clips.catalog()
        self.assertEqual(len(set(row["url"] for row in items)), 7)
        for row in items:
            self.assertEqual(set(row), {"title", "summary", "category", "source", "author", "url"})
            self.assertEqual(row["source"], "clip")
            self.assertTrue(row["url"].startswith("https://commons.wikimedia.org/wiki/File:"))
            self.assertTrue(clips.valid(row["url"]))
        items[0]["url"] = "https://example.invalid"
        self.assertEqual(clips.catalog()[0]["url"], self.url)
        for bad in (self.url + "?redirect=bad", self.url + "#x", self.url + "/../", items[0]["url"],
                    self.url.replace("https://", "https://user@"), self.url.replace("File:", "File%3A"),
                    self.url.replace("org/", "org.invalid/"), "file:///test", None, []):
            self.assertFalse(clips.valid(bad))
            with self.assertRaises(ValueError):
                clips.download(bad, self.folder)
        self.request.assert_not_called()

    def test_anonymous_streaming_request_and_local_result(self):
        self.use_sample()
        response = Response(**{"Content-Length": str(len(DATA))})
        self.request.return_value = response
        path = clips.download(self.url, self.folder)
        self.assertEqual(path.parent, self.folder)
        self.assertEqual(path.suffix, ".webm")
        self.assertEqual(path.read_bytes(), DATA)
        self.assertTrue(response.closed)
        req = self.request.call_args.args[0]
        self.assertEqual(req.full_url, "https://upload.wikimedia.org/wikipedia/commons/4/4f/Howling_Husky_Dog.webm")
        self.assertEqual(set(req.headers), {"User-agent", "Accept-encoding"})
        self.assertGreater(self.request.call_args.kwargs["timeout"], 0)
        proxy, redirect = self.opener.call_args.args
        self.assertEqual(proxy.proxies, {})
        self.assertIsNone(redirect.redirect_request(None, None, 302, "", {}, "https://example.invalid"))

    def test_corruption_rejected_and_partial_downloads_cleaned(self):
        self.use_sample()
        for response in (Response(status=302), Response(status=206), Response(**{"Content-Type": "text/html"}),
                         Response(**{"Content-Encoding": "gzip"}), Response(**{"Content-Length": "900000000"}),
                         Response(DATA[:-1]), Response(DATA + b"!"), Response(DATA[:-1] + b"!")):
            self.request.return_value = response
            with self.assertRaises(ValueError):
                clips.download(self.url, self.folder)
            self.assertTrue(response.closed)
            self.assertFalse(list(self.folder.iterdir()))

    def test_timeout_and_cancellation(self):
        with self.assertRaises(InterruptedError):
            clips.download(self.url, self.folder, lambda: True)
        self.request.assert_not_called()
        response = Response()
        self.request.return_value = response
        with self.assertRaises(InterruptedError):
            clips.download(self.url, self.folder, lambda: response.tell() > 0)
        self.assertTrue(response.closed)
        self.request.return_value = Response()
        with patch.object(clips.time, "monotonic", side_effect=[0, 0, 0, clips.DEADLINE + 1]):
            with self.assertRaises(TimeoutError):
                clips.download(self.url, self.folder)
        self.assertFalse(list(self.folder.iterdir()))

    def test_http_errors_and_interrupted_read(self):
        body = Response()
        self.request.side_effect = HTTPError(self.url, 403, "private", {}, body)
        with self.assertRaises(OSError) as error:
            clips.download(self.url, self.folder)
        self.assertNotIn("private", str(error.exception))
        self.assertTrue(body.closed)
        self.request.side_effect = None
        response = Response()
        self.request.return_value = response
        with patch.object(response, "read1", side_effect=[b"abc", IncompleteRead(b"def")]):
            with self.assertRaises(OSError):
                clips.download(self.url, self.folder)
        self.assertTrue(response.closed)
        self.assertFalse(list(self.folder.iterdir()))
