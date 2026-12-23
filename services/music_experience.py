"""让曲库复用下载经验与副歌分析。丢失这些表只会导致重新尝试或重新分析。"""
from contextlib import contextmanager
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import sqlite3
from time import time

from services import cover, music_library


_DAY = 86400
_ALGORITHM = "chorus-v1"
_MAX_EVENTS = 512
_MAX_TRACKS = 4096
_MAX_CHORUSES = 4096
_MAX_BYTES = 65536
_ERRORS = (OSError, sqlite3.Error, ValueError, TypeError, OverflowError, RecursionError)
_STATUSES = {"success": "success", "ok": "success", "failure": "failure", "failed": "failure",
             "error": "failure", "timeout": "timeout", "corrupt": "corrupt", "damaged": "corrupt"}


@contextmanager
def _index():
    from services import song_import
    if os.name == "nt" and not song_import._local_disk(cover.HOME):
        raise OSError("音乐经验只使用本机索引。")
    with music_library._open() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS source_events (
            source TEXT NOT NULL, status TEXT NOT NULL, seconds REAL NOT NULL, saved REAL NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS track_info (
            track BLOB PRIMARY KEY, source TEXT NOT NULL, bitrate INTEGER NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS chorus_cache (
            track BLOB NOT NULL, timeline BLOB NOT NULL, saved REAL NOT NULL,
            candidates TEXT NOT NULL, PRIMARY KEY(track, timeline))""")
        yield db


def _label(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[\w .:|+·-]{1,80}", value)) and bool(value.strip())


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def record(source: str, status: str, seconds: float) -> bool:
    """只计实际成功、失败、超时或损坏。没有这首歌、用户取消等不影响排序。"""
    outcome = _STATUSES.get(status)
    if not outcome or not _label(source) or not _number(seconds) or seconds < 0:
        return False
    now = time()
    try:
        with _index() as db:
            db.execute("INSERT INTO source_events VALUES (?,?,?,?)", (source, outcome, min(seconds, 600), now))
            db.execute("""DELETE FROM source_events WHERE saved < ? OR rowid IN
                          (SELECT rowid FROM source_events ORDER BY rowid DESC LIMIT -1 OFFSET ?)""",
                       (now - 30 * _DAY, _MAX_EVENTS))
        return True
    except _ERRORS:
        return False


def _score(history):
    # 一天和每三次新尝试各衰减一半。尚未尝试的来源用中性先验，耗时只在成功时比较。
    total, good, delay = 2., 1.2, 0.
    failures = 0
    for i, (status, seconds, age) in enumerate(history):
        weight = .5 ** (i / 3 + age / _DAY)
        total += weight
        if status == "success":
            good += weight
            delay += weight * min(1., seconds / 60)
        elif i == failures:
            failures += 1
    # 连续故障的来源短时排在最后，不从候选中剔除。超过七天回到初始顺序。
    cooling = bool(failures and history[0][2] < min(1800, failures * 300))
    return not cooling, (good - .15 * delay) / total


def rank(sources: list[str]) -> list[str]:
    """只排序调用方提供的可用来源，数据库里的名称不能增加可访问的来源。"""
    ordered = list(sources)
    if len(ordered) < 2:
        return ordered
    now = time()
    stats = {source: [] for source in ordered}
    try:
        with _index() as db:
            for source, status, seconds, saved in db.execute(
                "SELECT * FROM source_events WHERE saved BETWEEN ? AND ? ORDER BY rowid DESC LIMIT ?",
                (now - 7 * _DAY, now, _MAX_EVENTS),
            ):
                if (source in stats and status in _STATUSES and _number(seconds) and 0 <= seconds <= 600
                        and _number(saved)):
                    stats[source].append((_STATUSES[status], seconds, now - saved))
    except _ERRORS:
        return ordered
    return sorted(ordered, key=lambda source: _score(stats[source]), reverse=True)


def _track(path, stamp):
    from services import song_import
    if not stamp or not isinstance(path, Path) or song_import.stamp(path) != stamp:
        raise ValueError("音频已变更。")
    # Windows 的文件 ID 可能超出 SQLite 有符号整数范围。路径和版本只保存组合指纹。
    return sha256(os.fsencode(os.path.normcase(path)) + b"\0" + repr(stamp).encode("ascii")).digest()


def _timeline(key):
    if not isinstance(key, str) or not key or len(key) > 512:
        raise ValueError("时间轴标识无效。")
    return sha256((_ALGORITHM + "\0" + key).encode("utf-8")).digest()


def _validated(rows):
    """不写入候选之外的上下文，也不把任意数据库内容当成可用的截取指令。"""
    if not isinstance(rows, list) or not 1 <= len(rows) <= 128:
        raise ValueError
    clean = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError
        start, end, score = row.get("start"), row.get("end"), row.get("score")
        method = row.get("method")
        if (not all(_number(n) for n in (start, end, score)) or not 0 <= score <= 1
                or not 0 <= start < end <= 600 or not _label(method)):
            raise ValueError
        candidate = dict(start=start, end=end, score=score, method=method)
        if "features" in row:
            features = row["features"]
            if not isinstance(features, dict):
                raise ValueError
            candidate["features"] = {
                key: value for key, value in features.items()
                if key in ("lyrics", "melody", "intensity", "position", "completeness")
                and _number(value) and 0 <= value <= 1
            }
        clean.append(candidate)
    return sorted(clean, key=lambda item: item["start"])


def save_choruses(path: Path, stamp: tuple, timeline: str, rows: list[dict]) -> bool:
    try:
        payload = json.dumps(_validated(rows), ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        if len(payload.encode("utf-8")) > _MAX_BYTES:
            return False
        key = _track(path, stamp), _timeline(timeline)
        with _index() as db:
            db.execute("INSERT OR REPLACE INTO chorus_cache VALUES (?,?,?,?)", (*key, time(), payload))
            db.execute("""DELETE FROM chorus_cache WHERE rowid IN
                          (SELECT rowid FROM chorus_cache ORDER BY rowid DESC LIMIT -1 OFFSET ?)""",
                       (_MAX_CHORUSES,))
        return True
    except _ERRORS:
        return False


def get_choruses(path: Path, stamp: tuple, timeline: str) -> list[dict] | None:
    try:
        key = _track(path, stamp), _timeline(timeline)
        with _index() as db:
            row = db.execute("""SELECT saved, candidates FROM chorus_cache
                                WHERE track=? AND timeline=? AND length(candidates)<=?""",
                             (*key, _MAX_BYTES)).fetchone()
        if not row or not _number(row[0]) or not isinstance(row[1], str):
            return None
        if timeline.startswith("netease:") and not 0 <= time() - row[0] < 30 * _DAY:
            return None
        return _validated(json.loads(row[1]))
    except _ERRORS:
        return None


def remember_track(path: Path, stamp: tuple, source: str, bitrate: int) -> bool:
    """保存实际音源和码率（bit/s，未知为 0）。"""
    if not _label(source) or type(bitrate) is not int or not 0 <= bitrate <= 100_000_000:
        return False
    try:
        key = _track(path, stamp)
        with _index() as db:
            db.execute("INSERT OR REPLACE INTO track_info VALUES (?,?,?)", (key, source, bitrate))
            db.execute("""DELETE FROM track_info WHERE rowid IN
                          (SELECT rowid FROM track_info ORDER BY rowid DESC LIMIT -1 OFFSET ?)""",
                       (_MAX_TRACKS,))
        return True
    except _ERRORS:
        return False


def read_track_info(db, key: bytes) -> dict | None:
    """在已有连接中查找版本指纹。只读的版本查询不需要创建经验表。"""
    row = db.execute("SELECT source,bitrate FROM track_info WHERE track=?", (key,)).fetchone()
    if row and _label(row[0]) and type(row[1]) is int and 0 <= row[1] <= 100_000_000:
        return {"source": row[0], "bitrate": row[1]}
    return None


def get_track_info(path: Path, stamp: tuple) -> dict | None:
    try:
        key = _track(path, stamp)
        with _index() as db:
            return read_track_info(db, key)
    except _ERRORS:
        pass
    return None
