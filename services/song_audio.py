"""在本地核验下载的歌曲，下载临时文件可使用任意后缀。"""
from pathlib import Path

import av


def _deny_external(*args):
    raise ValueError("歌曲不能引用外部媒体。")


def check_download(path: Path) -> None:
    """检查 MP3 编码、时长和首帧，不解码整首歌。"""
    try:
        if (path.drive.startswith("\\\\") or path.resolve().drive.startswith("\\\\")
                or not path.is_file()):
            raise ValueError("找不到下载到本机的歌曲。")
        with path.open("rb") as file:
            # MP3 解复用器会主动跳过垃圾前缀，先拦下网页、播放列表等内容。
            header = file.read(3)
            sync = len(header) == 3 and header[0] == 0xff and header[1] & 0xe0 == 0xe0
            if header != b"ID3" and not sync:
                raise ValueError("下载的文件不是 MP3 歌曲。")
            file.seek(0)
            with av.open(file, format="mp3", io_open=_deny_external, timeout=5,
                         container_options={"protocol_whitelist": "none", "max_streams": "8"}) as source:
                if not source.streams.audio:
                    raise ValueError("歌曲中找不到音轨。")
                stream = source.streams.audio[0]
                if stream.codec_context.name not in ("mp3", "mp3float"):
                    raise ValueError("下载的文件不是 MP3 歌曲。")
                if stream.duration is not None and stream.time_base:
                    duration = float(stream.duration * stream.time_base)
                else:
                    duration = (source.duration or 0) / av.time_base
                if not 0.7 <= duration <= 600:
                    raise ValueError("歌曲时长无法确认或超出 0.7 秒至 10 分钟的范围。")
                frame = next(source.decode(stream), None)
                if frame is None or frame.is_corrupt or frame.samples <= 0:
                    raise ValueError("歌曲没有可用的音频帧。")
    except (av.FFmpegError, OSError, OverflowError) as error:
        raise ValueError("下载的 MP3 歌曲无法读取。") from error
