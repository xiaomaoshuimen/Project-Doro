"""本地截取翻唱片段。只将选中的声音交给后续翻唱任务。"""
from dataclasses import dataclass
from itertools import chain
import math
from pathlib import Path
import re
from threading import Event
import unicodedata
import wave

import av

from services import cover
from services.song_audio import _deny_external


RATE = 44100
_LRC_LIMIT = 512 * 1024
_STAMP = re.compile(r"\[(\d{1,3}):([0-5]\d(?:[.:]\d{1,3})?)\]")
_CHORUS = re.compile(r"^\s*[\[【(（]?\s*(?:副歌|chorus|refrain)\s*\d*\s*(?:[]】)）:：]|\Z)", re.I)


@dataclass(frozen=True)
class Clip:
    kind: str  # range 指定时间，lyric 按歌词，chorus 副歌，excerpt 代表片段
    seconds: float = 25
    start: float = 0
    lyric: str = ""
    occurrence: int = 0  # 0 选证据最充分的一段，-1 选择最后一段
    fixed: bool = False

    @property
    def natural(self):
        return self.kind == "chorus" and self.seconds == 25 and not self.fixed


def _check(cancel):
    if cancel.is_set():
        raise InterruptedError


def _words(line):
    return "".join(c for c in unicodedata.normalize("NFKC", line).casefold() if c.isalnum())


