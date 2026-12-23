"""洛雪桌面版下载目录。只对点名的本机音频做校验，原件留在洛雪。"""
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
from time import monotonic

import av

from services import cover, music_features, music_library, song_catalog, song_import


@dataclass(frozen=True)
class Library:
    path: Path
    pattern: str = "歌名 - 歌手"
    grouped: bool = False


_STABLE = 1.2
_POLL = .35
_FOLDER_ERROR = "请检查洛雪的本机下载目录，不能使用网络盘、链接或磁盘根目录。"
_OTHER_VERSION = re.compile(r"(?<![a-z])(?:live|remix|cover|karaoke)(?![a-z])|现场版?|翻唱版?|纯音乐|伴奏", re.I)
_PARTIAL = re.compile(r"\.(?:part|temp|tmp|download|crdownload)$", re.I)


def _directory(path):
    if (not cover._local(path) or path.parent == path or ".." in path.parts
            or (os.name == "nt" and (os.path.isreserved(path) or not song_import._local_disk(path)))):
        return False
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return False
    return True


def configured() -> Library:
    """只保留下载相关设置，配置缺失时不猜测用户目录。"""
    try:
        path = Path(os.environ["APPDATA"]) / "lx-music-desktop" / "LxDatas" / "config_v2.json"
        info = music_library._regular(path) if _directory(path.parent) else None
        if not info or info.st_nlink != 1 or info.st_size > 4 * 1024**2:
            raise ValueError
        settings = json.loads(path.read_text(encoding="utf-8-sig"))["setting"]
        enabled = settings.get("download.enable")
        folder = Path(settings["download.savePath"])
        pattern = settings.get("download.fileName", "歌名 - 歌手")
        grouped = settings.get("download.isSavePathGroupByListName", False)
    except (KeyError, AttributeError, TypeError, OSError, ValueError, RecursionError):
        raise ValueError("读不到洛雪的下载设置，请先在洛雪桌面版中设置下载目录。") from None
    if enabled is not True:
        raise ValueError("请先在洛雪桌面版中开启下载。")
    if not isinstance(pattern, str) or not re.fullmatch(r"歌名|歌名\s*-\s*歌手|歌手\s*-\s*歌名", pattern):
        raise ValueError("请将洛雪的下载文件名设为「歌名 - 歌手」或「歌手 - 歌名」。")
    try:
        if _directory(folder):
            return Library(folder, pattern, grouped is True)
    except (OSError, ValueError):
        pass
    raise ValueError(_FOLDER_ERROR)


def _entries(library, cancel, *, watch_partial=False):
    """分组时仅多看一层歌单目录，遍历时不跟随链接。"""
    song_import._check(cancel)
    try:
        if not _directory(library.path):
            raise ValueError
        folders = [library.path]
        for folder in folders:
            if folder != library.path and not _directory(folder):
                continue
            for path in folder.iterdir():
                song_import._check(cancel)
                if (folder == library.path and library.grouped
                        and path.is_dir(follow_symlinks=False) and not path.is_junction()):
                    folders.append(path)
                elif watch_partial and (_PARTIAL.search(path.name) or _PARTIAL.search(path.stem)):
                    yield path
                elif path.suffix.lower() in music_features._FORMATS and not _PARTIAL.search(path.stem):
                    yield path
    except InterruptedError:
        raise
    except (OSError, ValueError):
        raise ValueError(_FOLDER_ERROR) from None


def snapshot(library, cancel, *, title="", artist=""):
    """下载前记录文件状态。存在无法安全复用的同名文件时，不再交给洛雪下载。"""
    before = {}
    for path in _entries(library, cancel, watch_partial=bool(title)):
        clean = path.with_suffix("") if _PARTIAL.search(path.name) else path
        if _PARTIAL.search(clean.stem):
            clean = clean.with_name(_PARTIAL.sub("", clean.stem) + clean.suffix)
        name, singer = _name(clean, library.pattern)
        if title and _matches(name, singer, title, artist if singer else ""):
            raise ValueError("洛雪目录里已有同名文件，但还没读出来。等下载完成，或把想听的文件拖给我吧。")
        before[path] = song_import.stamp(path)
    return before


def _name(path, pattern):
    if pattern == "歌名":
        return path.stem, ""
    separator = pattern[2:-2]
    if pattern.startswith("歌手"):
        singer, _, title = path.stem.partition(separator)
        return (title, singer) if title else (path.stem, "")
    title, _, singer = path.stem.rpartition(separator)
    return (title, singer) if title else (path.stem, "")


