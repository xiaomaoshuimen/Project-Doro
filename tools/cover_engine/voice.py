"""本地 Seed-VC 歌声转换。所有裁切、重叠和回填都沿用输入的 44100 Hz 时间轴。"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import soundfile as sf
from scipy import ndimage, signal


DIFFUSION_STEPS = 15
RATE = 44_100
FRAME = 441  # RMVPE 每 10 毫秒估计一次音高
HOP = 512
WINDOW = 1344 * HOP  # 15.6 秒固定输入，复用 AMD 卷积内核
OVERLAP = round(.078 * RATE)


def correct_f0(f0: np.ndarray) -> np.ndarray:
    """只在长音两端稳定且回到原音时修正夹在中间的跳音，保留换气、滑音、颤音。"""
    freq = np.asarray(f0, dtype=np.float32)
    if freq.ndim != 1 or not np.isfinite(freq).all():
        raise ValueError("音高轨无效。")
    fixed = freq.copy()
    cents = 1200 * np.log2(np.maximum(freq, 1.0))
    # 只检查骤变点，避免把流畅的滑音或整段转调拉到某个固定音高。
    for start in np.flatnonzero(np.abs(np.diff(cents)) > 130) + 1:
        if start < 12 or start + 11 >= len(freq) or freq[start] <= 1:
            continue
        before = cents[start - 12:start]
        base = np.median(before)
        if base <= 0 or np.ptp(before) > 165:
            continue
        # 细小毛刺须在 20 ms 内骤然折返，常规跳音最多修 160 ms，八度误读放宽至 360 ms。
        offset = abs(cents[start] - base)
        tiny = offset < 250 or abs(cents[start] - cents[start - 1]) < 220
        limit = 2 if tiny else (36 if abs(offset - 1200) < 130 else 16)
        for end in range(start + 1, min(start + limit + 1, len(freq) - 9)):
            if freq[end] <= 1:
                break
            if abs(cents[end] - base) > 90:
                continue
            after = cents[end:end + 10]
            if np.ptp(after) > 165 or abs(np.median(after) - base) > 80:
                break
            jumps = cents[start:end] - base
            if tiny and (abs(cents[end] - cents[start - 1]) > 50
                         or abs(cents[end] - cents[end - 1]) < 130):
                break
            if np.min(abs(jumps)) < (125 if tiny else 175) or np.ptp(jumps) > 290:
                break
            # 在对数音高上连接两侧真实的音，保留偏离十二平均律的细节。
            bridge = np.linspace(cents[start - 1], cents[end], end - start + 2)
            fixed[start:end] = np.exp2(bridge[1:-1] / 1200)
            break
    return fixed


def _levels(x: np.ndarray) -> np.ndarray:
    frames = np.pad(x, (0, -len(x) % FRAME)).reshape(-1, FRAME)
    return np.sqrt(np.mean(frames * frames, axis=1))


def plan_windows(audio: np.ndarray) -> list[tuple[int, int]]:
    """跳过长间奏，优先在音量低谷断句。返回每段的绝对起止采样点。"""
    if not len(audio):
        return []
    rms = ndimage.gaussian_filter1d(_levels(audio), 2)
    if rms.max() < 1e-5:
        return []
    # 和声可能只占全曲几秒，不能把大片静音计入基准音量。
    reference = np.percentile(rms[rms > rms.max() * .001], 94)
    db = 20 * np.log10(np.maximum(1e-6, rms / reference))
    active = np.flatnonzero(db > -32)
    valleys = ndimage.gaussian_filter1d(np.clip(db, -55, 0), 3.7)
    windows = []
    for group in np.split(active, np.flatnonzero(np.diff(active) > 245) + 1):
        start = max(0, int(group[0]) - 60)
        end = min(len(rms), int(group[-1]) + 66)
        while end - start > 1400:
            # 每段至多 14 秒，给最末一段至少留 4.7 秒上下文。
            lo, hi = start + 840, min(start + 1400, end - 470)
            scores = valleys[lo:hi + 1] + np.arange(hi - lo, -1, -1) * .013
            stop = lo + int(np.argmin(scores))
            windows.append((start * FRAME, stop * FRAME))
            start = stop
        windows.append((start * FRAME, min(len(audio), end * FRAME)))
    return windows


def _align(source: np.ndarray, converted: np.ndarray) -> np.ndarray:
    """只借用输入的响度包络，避免把原唱混回成品。抑制间隙里凭空生成的声音。"""
    a, b = _levels(source), _levels(converted)
    mask = a > max(1e-6, np.percentile(a, 95) * .12)
    if not mask.any():
        return np.zeros_like(source)
    target, actual = np.percentile(a[mask], 75), np.percentile(b[mask], 75)
    if actual < 1e-6:
        raise RuntimeError("这段歌声没有生成有效的人声。")
    scale = target / actual
    # 缓慢跟随乐句强弱，短促的咬字和吐气不做逐帧归一化。
    def smoothed(v):
        return np.sqrt(ndimage.gaussian_filter1d(v ** 2, 18))

    ratio = smoothed(a) / np.maximum(1e-7, smoothed(b) * scale)
    gate = ndimage.maximum_filter1d(a, 15) / target
    gate = ndimage.gaussian_filter1d(np.clip(gate / .035, 0, 1), 3)
    gain = scale * np.sqrt(np.clip(ratio, .5, 2)) * gate
    positions = np.arange(len(gain)) * FRAME + FRAME / 2
    return converted * np.interp(np.arange(len(source)), positions, gain).astype(np.float32)


def _verify(path: Path, digest: str) -> None:
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != digest:
            raise ValueError(f"本地音色文件校验失败，请检查 {path.name}。")


def _decode_frames(end: int, config) -> int:
    """只缩短已知局部卷积声码器的尾部。完整的音高、语义、扩散输入均保持不变。"""
    full = WINDOW // HOP
    if not (config and config.get("resblock") == "1"
            and config.get("upsample_rates") == [8, 4, 2, 2, 2, 2]
            and config.get("upsample_kernel_sizes") == [16, 8, 4, 4, 4, 4]
            and config.get("resblock_kernel_sizes") == [3, 7, 11]
            and config.get("resblock_dilation_sizes") == [[1, 3, 5]] * 3):
        return full
    # 末尾保留至少 64 帧（约 0.74 秒）供卷积、抗混叠和双向滤波使用。
    needed = (end + HOP - 1) // HOP + 64
    return next((n for n in (448, 896) if needed <= n), full)


def _load_model(run: Path, device: str, steps: int, *, pacing=None, timings):
    """在独立的语音进程内加载一次权重和参考音，主唱及和声共用。"""
    checkpoint = run / "Doro-SVC-2000.pth"
    reference = run / "reference.wav"
    records = json.loads((run / "checkpoints.json").read_text(encoding="utf-8"))
    record = next((r for r in records if r["step"] == 2000), None)
    if not record or record["file"] != checkpoint.name:
        raise ValueError("未找到 2000 步的 Doro 音色模型。")
    _verify(checkpoint, record["sha256"])
    dataset = json.loads((run / "dataset.json").read_text(encoding="utf-8"))
    _verify(reference, dataset["reference_sha256"])
    ref, rate = sf.read(reference, dtype="float32", always_2d=True)
    ref = ref.mean(axis=1)
    if (rate != RATE or not RATE <= len(ref) <= 13 * RATE
            or not np.isfinite(ref).all() or np.max(np.abs(ref)) < 1e-4):
        raise ValueError("音色参考音频无效。")
    ref *= .78 / np.max(np.abs(ref))

    import convert
    os.environ["DORO_VC_DEVICE"] = device
    if device == "cpu":
        sys.path.insert(0, str(convert.ROOT / "runtime-cpu"))
    import torch
    import torchaudio
    import inference

    if inference.device.type != device:
        raise RuntimeError("当前计算设备不可用，请检查本地语音环境。")
    torch.set_num_threads(4)
    if device == "cuda":
        torch.backends.cuda.enable_flash_sdp(False)
        torch.backends.cuda.enable_mem_efficient_sdp(False)
        torch.backends.cuda.enable_math_sdp(True)
    opts = SimpleNamespace(fp16=False, f0_condition=True, checkpoint=str(checkpoint),
                           config=str(run / "local.yml"))
    model, semantic, pitch, vocoder, speaker, mel, params = inference.load_models(opts)
    if params["sampling_rate"] != RATE or params["hop_size"] != HOP:
        raise ValueError("模型的采样率或帧长不匹配。")
    # Seed-VC 通用加载器允许部分匹配。专属权重需要两组参数都严格匹配。
    state = torch.load(checkpoint, map_location="cpu", weights_only=True)
    if state["step"] != 2000 or set(state["net"]) != {"cfm", "length_regulator"}:
        raise ValueError("Doro 歌声模型不完整。")
    for key in state["net"]:
        model[key].load_state_dict(state["net"][key], strict=True)
        model[key].eval()
    del state
    if pacing is not None:
        pacing.attach(torch.cuda.synchronize, model, pitch, vocoder)

    def condition(x, *, target=False):
        if pacing is not None:
            pacing.begin_window()
        wave = torch.from_numpy(x).to(device)[None]
        short = torchaudio.functional.resample(wave, RATE, 16_000)
        # 源音频只需要帧数。当前 center=False 的对称填充恰好补到 n_fft - hop。
        direct = (params.get("center") is False
                  and (params["n_fft"] - HOP) % 2 == 0)
        spec = mel(wave) if target or not direct else None
        f0 = pitch(short[0], thred=.03)
        if not target:
            f0 = correct_f0(f0)
        frames = len(x) // HOP if spec is None else spec.size(2)
        lengths = torch.tensor([frames], device=device)
        cond = model.length_regulator(semantic(short), ylens=lengths, n_quantizers=3,
                                      f0=torch.from_numpy(f0).to(device)[None])[0]
        return cond, spec, short

    # 与 Seed-VC 的固定调高、单窗口推理一致。缓存不随歌曲改变的参考条件。
    t = time.monotonic()
    with torch.no_grad():
        prompt, ref_mel, short = condition(ref, target=True)
        features = torchaudio.compliance.kaldi.fbank(
            short, num_mel_bins=80, dither=0, sample_frequency=16_000)
        style = speaker((features - features.mean(0, keepdim=True))[None])
    timings["reference"] = time.monotonic() - t
    config = getattr(vocoder, "h", None)

    @torch.no_grad()
    def render(x, seed, end):
        t0 = time.monotonic()
        torch.manual_seed(seed)
        source = condition(x)[0]
        t1 = time.monotonic()
        combined = torch.cat([prompt, source], dim=1)
        lengths = torch.tensor([combined.size(1)], device=device)
        result = model.cfm.inference(combined, lengths, ref_mel, style, None, steps,
                                     inference_cfg_rate=.7)
        t2 = time.monotonic()
        frames = _decode_frames(end, config)
        offset = ref_mel.size(-1)
        spectrogram = result[:, :, offset:offset + frames].float().contiguous()
        audio = vocoder(spectrogram).flatten().cpu().numpy()
        for key, value in (("conditioning", t1 - t0), ("diffusion", t2 - t1),
                           ("vocoder", time.monotonic() - t2)):
            timings[key] = timings.get(key, 0.) + value
        return audio, frames * HOP

    return render


class Singer:
    """单声部歌手。调用方先在独立运行环境导入 convert，随后可复用同一个实例。"""

    def __init__(self, run: Path, device: str, steps: int = DIFFUSION_STEPS, *, pacing=None):
        if device not in {"cpu", "cuda"} or not 1 <= steps <= 100:
            raise ValueError("歌声合成参数无效。")
        self.run = Path(run)
        self.device = device
        self.steps = steps
        self.pacing = pacing if device == "cuda" else None
        self.timings = {}
        self._render = None

    def sing(self, audio: np.ndarray, progress: Callable[[int, int], None],
             seed: int = 143) -> np.ndarray:
        """保留输入的时间轴和响度，分段在呼吸处进行交叉淡化。"""
        audio = np.asarray(audio, dtype=np.float32)
        if audio.ndim != 1 or not np.isfinite(audio).all():
            raise ValueError("请输入 44100 Hz 单声道人声。")
        windows = plan_windows(audio)
        progress(0, len(windows))
        result = np.zeros_like(audio)
        if not windows:
            return result
        if self._render is None:
            kwargs = {"pacing": self.pacing} if self.pacing is not None else {}
            started = time.monotonic()
            self._render = _load_model(self.run, self.device, self.steps,
                                       timings=self.timings, **kwargs)
            self.timings["model_load"] = time.monotonic() - started - self.timings.get("reference", 0.)
        highpass = signal.butter(2, 75, fs=RATE, btype="highpass", output="sos")
        peak = np.max(np.abs(audio))
        cross = np.sin(np.linspace(0, np.pi / 2, 2 * OVERLAP)) ** 2
        for i, (start, stop) in enumerate(windows):
            left = OVERLAP if i and windows[i - 1][1] == start else 0
            right = OVERLAP if i + 1 < len(windows) and windows[i + 1][0] == stop else 0
            lo, hi = start - left, stop + right
            # 在两端保留模型上下文，在总音轨边缘补静音，保持绝对采样点不变。
            origin = (start - round(.68 * RATE)) // HOP * HOP
            chunk = np.zeros(WINDOW, dtype=np.float32)
            a, b = max(0, origin), min(len(audio), origin + WINDOW)
            chunk[a - origin:b - origin] = audio[a:b]
            x = signal.sosfiltfilt(highpass, chunk).astype(np.float32) * (.78 / peak)
            raw, expected = self._render(x, seed + i, hi - origin)
            if (raw.ndim != 1 or len(raw) < hi - origin or abs(len(raw) - expected) > 2 * HOP
                    or not np.isfinite(raw).all() or np.max(np.abs(raw)) < 1e-5):
                raise RuntimeError(f"第 {i + 1} 段歌声生成不完整。")
            y = signal.sosfiltfilt(highpass, raw)[lo - origin:hi - origin].astype(np.float32)
            phrase = _align(audio[lo:hi], y)
            if left:
                phrase[:2 * left] *= cross
            if right:
                phrase[-2 * right:] *= cross[::-1]
            result[lo:hi] += phrase
            progress(i + 1, len(windows))
        return result
