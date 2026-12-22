"""云端只接收解码后的音频。下载包按白名单读取，不使用远端路径。"""
import hashlib
import json
from pathlib import Path
import re
import secrets
import tarfile
from datetime import datetime
import wave

import av

from services import cover
from services.song_audio import _deny_external, check_download
from .provider import Problem

RATE = 44100
LIMIT = 600 * RATE


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def prepare_audio(path: Path, target: Path, check):
    if (not cover._local(path) or not cover._local(path.resolve())
            or path.is_symlink() or path.suffix.lower() not in cover.MEDIA or not path.is_file()):
        raise Problem("请先选择一首本机上的歌曲。")
    frames = 0
    heard = False
    converter = av.AudioResampler(format="s16", layout="stereo", rate=RATE)

    def write(frame, stream):
        nonlocal frames, heard
        for chunk in converter.resample(frame):
            frames += chunk.samples
            if frames > LIMIT:
                raise Problem("歌曲不能超过 10 分钟。")
            raw = memoryview(chunk.planes[0])[:chunk.samples * 4]
            if not heard:
                heard = any(abs(n) > 4 for n in raw.cast("h"))
            stream.writeframesraw(raw)
    try:
        with path.open("rb") as file, av.open(
            file, io_open=_deny_external, timeout=5,
            container_options={"protocol_whitelist": "none", "max_streams": "16"}
        ) as source, wave.open(str(target), "wb") as out:
            out.setparams((2, 2, RATE, 0, "NONE", ""))
            if not source.streams.audio:
                raise Problem("这份文件里没有声音，未开机。")
            for frame in source.decode(audio=0):
                check()
                if frame.is_corrupt:
                    raise Problem("这份原曲有损坏的音频片段，未开机。")
                write(frame, out)
            write(None, out)
        if frames < RATE * .7 or not heard:
            raise Problem("请选一段至少 0.7 秒、有声音的演唱。")
        return frames, digest(target)
    except (av.FFmpegError, wave.Error, OverflowError) as exc:
        raise Problem("原曲读取失败，请检查音频后再试。") from exc


def save(work, output, title, card, model_hash, frames, source_hash, check):
    """先校验声道、时长、内容摘要和模型，成品全部就绪才对桌面播放器可见。"""
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title)[:48].strip(" .") or "歌曲"
    name = "Doro-" + safe
    final = output / f"{name}-{card}-{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(4)}"
    stage = work / "ready"
    stage.mkdir()
    targets = {"result.wav": ("mix", name + ".wav"), "dry.wav": ("dry", name + "-清唱.wav"),
               "result.mp3": ("mp3", name + ".mp3"), "report.json": ("report", "质检.json")}
    seen = set()
    with tarfile.open(work / "result.tar", "r:") as package:
        for member in package:
            check()
            if (member.name not in targets or member.name in seen or not member.isreg()
                    or member.sparse or member.size < 1 or member.size > 160 * 1024**2
                    or member.name == "report.json" and member.size > 512 * 1024):
                raise Problem("云端返回的文件不符合预期，未播放。")
            seen.add(member.name)
            with package.extractfile(member) as f, (stage / targets[member.name][1]).open("xb") as dest:
                while block := f.read(1024 * 1024):
                    check()
                    dest.write(block)
    if seen != targets.keys():
        raise Problem("云端成品不完整，未播放。")
    report_file = stage / "质检.json"
    report = json.loads(report_file.read_text("utf-8"))
    if (report["source_sha256"] != source_hash or report["model_sha256"] != model_hash
            or report["model_step"] != 2000 or report["diffusion_steps"] != 15
            or card not in report["gpu"] or report["rate"] != RATE
            or not abs(report["seconds"] - frames / RATE) < .02):
        raise Problem("成品和本次点歌的音源或模型不匹配，未播放。")
    for key, filename in list(targets.values())[:3]:
        path = stage / filename
        if digest(path) != report[key]["sha256"] or abs(report[key]["frames"] - frames) > 2:
            raise Problem("音频内容校验失败，未播放。")
        if key == "mp3":
            check_download(path)
        else:
            with wave.open(str(path), "rb") as stream:
                if (stream.getframerate() != RATE or stream.getsampwidth() != 3
                        or stream.getnchannels() != (1 if key == "dry" else 2)
                        or stream.getnframes() != report[key]["frames"]):
                    raise Problem("云端返回的音轨格式异常。")
        report[key]["file"] = filename
    report_file.write_text(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2), "utf-8")
    check()
    stage.rename(final)
    return dict(kind="done", percent=100, card=card, message="云端已关机，唱好啦！",
                folder=str(final), audio=str(final / (name + ".wav")),
                dry=str(final / (name + "-清唱.wav")), mp3=str(final / (name + ".mp3")))
