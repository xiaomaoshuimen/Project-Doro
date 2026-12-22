"""本地立体声混音、导出和回读质检。成品目录只在全部文件通过后出现。"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time
import uuid

import imageio_ffmpeg
import numpy as np
import soundfile as sf
from scipy import ndimage, signal


RATE = 44_100


def rms(x):
    return float(np.sqrt(np.mean(np.square(x), dtype=np.float64)))


def _room(x):
    """很轻的短混响，两侧错开几毫秒，避免盖住字头。"""
    rng = np.random.default_rng(556)
    stereo = np.zeros((len(x), 2), np.float32)
    t = np.arange(round(.68 * RATE)) / RATE
    filt = signal.butter(2, [295, 6300], btype="bandpass", output="sos", fs=RATE)
    for ch, delay in enumerate((.019, .028)):
        h = rng.normal(size=len(t)) * np.clip((t - delay) / .02, 0, 1) * np.exp(-t * 9.4)
        h = signal.sosfilt(filt, h)
        h /= np.linalg.norm(h)
        h[round(delay * RATE)] += .38
        wet = signal.oaconvolve(x, h.astype(np.float32))[:len(x)]
        stereo[:, ch] = wet * (.091 * rms(x) / max(1e-10, rms(wet)))
    return stereo


def combine(band, lead, extra, amount):
    if (lead.ndim != 1 or band.shape != (len(lead), 2) or not len(lead)
            or not np.isfinite(lead).all() or not np.isfinite(band).all() or rms(lead) < 1e-6):
        raise ValueError("没有生成完整的人声和伴奏，请换一份音源试试。")
    if (extra is None) != (amount is None):
        raise ValueError("音轨缺少和声的混合权重。")
    if extra is not None:
        if (extra.shape != lead.shape or amount.shape != lead.shape
                or not np.isfinite(extra).all() or not np.isfinite(amount).all()
                or np.min(amount) < 0 or np.max(amount) > .7):
            raise ValueError("音轨中的和声与主旋律不匹配。")
        selected = amount > .1
        if not selected.any() or rms(extra[selected]) < 1e-6:
            raise ValueError("没有生成有效的和声。")
        ratio = np.clip(rms(lead[selected]) / rms(extra[selected]), .55, 1.65)
        secondary = extra * amount * np.float32(ratio)
        center = lead * np.sqrt(1 - .92 * amount ** 2)
        dry = center + secondary
    else:
        secondary = None
        center = dry = lead.copy()
    stereo = _room(dry)
    stereo += band
    stereo += center[:, None] * 1.045
    if secondary is not None:
        stereo += secondary[:, None] * np.array([.926, 1.074], dtype=np.float32)
    return dry, stereo


def _true_peak(x):
    peak = 0.
    for start in range(0, len(x), RATE * 6):
        a = max(0, start - 64)
        end = min(len(x), start + RATE * 6)
        up = signal.resample_poly(x[a:end + 64], 4, 1, axis=0)
        peak = max(peak, float(np.max(np.abs(up[(start-a)*4:(end-a)*4]))))
    return peak


def master(x, target):
    """左右声道共用瞬态限幅，四倍过采样检查峰值，为有损编码留余量。"""
    level = rms(x)
    if not np.isfinite(level) or level < 1e-6:
        raise ValueError("成品出现静音或无效采样，请检查输入歌曲。")
    scale = min(target / level, 12.)
    loud = np.abs(x) if x.ndim == 1 else np.max(np.abs(x), axis=1)
    env = ndimage.maximum_filter1d(loud * scale, round(RATE * .024) + 1)
    env = ndimage.uniform_filter1d(env, round(RATE * .009))
    limit = np.minimum(1, .816 / np.maximum(.00001, env))
    x *= scale * (limit if x.ndim == 1 else limit[:, None])
    peak = _true_peak(x)
    gain = min(1., .856 / max(peak, .001))
    x *= gain
    return dict(rms=rms(x), true_peak=peak*gain,
                limiter_percent=round(float(np.mean(limit < .999)*100), 3))


def _digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _wav(path, audio):
    sf.write(path, audio, RATE, subtype="PCM_24")
    with sf.SoundFile(path) as f:
        if f.samplerate != RATE or f.frames != len(audio) or f.subtype != "PCM_24":
            raise ValueError("成品 WAV 格式或时长异常。")
        for j in range(0, len(audio), 3 * RATE):
            z = f.read(3 * RATE, dtype="float32")
            ref = audio[j:j+len(z)]
            if (ref.shape != z.shape or not np.isfinite(z).all()
                    or np.max(np.abs(z - ref)) > 2.e-7):
                raise ValueError("成品 WAV 回读与混音不一致。")
    return dict(file=path.name, frames=len(audio), sha256=_digest(path))


def _mp3(wav, mp3, length):
    cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-loglevel", "error", "-hide_banner"]
    options = dict(check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    subprocess.run(cmd + ["-i", str(wav), "-codec:a", "libmp3lame", "-b:a", "256k",
                          "-metadata", "artist=Doro", "-metadata", "title=" + wav.stem,
                          str(mp3)], **options)
    raw = subprocess.run(cmd + ["-i", str(mp3), "-ac", "2", "-ar", str(RATE),
                                "-f", "f32le", "-"], stdout=subprocess.PIPE, **options).stdout
    samples = np.frombuffer(raw, dtype="<f4")
    if (samples.size != 2 * length or not np.isfinite(samples).all()
            or rms(samples) < 1e-6 or np.max(np.abs(samples)) >= 1):
        raise ValueError("成品 MP3 出现时长、静音或峰值异常。")
    return dict(file=mp3.name, frames=length, peak=float(np.max(np.abs(samples))), sha256=_digest(mp3))


def export(home, title, band, lead, extra, amount, report, progress, started):
    dry, stereo = combine(band, lead, extra, amount)
    report.update(rate=RATE, seconds=len(dry)/RATE, vocal_levels=master(dry, .115),
                  mix_levels=master(stereo, .142))
    output = home / "output"
    output.mkdir(exist_ok=True)
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title)[:48].strip(" .") or "歌曲"
    name = "Doro-" + safe
    dest = output / f"{name}-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:8]}"
    progress(95, "正在保存并回读清唱和带伴奏的 WAV")
    with tempfile.TemporaryDirectory(dir=home / "temp", prefix="cover-") as folder:
        stage = Path(folder) / "audio"
        stage.mkdir()
        wav = stage / (name + ".wav")
        vocal = stage / (name + "-清唱.wav")
        mp3 = wav.with_suffix(".mp3")
        report["dry"] = _wav(vocal, dry)
        report["mix"] = _wav(wav, stereo)
        progress(98, "正在检查 MP3 时长、音量和峰值")
        report["mp3"] = _mp3(wav, mp3, len(stereo))
        report["elapsed_seconds"] = round(time.monotonic() - started, 2)
        (stage / "质检.json").write_text(
            json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")
        stage.rename(dest)
    return dict(audio=str(dest / wav.name), mp3=str(dest / mp3.name),
                dry=str(dest / vocal.name), folder=str(dest))
