"""云端推理包的离线测试。只用临时小文件，不需要启动任何实例。"""
import hashlib
import json
from pathlib import Path
import tarfile
import tempfile
import unittest

from services.cloud_cover import payload
from services.cloud_cover.remote import runner


def _sha(data):
    return hashlib.sha256(data).hexdigest()


class CloudPayloadTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = root / "Seed-VC"
        self.engine = root / "engine"
        self.work = root / "work"

        def save(path, data):
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(data)
            return _sha(data)

        for name in payload._ENGINE:
            save(self.engine / name, b"")
        for name in payload._SOURCE:
            save(self.home / name, b"")
        for name in ("Kim_Vocal_2.onnx", "kim.json"):
            save(root / "runtime/song-reference" / name, b"Kim")
        save(self.home / "convert.py", b"assert len(items)==9")
        records = []
        for path, repo in payload._PUBLIC.items():
            data = b"x" * (1024**2 if path.endswith(".pt") else 7)
            digest = save(self.home / "models" / path, data)
            records.append(dict(path=path, repo=repo, filename=path.split("/")[1],
                                size=len(data), sha256=digest, revision="a" * 40, private="secret"))
        self.manifest = self.home / "models/manifest.json"
        self.manifest.write_text(json.dumps(records), "utf-8")
        run = self.home / "training/Test"
        profile = dict(
            run="training/Test", note="secret",
            checkpoint_sha256=save(run / "Doro-SVC-2000.pth", b"model"),
            reference_sha256=save(run / "reference.wav", b"reference"),
            config_sha256=save(run / "local.yml", b"log_dir: private/secret\n"),
        )
        self.profile = self.home / "cover-profile.json"
        self.profile.write_text(json.dumps(profile), "utf-8")
        for path in (run / "dataset.json", run / "summary.txt", run / "checkpoints.json",
                     self.home / ".env", self.home / "songs/song.wav", self.engine / "other.py",
                     self.home / "source/modules/private.py"):
            save(path, b"secret")

    def prepare(self, check=lambda: None):
        return payload.prepare(self.home, self.engine, self.work, check)

    def test_reproducible_and_limited_to_inference_assets(self):
        pack = self.prepare()
        data = pack.archive.read_bytes()
        self.assertEqual(_sha(data), pack.digest)
        self.assertNotIn(b"secret", data)
        self.assertEqual(pack.model_sha256, _sha(b"model"))
        self.assertNotIn("secret", str(pack.weights))
        self.assertEqual({w["path"] for w in pack.weights}, {"big/bigvgan_generator.pt", "rmvpe/rmvpe.pt"})
        with tarfile.open(pack.archive) as tar:
            hashes = tar.extractfile("artifacts.sha256").read().decode().splitlines()
            expected = {line[66:]: line[:64] for line in hashes}
            for member in tar:
                self.assertTrue(member.isfile())
                if member.name != "artifacts.sha256":
                    self.assertEqual(_sha(tar.extractfile(member).read()), expected.pop(member.name))
            self.assertEqual(expected, {"Seed-VC/models/" + w["path"]: w["sha256"] for w in pack.weights})
            self.assertIn(b"assert len(items)==7", tar.extractfile("Seed-VC/convert.py").read())
            self.assertIn("runner.py", tar.getnames())
            self.assertIn("run.sh", tar.getnames())
            self.assertIn("setup.sh", tar.getnames())
        (self.home / "songs/song.wav").write_bytes(b"new")
        self.assertEqual(self.prepare().digest, pack.digest)
        (self.engine / "voice.py").write_bytes(b"# v2")
        self.assertNotEqual(self.prepare().digest, pack.digest)

    def test_preflight_fails_before_uploading_invalid_data(self):
        (self.home / "training/Test/reference.wav").write_bytes(b"other")
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse(list(self.work.iterdir()))

    def test_refuses_unsafe_metadata(self):
        for path, key, value in ((self.profile, "run", "training/../../elsewhere"),
                                 (self.manifest, "path", "../private"),
                                 (self.manifest, "repo", "not-an-approved-source"),
                                 (self.manifest, "revision", "a" * 40 + "; echo test")):
            with self.subTest(key=key):
                original = path.read_text("utf-8")
                data = json.loads(original)
                record = data[0] if isinstance(data, list) else data
                record[key] = value
                path.write_text(json.dumps(data), "utf-8")
                with self.assertRaises(ValueError):
                    self.prepare()
                path.write_text(original, "utf-8")

    def test_cancel_removes_partial_archive(self):
        def check():
            if self.work.exists() and any(self.work.iterdir()):
                raise InterruptedError

        with self.assertRaises(InterruptedError):
            self.prepare(check)
        self.assertFalse(list(self.work.iterdir()))

    def test_result_contains_only_the_expected_outputs(self):
        job = self.work
        job.mkdir()
        song = job / "song.wav"
        song.write_bytes(b"input")
        output = {"folder": str(job)}
        for key in ("audio", "mp3", "dry"):
            output[key] = job / key
            output[key].write_bytes(key.encode())
        report = {"model_step": 2000, "diffusion_steps": 15, "seconds": 120}
        (job / "质检.json").write_text(json.dumps(report), "utf-8")
        runner.finish(job, song, output, "RTX 3090", 60.0)
        with tarfile.open(job / "result.tar") as tar:
            self.assertEqual(set(tar.getnames()), {"report.json", "result.mp3", "result.wav", "dry.wav"})
            report = json.load(tar.extractfile("report.json"))
            self.assertEqual(report["source_sha256"], _sha(b"input"))
            self.assertEqual(report["gpu"], "RTX 3090")
