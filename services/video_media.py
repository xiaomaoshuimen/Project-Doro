"""在本地按播放时间读取视频。导出的画面和语音严格限于 [start, end)。"""
import math
from contextlib import contextmanager
from pathlib import Path

import av
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QImage

FORMATS = {".mp4": "mov", ".m4v": "mov", ".mov": "mov", ".m4a": "mov",
           ".webm": "matroska", ".mkv": "matroska"}
RATE = 16_000
MAX_PIXELS = 4096 * 2160


def _deny_external(*args):
    raise ValueError("不支持外部媒体引用")


@contextmanager
def _media(path):
    # 只交给解码器已经打开的文件和指定容器，不让它解析 URL、播放列表或外部轨道。
    try:
        path = Path(path)
        fmt = FORMATS.get(path.suffix.lower())
        if (not fmt or path.drive.startswith("\\\\") or path.resolve().drive.startswith("\\\\")
                or not path.is_file()):
            raise ValueError("请选择本地视频文件")
        settings = {"protocol_whitelist": "none", "max_streams": "32"}
        if fmt == "mov":
            settings["enable_drefs"] = "0"
        with path.open("rb") as file, av.open(
            file, format=fmt, io_open=_deny_external, timeout=5,
            container_options=settings, options={"max_pixels": str(MAX_PIXELS)},
        ) as source:
            yield source
    except InterruptedError:
        raise
    except (av.FFmpegError, OSError, OverflowError) as error:
        raise ValueError("视频文件暂时无法读取") from error


def _video(source):
    for stream in source.streams.video:
        if stream.disposition & av.stream.Disposition.attached_pic:
            continue
        if 0 < stream.codec_context.width * stream.codec_context.height <= MAX_PIXELS:
            return stream
    raise ValueError("找不到可用画面，或画面超过 4K")


def probe(path: Path) -> float:
    with _media(path) as source:
        stream = _video(source)
        if stream.duration:
            duration = float(stream.duration * stream.time_base)
        else:
            duration = (source.duration or 0) / av.time_base
        if duration <= 0:
            raise ValueError("无法确定视频时长")
        return duration


def _check(start, end, cancelled):
    if not 0 <= start < end < math.inf:
        raise ValueError("无效的时间范围")
    if cancelled():
        raise InterruptedError


def _frames(source, stream, start, end, cancelled):
    # seek 只能保证跳到前面的关键帧，输出时仍需逐帧检查实际时间。
    origin = (source.start_time or 0) / av.time_base
    if start:
        source.seek(int((origin + start) / stream.time_base), stream=stream)
    for frame in source.decode(stream):
        if cancelled():
            raise InterruptedError
        if frame.pts is None:
            continue
        stamp = round(float(frame.pts * frame.time_base) - origin, 9)
        if stamp >= end:
            break
        yield stamp, frame


def _rgb(frame, width, height):
    small = frame.reformat(width=width, height=height, format="rgb24")
    plane = small.planes[0]
    return QImage(memoryview(plane), width, height, plane.line_size, QImage.Format_RGB888).copy()


def _jpeg(frame):
    ratio = min(640 / frame.width, 360 / frame.height, 1)
    image = _rgb(frame, max(1, int(frame.width * ratio)), max(1, int(frame.height * ratio)))
    out = QBuffer()
    out.open(QIODevice.WriteOnly)
    if not image.save(out, "JPEG", 80):
        raise ValueError("无法编码视频画面")
    return bytes(out.data())


def sample(path: Path, start: float, end: float, limit: int, cancelled=lambda: False) -> list[tuple[float, bytes]]:
    """均分时段，每段优先保留变化最大的画面，静止镜头只取一次。"""
    _check(start, end, cancelled)
    if type(limit) is not int or not 1 <= limit <= 120:
        raise ValueError("无效的抽帧数")
    slots = {}
    previous = None
    check_at = start
    with _media(path) as source:
        stream = _video(source)
        for stamp, frame in _frames(source, stream, start, end, cancelled):
            if stamp < check_at:
                continue
            check_at = stamp + min(.5, (end - start) / (limit * 3))
            # 用低分辨率 RGB 色差筛选镜头，只有入选的画面才生成 JPEG。
            thumb = _rgb(frame, 16, 9)
            signature = bytes(thumb.constBits())
            score = 0
            if previous is not None:
                score = sum(abs(a - b) for a, b in zip(signature, previous)) / len(signature)
                if score < 5:
                    continue
            previous = signature
            slot = min(limit - 1, int((stamp - start) * limit / (end - start)))
            if slot not in slots or score > slots[slot][0]:
                slots[slot] = score, stamp, _jpeg(frame)
    return [(stamp, data) for _, stamp, data in slots.values()]


def _clip(frame, first, last):
    # 先裁掉边界外的音频，再重采样，避免滤波时混入下一段声音。
    result = av.AudioFrame(format=frame.format.name, layout=frame.layout.name, samples=last - first, align=1)
    result.sample_rate = frame.sample_rate
    stride = frame.format.bytes * (1 if frame.format.is_planar else len(frame.layout.channels))
    for output, original in zip(result.planes, frame.planes):
        output.update(memoryview(original)[first * stride:last * stride])
    return result


def audio(path: Path, start: float, end: float, cancelled=lambda: False) -> bytes:
    """输出单声道、16 kHz 的 s16le PCM。无音轨时返回空字节。"""
    _check(start, end, cancelled)
    pcm = bytearray()
    resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)

    def convert(chunk):
        for mono in resampler.resample(chunk):
            pcm.extend(memoryview(mono.planes[0])[:mono.samples * 2])

    with _media(path) as source:
        if not source.streams.audio:
            return b""
        stream = source.streams.audio[0]
        for stamp, frame in _frames(source, stream, start, end, cancelled):
            first = max(0, math.ceil((start - stamp) * frame.sample_rate - 1e-5))
            last = min(frame.samples, math.ceil((end - stamp) * frame.sample_rate - 1e-5))
            if first < last:
                convert(_clip(frame, first, last))
        convert(None)
    return bytes(pcm[:round((end - start) * RATE) * 2])
