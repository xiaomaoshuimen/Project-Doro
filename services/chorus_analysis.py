"""在本机联合时间轴、短时自相关和响度估计副歌。结果只包含数值和定位依据。"""
from collections import defaultdict
from dataclasses import dataclass
import math
from pathlib import Path
import re
from statistics import mean, median
from threading import Event

import av

from services import song_clips as clips


_WEIGHTS = dict(lyrics=.35, melody=.25, completeness=.20, intensity=.15, position=.05)
_CREDIT = re.compile(r"^(?:作词|作曲|编曲|制作人|录音师|混音|母带|出品|词曲|监制|策划|发行|吉他手|版权所有)")
_MARK, _REPEAT, _SOUND = "歌词标注的副歌", "按重复歌词估计副歌", "按重复乐段估计副歌"


@dataclass
class _Signal:
    seconds: float
    levels: list[float]
    tones: list[tuple[float, ...]]

    def match(self, i, j):
        if not self.levels[i] or not self.levels[j]:
            return 0.
        # 比较多延迟自相关形状，减少整体音量差异的影响。
        return max(0., 1 - .65 * math.dist(self.tones[i], self.tones[j])
                   - .18 * abs(self.levels[i] - self.levels[j]))


def _signal(source, cancel):
    levels, tones = [], []
    samples = 0
    # 复用截取器的本地文件限制、禁止外部引用、逐帧取消及 10 分钟上限。
    for pcm in clips._pcm(source, cancel, analyze=True):
        samples += len(pcm)
        power = math.sumprod(pcm, pcm)
        levels.append(math.sqrt(power / max(1, len(pcm))))
        tones.append(tuple(math.sumprod(pcm[lag:], pcm[:-lag]) / max(1, power)
                           for lag in (1, 2, 4, 7, 11, 17, 23)))
    if not levels or max(levels) < 5:
        raise ValueError("这段音频里没听到声音，换一首试试吧。")
    peak = max(5, sorted(levels)[int(.90 * len(levels))])
    return _Signal(samples / 4000, [min(1., v / peak) if v > max(4, peak / 40) else 0. for v in levels], tones)


def _clean(rows, seconds):
    cleaned = []
    for start, line, marked in rows:
        if not 0 <= start < seconds or (not marked and (not line or _CREDIT.match(line))):
            continue
        # 合并同一时刻的翻译行，密集的片头署名不参加连续唱句匹配。
        if cleaned and start - cleaned[-1][0] < .45:
            if marked:
                cleaned[-1] = start, line or cleaned[-1][1], True
            continue
        cleaned.append((start, line, marked))
    return cleaned


