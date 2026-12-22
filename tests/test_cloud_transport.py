"""不访问云端。验证 SSH 身份、分块重传、模型缓存、下载限额及取消清理。"""
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

from services.cloud_cover import transport as tx


def sha(data):
    return hashlib.sha256(data).hexdigest()


def check():
    pass


class TransportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)
        self.source = self.work / "不应传到云端的名字 和参数 & 'x'.wav"
        self.source.write_bytes(b"123456789")
        self.bundle = Mock(digest=sha(b"model"), archive=self.work / "model.tar", weights=[])
        self.bundle.archive.write_bytes(b"model")
        self.machine = Mock(card="3090", cleanup_pending=False)
        self.machine.row = {"SshLoginCommand": "ssh -p 1234 root@host.example", "Password": "YWJj"}
        self.machine.poll.return_value = {"Status": "Finished", "Result": {"RetCode": 0}}
        self.calls = []
        self.cache = "cached"
        self.machine.command.side_effect = self.command

    def command(self, script):
        self.calls.append(script)
        if script == tx._IDENTIFY:
            return "NVIDIA GeForce RTX 3090\nssh-rsa abc\n"
        if tx._INIT in script:
            return self.cache
        if script.startswith("mkdir -m 700 "):
            return "ok"
        if "print('clean')" in script:
            return "clean"
        raise AssertionError("Unexpected call")

    def run_job(self, verify=check):
        tx.execute(self.machine, self.bundle, self.work, self.source, self.work, verify, Mock())

    def test_host_key_must_match_before_login(self):
        with patch.object(tx.socket, "create_connection") as sock, \
                patch.object(tx.paramiko, "Transport") as transport:
            conn = transport.return_value
            key = conn.get_remote_server_key.return_value
            key.get_name.return_value = "ssh-rsa"
            key.get_base64.return_value = "untrusted"
            with self.assertRaises(tx.TransferError):
                with tx._channel(self.machine, {"ssh-rsa abc"}, "test"):
                    self.fail()
            sock.assert_called_once_with(("host.example", 1234), timeout=12)
            conn.auth_password.assert_not_called()
            conn.close.assert_called_once()

    def test_wrong_gpu_rejected_before_transferring_anything(self):
        self.machine.card = "4090"
        with self.assertRaises(tx.TransferError), patch.object(tx, "_channel") as send:
            self.run_job()
        send.assert_not_called()
        self.machine.submit.assert_not_called()

    def test_chunk_retry_only_resends_failed_piece(self):
        received = {}
        failed_once = set()
        commands = []

        def channel(_, __, command):
            piece = command.split()[-1]
            ch = MagicMock()
            ch.__enter__.return_value = ch
            ch.recv_exit_status.return_value = 0

            def send(data):
                if data == b"456" and not failed_once:
                    failed_once.add(piece)
                    raise EOFError
                received[piece] = data
            ch.sendall.side_effect = send
            return ch

        def combine(cmd):
            commands.append(cmd)
            parts = cmd.split("; cat ")[1].split(" > ")[0].split()
            self.assertTrue(failed_once.isdisjoint(parts))
            data = b"".join(received[p] for p in parts)
            return sha(data) + "  song.wav"

        with patch.object(tx, "_CHUNK", 3), patch.object(tx, "_channel", side_effect=channel) as send, \
                patch.object(tx.time, "sleep"):
            machine = Mock()
            machine.command.side_effect = combine
            tx._upload(machine, set(), self.source, "/job/song.wav",
                       sha(self.source.read_bytes()), check, Mock())
            self.assertEqual(send.call_count, 4)
            self.assertEqual(len(commands), 1)
            self.assertNotIn(self.source.name, commands[0])

    def test_oversized_or_corrupt_result_never_published(self):
        machine = self.machine
        machine.command.side_effect = None
        machine.command.return_value = f"{tx._MAX_RESULT + 1}\n{sha(b'abc')}  /job/result.tar"
        with patch.object(tx, "_channel") as channel, patch.object(tx.time, "sleep"):
            with self.assertRaises(tx.TransferError):
                tx._download(machine, set(), "/job/result.tar", self.work, check)
            channel.assert_not_called()
            machine.command.return_value = f"3\n{sha(b'abc')}  /job/result.tar"
            ch = channel.return_value.__enter__.return_value
            ch.recv_exit_status.return_value = 0
            ch.recv.side_effect = [b"def", b""] * 3
            with self.assertRaises(OSError):
                tx._download(machine, set(), "/job/result.tar", self.work, check)
            self.assertFalse((self.work / "result.tar").exists())
            self.assertFalse(list(self.work.glob("*.part")))
            ch.recv.side_effect = [b"abc", b""]
            tx._download(machine, set(), "/job/result.tar", self.work, check)
            self.assertEqual((self.work / "result.tar").read_bytes(), b"abc")

    def test_cache_hit_sends_only_anonymous_wav_and_cleans(self):
        with patch.object(tx, "_upload") as upload, patch.object(tx, "_download") as download:
            self.run_job()
        upload.assert_called_once()
        self.assertEqual(upload.call_args.args[2], self.source)
        job = upload.call_args.args[3].removesuffix("/song.wav")
        self.assertRegex(job, r"^/root/\.doro-cover/jobs/[a-f0-9]{32}$")
        self.assertEqual(download.call_args.args[2], job + "/result.tar")
        self.machine.submit.assert_called_once()
        script = self.machine.submit.call_args.args[0]
        self.assertIn("run.sh", script)
        self.assertIn(job, self.calls[-1])
        self.assertNotIn(self.source.name, script + "".join(self.calls))
        self.assertFalse(self.machine.cleanup_pending)

    def test_install_download_fallback_and_render_once(self):
        self.cache = "new"
        public = self.work / "models/whisper/model.safetensors"
        public.parent.mkdir(parents=True)
        public.write_bytes(b"abc")
        self.bundle.weights = [
            dict(repo="openai/whisper-small", filename="model.safetensors", revision="a" * 40,
                 size=3, path="whisper/model.safetensors", sha256=sha(b"abc")),
        ]
        self.machine.command.side_effect = lambda cmd: "" if cmd.startswith("if test -f") else self.command(cmd)
        with patch.object(tx, "_upload") as upload, patch.object(tx, "_download"):
            self.run_job()
        self.assertEqual([call.args[2] for call in upload.call_args_list],
                         [self.bundle.archive, self.work / "models/whisper/model.safetensors", self.source])
        fetch, setup, render = [call.args[0] for call in self.machine.submit.call_args_list]
        self.assertIn("https://hf-mirror.com/openai/whisper-small/resolve/", fetch)
        self.assertIn("Seed-VC/models/whisper/model.safetensors", setup)
        self.assertIn("bash setup.sh", setup)
        self.assertIn("run.sh", render)

    def test_cancel_timeout_failure_cleanup_even_if_check_would_raise(self):
        for err in (InterruptedError(), TimeoutError(), OSError()):
            with self.subTest(err=type(err)), patch.object(tx, "_upload", side_effect=err):
                with self.assertRaises(type(err)):
                    self.run_job()
                self.assertIn("print('clean')", self.calls[-1])
                self.machine.submit.assert_not_called()

    def test_cancel_during_render_never_resubmits_and_marks_cleanup_failure(self):
        def missed(cmd):
            if "print('clean')" in cmd:
                raise TimeoutError
            return self.command(cmd)

        self.machine.command.side_effect = missed
        self.machine.poll.side_effect = InterruptedError
        with patch.object(tx, "_upload"), patch.object(tx, "_download") as receive:
            with self.assertRaises(InterruptedError):
                self.run_job()
        receive.assert_not_called()
        self.machine.submit.assert_called_once()
        self.assertTrue(self.machine.cleanup_pending)

    def test_init_reuses_ready_cache_only_and_scrubs_specific_jobs(self):
        root = self.work / "cloud"
        script = f"digest={self.bundle.digest!r}\n" + tx._GUARD + tx._INIT
        script = script.replace(tx._ROOT, root.as_posix())

        def initialize():
            return subprocess.run([sys.executable, "-I", "-c", script], capture_output=True, text=True)

        self.assertEqual(initialize().stdout.strip(), "new")
        model = root / "models" / self.bundle.digest
        old = root / "jobs" / ("a" * 32)
        other = root / "jobs" / "keep"
        old.mkdir()
        other.mkdir()
        (old / "song.wav").write_bytes(b"temporary")
        (model / ".ready").write_text(self.bundle.digest)
        for name in ("run.sh", "setup.sh", "runner.py", "artifacts.sha256"):
            (model / name).touch()
        self.assertEqual(initialize().stdout.strip(), "cached")
        self.assertFalse(old.exists())
        self.assertTrue(other.exists())
        (root / ".owner").write_text("someone else")
        self.assertNotEqual(initialize().returncode, 0)
        self.assertTrue(model.exists())

    def test_untrusted_paths_never_reach_shell(self):
        for field, value in (("filename", "x;id"), ("repo", "untrusted/user$X"), ("path", "../credentials")):
            w = dict(repo="openai/whisper-small", filename="model.safetensors", revision="a" * 40,
                     size=3, path="whisper/model.safetensors", sha256=sha(b"abc"))
            w[field] = value
            with self.assertRaises(tx.TransferError):
                tx._public_files([w], "job")
        self.bundle.digest = "../bad"
        with self.assertRaises(tx.TransferError):
            self.run_job()
        self.machine.command.assert_not_called()
