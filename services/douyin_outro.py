"""在本机识别抖音分享片尾。只给出高置信度的静音切点，不修改源文件。"""
from array import array
from itertools import chain
from math import sumprod
from pathlib import Path
from threading import Event

import av

from services.song_audio import _deny_external


# 8 kHz 单声道，每 40 ms 一组归一化自相关系数（百分比）。
# 描述提示音从起音到衰减的变化，不保存原始采样，也不依赖绝对音量。
_LAGS = (1, 2, 4, 8, 12, 20)
_PROFILE = (
    (81, 45, 8, -18, -16, -13), (83, 48, -3, -18, 2, -14),
    (91, 75, 36, -17, -31, -39), (95, 87, 58, -14, -58, -53),
    (95, 89, 61, -15, -79, -36), (84, 80, 42, -32, -87, 19),
    (86, 79, 36, -47, -85, 52), (92, 82, 38, -58, -87, 72),
    (95, 82, 38, -64, -88, 80), (95, 82, 38, -61, -79, 79),
)


def _matches(burst):
    error = 0.
    for i, expected in enumerate(_PROFILE):
        frame = burst[i * 320:(i + 1) * 320]
        power = sumprod(frame, frame)
        if not power:
            return False
        for lag, value in zip(_LAGS, expected):
            diff = 100 * sumprod(frame[:-lag], frame[lag:]) / power - value
            if abs(diff) > 32:
                return False
            error += diff * diff
    return error <= 10 ** 2 * len(_PROFILE) * len(_LAGS)


def _cut(pcm, duration):
    # 每格 10 ms。提示音应独立出现，前后都有静音，持续约 0.4 秒。
    count = len(pcm) // 80
    if count < 300:
        return None
    pcm = pcm[-count * 80:]
    energy = [sumprod(x, x) / 80 for x in (pcm[i:i + 80] for i in range(0, len(pcm), 80))]
    peak = max(energy[-235:])
    if peak < 120 ** 2:
        return None
    start = next(i for i in range(count - 235, count) if energy[i] >= peak * .1)
    if not 170 <= count - start <= 225:
        return None
    if (max(energy[start - 62:start - 2]) > peak * .0004
            or max(energy[start + 48:]) > peak * .0004
            or min(energy[start + 3:start + 35]) < peak * .035):
        return None
    if not _matches(pcm[(start + 1) * 80:(start + 41) * 80]):
        return None
    # 在连续静音内部落刀，给前面的尾音再留 80 ms。静音不足则保留整段。
    # AAC 压缩在明显起音前约 50 ms 就可能出现很弱的前回声。
    gap = start - 7
    while gap > start - 95 and energy[gap - 1] < peak * .00001:
        gap -= 1
    if start - gap < 20:
        return None
    end = duration - (count - gap - 8) / 100
    return end if end >= .7 else None


def retained(path: Path, cancel: Event) -> float | None:
    """只分析 Doro 提取出的 FLAC 尾部。无法确认时沿用原曲。"""
    if cancel.is_set():
        raise InterruptedError
    try:
        with path.open("rb") as file, av.open(
            file, format="flac", io_open=_deny_external, timeout=5,
            container_options={"protocol_whitelist": "none", "max_streams": "16"},
        ) as media:
            stream = media.streams.audio[0]
            if not stream.duration or not stream.time_base:
                return None
            duration = float(stream.duration * stream.time_base)
            if not 3.15 <= duration <= 600:
                return None
            if duration > 5:
                media.seek(int((duration - 5) / stream.time_base), stream=stream)
            resample = av.AudioResampler(format="s16", layout="mono", rate=8000)
            pcm = array("h")
            for frame in chain(media.decode(audio=0), (None,)):
                if cancel.is_set():
                    raise InterruptedError
                if frame is not None and frame.is_corrupt:
                    return None
                for part in resample.resample(frame):
                    pcm.frombytes(memoryview(part.planes[0])[:part.samples * 2])
                    if len(pcm) > 8 * 8000:
                        return None
            return _cut(pcm[-4 * 8000:], duration)
    except InterruptedError:
        raise
    except (av.FFmpegError, OSError, ValueError, IndexError, OverflowError, EOFError):
        return None