def supported(name, singer):
    return not _OTHER_VERSION.search(name + " " + singer) and not song_catalog.instrumental(name)


def _matches(name, singer, title, artist):
    return (song_catalog.key(name) == song_catalog.key(title)
            and supported(name, singer)
            and (not artist or song_catalog.key(singer) == song_catalog.key(artist)))


@contextmanager
def _read_only(path):
    """在 Windows 上拒绝仍有写入者的文件，并在校验、复制期间阻止改写。"""
    if os.name != "nt":
        yield
        return
    import ctypes
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateFileW.restype = ctypes.c_void_p
    # GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT
    handle = api.CreateFileW(str(path), 0x80000000, 1, None, 3, 0x00200000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise OSError
    try:
        yield
    finally:
        api.CloseHandle(ctypes.c_void_p(handle))


class WaitTimeout(ValueError):
    """仅表示尚未收到文件，不代表下载任务已终止。"""


def _labels(path, fallback, stamp, ticket=None):
    with path.open("rb") as raw:
        header = raw.read(12)
        if header.startswith(b"RIFF") and int.from_bytes(header[4:8], "little") + 8 > stamp[2]:
            return None
        raw.seek(0)
        with av.open(raw, format=music_features._FORMATS[path.suffix.lower()],
                     io_open=song_import._deny_external, timeout=5,
                     container_options={"protocol_whitelist": "none", "max_streams": "16"}) as media:
            if not media.streams.audio:
                return None
            stream = media.streams.audio[0]
            tags = {k.lower(): v for k, v in (stream.metadata | media.metadata).items()}
            if ticket is not None:
                duration = (float(stream.duration * stream.time_base) if stream.duration and stream.time_base
                            else (media.duration or 0) / av.time_base)
                album = music_library._field(tags, "album")
                if (ticket.seconds and (not duration or abs(duration - ticket.seconds) > 2)
                        or album and ticket.album and song_catalog.key(album) != song_catalog.key(ticket.album)):
                    return None
                codec = stream.codec_context
                if ticket.quality == "FLAC" and codec.name != "flac":
                    return None
                if ticket.quality == "320K" and codec.name != "flac" and (codec.bit_rate or 0) < 310000:
                    return None
            return (music_library._field(tags, "title") or fallback[0],
                    music_library._field(tags, "artist") or fallback[1])


def _find(library, title, artist, cancel, before, stable, ticket=None):
    matches = []
    seen = {}
    pending = False
    for path in _entries(library, cancel):
        name, singer = _name(path, library.pattern)
        if not _matches(name, singer, title, artist if singer else ""):
            continue
        version = song_import.stamp(path)
        # 只改写时间戳不能把旧录音变成本轮的下载结果。
        if not version or before.get(path, ())[:3] == version[:3]:
            continue
        if stable is not None:
            token = path, version
            seen[token] = stable.get(token, monotonic())
            if monotonic() - seen[token] < _STABLE:
                pending = True
                continue
        try:
            with _read_only(path):
                if song_import.stamp(path) != version:
                    continue
                labels = _labels(path, (name, singer), version, ticket)
        except (OSError, av.FFmpegError, ValueError, EOFError, OverflowError, TypeError):
            continue
        if labels and _matches(*labels, title, artist or singer):
            matches.append((path, version, labels))
    if stable is not None:
        stable.clear()
        stable.update(seen)
    song_import._check(cancel)
    if len(matches) > 1:
        raise ValueError("洛雪里有多个同名版本，请指定歌手，或直接把想听的文件拖给我。")
    if matches and not pending:
        path, version, labels = matches[0]
        try:
            with _read_only(path):
                if song_import.stamp(path) == version:
                    return song_import.import_media(path, cancel, labels=labels)
        except InterruptedError:
            raise
        except OSError:
            pass
    return None


def lookup(library, title, artist, cancel) -> song_import.Imported | None:
    return _find(library, title, artist, cancel, {}, None)


def wait_import(library, before, title, artist, cancel, *, timeout=120, ticket=None) -> song_import.Imported:
    deadline = monotonic() + timeout
    stable = {}
    while True:
        result = _find(library, title, artist, cancel, before, stable, ticket)
        if result:
            return result
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise WaitTimeout("还没等到洛雪下载完这首歌，请检查下载任务和歌手，或把音频拖给我。")
        if cancel.wait(min(_POLL, remaining)):
            raise InterruptedError
