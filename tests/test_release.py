"""发布命令的隔离测试。禁止真实上传，临时密钥和构建产物只在测试中使用。"""
import base64
import contextlib
import io
import os
import tomllib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import release as cli
from release import push_tag as push_real
from services import updates


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        key = Ed25519PrivateKey.generate()
        self.cfg = {"github": "org/app", "cnb": "group/app",
                    "public_key": base64.b64encode(key.public_key().public_bytes_raw()).decode()}
        self.enterContext(patch.object(updates, "load_config", return_value=self.cfg))
        self.enterContext(patch.object(updates, "current_version", return_value="0.9.1"))
        self.enterContext(patch.object(cli.release_key, "read_key", return_value=key))
        self.enterContext(patch.object(cli, "settings", return_value={"output": str(self.root / "out")}))
        self.enterContext(patch.object(cli, "assert_clean", return_value="sample"))
        self.enterContext(patch.dict(os.environ, {"DORO_GITHUB_TOKEN": "offline", "DORO_CNB_TOKEN": "offline"}))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.pre = self.enterContext(patch.object(cli.publish, "preflight"))
        self.send = self.enterContext(patch.object(cli.publish, "publish"))
        self.verify = self.enterContext(patch.object(cli.publish, "verify_public"))
        self.tag = self.enterContext(patch.object(cli, "push_tag"))
        self.notes = self.root / "notes.txt"
        self.notes.write_text("聊天时会先等一等。", encoding="utf-8")
        self.command = ["v0.10.0", "--notes", str(self.notes), "--important"]

        def build(tree, work, cfg):
            self.assertFalse((tree / ".env").exists())
            self.assertFalse((tree / "data").exists())
            self.assertEqual(tomllib.loads((tree / "pyproject.toml").read_text())["project"]["version"], "0.10.0")
            lock = tomllib.loads((tree / "uv.lock").read_text(encoding="utf-8"))
            self.assertIn("0.10.0", [p["version"] for p in lock["package"] if p["name"] == "project-xiyue"])
            path = work / "fake"
            path.write_bytes(b"offline sample only")
            return path
        self.build = self.enterContext(patch.object(cli, "build", side_effect=build))

    def test_default_preview_has_no_publication_or_git_change(self):
        original = (cli.ROOT / "pyproject.toml").read_bytes()
        self.assertEqual(cli.main(self.command), 0)
        self.assertEqual(original, (cli.ROOT / "pyproject.toml").read_bytes())
        self.pre.assert_not_called()
        self.tag.assert_not_called()
        self.send.assert_not_called()
        path = next(self.root.rglob(updates.INSTALLER))
        offer = updates.verify_installer(path, "0.10.0")
        self.assertTrue(offer.important)
        self.assertEqual(offer.notes, "聊天时会先等一等。")

    def test_missing_cnb_blocks_publication_even_if_credentials_available(self):
        self.cfg["cnb"] = ""
        self.assertEqual(cli.main(self.command + ["--publish"]), 1)
        self.pre.assert_not_called()
        self.build.assert_not_called()
        self.tag.assert_not_called()

    def test_preflight_failure_leaves_both_platforms_untouched(self):
        self.pre.side_effect = [None, cli.publish.PublishError("mock failure")]
        self.assertEqual(cli.main(self.command + ["--publish"]), 1)
        self.send.assert_not_called()
        self.build.assert_not_called()
        self.tag.assert_not_called()

    def test_two_providers_share_identical_signed_files_and_resume_after_disconnect(self):
        self.send.side_effect = [None, cli.publish.PublishError("offline"), None, None]
        self.assertEqual(cli.main(self.command + ["--publish"]), 1)
        self.assertEqual(cli.main(self.command + ["--publish"]), 0)
        self.assertEqual(self.verify.call_count, 3)
        self.assertEqual(self.build.call_count, 1)
        self.assertEqual(len({call.args[5:] for call in self.send.call_args_list}), 1)
        self.assertEqual([c.args[0] for c in self.send.call_args_list], ["github", "cnb"]*2)

    def test_tampered_output_blocks_retry(self):
        self.assertEqual(cli.main(self.command + ["--publish"]), 0)
        next(self.root.rglob(updates.INSTALLER)).write_bytes(b"tampered")
        self.assertEqual(cli.main(self.command + ["--publish"]), 1)
        self.assertEqual(self.send.call_count, 2)

    def test_failed_test_suite_blocks_tag_and_upload(self):
        self.build.side_effect = OSError("test failed")
        self.assertEqual(cli.main(self.command + ["--publish"]), 1)
        self.tag.assert_not_called()
        self.send.assert_not_called()

    def test_no_retag_or_force_push(self):
        with patch.object(cli, "git", side_effect=["v0.10.0", "another"]) as git:
            with self.assertRaises(ValueError):
                push_real(self.cfg, "0.10.0", "v0.10.0", "sample")
            self.assertNotIn("push", [call.args[0] for call in git.call_args_list])
