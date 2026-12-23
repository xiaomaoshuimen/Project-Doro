"""拖入单个本机媒体。先在曲库内暂存并核对音轨，完成后才显示给搜歌器。"""
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass
from itertools import chain
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Event, Lock

import av

from services import cover, douyin_outro, music_features, music_library
from services.song_audio import _deny_external
from services.song_clips import RATE


@dataclass(frozen=True)
class Imported:
    track: music_library.Track
    video: bool
    duplicate: bool
    stamp: tuple = ()
    link_saved: bool = True


class _Problem(ValueError):
    """只向界面传递自定义说明，不展示系统路径、音轨标签或解码器消息。"""


_VIDEO = {".mp4": "mov", ".mov": "mov", ".mkv": "matroska", ".webm": "matroska"}
_FORMATS = music_features._FORMATS | _VIDEO
_LOCK = Lock()


def _version(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def stamp(path: Path) -> tuple:
    """提交翻唱前比较文件标识。空元组代表已失效，不可作为有效版本。"""
    try:
        if (isinstance(path, Path) and path.suffix.lower() in cover.MEDIA
                and path.suffix.lower() in _FORMATS and music_features.ordinary(path)):
            return _version(path.lstat())
    except (OSError, ValueError):
        pass
    return ()


def _check(cancel):
    if cancel.is_set():
        raise InterruptedError


def _library():
    folder = cover.HOME / "songs"
    if (not cover._local(folder) or ".." in folder.parts
            or (os.name == "nt" and not _local_disk(folder))
            or any(p.is_symlink() or p.is_junction() for p in (*reversed(folder.parents), folder))
            or not cover.HOME.is_dir()):
        raise _Problem("请先检查本机语音目录，曲库不能放在链接或网络盘上。")
    folder.mkdir(exist_ok=True)
    return folder


def _local_disk(path):
    import ctypes
    return ctypes.windll.kernel32.GetDriveTypeW(path.anchor) in (2, 3, 6)


def _frames(media, cancel):
    # 同时检查没有音频的间隙。只解码第一条音轨，不解码视频画面。
    stream = media.streams.audio[0]
    for packet in media.demux():
        _check(cancel)
        if packet.stream.index == stream.index:
            if packet.is_corrupt:
                raise _Problem("音轨有损坏，请换一份原曲。")
            yield from packet.decode()


def _decode(media, output, cancel, *, limit=None):
    converter = av.AudioResampler(format="s16", layout="stereo", rate=RATE, frame_size=4096)
    if output:
        audio = output.add_stream("flac", rate=RATE)
        audio.codec_context.layout = "stereo"
    heard = False
    samples = 0
    for frame in chain(_frames(media, cancel), (None,)):
        _check(cancel)
        if frame is not None and (frame.is_corrupt or not 0 < frame.samples <= 2 * frame.sample_rate):
            raise _Problem("无法完整读取音轨，请换一份原曲。")
        for chunk in converter.resample(frame):
            if limit is not None and samples + chunk.samples > limit:
                part = av.AudioFrame(format="s16", layout="stereo", samples=limit - samples)
                part.sample_rate = RATE
                part.planes[0].update(memoryview(chunk.planes[0])[:part.samples * 4])
                chunk = part
            samples += chunk.samples
            if samples > 600 * RATE:
                raise _Problem("音轨超过 10 分钟，请先截取想唱的部分。")
            if not heard:
                pcm = memoryview(chunk.planes[0]).cast("h")[:chunk.samples * 2]
                heard = max(pcm) - min(pcm) > 8
            if output:
                chunk.pts = None
                output.mux(audio.encode(chunk))
            if samples == limit:
                break
        if samples == limit:
            break
    if limit is not None and samples != limit:
        raise _Problem("未能完整读取视频音轨，请重新导入。")
    if samples < .7 * RATE or not heard:
        raise _Problem("请给我一段至少 0.7 秒、有声音的演唱吧。")
    if output:
        output.mux(audio.encode())
    return samples / RATE


def _stage(path, target, cancel, expected, labels=None):
    suffix = path.suffix.lower()
    with path.open("rb") as raw:
        original = os.fstat(raw.fileno())
        if _version(original) != expected:
            raise _Problem("导入时文件发生了变化，请重新拖入。")
        # MP3 解封装器允许跳过无关前缀。不要把带媒体帧的播放列表原样留给后续播放器。
        header = raw.read(512).removeprefix(b"\xef\xbb\xbf").lstrip().lower()
        if header.startswith((b"#extm3u", b"[playlist]", b"ffconcat", b"<?xml", b"<mpd",
                              b"<asx", b"http://", b"https://")):
            raise _Problem("请拖入本机音视频原文件，不能导入播放列表或链接。")
        raw.seek(0)
        with av.open(raw, format=_FORMATS[suffix], io_open=_deny_external, timeout=5,
                     container_options={"protocol_whitelist": "none", "max_streams": "16"}) as media:
            if not media.streams.audio:
                raise _Problem("这个文件没有音轨，换一个带人声的试试吧。")
            video = suffix in _VIDEO or any(not v.disposition & av.stream.Disposition.attached_pic
                                            for v in media.streams.video)
            tags = {k.lower(): v for k, v in (media.streams.audio[0].metadata | media.metadata).items()}
            fallback, _, name = path.stem.rpartition(" - ")
            title = music_library._field(tags, "title") or name
            artist = music_library._field(tags, "artist") or fallback
            if labels is not None:
                # 链接导入只写经过筛选的曲名，不沿用容器中的地址、作者账号或临时文件名。
                title, artist = labels
            with av.open(target, mode="w", format="flac") if video else nullcontext() as output:
                if video:
                    output.metadata.update(title=title, artist=artist)
                seconds = _decode(media, output, cancel)
        if not video:
            # 原音频按字节复制，保留编码、标签和封面。
            raw.seek(0)
            remaining = original.st_size
            while remaining:
                _check(cancel)
                block = raw.read(min(remaining, 1024 * 1024))
                if not block:
                    raise _Problem("导入时文件发生了变化，请重新拖入。")
                target.write(block)
                remaining -= len(block)
        if stamp(path) != expected:
            raise _Problem("导入时文件发生了变化，请重新拖入。")
    return title, artist, seconds, video


def _same(left, right, cancel):
    with left.open("rb") as a, right.open("rb") as b:
        while True:
            _check(cancel)
            chunk = a.read(1024 * 1024)
            if b.read(1024 * 1024) != chunk:
                return False
            if not chunk:
                return True


def _publish(staged, ext, title, artist, cancel):
    """同格式、同大小、全文件逐字节一致才算同一份。重名的不同版本保留两份。"""
    size = staged.stat().st_size
    for entry in staged.parent.iterdir():
        _check(cancel)
        if entry.suffix.lower() != ext:
            continue
        try:
            if entry.lstat().st_size == size and music_features.ordinary(entry) and _same(staged, entry, cancel):
                return entry, True
        except FileNotFoundError:
            continue
    label = " - ".join(filter(None, (artist, title)))
    stem = re.sub(r'[\x00-\x1f\\/:*?"<>|]', "_", label)[:96].strip(" .") or "歌曲"
    if os.name == "nt" and os.path.isreserved(stem + ext):
        stem = "_" + stem
    for n in range(1, 1001):
        _check(cancel)
        file = staged.parent / (stem + (f" ({n})" if n > 1 else "") + ext)
        try:
            # 两种原语均不会替换已有文件。临时文件由调用者负责清理。
            if os.name == "nt":
                staged.rename(file)
            else:
                os.link(staged, file)
            return file, False
        except FileExistsError:
            continue
    raise _Problem("曲库中同名版本太多，请换个名字后再试。")


def import_media(path: Path, cancel: Event, *, labels=None) -> Imported:
    """由后台线程执行。曲库沿用现有按需索引，搜索时就能发现新文件。"""
    _check(cancel)
    try:
        expected = stamp(path)
        if not expected:
            raise _Problem("请拖入本机的音频或视频原文件，不能是链接，文件最大 512 MiB。")
        folder = _library()
        with ExitStack() as stack:
            def temporary():
                return stack.enter_context(NamedTemporaryFile(
                    dir=folder, prefix=".doro-", suffix=".part", delete_on_close=False))

            temp = temporary()
            title, artist, seconds, video = _stage(path, temp, cancel, expected, labels)
            temp.close()
            staged = Path(temp.name)
            if video and (end := douyin_outro.retained(staged, cancel)) is not None:
                # 只在确认有片尾时无损重写暂存音轨，原视频不动。
                cropped = temporary()
                with staged.open("rb") as raw, av.open(
                    raw, format="flac", io_open=_deny_external, timeout=5,
                    container_options={"protocol_whitelist": "none", "max_streams": "16"},
                ) as media, av.open(cropped, mode="w", format="flac") as output:
                    output.metadata.update(title=title, artist=artist)
                    seconds = _decode(media, output, cancel, limit=round(end * RATE))
                cropped.close()
                staged = Path(cropped.name)
            _check(cancel)
            ext = ".flac" if video else path.suffix.lower()
            with _LOCK:
                dest, duplicate = _publish(staged, ext, title, artist, cancel)
            version = stamp(dest)
            if not version:
                raise _Problem("未找到刚导入的歌曲，请检查曲库。")
            if duplicate:
                title, artist, _ = music_library._inspect(dest)
            lrc = dest.with_suffix(".lrc")
            lyrics = not lrc.is_symlink() and lrc.is_file()
            return Imported(music_library.Track(dest, title, artist, seconds, lyrics), video, duplicate, version)
    except (_Problem, InterruptedError):
        raise
    except (av.FFmpegError, ValueError, TypeError, OverflowError, EOFError):
        raise ValueError("读不出这份音频，请换一个能正常播放的文件。") from None
    except OSError:
        raise ValueError("无法导入，请检查本机文件、曲库权限和磁盘空间。") from None
