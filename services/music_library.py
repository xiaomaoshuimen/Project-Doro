"""本机曲库。索引可以重建，任何资料记录都不能直接成为翻唱输入。"""
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
import sqlite3
import stat
from threading import Lock

from services import cover
from services.song_catalog import key, title_score

DB_NAME = "music-library.sqlite3"
_LOCK = Lock()
_ERRORS = (OSError, sqlite3.Error, UnicodeError, OverflowError)


@dataclass(frozen=True)
class Track:
    path: Path
    title: str
    artist: str
    seconds: float
    lyrics: bool


def _check(cancel):
    if cancel.is_set():
        raise InterruptedError


def _regular(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return None
    return info


def _catalogue():
    home = cover.HOME
    if (not cover._local(home) or ".." in home.parts
            or any(path.is_symlink() or path.is_junction() for path in (*reversed(home.parents), home))
            or not home.is_dir()):
        raise OSError("翻唱目录不可用")
    db = home / DB_NAME
    for ext in ("", "-journal", "-wal", "-shm"):
        try:
            info = _regular(home / (DB_NAME + ext))
        except FileNotFoundError:
            continue
        if not info or info.st_nlink != 1:
            raise OSError("曲库索引不能使用链接")
    return db


@contextmanager
def _open():
    with closing(sqlite3.connect(_catalogue(), timeout=.4)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("""CREATE TABLE IF NOT EXISTS files (
            filename TEXT PRIMARY KEY, size INTEGER, mtime INTEGER, title TEXT,
            artist TEXT, seconds REAL, lyrics INTEGER)""")
        db.execute("""CREATE TABLE IF NOT EXISTS catalogue (
            provider TEXT, title TEXT, artist TEXT, duration TEXT,
            PRIMARY KEY(provider,title,artist,duration))""")
        yield db


def _field(tags, label):
    value = tags.get(label, "")
    return " ".join(value.split()) if isinstance(value, str) and value.isprintable() and len(value) <= 160 else ""


def _inspect(path):
    """只读取音轨头和嵌入标签。未命名的录音仍可按文件名查找。"""
    import av
    from services.song_clips import _open_audio
    singer, _, name = path.stem.rpartition(" - ")
    try:
        if path.stat().st_size < 32:
            return name, singer, 0.
        with path.open("rb") as raw, _open_audio(raw) as media:
            if media.streams.audio:
                stream = media.streams.audio[0]
                tags = {k.lower(): v for k, v in (stream.metadata | media.metadata).items()}
                seconds = (float(stream.duration * stream.time_base) if stream.duration and stream.time_base
                           else (media.duration or 0) / av.time_base)
                return (_field(tags, "title") or name, _field(tags, "artist") or singer,
                        seconds if 0 < seconds < 86400 else 0.)
    except (OSError, ValueError, OverflowError, av.FFmpegError):
        pass
    return name, singer, 0.


def _snapshot(cancel, db=None):
    folder = cover.HOME / "songs"
    if folder.is_symlink() or folder.is_junction():
        raise ValueError("请使用本地曲库文件夹，不支持目录链接。")
    cached = {name: tuple(row) for name, *row in db.execute("SELECT * FROM files")} if db else {}
    tracks, changes = [], []
    for path in sorted(folder.iterdir()) if folder.is_dir() else ():
        _check(cancel)
        if path.suffix.lower() not in cover.MEDIA:
            continue
        try:
            info = _regular(path)
            if not info:
                continue
        except OSError:
            continue
        try:
            lyrics = bool(_regular(path.with_suffix(".lrc")))
        except OSError:
            lyrics = False
        old = cached.pop(path.name, None)
        version = info.st_size, info.st_mtime_ns
        valid = (old and len(old) == 6 and version == old[:2]
                 and all(isinstance(s, str) and len(s) <= 255 and s.isprintable() for s in old[2:4])
                 and isinstance(old[4], (int, float)) and 0 <= old[4] < 86400)
        tags = old[2:5] if valid else _inspect(path)
        current = (*version, *tags, int(lyrics))
        if current != old:
            changes.append((path.name, *current))
        tracks.append(Track(path, *tags, lyrics))
    _check(cancel)
    if db and (changes or cached):
        db.executemany("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?)", changes)
        db.executemany("DELETE FROM files WHERE filename=?", [(name,) for name in cached])
        _check(cancel)
    return tracks


def refresh(cancel):
    """所有结果都从当前目录枚举。数据库损坏、只读或忙时仍能搜本机文件。"""
    _check(cancel)
    if not cover._local(cover.HOME) or ".." in cover.HOME.parts or not cover.HOME.is_dir():
        return [], False
    if any(path.is_symlink() or path.is_junction() for path in (*cover.HOME.parents, cover.HOME)):
        raise ValueError("曲库所在目录不能是链接。")
    with _LOCK:
        _check(cancel)
        try:
            with _open() as db:
                return _snapshot(cancel, db), True
        except InterruptedError:
            raise
        except _ERRORS:
            try:
                return _snapshot(cancel), False
            except InterruptedError:
                raise
            except OSError as exc:
                raise ValueError("本地曲库读取失败，请检查文件夹权限。") from exc


def remember(songs, cancel):
    """只收录曲目资料，不保存搜索文本、歌词、音频、链接或凭据。"""
    _check(cancel)
    rows = []
    for song in songs:
        if song.path or song.source.name == "Jamendo" or "jamendo.com/" in song.page:
            continue
        row = (song.source.name, song.title, song.artist, song.duration)
        if all(isinstance(s, str) and len(s) <= 256 and s.isprintable() for s in row):
            rows.append(row)
    if not rows:
        return
    try:
        with _LOCK, _open() as db:
            _check(cancel)
            db.executemany("INSERT OR IGNORE INTO catalogue VALUES (?,?,?,?)", rows)
            _check(cancel)
    except InterruptedError:
        raise
    except _ERRORS:
        pass  # 曲库不可写不能影响本轮结果。


def references(title, cancel, artist=""):
    """历史命中仅供核对版本，过期的下载权限不随资料恢复。"""
    from services.song_sources import Song
    _check(cancel)
    matches = []
    try:
        with _open() as db:
            for provider, name, singer, length in db.execute("SELECT * FROM catalogue"):
                _check(cancel)
                if not all(isinstance(t, str) and len(t) <= 256 and t.isprintable()
                           for t in (provider, name, singer, length)):
                    continue
                score = title_score(name, title)
                if score:
                    song = Song(_Reference(provider), name, singer, duration=length,
                                discovery_only=True, fuzzy=score < 1)
                    matches.append(((score, key(artist) == key(singer) if artist else False), song))
    except InterruptedError:
        raise
    except _ERRORS:
        return []
    matches.sort(key=lambda item: item[0], reverse=True)
    return [song for _, song in matches[:8]]


@dataclass(frozen=True)
class _Reference:
    name: str

    def prepare(self, song, folder, cancel):
        raise ValueError("这里只保存了曲目资料。")


def summary(cancel):
    from services.song_recordings import catalog
    tracks, saved = refresh(cancel)
    records = catalog(cancel=cancel)
    trials = sum(row["detail"].startswith("试唱 · ") for row in records)
    count = 0
    if saved:
        try:
            with _open() as db:
                count = db.execute("SELECT COUNT(*) FROM catalogue").fetchone()[0]
        except _ERRORS:
            saved = False
    lines = [f"本地曲库有 {len(tracks)} 个音频或视频文件，{sum(t.lyrics for t in tracks)} 个带歌词。",
             f"另有 {len(records)} 份录音，其中 {trials} 份试唱。",
             f"已收录 {count} 条在线曲目资料。" if saved else "索引暂不可用，已直接扫描曲库。"]
    for track in tracks[:5]:
        lines.append(" · ".join(t[:32] for t in (track.title, track.artist) if t))
    lines.append("发「查曲库 歌名」就能离线查找。")
    return "\n".join(lines)
