"""双源发布全过程用内存模拟。任何未预期的请求都会让测试失败。"""
import hashlib
import io
import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from services import updates
from tools import publish as api


class Reply(io.BytesIO):
    def __init__(self, body=b"", status=200):
        super().__init__(body if isinstance(body, bytes) else json.dumps(body).encode())
        self.status = status


class Server:
    """模拟草稿、附件上传、变更为正式版以及无凭证下载。"""

    def __init__(self, provider):
        self.github = provider == "github"
        self.root = ("https://api.github.com/repos/org/pet" if self.github
                     else "https://api.cnb.cool/org/pet")
        self.endpoint = self.root + ("/releases" if self.github else "/-/releases")
        self.release = None
        self.files = {}
        self.log = []
        self.visibility = "public" if self.github else "Public"
        self.latest = "v0.9.1"
        self.stop_before = None
        self.use_hash = True
        self.slot = None
        self.interrupt_at = None

    def store(self, name, content):
        if name == self.interrupt_at:
            raise TimeoutError("temporary-token")
        assert name not in self.files
        self.files[name] = content
        sha = hashlib.sha256(content).hexdigest()
        info = {"id": len(self.files), "name": name, "size": len(content)}
        if self.use_hash:
            if self.github:
                info["digest"] = "sha256:" + sha
            else:
                info.update(hash_value=sha, hash_algo="sha256")
        self.release["assets"].append(info)

    def __call__(self, request, timeout=None):
        url = request.full_url
        verb = request.get_method()
        host = urlsplit(url).hostname
        auth = request.get_header("Authorization")
        self.log.append((verb, url))
        assert timeout > 0
        if host in ("api.github.com", "api.cnb.cool", "uploads.github.com"):
            assert auth == "Bearer fake-token"
        else:
            assert auth is None, "令牌不应离开认证 API"
        if self.stop_before == url:
            raise HTTPError(url, 307, "secret", {"Location": "https://evil.test/secret"}, None)

        def redirect(name):
            dst = "https://asset.cnb.cool/" + name
            raise HTTPError(url, 302, "redirect", {"Location": dst}, None)

        if verb == "GET":
            if url == self.root:
                return Reply({"visibility" if self.github else "visibility_level": self.visibility})
            if url == self.root + "/-/git/head":
                return Reply({"name": "trunk"})
            if url == self.endpoint + "/latest":
                if self.latest:
                    return Reply({"tag_name": self.latest})
                raise HTTPError(url, 404, "empty", {}, None)
            if url.startswith(self.endpoint + "/tags/"):
                if not self.release or self.release["draft"]:
                    raise HTTPError(url, 404, "missing", {}, None)
                return Reply(self.release)
            if url.startswith(self.endpoint + "?"):
                return Reply([self.release] if self.release else [])
            if url == self.endpoint + "/7":
                return Reply(self.release)
            if url.startswith(self.endpoint + "/assets/"):
                redirect(list(self.files)[int(url.split("/")[-1]) - 1])
            if "/download/v0.10.0/" in url:
                redirect(url.split("/")[-1])
            if host == "asset.cnb.cool":
                return Reply(self.files[url.split("/")[-1]])
        if verb == "POST" and url == self.endpoint:
            assert not self.release
            data = json.loads(request.data)
            assert data["draft"] and not data["prerelease"]
            assert data["tag_name"] == "v0.10.0"
            if not self.github:
                assert data["target_commitish"] == "trunk" and data["make_latest"] == "false"
            self.release = dict(data, id=7 if self.github else "7", assets=[])
            return Reply(self.release, 201)
        if verb == "POST" and url.startswith("https://uploads.github.com/repos/org/pet/releases/7/assets?"):
            name = parse_qs(urlsplit(url).query)["name"][0]
            self.store(name, request.data.read())
            return Reply({}, 201)
        if verb == "POST" and url == self.endpoint + "/7/asset-upload-url":
            form = json.loads(request.data)
            assert not form["overwrite"] and form["ttl"] == 0
            name = form["asset_name"]
            return Reply(self.slot or {
                "upload_url": "https://bucket.cos.ap-shanghai.myqcloud.com/" + name + "?sign=temporary-token",
                "verify_url": self.endpoint + "/7/asset-upload-confirmation/key/" + name
            }, 201)
        if verb == "PUT" and host.endswith(".myqcloud.com"):
            self.binary = request.data.read()
            assert str(len(self.binary)) == request.get_header("Content-length")
            return Reply()
        if verb == "POST" and "/7/asset-upload-confirmation/key/" in url:
            self.store(url.split("/")[-1], self.binary)
            return Reply()
        if verb == "PATCH" and url == self.endpoint + "/7":
            assert list(self.files) == ["Doro-Setup.exe", "update.json"]
            data = json.loads(request.data)
            assert data["draft"] is False and data["make_latest"] == "true"
            self.release.update(data)
            self.latest = self.release["tag_name"]
            return Reply()
        raise AssertionError((verb, url))


class PublishTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.exe, self.manifest = folder / "Doro-Setup.exe", folder / "update.json"
        self.exe.write_bytes(b"sample")
        self.manifest.write_bytes(b"fake manifest")
        # 即便在测试失败后也不能发出真实请求。
        self.open = self.enterContext(patch.object(api._OPENER, "open"))

    def send(self, provider):
        api.publish(provider, "org/pet", "fake-token", "0.10.0", "测试更新", self.exe, self.manifest)

    def test_both_sources_stage_assets_then_publish_and_check_anonymous_urls(self):
        for provider in ("github", "cnb"):
            with self.subTest(provider=provider):
                server = Server(provider)
                server.latest = None
                self.open.side_effect = server
                self.send(provider)
                self.assertEqual(server.files, {p.name: p.read_bytes() for p in (self.exe, self.manifest)})
                self.assertEqual(server.release["body"], "测试更新")
                self.assertFalse(server.release["draft"])
                with patch.object(updates, "latest_tag", return_value=server.latest):
                    api.verify_public(provider, "org/pet", "0.10.0", self.exe, self.manifest)
                    server.files[self.exe.name] = b"second"
                    with self.assertRaises(api.PublishError):
                        api.verify_public(provider, "org/pet", "0.10.0", self.exe, self.manifest)

    def test_resume_after_manifest_upload_interruption_never_overwrites(self):
        for provider in ("github", "cnb"):
            server = Server(provider)
            self.open.side_effect = server
            server.interrupt_at = self.manifest.name
            with self.assertRaises(api.PublishError) as err:
                self.send(provider)
            self.assertNotIn("temporary-token", str(err.exception))
            self.assertTrue(server.release["draft"])
            self.assertEqual(list(server.files), [self.exe.name])
            server.interrupt_at = None
            self.send(provider)
            self.assertEqual(server.latest, "v0.10.0")
            marker = len(server.log)
            self.send(provider)
            self.assertTrue(all(verb == "GET" for verb, _ in server.log[marker:]))

    def test_mismatched_release_rejected_even_if_size_matches(self):
        server = Server("github")
        self.open.side_effect = server
        self.send("github")
        remote = deepcopy(server.release)
        self.exe.write_bytes(b"forged")
        with self.assertRaisesRegex(api.PublishError, "SHA-256"):
            self.send("github")
        self.assertEqual(remote, server.release)

    def test_mismatched_draft_refused_before_writes(self):
        server = Server("cnb")
        self.open.side_effect = server
        server.interrupt_at = self.exe.name
        with self.assertRaises(api.PublishError):
            self.send("cnb")
        self.manifest.write_bytes(b"changed")
        server.interrupt_at = None
        with self.assertRaises(api.PublishError):
            self.send("cnb")
        self.assertEqual(server.files, {})

    def test_unexpected_files_in_draft_are_not_published(self):
        server = Server("github")
        self.open.side_effect = server
        server.interrupt_at = self.manifest.name
        with self.assertRaises(api.PublishError):
            self.send("github")
        server.store("extra.exe", b"other")
        server.interrupt_at = None
        with self.assertRaises(api.PublishError):
            self.send("github")
        self.assertTrue(server.release["draft"])
        self.assertNotIn(self.manifest.name, server.files)

    def test_hash_fallback_is_streamed_without_redirecting_bearer(self):
        for provider in ("github", "cnb"):
            server = Server(provider)
            self.open.side_effect = server
            server.use_hash = False
            self.send(provider)
            self.assertTrue(any(url.startswith("https://asset.cnb.cool/") for _, url in server.log))

    def test_reject_redirect_on_api_and_foreign_slot(self):
        server = Server("cnb")
        self.open.side_effect = server
        server.stop_before = server.endpoint
        with self.assertRaisesRegex(api.PublishError, "307"):
            self.send("cnb")
        self.assertFalse(any("evil.test" in url for _, url in server.log))
        server.stop_before = None
        for host in ("https://evil.test", "http://api.cnb.cool", "https://api.cnb.cool@evil.test"):
            server.slot = {"upload_url": "https://assets.cnb.cool/key",
                           "verify_url": host + "/org/pet/-/releases/7/asset-upload-confirmation/key/app"}
            with self.assertRaises(api.PublishError):
                self.send("cnb")
        self.assertFalse(any(verb == "PUT" for verb, _ in server.log))

    def test_preflight_refuses_downgrade_or_private_repository(self):
        server = Server("github")
        self.open.side_effect = server
        server.latest = "v0.11.0"
        with self.assertRaises(api.PublishError):
            api.preflight("github", "org/pet", "fake-token", "0.10.0")
        server.visibility = "private"
        server.latest = None
        with self.assertRaises(api.PublishError):
            self.send("github")
        self.assertTrue(all(verb == "GET" for verb, _ in server.log))

    def test_public_latest_not_visible_does_not_pass(self):
        with patch.object(updates, "latest_tag", return_value="v0.9.1"), patch.object(api.time, "sleep"):
            with self.assertRaises(api.PublishError):
                api.verify_public("cnb", "org/pet", "0.10.0", self.exe, self.manifest)
        self.open.assert_not_called()

    def test_invalid_location_never_opens_network(self):
        for repo in ("../repo", "x/y?q", "x/y#frag", "x/y\n", "a@b/repo"):
            with self.assertRaises(api.PublishError):
                api.preflight("github", repo, "fake-token", "0.10.0")
        self.open.assert_not_called()
