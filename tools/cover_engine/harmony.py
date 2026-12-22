"""从录音中重复使用的唱句找主旋律，另取当前叠加的声部。所有时间轴以采样点对齐。"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy import ndimage, signal


RATE = 44_100
DECIMATE = 6
COARSE = RATE // DECIMATE
HOP = 512
FFT = 4096


@dataclass
class Harmony:
    melody: np.ndarray
    harmony: np.ndarray | None
    amount: np.ndarray | None
    info: dict


def _ranges(mask):
    """连续为真的区间，右端不含在内。"""
    edges = np.diff(np.r_[False, mask, False].astype(np.int8))
    return zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1))


def _mid(audio):
    samples = np.asarray(audio, dtype=np.float32)
    if samples.ndim == 1:
        samples = samples[:, None]
    if samples.ndim != 2 or samples.shape[1] not in (1, 2) or not np.isfinite(samples).all():
        raise ValueError("音轨需要是有效的单声道或双声道数组。")
    return samples, samples.mean(axis=1)


def _delays(diff):
    # 预加重突出辅音和起音，防止两个偶然同音高的长音被认成一句。
    energy = diff * diff
    floor = max(1e-12, .004 * energy.mean())
    weight = ndimage.uniform_filter1d(energy, COARSE // 4)
    x = diff / np.sqrt(np.maximum(0, weight) + floor)
    ac = signal.correlate(x, x, mode="full", method="fft")[len(x) - 1:]
    ac /= max(1e-10, ac[0])
    peaks, _ = signal.find_peaks(ac, height=.014, distance=.35 * COARSE)
    peaks = peaks[peaks >= 5 * COARSE]
    return peaks[np.argsort(ac[peaks])[::-1][:8]]


def _matching_sections(vocal, band):
    """全曲自相关找候选偏移，再用局部人声波形、起音、伴奏三重验证。"""
    v = signal.resample_poly(vocal, 1, DECIMATE)
    diff = np.diff(v, prepend=np.float32(0))
    delays = _delays(diff)
    if not len(delays):
        return []
    b = signal.resample_poly(band, 1, DECIMATE)
    hop = COARSE // 10

    def pool(x):
        frames = x[:len(x) // hop * hop].reshape(-1, hop).mean(1)
        return ndimage.uniform_filter1d(frames, 12)

    def match(x, lag):
        new, old = x[lag:], x[:-lag]
        a, c = np.maximum(pool(new * new), 1e-12), np.maximum(pool(old * old), 1e-12)
        return pool(new * old) / np.sqrt(a * c), np.minimum(a, c)

    sections = []
    for lag in delays:
        if len(v) - lag < 4 * COARSE:
            continue
        wave, energy = match(v, lag)
        consonant, _ = match(diff, lag)
        music, _ = match(b, lag)
        # 伴奏零星相同或某处变了歌词时，保留原句。
        valid = (wave > .105) & (consonant > .07) & (energy > .035 * np.mean(v * v))
        joined = ndimage.binary_closing(valid, iterations=5, border_value=0)
        for i, j in _ranges(joined):
            if j - i < 40 or valid[i:j].mean() < .76:
                continue
            a, c, m = (float(x[i:j].mean()) for x in (wave, consonant, music))
            if a < .18 or c < .13 or (m < .12 and (a < .6 or c < .5)):
                continue
            start, stop = (int((lag + k * hop) * DECIMATE) for k in (i, j))
            if stop - start > lag * DECIMATE:
                continue  # 同一个长循环内周期性重复的音符
            sections.append((a + c + .35 * m, start, stop, int(lag * DECIMATE)))
    return sorted(sections, reverse=True)


def _isolate(mid, side, prior):
    """软掩膜留下新唱的中置声部。另用频谱判断是否真的有两条不同的旋律。"""
    def fft(x):
        return signal.stft(x, fs=RATE, nperseg=FFT, noverlap=FFT - HOP)[2]

    def smooth(x):
        return ndimage.gaussian_filter(x, (.7, 1.3))

    current = fft(mid)
    power = smooth(abs(current) ** 2)
    wide = smooth(abs(fft(side)) ** 2)
    old = smooth(abs(fft(prior)) ** 2)
    old *= np.clip(power.sum() / max(old.sum(), 1e-10), .3, 3.)
    mask = power / (power + 4.8 * wide + .85 * old + 1e-12)
    mask = smooth(np.clip((mask - .13) * 1.25, .012, 1.) ** 1.2)

    # 对照两轨基频和前两个泛音。响度变化、倍频、混响均不足以单独触发分轨。
    bins = np.arange(9, 69)
    def pitch(p):
        return bins[(p[bins] + .5 * p[2 * bins] + .25 * p[3 * bins]).argmax(axis=0)]

    isolated = power * mask ** 2
    note = pitch(isolated)
    distance = np.abs(np.log2(note / pitch(old)))
    novel = abs(distance - np.round(distance)) > .13
    total, past = power.sum(0), old.sum(0)
    overlap = np.sqrt(power * old).sum(0) / np.sqrt(total * past + 1e-20)
    shared = np.sqrt((power + wide) * old).sum(0) / np.sqrt((total + wide.sum(0)) * past + 1e-20)
    strength = isolated.sum(0)
    level = max(float(np.median(total)), .08 * float(total.mean()), 1e-10)
    layer = ((strength > .09 * level) & (strength > .19 * total) & (past > .09 * level)
             & (overlap < .76) & (shared > .29))
    around = note[None, :] + np.arange(-2, 3)[:, None]
    old_at_note = np.take_along_axis(old, around, axis=0).sum(0)
    distinct = layer & novel & (old_at_note < .09 * past)
    # 嘶声、换气不宜全滤掉，保留一小部分宽频信息。
    floor = np.interp(np.arange(len(mask)) * RATE / FFT, [3500, 6500], [.04, .18]).astype('f')
    mask = np.maximum(mask, floor[:, None] * np.sqrt(power / (power + 3 * wide + old + 1e-12)))
    high = signal.istft(current * mask, fs=RATE, nperseg=FFT, noverlap=FFT - HOP)[1]
    return high[:len(mid)], layer, distinct


def _layers(mid, side, prior):
    # 频谱只在命中区间内计算，按固定大小分块，块边界各多取少量上下文。
    high = np.empty_like(mid)
    layers, notes = [], []
    block = HOP * 960
    for left in range(0, len(mid), block):
        right = min(len(mid), left + block)
        start, end = max(0, left - HOP * 24), min(len(mid), right + HOP * 24)
        y, active, distinct = _isolate(mid[start:end], side[start:end], prior[start:end])
        high[left:right] = y[left - start:right - start]
        use = slice((left - start) // HOP, (right - start + HOP - 1) // HOP)
        layers.append(active[use])
        notes.append(distinct[use])

    # 瞬时分歧很容易来自齿音或换气，只有稳定的两声部才重唱。
    active, distinct = np.concatenate(layers), np.concatenate(notes)
    confidence = ndimage.uniform_filter1d(distinct.astype('f'), 40)
    support = ndimage.uniform_filter1d(active.astype('f'), 40)
    ranges = []
    for a, b in _ranges(ndimage.binary_closing(support > .33, iterations=30)):
        count = int(np.count_nonzero(confidence[a:b] > .27))
        if b - a >= 50 and count >= 24:
            ranges.append((int(a * HOP), int(b * HOP), count))
    if sum(k for _, _, k in ranges) < 62:
        return None, []
    return high, ranges


def _ramp(length, samples):
    y = np.ones(length, dtype=np.float32)
    edge = min(samples, length // 2)
    y[:edge] = np.sin(np.linspace(0, np.pi / 2, edge, dtype=np.float32)) ** 2
    y[-edge:] = y[:edge][::-1]
    return y


def separate(vocal, band) -> Harmony:
    """保守分轨。输入为 44100 Hz，输出等长单声道。amount 只在换声后混音时应用。"""
    stereo, center = _mid(vocal)
    _, music = _mid(band)
    if len(music) != len(center):
        raise ValueError("人声与伴奏必须在同一时间轴上。")
    result = Harmony(center, None, None, {"mode": "single", "regions": []})
    if not len(center) or stereo.shape[1] != 2:
        return result
    side = (stereo[:, 0] - stereo[:, 1]) * .5
    mid_energy = np.mean(center ** 2)
    spread = np.mean(side ** 2)
    if spread > 20 * mid_energy:
        # 反相录音的左右声道直接相加会消声。
        result.melody = stereo[:, 0].copy()
        return result
    if len(center) < 10 * RATE or mid_energy < 1e-12 or spread < .0025 * mid_energy:
        return result
    regions = result.info["regions"]
    for score, i, j, lag in _matching_sections(center, music):
        if result.amount is not None and result.amount[i:j].any():
            continue
        prev = center[i - lag:j - lag]
        now = center[i:j]
        high, events = _layers(now, side[i:j], prev)
        if not events:
            continue
        if not regions:
            result.melody = center.copy()
            result.harmony = np.zeros_like(center)
            result.amount = np.zeros_like(center)
            result.info["mode"] = "layered"
        gain = np.clip(np.linalg.norm(now) / max(1e-9, np.linalg.norm(prev)), .75, 1.3)
        mix = _ramp(len(now), round(.24 * RATE))
        result.melody[i:j] = now * (1 - mix) + prev * gain * mix
        spans = []
        for a, b, count in events:
            start, stop = max(0, a - RATE // 6), min(j - i, b + RATE // 6)
            y = high[start:stop]
            ratio = np.linalg.norm(prev[start:stop]) / max(np.linalg.norm(y), 1e-9)
            y = y * np.clip(ratio * gain, .65, 2.5) * _ramp(len(y), RATE // 9)
            amount = float(np.clip(.18 + .18 * count * HOP / RATE, .23, .56))
            result.harmony[i + start:i + stop] = y
            result.amount[i + start:i + stop] = _ramp(len(y), RATE // 4) * amount
            spans.append({"start": round((i + start) / RATE, 3), "end": round((i + stop) / RATE, 3),
                          "amount": round(amount, 3)})
        regions.append({"start": round(i / RATE, 3), "end": round(j / RATE, 3),
                        "offset": round(lag / RATE, 6), "match": round(score, 3), "layers": spans})
    regions.sort(key=lambda row: row["start"])
    return result
