"""本地翻唱入口。桌宠只读标准输出中的进度通知，语音依赖在子进程加载。"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
from pathlib import Path
import shutil
import sys
import time


class CoverError(Exception):
    """可直接显示给用户的错误提示。"""


def notify(kind, percent, message, **details):
    data = dict(kind=kind, percent=percent, message=message, **details)
    print("DORO_COVER " + json.dumps(data, ensure_ascii=False), file=sys.__stdout__, flush=True)


@contextlib.contextmanager
def one_job(home):
    """使用系统锁。即使桌宠取消子进程，下次也能重新获取这把锁。"""
    temp = home / "temp"
    temp.mkdir(exist_ok=True)
    with (temp / "cover.lock").open("a+b") as handle:
        handle.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise CoverError("已经有一首歌在翻唱了，请等它唱完再试。") from exc
        yield


def read_profile(home):
    def read(p):
        return json.loads(p.read_text(encoding="utf-8-sig"))

    try:
        profile = read(home / "cover-profile.json")
        folder = Path(profile["run"])
        if folder.anchor or ".." in folder.parts:
            raise ValueError
        run = (home / folder).resolve(strict=True)
        if not run.is_relative_to((home / "training").resolve()):
            raise ValueError
        meta = read(run / "dataset.json")
        records = read(run / "checkpoints.json")
        checkpoint = next(c for c in records if c["step"] == 2000)
        # voice.Singer 随后核验权重和参考音文件本身，本处固定训练批次和配置。
        if (checkpoint["sha256"] != profile["checkpoint_sha256"]
                or meta["reference_sha256"] != profile["reference_sha256"]
                or hashlib.sha256((run / "local.yml").read_bytes()).hexdigest()
                != profile["config_sha256"]):
            raise ValueError
    except (OSError, TypeError, KeyError, ValueError, StopIteration) as exc:
        raise CoverError("没能核对 Doro 的 2000 步歌声模型，请检查音色配置和模型文件。") from exc
    return run, checkpoint["sha256"]


def render(parts, singer, progress):
    """主唱和和声共用一次模型加载。没检测到和声时只唱主旋律。"""
    layered = parts.harmony is not None
    split = 72 if layered else 90
    counts = {}

    def track(name, samples, start, end, seed):
        def advance(i, total):
            counts[name] = total
            if not total:
                raise CoverError("没找到能唱的声部，请换一首有人声的歌。")
            label = (f"正在载入音色并准备主唱，共 {total} 段" if not i and name == "主唱"
                     else f"{name}已完成 {i}/{total} 段")
            progress(start + (end - start) * i // total, label)
        return singer.sing(samples, advance, seed=seed)

    lead = track("主唱", parts.melody, 26, split, 143)
    extra = track("和声", parts.harmony, split, 90, 5143) if layered else None
    return lead, extra, counts


def produce(home, source, device):
    stage = (0, "")

    def progress(percent, message):
        nonlocal stage
        stage = percent, message
        notify("progress", percent, message)

    def target_changed(target):
        notify("progress", *stage, gpu_target=target)

    started = time.monotonic()
    progress(1, "正在检查本地音色和歌曲")
    run, fingerprint = read_profile(home)
    sys.path.insert(0, str(home))
    import convert  # 设置离线缓存和设备环境，需要先于其他音频库导入
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import numpy as np
    import soundfile as sf
    import harmony
    import voice
    from sv_stems import split

    convert.verify(False)
    try:
        if source.suffix.lower() in {".wav", ".flac", ".ogg", ".aif", ".aiff"}:
            info = sf.info(source)
            if info.duration > 600 or info.channels > 8:
                raise ValueError
        raw = convert.load(source)
    except Exception as exc:
        raise CoverError("读取歌曲失败，请选 0.7 秒到 10 分钟内、有声音且能正常播放的文件。") from exc
    if shutil.disk_usage(home).free < len(raw) * 12 + 128 * 1024**2:
        raise CoverError("本地语音盘剩余空间不足，请留出足够的成品保存空间。")
    progress(6, "正在分离人声和伴奏，长歌需要等一会儿")
    split_at = time.monotonic()
    vocal, band = split(raw, home.parent / "runtime" / "song-reference")
    if np.max(np.abs(vocal)) < 1e-4 or np.mean(vocal**2) < .0002 * np.mean(raw**2):
        raise CoverError("这首歌里没有分出清晰的人声，试试有演唱的版本吧。")
    del raw
    progress(21, "正在对齐重复唱句，检查有没有叠唱")
    parts = harmony.separate(vocal, band)
    del vocal
    progress(25, "发现叠唱，主唱和和声会分开唱" if parts.harmony is not None
             else "按单声部处理，保留原来的旋律")
    vocals_at = time.monotonic()
    pacing = None
    if device == "cuda" and sys.platform == "win32":
        import gpu_pacing
        pacing = gpu_pacing.GpuPacer(target_changed)
    try:
        singer = voice.Singer(run, device, steps=voice.DIFFUSION_STEPS, pacing=pacing)
        lead, extra, counts = render(parts, singer, progress)
    finally:
        if pacing is not None:
            pacing.close()
    progress(91, "正在合并人声、和声和原曲伴奏")
    import mix
    timings = dict(prepare=split_at - started, separation=vocals_at - split_at, **singer.timings)
    report = dict(model_step=2000, model_sha256=fingerprint, diffusion_steps=singer.steps,
                  device=device, parts=parts.info, segments=counts,
                  stage_seconds={k: round(v, 3) for k, v in timings.items()})
    if pacing is not None:
        report["gpu_pacing"] = pacing.report()
    return mix.export(home, source.stem, band, lead, extra, parts.amount, report, progress, started)


def friendly_error(exc):
    if isinstance(exc, CoverError):
        return str(exc)
    if isinstance(exc, FileNotFoundError):
        return "本地模型或歌曲文件不完整，请检查翻唱环境。"
    if isinstance(exc, ImportError):
        return "本地翻唱环境缺少运行库，请检查独立语音环境。"
    if isinstance(exc, PermissionError):
        return "无法读歌曲或写入成品，请检查文件权限。"
    if isinstance(exc, MemoryError) or "out of memory" in str(exc).lower():
        return "内存或显存不足，可以关掉占用较多的程序再试。"
    if isinstance(exc, (RuntimeError, ValueError)) and str(exc).startswith(
            ("当前计算设备不可用", "本地音色文件校验失败", "音轨", "成品", "没有生成", "这段歌声")):
        return str(exc)
    return "这次翻唱没能完成，请检查本地语音环境或换一首歌曲再试。"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--device", choices=("cuda", "cpu"), default="cuda")
    options = parser.parse_args()
    try:
        for path in (options.home, options.source):
            if not path.is_absolute() or str(path).startswith(("\\\\", "//")):
                raise CoverError("只能选择本机文件。")
        home = options.home.resolve(strict=True)
        source = options.source.resolve(strict=True)
        with contextlib.redirect_stdout(sys.stderr), one_job(home):
            files = produce(home, source, options.device)
        notify("done", 100, "唱好啦，点一下就能听～", **files)
    except Exception as exc:
        notify("error", 0, friendly_error(exc))
        import traceback
        traceback.print_exc(file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
