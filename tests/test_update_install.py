"""在隔离目录验证更新交接。不启动安装程序、不改注册表。"""
import base64
import hashlib
import json
import os
import subprocess
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from zipfile import ZipFile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from services import history_store, storage, update_install as install, updates


class InstallTests(unittest.TestCase):
    def setUp(self):
        temp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = temp / "本地资料"
        self.data = self.root / "data"
        self.data.mkdir(parents=True)
        self.enterContext(patch.multiple(storage, ROOT=self.root, DATA_DIR=self.data))
        self.app = temp / "桌宠 安装 & 测试"
        (self.app / "_internal").mkdir(parents=True)
        (self.app / "_internal" / "runtime").write_bytes(b"old library")
        (self.app / "Doro.exe").write_bytes(b"old exe")
        key = Ed25519PrivateKey.generate()
        public = base64.b64encode(key.public_key().public_bytes_raw()).decode()
        self.enterContext(patch.object(updates, "load_config", return_value={"public_key": public}))
        self.enterContext(patch.object(updates, "current_version", return_value="0.9.1"))
        package = b"offline-example"
        proposal = updates.Release("0.10.0", "更新", False, len(package),
                                   hashlib.sha256(package).hexdigest())
        signature = base64.b64encode(key.sign(proposal.signing_bytes())).decode()
        self.release = replace(proposal, signature=signature)
        self.package = self.data / "updates" / self.release.version / updates.INSTALLER
        self.package.parent.mkdir(parents=True)
        self.package.write_bytes(package)
        self.package.with_name(updates.MANIFEST).write_text(
            json.dumps(self.release.document()), encoding="utf-8")
        self.child = self.enterContext(patch.object(install, "_child"))
        self.warn = self.enterContext(patch.object(install, "_warn"))

    def test_dev_cannot_handoff_or_launch_other_installation(self):
        self.assertFalse(install.available())
        with self.assertRaises(ValueError):
            install.launch(self.package, self.release)
        with patch.object(install, "_installed_dir", return_value=self.app):
            self.assertFalse(install.available())
            with patch.object(install.sys, "executable", str(self.app / "Doro.exe")):
                self.assertTrue(install.available())
                with self.assertRaises(ValueError):
                    install.launch(self.app / "Doro.exe", self.release)
        self.child.assert_not_called()

    def test_other_path_malformed_version_or_downgrade_rejected(self):
        for version in ("0.9.1", "0.9.0", "..", "1.2.3/../x", "1.2;exit"):
            with self.subTest(version=version), self.assertRaises((ValueError, updates.UpdateError)):
                install._package(version)

    def test_handoff_requires_signed_bytes_and_working_helper(self):
        with (patch.object(install, "_installed_dir", return_value=self.app),
              patch.object(install.sys, "executable", str(self.app / "Doro.exe"))):
            self.child.return_value.poll.return_value = 1
            with self.assertRaises(OSError):
                install.launch(self.package, self.release)
            helper, command, version, nonce = self.child.call_args.args
            self.assertEqual(command, "--finish-update")
            self.assertEqual(version, self.release.version)
            self.assertEqual(helper.read_bytes(), b"old exe")
            self.assertFalse((helper.parent / (nonce + ".go")).exists())
            self.package.write_bytes(b"changed")
            with self.assertRaises(updates.UpdateError):
                install.launch(self.package, self.release)
            self.child.assert_called_once()

    def test_handoff_commits_only_after_helper_ready(self):
        def ready(path, _command, _version, nonce):
            (path.parent / nonce).touch()
            return Mock(**{"poll.return_value": None})

        self.child.side_effect = ready
        with (patch.object(install, "_installed_dir", return_value=self.app),
              patch.object(install.sys, "executable", str(self.app / "Doro.exe"))):
            install.launch(self.package, self.release)
        helper, _, _, nonce = self.child.call_args.args
        self.assertTrue((helper.parent / (nonce + ".go")).is_file())
        self.assertFalse((helper.parent / "data.zip").exists())

    def test_backup_respects_active_history_but_does_not_copy_keys_or_old_chats(self):
        (self.root / ".env").write_bytes(b"private")
        (self.data / storage.MEMORIES).write_bytes(b"remember me")
        (self.data / storage.HISTORY).write_bytes(b"[]")
        external = self.root / "自己的聊天"
        external.mkdir()
        history_store.relocate(self.data, external)
        (external / storage.HISTORY).write_bytes(b"current")
        (self.data / storage.HISTORY).write_bytes(b"old records")
        backup = install._backup_program(self.app).parent
        install._backup_data(backup)
        with ZipFile(backup / "data.zip") as archive:
            self.assertEqual(set(archive.namelist()), {"external/history.json", "data/memories.json",
                                                       "data/history_location.json"})
            self.assertEqual(archive.read("external/history.json"), b"current")
        (external / storage.HISTORY).unlink()
        with self.assertRaises(OSError):
            install._backup_data(backup)
        with ZipFile(backup / "data.zip") as archive:
            self.assertEqual(archive.read("external/history.json"), b"current")

    def test_unrelated_directory_not_discarded(self):
        backup = self.root / "update-backup" / "program"
        backup.mkdir(parents=True)
        (backup / "file").write_bytes(b"unrelated")
        with self.assertRaises(ValueError):
            install._backup_program(self.app)
        self.assertEqual((backup / "file").read_bytes(), b"unrelated")

    def test_original_process_still_alive_no_install(self):
        program = install._backup_program(self.app)
        with (patch.object(install, "_installed_dir", return_value=self.app),
              patch.object(install.sys, "executable", str(program / "Doro.exe")),
              patch.object(install, "_wait_for_exit", return_value=False)):
            result = install.finish(self.release.version, "c" * 32)
        self.assertEqual(result, 1)
        self.child.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows 进程句柄")
    def test_unrelated_parent_process_cannot_authorize_installation(self):
        ready = self.root / "should-not-be-created"
        with patch.object(install.os, "getppid", return_value=os.getpid()):
            self.assertFalse(install._wait_for_exit(ready, self.app))
        self.assertFalse(ready.exists())

    @unittest.skipUnless(os.name == "nt", "Windows 文件共享锁")
    def test_package_locked_and_signature_rechecked_on_disk(self):
        with install._verified_setup(self.package, self.release.version):
            with self.assertRaises(PermissionError):
                self.package.write_bytes(b"changed")
        self.package.write_bytes(b"changed")
        program = install._backup_program(self.app)
        self.assertTrue(install._apply(self.app, program, self.release.version))
        self.child.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows 更新助手")
    def test_installs_only_after_exit_checks_then_restarts_from_registered_path(self):
        program = install._backup_program(self.app)
        self.child.return_value.wait.return_value = 0
        with (patch.object(install, "_installed_dir", return_value=self.app),
              patch.object(install.sys, "executable", str(program / "Doro.exe")),
              patch.object(install, "_wait_for_exit", return_value=True)):
            self.assertEqual(install.finish(self.release.version, "a" * 32), 0)
        calls = [item.args for item in self.child.call_args_list]
        self.assertEqual(calls[0][0], self.package)
        self.assertFalse(self.package.exists())
        for option in ("/NORESTART", "/NOCLOSEAPPLICATIONS", "/DIR=" + str(self.app)):
            self.assertIn(option, calls[0])
        self.assertEqual(calls[1], (self.app / "Doro.exe", "--smoke-test", self.release.version))
        self.assertEqual(calls[2], (self.app / "Doro.exe",))
        self.warn.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows 更新助手")
    def test_broken_upgrade_restores_old_program_without_touching_history(self):
        (self.data / storage.HISTORY).write_bytes(b"[]")
        program = install._backup_program(self.app)
        (self.app / "Doro.exe").write_bytes(b"bad exe")
        (self.app / "_internal" / "runtime").write_bytes(b"bad library")
        self.child.return_value.wait.side_effect = [0, 20, 21, 0]
        self.assertIn("恢复", install._apply(self.app, program, self.release.version))
        self.assertEqual((self.app / "Doro.exe").read_bytes(), b"old exe")
        self.assertEqual((self.app / "_internal" / "runtime").read_bytes(), b"old library")
        self.assertEqual((self.data / storage.HISTORY).read_bytes(), b"[]")
        self.assertEqual(self.child.call_args.args[-1], "0.9.1")

    def test_actual_startup_failure_after_smoke_test_restarts_old_version_once(self):
        program = install._backup_program(self.app)
        (self.app / "Doro.exe").write_bytes(b"bad exe")
        self.child.return_value.wait.side_effect = [1, 0, subprocess.TimeoutExpired("ok", 4)]
        with (patch.object(install, "_installed_dir", return_value=self.app),
              patch.object(install.sys, "executable", str(program / "Doro.exe")),
              patch.object(install, "_wait_for_exit", return_value=True),
              patch.object(install, "_apply", return_value="")):
            self.assertEqual(install.finish(self.release.version, "a" * 32), 1)
        self.assertEqual(self.child.call_count, 3)
        self.child.return_value.kill.assert_not_called()
        self.assertEqual((self.app / "Doro.exe").read_bytes(), b"old exe")
        self.assertIn("已恢复", self.warn.call_args.args[0])