def _lyrics(source):
    """只读同目录下的同名小型歌词文件。"""
    path = source.with_suffix(".lrc")
    try:
        if path.is_symlink() or not path.is_file():
            return []
        with path.open("rb") as file:
            raw = file.read(_LRC_LIMIT + 1)
        if len(raw) > _LRC_LIMIT:
            return []
        try:
            text = raw.decode("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("gb18030")
    except (OSError, UnicodeError):
        return []
    return parse_lrc(text)


def parse_lrc(text: str) -> list[tuple[float, str, bool]]:
    """按时间返回起点、匹配用的归一化歌词和副歌标记。支持同一行多个时间戳。"""
    if not isinstance(text, str) or len(text) > _LRC_LIMIT:
        return []
    text = text.lstrip("\ufeff")
    offset = re.search(r"\[offset:\s*([+-]?\d{1,6})\s*\]", text, re.I)
    advance = int(offset[1]) / 1000 if offset else 0
    rows = []
    mark_next = False
    for line in text.splitlines():
        if len(line) > 2048:
            continue
        times = _STAMP.findall(line)
        body = _STAMP.sub("", line).strip()
        marked = bool(_CHORUS.match(body))
        if not times:
            mark_next |= marked
            continue
        words = _words(re.sub(r"<\d+:\d+(?:[.:]\d+)?>", "", _CHORUS.sub("", body)))
        for minute, second in times:
            start = int(minute) * 60 + float(second.replace(":", ".")) - advance
            if -1 <= start < 600 and (words or marked or mark_next):
                rows.append((max(0., start), words, marked or mark_next))
            if len(rows) > 6000:
                return []
        mark_next = False
    return sorted(rows, key=lambda row: row[0])


def has_lyric(source, clip):
    """找歌与截取使用同一个歌词定位规则，支持跨行的短句。"""
    if not clip or clip.kind != "lyric":
        return False
    try:
        return bool(_from_lyrics(_lyrics(source), clip))
    except ValueError:
        return False


def _from_lyrics(rows, clip, *, online=False):
    if clip.kind == "lyric":
        phrase = _words(clip.lyric)
        if len(phrase) < 2 or len(clip.lyric) > 160:
            raise ValueError("请给我一句更明确的歌词，或者直接告诉我起止时间。")
        for i, (start, line, _) in enumerate(rows):
            # 一句歌词有时被拆成几行。必须从当前行开始匹配，避免提前几句开唱。
            if line and 0 <= "".join(row[1] for row in rows[i:i+5]).find(phrase) < len(line):
                return start, "按歌词定位"
        if online:
            raise ValueError("没在网易云歌词里找到这句，试试另一句或告诉我起止时间吧。")
        raise ValueError("没在歌曲旁的同名 .lrc 里找到这句歌词。可以发「查歌词 歌手 - 歌名」，也可以告诉我起止时间。")

    for start, _, marked in rows:
        if marked:
            return start, "歌词标注的副歌"
    # 连续两句相同、隔开一段时间才再次出现，优先选重复次数最多的一组。
    pairs = {}
    for (start, line, _), (following, other, _) in zip(rows, rows[1:]):
        if line and other and line != other and len(line + other) >= 8 and 0 < following - start < 12:
            times = pairs.setdefault((line, other), [])
            if not times or start - times[-1] > 8:
                times.append(start)
    best = max(pairs.values(), key=len, default=[])
    if len(best) > 1:
        return best[0], "按重复歌词估计副歌"
    return None


def chorus_start(rows) -> float | None:
    """只用歌词定位副歌，无法确定时留空。"""
    result = _from_lyrics(rows, Clip("chorus"))
    return result[0] if result else None


def _local_media(source):
    return (cover._local(source) and not source.is_symlink() and cover._local(source.resolve())
            and source.is_file() and source.suffix.lower() in cover.MEDIA)


def _open_audio(file):
    return av.open(file, io_open=_deny_external, timeout=5,
                   container_options={"protocol_whitelist": "none", "max_streams": "16"})


def duration(source: Path) -> float:
    """只读本机第一条音轨的时长，无法核实时返回 0。"""
    try:
        if not _local_media(source):
            return 0.
        with source.open("rb") as file, _open_audio(file) as media:
            if not media.streams.audio:
                return 0.
            stream = media.streams.audio[0]
            if stream.duration and stream.time_base:
                seconds = float(stream.duration * stream.time_base)
            else:
                seconds = (media.duration or 0) / av.time_base
            return seconds if math.isfinite(seconds) and seconds > 0 else 0.
    except (OSError, ValueError, av.FFmpegError, OverflowError):
        return 0.


def _pcm(source, cancel, *, analyze=False):
    """分析时只保留每半秒的特征。导出时按帧写入，避免把完整的立体声放进内存。"""
    rate = 4000 if analyze else RATE
    channels = 1 if analyze else 2
    converter = av.AudioResampler(format="s16", layout="mono" if analyze else "stereo",
                                  rate=rate, frame_size=rate // 2 if analyze else 4096)
    with source.open("rb") as file, _open_audio(file) as media:
        if not media.streams.audio:
            raise ValueError("这个文件里没有音轨，换一段带演唱的吧。")
        samples = 0
        for frame in chain(media.decode(audio=0), (None,)):
            _check(cancel)
            if frame is not None and frame.is_corrupt:
                raise ValueError("这段音频有损坏，换一份原曲试试吧。")
            for chunk in converter.resample(frame):
                samples += chunk.samples
                if samples > 600 * rate:
                    raise ValueError("请选择 10 分钟以内的歌曲。")
                yield memoryview(chunk.planes[0]).cast("h")[:chunk.samples * channels]


def _averages(values, width):
    total = sum(values[:width])
    yield total / width
    for end in range(width, len(values)):
        total += values[end] - values[end - width]
        yield total / width


def _from_audio(source, clip, cancel):
    """用低采样率音频的局部相关性和响度走势找重复乐段。结果不等于准确的曲谱标注。"""
    levels, tones = [], []
    for pcm in _pcm(source, cancel, analyze=True):
        if len(pcm) < 1000:
            break
        power = math.sumprod(pcm, pcm)
        levels.append(math.sqrt(power / len(pcm)))
        tones.append(tuple(math.sumprod(pcm[lag:], pcm[:-lag]) / max(1, power)
                           for lag in (1, 2, 4, 7, 11, 17)))
    if not levels or max(levels) < 5:
        raise ValueError("这段音频里没听到声音，换一首试试吧。")
    n = len(levels)
    peak = max(5, sorted(levels)[int(.9 * n)])
    loud = [min(1, level / peak) if level > max(4, peak / 40) else 0 for level in levels]
    shape = [tone + (volume,) for tone, volume in zip(tones, loud)]
    change = [0.] + [min(1, math.dist(a, b)) for a, b in zip(shape, shape[1:])]
    if clip.kind == "excerpt":
        width = min(n, max(2, round(clip.seconds * 2)))
        scores = list(_averages([v * (.7 + .3 * d) for v, d in zip(loud, change)], width))
        return scores.index(max(scores)) / 2, "按声音强弱与变化选段"

    # 对比间隔不同的两段。持续噪声的频带分布也会反复相似，排除缺少音调的窗口。
    width = min(24, max(8, round(clip.seconds * 2)), max(8, n // 4))
    strength = list(_averages(loud, width))
    variation = list(_averages(change, width))
    pitched = list(_averages([max(map(abs, tone)) for tone in tones], width))
    best, first = 0., None
    for gap in range(width + 2, n - width + 1):
        _check(cancel)
        matches = [max(0., 1 - math.dist(shape[i], shape[i + gap]))
                   if loud[i] and loud[i + gap] else 0. for i in range(n - gap)]
        for i, match in enumerate(_averages(matches, width)):
            if match < .62 or variation[i] < .04 or pitched[i] < .2:
                continue
            score = match * (.5 + .4 * strength[i] + .1 * variation[i])
            if score > best:
                best, first = score, i
    if first is None:
        raise ValueError("没听出明显的重复段落，告诉我副歌的起止时间吧。")
    return first / 2, "按重复乐段估计副歌"


def _fade(piece, offset, length):
    """只复制首尾的少量双声道 PCM，减少硬切的爆音。"""
    attack, release = int(.04 * RATE), int(.14 * RATE)
    if offset >= attack and offset + len(piece) // 2 <= length - release:
        return piece
    samples = memoryview(bytearray(piece.cast("B"))).cast("h")
    for i in range(0, len(samples), 2):
        pos = offset + i // 2
        gain = min(1., pos / attack, (length - 1 - pos) / release)
        samples[i] = round(samples[i] * gain)
        samples[i+1] = round(samples[i+1] * gain)
    return samples


def _write(source, dest, start, seconds, cancel, *, fade=False):
    begin, length = round(start * RATE), round(seconds * RATE)
    pos = written = 0
    heard = False
    with wave.open(dest, "wb") as wav:
        wav.setparams((2, 2, RATE, 0, "NONE", ""))
        for pcm in _pcm(source, cancel):
            a = max(0, begin - pos)
            b = min(len(pcm) // 2, begin + length - pos)
            pos += len(pcm) // 2
            if b > a:
                piece = pcm[2 * a:2 * b]
                if not heard:
                    heard = any(abs(v) > 4 for v in piece)
                if fade:
                    piece = _fade(piece, written, length)
                wav.writeframesraw(piece.cast("B"))
                written += b - a
            if written == length:
                break
    _check(cancel)
    if written < .7 * RATE:
        raise ValueError("这段超出了歌曲范围，至少要保留 0.7 秒哦。")
    if not heard:
        raise ValueError("选中的片段没有声音，换个时间段试试吧。")
    return written / RATE


def extract(source: Path, target: Path, clip: Clip, cancel: Event, *,
            online_lrc: str = "", song=None, end_limit: float | None = None) -> tuple[float, float, str]:
    """剪出本地 WAV，返回起点、实际秒数和定位方式。失败或取消不留下部分成品。"""
    _check(cancel)
    if (clip.kind not in ("range", "lyric", "chorus", "excerpt")
            or not .7 <= clip.seconds <= 600 or not 0 <= clip.start or clip.start + clip.seconds > 600):
        raise ValueError("片段需在歌曲的前 10 分钟内，时长至少 0.7 秒。")
    created = False
    try:
        if (not _local_media(source)
                or not cover._local(target) or not cover._local(target.resolve())):
            raise ValueError("请选一份本机的歌曲或视频。")
        seconds = clip.seconds
        if clip.kind == "chorus" and (song is not None or clip.natural or clip.occurrence):
            from services.chorus import select
            start, seconds, method = select(source, clip, cancel, online_lrc=online_lrc, song=song)
        elif clip.kind == "range":
            start, method = clip.start, "指定时间"
        else:
            sidecar = source.with_suffix(".lrc")
            online = bool(online_lrc) and not sidecar.is_symlink() and not sidecar.exists()
            rows = parse_lrc(online_lrc) if online else _lyrics(source)
            match = _from_lyrics(rows, clip, online=online)
            if match:
                start, method = match
                if online:
                    method = f"网易云 · {method}"
            else:
                start, method = _from_audio(source, clip, cancel)
        _check(cancel)
        if end_limit is not None:
            seconds = min(seconds, end_limit - start)
            if seconds < .7:
                raise ValueError("这段已经到抖音片尾啦，试试往前选一段吧。")
        with target.open("xb") as dest:
            created = True
            written = _write(source, dest, start, seconds, cancel, fade=clip.kind == "chorus")
        created = False
        return start, written, method
    except InterruptedError:
        raise
    except (OSError, av.FFmpegError, wave.Error, OverflowError) as error:
        raise ValueError("无法截取片段，请检查原曲和临时目录。") from error
    finally:
        if created:
            target.unlink(missing_ok=True)
