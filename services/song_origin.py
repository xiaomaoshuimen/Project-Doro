"""本地核实同名歌曲的来源、可唱时长。仅后台调用，不从文件名猜平台。"""
from contextlib import closing
import os
import sqlite3
from threading import Event
from typing import TYPE_CHECKING

from services import cover, douyin_outro, music_experience, music_library, song_import, song_link_cache

if TYPE_CHECKING:
    from services.song_sources import Song


_PROVIDERS = {
    "Jamendo": "Jamendo", "Openverse": "Openverse", "Wikimedia Commons": "维基共享资源",
    "ccMixter": "ccMixter", "网易云音乐": "网易云音乐", "HIFIVE 音加加": "HIFIVE",
}


def _metadata(path, stamp):
    if os.name == "nt" and not song_import._local_disk(cover.HOME):
        return set(), None
    file = music_library._catalogue()
    if not file.is_file():
        return set(), None
    with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True, timeout=.4)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        tables = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('song_links','track_info')")}
        hashes = song_link_cache.video_hashes(db, path) if "song_links" in tables else set()
        info = None
        if "track_info" in tables:
            info = music_experience.read_track_info(db, music_experience._track(path, stamp))
        return hashes, info


def describe(song: "Song", cancel: Event) -> tuple[str, float]:
    """只对有抖音缓存记录的文件核对完整摘要。其余由文件版本核对平台。"""
    song_import._check(cancel)
    path = song.path
    if path is None:
        return _PROVIDERS.get(song.source.name, "在线"), song.seconds
    fallback = "本地", song.seconds
    if path.parent != cover.HOME / "songs":
        return fallback
    stamp = song_import.stamp(path)
    if not stamp or (song.file_stamp and stamp != song.file_stamp):
        return fallback
    try:
        hashes, info = _metadata(path, stamp)
        song_import._check(cancel)
        if hashes and song_link_cache._digest(path, stamp, cancel) in hashes:
            seconds = douyin_outro.retained(path, cancel) or song.seconds
            song_import._check(cancel)
            if song_import.stamp(path) == stamp:
                return "抖音", seconds
        elif info and song_import.stamp(path) == stamp:
            source = info["source"]
            if source.startswith("lx:") and source[3:].strip():
                return "洛雪", song.seconds
            return _PROVIDERS.get(source, "本地"), song.seconds
    except InterruptedError:
        raise
    except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
        song_import._check(cancel)
    return fallback