def _blocks(rows, cancel):
    """先找整组重复唱句，再比较不同段落，避免仅凭两句重复的衬词决定副歌。"""
    blocks = []
    for size in range(2, min(16, len(rows) // 2) + 1):
        clips._check(cancel)
        phrases = defaultdict(list)
        for i in range(len(rows) - size + 1):
            chunk = rows[i:i + size]
            span = chunk[-1][0] - chunk[0][0]
            if not 1 <= span <= 37 or any(b[0] - a[0] > 11 for a, b in zip(chunk, chunk[1:])):
                continue
            words = tuple(r[1] for r in chunk)
            if not all(words) or len(set(words)) < min(3, size) or sum(map(len, words)) < 8:
                continue
            found = phrases[words]
            if not found or (i >= found[-1] + size and rows[i][0] - rows[found[-1]][0] > 8):
                found.append(i)
        for indices in phrases.values():
            # 网页歌词有时会将整首歌填成同一小段循环字幕。
            if not 2 <= len(indices) <= 24:
                continue
            span = median(rows[i + size - 1][0] - rows[i][0] for i in indices)
            strength = (.5 * min(1., (len(indices) - 1) / 2)
                        + .25 * min(1., size / 7) + .25 * min(1., span / 19))
            blocks.append((strength, size, indices))
    # 同一组的子串只评一次。分段若有共同的后半部分，保留重复次数更高的一组。
    occupied = set()
    for strength, size, indices in sorted(blocks, reverse=True):
        available = [i for i in indices if not occupied.intersection(range(i, i + size))]
        if len(available) < 2:
            continue
        for i in available:
            occupied.update(range(i, i + size))
        yield strength, size, available


def _spans(rows, size, indices, seconds):
    """从其余轮的换句位置推算最后一句时长，防止间奏被整段保留。"""
    lengths, gaps = [], []
    for i in indices:
        tail = i + size - 1
        gaps.extend(rows[k + 1][0] - rows[k][0] for k in range(i, tail))
        if tail + 1 < len(rows) and rows[tail + 1][0] - rows[tail][0] <= 8:
            lengths.append(rows[tail + 1][0] - rows[i][0])
    typical = median(lengths) if lengths else None
    for i in indices:
        start, last = rows[i][0], rows[i + size - 1][0]
        next_line = rows[i + size][0] if i + size < len(rows) else seconds
        if next_line - last <= 8:
            end = next_line
        else:
            estimate = start + typical if typical else last + min(7., max(2., median(gaps) * 1.35))
            end = min(next_line, max(last + 1.5, estimate + .12))
        yield start, min(seconds, end, start + 40)


def _marked(rows, seconds):
    for i, (start, _, marked) in enumerate(rows):
        if marked:
            limit = next((r[0] for r in rows[i+1:] if r[2]), seconds)
            boundaries = [r[0] for r in rows[i+1:] if 16 <= r[0]-start <= 34 and r[0] <= limit]
            end = min(boundaries, key=lambda t: abs(t - start - 26)) if boundaries else min(limit, start + 26)
            yield start, end


def _echo(signal, cancel):
    """无时间轴时沿时间差滑动，寻找有音高变化、间隔充分的同一段音乐。"""
    levels, tones = signal.levels, signal.tones
    n = len(levels)
    width = min(24, max(8, n // 4))
    if n < 2 * width + 2:
        return []
    motion = [0.] + [min(1., math.dist(x, y)) for x, y in zip(tones, tones[1:])]
    movement = list(clips._averages(motion, width))
    pitch = list(clips._averages([max(map(abs, t)) for t in tones], width))
    if max(movement) < .04 or max(pitch) < .2:
        return []
    intensity = list(clips._averages(levels, width))
    best, anchor = 0., None
    for gap in range(width + 2, n - width + 1):
        clips._check(cancel)
        matches = [signal.match(i, i + gap) for i in range(n - gap)]
        for i, match in enumerate(clips._averages(matches, width)):
            if (match < .66 or min(pitch[i], pitch[i+gap]) < .2
                    or min(movement[i], movement[i+gap]) < .04):
                continue
            score = match * (.6 + .4 * min(intensity[i], intensity[i+gap]))
            if score > best:
                best, anchor = score, i
    if anchor is None:
        return []
    offsets = [anchor]
    matches = []
    for i in range(n - width + 1):
        if abs(i - anchor) > width:
            match = mean(signal.match(anchor + k, i + k) for k in range(width))
            if match >= .66 and pitch[i] >= .2 and movement[i] >= .04:
                matches.append((match, i))
    for _, i in sorted(matches, reverse=True):
        if all(abs(i - other) > width for other in offsets):
            offsets.append(i)
            if len(offsets) == 8:
                break
    if len(offsets) < 2:
        return []
    # 延伸到重复段边界。半秒一个特征帧，最长 36 秒。
    other = offsets[1]

    def same(k):
        return 0 <= anchor+k < n and 0 <= other+k < n and signal.match(anchor+k, other+k) > .48

    left, right = 0, width
    limit = min(72, min(b-a for a, b in zip(sorted(offsets), sorted(offsets)[1:])))
    while left > -22 and right-left < limit and same(left - 1):
        left -= 1
    while right-left < limit and same(right):
        right += 1
    return [(max(0., (i+left)/2), min(signal.seconds, (i+right)/2)) for i in sorted(offsets)]


def _evaluate(signal, spans, method, strength, cancel, lead_in=None):
    candidates = []
    for start, end in spans:
        clips._check(cancel)
        # 零散重复的口头禅不足以作为整段副歌，短片和显式标记除外。
        if end - start < .7 or (method == _REPEAT and end - start < min(8., .15 * signal.seconds)):
            continue
        at = round(2*start)
        power = signal.levels[at:round(2*end)]
        if not power or not max(power):
            continue
        position = max(0., 1 - abs((start + end) / signal.seconds - 1))
        coverage = min(1., (end-start) / min(18., signal.seconds * .35))
        features = dict(completeness=coverage * sum(v > 0 for v in power)/len(power),
                        intensity=mean(power), position=position)
        if strength:
            features["lyrics"] = strength
        related = []
        for t, until in spans:
            if t == start:
                continue
            j = round(2*t)
            size = min(len(power), round(2*until)-j, len(signal.levels)-j)
            if size >= 2:
                related.append(mean(signal.match(at+k, j+k) for k in range(size)))
        if related:
            features["melody"] = mean(related)
        total = sum(_WEIGHTS[k] for k in features)
        score = sum(_WEIGHTS[k] * v for k, v in features.items()) / total
        lead = min(.32, (lead_in or {}).get(start, .32))
        candidates.append(dict(start=round(max(0., start-lead), 3), end=round(end, 3),
                               score=round(score, 5), method=method,
                               features={key: round(value, 4) for key, value in features.items()}))
    return candidates


def analyze(source: Path, rows: list[tuple[float, str, bool]], cancel: Event) -> list[dict]:
    """按时间返回同一副歌的各次出现。最高分是推荐版本，证据不足时返回空列表。"""
    clips._check(cancel)
    try:
        if not clips._local_media(source):
            raise ValueError("请先选择本机音频。")
        signal = _signal(source, cancel)
    except InterruptedError:
        raise
    except (OSError, av.FFmpegError, OverflowError) as exc:
        raise ValueError("无法分析歌曲，请检查音轨。") from exc
    lines = _clean(rows, signal.seconds)
    # 紧接上一句的快唱只留短引子，避免把上一句的尾字带进来。
    lead_in = {b[0]: .2 * (b[0]-a[0]) for a, b in zip(lines, lines[1:])}
    marked = list(_marked(lines, signal.seconds))
    groups = []
    for strength, size, indices in _blocks(lines, cancel):
        spans = list(_spans(lines, size, indices, signal.seconds))
        has_mark = any(abs(start - m) <= 1 for start, _ in spans for m, _ in marked)
        if marked and not has_mark:
            continue
        candidates = _evaluate(signal, spans, _MARK if has_mark else _REPEAT,
                               1. if has_mark else strength, cancel, lead_in)
        if len(candidates) >= 2:
            groups.append(candidates)
    if groups:
        return max(groups, key=lambda g: mean(c["score"] for c in g))
    if marked:
        result = _evaluate(signal, marked, _MARK, 1., cancel, lead_in)
        if result:
            return result
    return _evaluate(signal, _echo(signal, cancel), _SOUND, 0., cancel)
