"""在当前录音上对齐时间轴和声学候选。缓存不保存歌词、音频和用户输入。"""
from hashlib import sha256

import av

from services import chorus_analysis, music_experience, song_clips as clips, song_import
from services.song_catalog import key


def _digest(value):
    return sha256(repr(value).encode("utf-8")).hexdigest()


def _embedded(source):
    try:
        with source.open("rb") as file, clips._open_audio(file) as media:
            if media.streams.audio:
                tags = media.metadata | media.streams.audio[0].metadata
                for name, text in tags.items():
                    if name.casefold().split("-")[0] in {"lyrics", "syncedlyrics", "uslt", "lrc"}:
                        if rows := clips.parse_lrc(text):
                            return rows
    except (av.FFmpegError, ValueError, OSError, OverflowError):
        pass
    return []


def _query(song, length):
    if not song or not song.path or song.fuzzy or not song.lyric_query or length < 15:
        return None
    title, artist = song.lyric_query
    if not key(title) or key(title) != key(song.title) or (artist and key(artist) != key(song.artist)):
        return None
    return title, artist


def _fetch(query, song, length, cancel):
    from services.netease import Netease
    from services.song_sources import query_lyrics

    try:
        candidates = Netease().search(query[0], cancel, query[1])
        clips._check(cancel)
        exact = {s.track_id: s for s in candidates if s.track_id and not s.fuzzy
                 and key(s.title) == key(song.title) and abs(s.seconds - length) <= 1.5
                 and (not song.artist or key(s.artist) == key(song.artist))}
        if len(exact) == 1:
            timeline = query_lyrics(next(iter(exact.values())), cancel)
            return clips.parse_lrc(timeline.text)
    except InterruptedError:
        raise
    except (ValueError, OSError):
        clips._check(cancel)
    return []


def _locate(source, stamp, length, cancel, song, online_lrc):
    rows = clips._lyrics(source)
    kind = "lrc"
    if not rows:
        rows = _embedded(source)
        kind = "embedded"
    if not rows and online_lrc:
        rows = clips.parse_lrc(online_lrc)
        kind = "online"
    if rows:
        timeline = kind + ":" + _digest(rows)
    elif query := _query(song, length):
        # 此键有过期时间。先查已验证的同一录音，命中时不请求网络。
        timeline = "netease:" + _digest((key(song.title), key(song.artist), round(length, 2)))
        if cached := music_experience.get_choruses(source, stamp, timeline):
            return cached, True
        rows = _fetch(query, song, length, cancel)
        kind = "netease"
    if not rows:
        timeline, kind = "audio:v1", "audio"
    clips._check(cancel)
    candidates = music_experience.get_choruses(source, stamp, timeline)
    if not candidates:
        candidates = chorus_analysis.analyze(source, rows, cancel)
        clips._check(cancel)
        if candidates and stamp:
            music_experience.save_choruses(source, stamp, timeline, candidates)
    return candidates, kind in ("netease", "online")


def select(source, clip, cancel, *, online_lrc="", song=None):
    """未指定时按综合分数选择，指定次数时严格遵循时间顺序。"""
    clips._check(cancel)
    stamp = song_import.stamp(source)
    length = clips.duration(source)
    candidates, online = _locate(source, stamp, length, cancel, song, online_lrc)
    clips._check(cancel)
    if stamp and song_import.stamp(source) != stamp:
        raise ValueError("分析时原曲变了，请重新选一次。")
    valid = sorted((c for c in candidates if c["end"]-c["start"] >= .7
                    and (not length or c["end"] <= length + .25)), key=lambda c: c["start"])
    if not valid:
        raise ValueError("没听出明确的副歌，告诉我想听的起止时间吧。")
    n = clip.occurrence
    if n < -1 or n > len(valid):
        raise ValueError(f"我只辨认出 {len(valid)} 段副歌，告诉我想听的起止时间吧。")
    best = valid[-1 if n == -1 else n - 1] if n else max(valid, key=lambda c: c["score"])
    start = best["start"]
    seconds = best["end"] - start if clip.natural else clip.seconds
    seconds = min(seconds, (length or 600.) - start, 600. - start)
    method = best["method"]
    if online and "歌词" in method:
        method = "网易云 · " + method
    return start, seconds, method
