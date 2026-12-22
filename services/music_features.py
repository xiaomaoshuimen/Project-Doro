"""在本地分析开头最多 24 秒的声音。只返回相对特征，不保存波形或歌曲信息。"""
from hashlib import sha256
from itertools import chain
import math
import os
from pathlib import Path
import stat

import av

from services import cover
from services.song_audio import _deny_external


# 明确指定解封装器，避免把改了后缀的播放列表当作媒体源。
_FORMATS = {".wav": "wav", ".mp3": "mp3", ".flac": "flac", ".m4a": "mov", ".aac": "aac",
            ".ogg": "ogg", ".opus": "ogg", ".aif": "aiff", ".aiff": "aiff"}
_RATE = 16000
_HZ = 50  # 每 20 毫秒一个统计窗口
_WINDOW = _RATE // _HZ


def ordinary(path):
    if not cover._local(path) or ".." in path.parts:
        return False
    if os.name == "nt":
        import ctypes
        if os.path.isreserved(path) or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3, 6):
            return False  # 不访问映射到网络的盘符。
    for part in reversed(path.parents):
        if part.is_symlink() or part.is_junction():
            return False
    info = path.lstat()
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            and 32 <= info.st_size <= 512 * 1024**2)


def _windows(media, limit):
    converter = av.AudioResampler(format="s16", layout="mono", rate=_RATE, frame_size=_WINDOW)
    levels, edges = [], []
    signature = sha256()
    for frame in chain(media.decode(audio=0), (None,)):
        if frame is not None and (frame.is_corrupt or not 0 < frame.samples <= frame.sample_rate * 2):
            return None
        for chunk in converter.resample(frame):
            if chunk.samples < _WINDOW:
                continue
            x = memoryview(chunk.planes[0]).cast("h")[:_WINDOW]
            if len(levels) < 4 * _HZ:
                signature.update(x)
            power = math.sumprod(x, x)
            # 去掉直流偏移。差分能量用相邻样本内积展开，避免逐个样本跑 Python 循环。
            energy = power - sum(x) ** 2 / _WINDOW
            delta = 2 * (power - math.sumprod(x[1:], x[:-1])) - x[0] ** 2 - x[-1] ** 2
            levels.append(math.sqrt(max(0, energy) / _WINDOW))
            edges.append(math.sqrt(max(0, delta) / _WINDOW))
            if len(levels) == limit:
                return levels, edges, signature.hexdigest()
    return levels, edges, signature.hexdigest()


def _describe(levels, edges):
    if len(levels) < 4 * _HZ:
        return None
    reference = sorted(levels)[int(.95 * len(levels))]
    if reference < 32:  # 16 位音频约 -60 dBFS
        return None
    active = [i for i, level in enumerate(levels) if level >= max(8, reference / 100)]
    if len(active) < max(_HZ, len(levels) / 5):
        return None

    # 差分相对于信号本身越强，高频通常越多。对数压缩使低频区仍可区分。
    ratio = sum(edges[i] for i in active) / sum(levels[i] for i in active)
    brightness = math.log2(1 + 10 * ratio) / 4

    # 去除首尾留白，以响度的 95 分位归一化，限制孤立爆音的影响。
    envelope = [min(1.3, level / reference) for level in levels[active[0]:active[-1] + 1]]
    # 每秒内 40 毫秒急升的总幅度，忽略细小波动。它衡量重音，不推断 BPM。
    rises = sum(max(0., b - a - .08) for a, b in zip(envelope, envelope[2:]))
    pulse = rises * _HZ / (5 * len(envelope))

    # 对比 200 毫秒平均响度的高低十分位，24 dB 差距对应满分。
    blocks = sorted(sum(envelope[i:i + 10]) / 10 for i in range(0, len(envelope) - 9, 10))
    soft, loud = blocks[len(blocks) // 10], blocks[-1 - len(blocks) // 10]
    dynamics = 20 * math.log10(max(.01, loud) / max(.01, soft)) / 24
    scores = dict(brightness=brightness, pulse=pulse, dynamics=dynamics)
    return {name: min(100, max(0, round(100 * value))) for name, value in scores.items()}


def _read(path, seconds):
    try:
        if (not isinstance(path, Path) or not isinstance(seconds, (float, int))
                or not math.isfinite(seconds) or seconds < 4):
            return None
        fmt = _FORMATS.get(path.suffix.lower())
        if not fmt or not ordinary(path):
            return None
        with path.open("rb") as file:
            if fmt in ("wav", "aiff"):
                header = file.read(12)
                size = int.from_bytes(header[4:8], "little" if fmt == "wav" else "big")
                if size + 8 > os.fstat(file.fileno()).st_size:
                    return None  # 头部声明的数据量大于实际文件，已经截断。
                file.seek(0)
            with av.open(file, format=fmt, io_open=_deny_external, timeout=5,
                         container_options={"protocol_whitelist": "none", "max_streams": "8"}) as media:
                if len(media.streams.audio) != 1 or any(
                        not v.disposition & av.stream.Disposition.attached_pic for v in media.streams.video):
                    return None
                return _windows(media, int(min(24, seconds) * _HZ))
    except (av.FFmpegError, OSError, ValueError, OverflowError, EOFError):
        return None


def extract(path: Path, *, seconds: float = 24) -> dict[str, int] | None:
    """仅统计已经听过的部分。明亮度、重音起伏和强弱对比各为 0～100。"""
    result = _read(path, seconds)
    return _describe(*result[:2]) if result else None


def listen(path: Path, seconds: float):
    """开头用作线索，后段独立形成听感。短片只有当次印象，不把同一段当成答案。"""
    result = _read(path, seconds)
    if not result:
        return None
    levels, edges, signature = result
    cut = min(len(levels) // 2, 8 * _HZ) if len(levels) >= 8 * _HZ else len(levels)
    opening = _describe(levels[:cut], edges[:cut])
    if opening is None:
        return None
    return signature, opening, _describe(levels[cut:], edges[cut:])
