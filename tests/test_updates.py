"""不访问真实仓库。使用一次性密钥与内存中的两套发行版。"""
import base64
import hashlib
import io
import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from services import updates as u


class Response(io.BytesIO):
    status = 200
    headers = {}


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.key = Ed25519PrivateKey.generate()
        public = base64.b64encode(self.key.public_key().public_bytes_raw()).decode()
        self.config = dict(public_key=public, github="owner/app", cnb="org/group/app")
        self.enterContext(patch.object(u, "load_config", return_value=self.config))
        self.enterContext(patch.object(u, "current_version", return_value="0.9.1"))
        self.package = b"expected"
        self.new = self.sign()
        self.web = self.enterContext(patch.object(u, "_open"))
        self.progress = Mock()

    def sign(self, version="0.10.0", notes="体贴一点点"):
        value = u.Release(version, notes, False, len(self.package), hashlib.sha256(self.package).hexdigest())
        return replace(value, signature=base64.b64encode(self.key.sign(value.signing_bytes())).decode())

    def answer(self, item):
        if isinstance(item, u.Release):
            return Response(json.dumps(item.document()).encode())
        return Response(item)

    def fetch(self, release=None, cancelled=lambda: False):
        return u.download(self.root, release or self.new, self.progress, cancelled)

    def test_public_redirect_latest_and_no_release(self):
        for provider, code, target, expected in [
                ("github", 302, "https://github.com/owner/app/releases", ""),
                ("cnb", 307, "/org/group/app/-/releases/tag/v0.10.0", "v0.10.0")]:
            self.web.side_effect = HTTPError("url", code, "", {"Location": target}, io.BytesIO())
            self.assertEqual(u.latest_tag(provider, self.config[provider]), expected)
            self.assertFalse(self.web.call_args.kwargs["follow"])

    def test_unknown_redirect_and_arbitrary_paths_refused(self):
        self.web.side_effect = HTTPError("url", 302, "", {"Location": "https://bad.example/file"}, io.BytesIO())
        with self.assertRaises(u.UpdateError):
            u.latest_tag("github", "owner/app")
        for value in ("https://bad.example/x", "org/../app", "org/app?secret", ""):
            with self.assertRaises(u.UpdateError):
                u.asset_url("cnb", value, "v1.0.0", u.INSTALLER)
        for target in ("http://github.com/file", "https://github.com.bad.example", "https://bad.example"):
            with self.assertRaises(u.UpdateError):
                u._Redirect(True).redirect_request(None, None, 302, "", {}, target)

    def test_cnb_alone_when_github_unavailable(self):
        with patch.object(u, "latest_tag", side_effect=["v0.10.0", u.UpdateError("断线")]):
            self.web.return_value = self.answer(self.new)
            offer = u.check(self.root)
        self.assertEqual(offer.provider, "cnb")
        self.assertEqual(self.web.call_args.args[0],
                         "https://cnb.cool/org/group/app/-/releases/download/v0.10.0/update.json")

    def test_one_channel_is_current_when_other_unreachable(self):
        with patch.object(u, "latest_tag", side_effect=["v0.9.1", u.SourceUnavailable("offline")]):
            self.assertIsNone(u.check(self.root))

    def test_first_source_stale_second_source_is_newer(self):
        with patch.object(u, "latest_tag", side_effect=["v0.9.9", "v0.10.0"]):
            self.web.side_effect = [self.answer(self.sign("0.9.9")), self.answer(self.new)]
            self.assertEqual(u.check(self.root).provider, "github")

    def test_unconfigured_cnb_never_contacted(self):
        self.config["cnb"] = ""
        with patch.object(u, "latest_tag", return_value="") as latest:
            self.assertIsNone(u.check(self.root))
            latest.assert_called_once_with("github", "owner/app")
        self.web.assert_not_called()

    def test_conflicting_same_version_and_unsigned_new_version(self):
        with patch.object(u, "latest_tag", return_value="v0.10.0"):
            self.web.side_effect = [self.answer(self.new), self.answer(self.sign(notes="不同说明"))]
            with self.assertRaisesRegex(u.UpdateError, "不一致"):
                u.check(self.root)
            self.web.side_effect = [self.answer(replace(self.new, important=True)), self.answer(b"{}")]
            with self.assertRaises(u.UpdateError):
                u.check(self.root, manual=True)

    def test_bad_or_unsigned_manifest_stops_before_download(self):
        for item in (replace(self.new, size=0), replace(self.new, notes="different"),
                     replace(self.new, signature=""), self.sign("0.9.1"), self.sign("0.8.1")):
            with self.assertRaises(u.UpdateError):
                self.fetch(item)
        self.web.assert_not_called()

    def test_offline_ratelimit_and_manual_retry(self):
        with patch.object(u, "latest_tag", side_effect=u.UpdateError("offline")) as query:
            self.assertTrue(u.due(self.root))
            with self.assertRaises(u.UpdateError):
                u.check(self.root)
            self.assertFalse(u.due(self.root))
            self.assertIsNone(u.check(self.root))
            with self.assertRaises(u.UpdateError):
                u.check(self.root, manual=True)
            self.assertEqual(query.call_count, 4)

    def test_snooze_one_version_does_not_hide_the_next_one(self):
        self.config["github"] = ""
        with patch.object(u, "latest_tag", side_effect=["v0.10.0", "v0.10.0", "v0.10.1"]):
            u.snooze(self.root, self.new)
            self.web.side_effect = [self.answer(self.new), self.answer(self.new), self.answer(self.sign("0.10.1"))]
            self.assertIsNone(u.check(self.root))
            self.assertEqual(u.check(self.root, manual=True), self.new)
            with patch.object(u.time, "time", return_value=u._state(self.root)["checked"] + u.DAY + 1):
                self.assertTrue(u.due(self.root))
                self.assertEqual(u.check(self.root).version, "0.10.1")

    def test_download_bad_primary_can_fall_back_using_same_signed_checksum(self):
        self.web.side_effect = [self.answer(b"bad data"), self.answer(self.package)]
        path = self.fetch(replace(self.new, provider="github"))
        self.assertIn("github.com", self.web.call_args_list[0].args[0])
        self.assertIn("cnb.cool", self.web.call_args_list[1].args[0])
        self.assertEqual(path.read_bytes(), self.package)
        self.assertEqual(self.new, u.verify_installer(path, self.new.version))
        self.progress.assert_called_with(len(self.package), len(self.package))
        path.write_bytes(b"bad data")
        with self.assertRaises(u.UpdateError):
            u.verify_installer(path, self.new.version)

    def test_corrupted_or_cancelled_download_leaves_no_installer(self):
        self.web.side_effect = [self.answer(b"incomp"), self.answer(b"x"*16)]
        with self.assertRaises(u.UpdateError):
            self.fetch()
        self.web.side_effect = [self.answer(self.package)]
        with self.assertRaises(u.UpdateCancelled):
            self.fetch(cancelled=Mock(side_effect=[False, False, True]))
        self.assertFalse(list(self.root.rglob("*.part")))
        self.assertFalse(list(self.root.rglob("*.exe")))
