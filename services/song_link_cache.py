"""抖音作品与本地曲库的对应关系。只记录链接摘要和曲库内的文件，不保存分享原文。"""
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
from threading import Event

from services import cover, douyin, douyin_outro, music_features, music_library, song_import


_ERRORS = (OSError, sqlite3.Error, TypeError, ValueError, OverflowError)


def _key(url):
    if not douyin.valid(url):
        raise ValueError("需要规范的抖音作品链接。")
    return sha256(url.encode("ascii")).digest()


@contextmanager
def _index():
    if os.name == "nt" and not song_import._local_disk(cover.HOME):
        raise OSError("链接索引只使用本机目录。")
    # 曲库已有的连接会检查父目录、索引文件及 SQLite 辅助文件是否为链接。
    with music_library._open() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS song_links (
            link_hash BLOB PRIMARY KEY, filename TEXT NOT NULL,
            audio_hash BLOB NOT NULL, video INTEGER NOT NULL) WITHOUT ROWID""")
        yield db


def _audio(name):
    if (not isinstance(name, str) or not 1 <= len(name) <= 255 or not name.isprintable()
            or any(char in name for char in "\\/:") or Path(name).suffix.lower() not in music_features._FORMATS):
        raise ValueError("缓存只能指向曲库中的单个音频。")
    return cover.HOME / "songs" / name


def _digest(path, expected, cancel):
    """只校验当前文件，哈希期间不占用数据库。"""
    if not expected or song_import.stamp(path) != expected:
        raise ValueError("曲库中的音频已变更。")
    digest = sha256()
    with path.open("rb") as file:
        if song_import._version(os.fstat(file.fileno())) != expected:
            raise ValueError("音频已变更。")
        remaining = expected[2]
        while remaining:
            song_import._check(cancel)
            part = file.read(min(remaining, 1024 * 1024))
            if not part:
                raise ValueError("音频读取不完整。")
            digest.update(part)
            remaining -= len(part)
    song_import._check(cancel)
    if song_import.stamp(path) != expected:
        raise ValueError("音频已变更。")
    return digest.digest()


def remember(urls: tuple[str, ...], media: song_import.Imported, cancel: Event) -> bool:
    """同时登记短链和作品链接，索引不可写时仍可正常使用已导入的歌曲。"""
    song_import._check(cancel)
    try:
        keys = {_key(url) for url in urls}
        path = media.track.path
        if not keys or path != _audio(path.name):
            return False
        audio_hash = _digest(path, media.stamp, cancel)
        with _index() as db:
            db.executemany("INSERT OR REPLACE INTO song_links VALUES (?,?,?,?)",
                           [(key, path.name, audio_hash, int(media.video)) for key in keys])
            song_import._check(cancel)
        return True
    except InterruptedError:
        raise
    except _ERRORS:
        return False


def video_hashes(db, path: Path) -> set[bytes]:
    """只取同名视频缓存的摘要。是否为同一音轨还要在关闭索引后验证。"""
    if path.suffix.lower() != ".flac" or path != _audio(path.name):
        return set()
    return {row[0] for row in db.execute(
        "SELECT DISTINCT audio_hash FROM song_links WHERE video=1 AND filename=? "
        "AND typeof(audio_hash)='blob' AND length(audio_hash)=32", (path.name,))}


def video_end(path: Path, cancel: Event) -> float | None:
    """旧缓存只在准备翻唱时截取，保留原文件、摘要及所有短链映射。"""
    try:
        if path.suffix.lower() != ".flac" or path != _audio(path.name):
            return None
        expected = song_import.stamp(path)
        if not expected or not (cover.HOME / music_library.DB_NAME).is_file():
            return None
        with _index() as db:
            hashes = video_hashes(db, path)
        if not hashes:
            return None
        end = douyin_outro.retained(path, cancel)
        if end is not None and _digest(path, expected, cancel) in hashes:
            return end
    except InterruptedError:
        raise
    except _ERRORS:
        pass
    return None


def lookup(url: str, cancel: Event) -> song_import.Imported | None:
    """文件已删除、被替换、无法完整验证或索引损坏时，均视为未命中。"""
    song_import._check(cancel)
    try:
        key = _key(url)
        with _index() as db:
            row = db.execute("SELECT filename, audio_hash, video FROM song_links WHERE link_hash=?",
                             (key,)).fetchone()
        if not row:
            return None
        name, audio_hash, video = row
        if not isinstance(audio_hash, bytes) or len(audio_hash) != 32 or video not in (0, 1):
            return None
        path = _audio(name)
        expected = song_import.stamp(path)
        if _digest(path, expected, cancel) != audio_hash:
            return None
        title, artist, seconds = music_library._inspect(path)
        if video and path.suffix.lower() == ".flac" and .7 <= seconds <= 600:
            # 旧链接的选段卡片也展示实际可唱时长，不把提示音算进去。
            seconds = douyin_outro.retained(path, cancel) or seconds
        song_import._check(cancel)
        if not .7 <= seconds <= 600 or song_import.stamp(path) != expected:
            return None
        lrc = path.with_suffix(".lrc")
        track = music_library.Track(path, title, artist, seconds, not lrc.is_symlink() and lrc.is_file())
        return song_import.Imported(track, video=bool(video), duplicate=True, stamp=expected)
    except InterruptedError:
        raise
    except _ERRORS:
        return None
