"""用可选的本机 whisper.cpp 转写已观看的音频。只通过管道传数据。"""
import io
import os
import subprocess
import time
import wave
from pathlib import Path

HOME = Path(os.environ.get("DORO_VIDEO_HOME") or r"D:\Doro-Video")
CLI = HOME / "bin" / "whisper-cli.exe"
MODEL = HOME / "models" / "ggml-base.bin"
VAD = HOME / "models" / "ggml-silero-v6.2.0.bin"
SAMPLE_RATE = 16000
MAX_SECONDS = 120
TIMEOUT = 60


def available():
    """缺少独立语音环境时，视频仍可使用画面或字幕。"""
    return HOME.is_absolute() and CLI.is_file() and MODEL.is_file()


def _wav(pcm):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as audio:
        audio.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        audio.writeframes(pcm)
    return stream.getvalue()


def transcribe(pcm: bytes, cancelled=lambda: False) -> str:
    """在后台线程转录单声道 s16le 片段，取消、超时或识别失败时不使用转录。"""
    if (not pcm or len(pcm) % 2 or len(pcm) > MAX_SECONDS * SAMPLE_RATE * 2
            or cancelled() or not available() or not pcm.strip(b"\0")):
        return ""

    args = [str(CLI), "-m", str(MODEL), "-t", "4", "-ng", "-l", "auto", "-np", "-nt"]
    if VAD.is_file():
        args.extend(["--vad", "-vm", str(VAD)])
    args.extend(["-otxt", "-of", "-", "-f", "-"])
    # 不继承聊天服务的密钥和代理等环境变量。
    env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "TEMP", "TMP") if key in os.environ}
    try:
        data = _wav(pcm)
        deadline = time.monotonic() + TIMEOUT
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, cwd=CLI.parent, env=env,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
            while not cancelled() and time.monotonic() < deadline:
                try:
                    output, _ = process.communicate(data, timeout=0.2)
                except subprocess.TimeoutExpired:
                    data = None  # communicate 会继续传输上次尚未写完的数据。
                    continue
                if process.returncode or cancelled():
                    return ""
                return " ".join(output.decode("utf-8").split())[:2000]
            process.kill()
            process.communicate()
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return ""
