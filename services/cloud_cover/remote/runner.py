"""云端单曲任务。模型只读共享，原曲、临时文件和成品都保留在一次性任务目录。"""
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tarfile
import time


ROOT = Path(__file__).resolve().parent


def make_home(job):
    home = job / "Seed-VC"
    home.mkdir(mode=0o700)
    cache = ROOT / "Seed-VC"
    # convert 按自身文件位置创建 temp、cache 和 output，必须在任务内有独立副本。
    shutil.copyfile(cache / "convert.py", home / "convert.py")
    for name in ("cover-profile.json", "models", "source", "sv_stems.py", "training"):
        (home / name).symlink_to(cache / name)
    (job / "runtime").symlink_to(ROOT / "runtime")
    return home


def finish(job, source, files, gpu, elapsed):
    report = json.loads((Path(files["folder"]) / "质检.json").read_text("utf-8"))
    if (report["model_step"] != 2000 or report["diffusion_steps"] != 15
            or not 0.7 <= report["seconds"] <= 600):
        raise ValueError("Unexpected model or length")
    with source.open("rb") as stream:
        report.update(source_sha256=hashlib.file_digest(stream, "sha256").hexdigest(),
                      gpu=gpu, total_seconds=round(elapsed, 3))
    summary = job / "report.json"
    summary.write_text(json.dumps(report, ensure_ascii=False, allow_nan=False), "utf-8")
    partial = job / "result.tar.part"
    with tarfile.open(partial, "x", format=tarfile.USTAR_FORMAT) as archive:
        archive.add(summary, arcname="report.json", recursive=False)
        for key, name in (("mp3", "result.mp3"), ("audio", "result.wav"), ("dry", "dry.wav")):
            archive.add(files[key], arcname=name, recursive=False)
    partial.replace(job / "result.tar")


def main(job, extension):
    if (not job.is_absolute() or job.resolve(strict=True) != job or job.is_relative_to(ROOT)
            or extension not in ("wav", "m4a", "mp3", "flac", "ogg", "aac", "aif", "aiff", "opus")):
        raise ValueError("Invalid input")
    source = job / ("song." + extension)
    if source.is_symlink() or not source.is_file():
        raise ValueError("Missing audio")
    sys.path.insert(0, str(ROOT / "engine"))
    import sing

    home = make_home(job)
    start = time.monotonic()
    with sing.one_job(home):
        files = sing.produce(home, source, "cuda")
    import torch
    finish(job, source, files, torch.cuda.get_device_name(0), time.monotonic() - start)


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2])
