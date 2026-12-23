"""洛雪未取得音轨时，只自动导入可核实 CC0、版本与音质的人声原曲。"""
import math
from pathlib import Path
import re
from threading import Event
from time import monotonic

import av

from services import (lx_files, music_experience, music_features, music_library, song_catalog,
                      song_import, song_requests, song_sources)
from services.jamendo import Jamendo
from services.openverse import WikimediaCommons


_CC0 = "https://creativecommons.org/publicdomain/zero/1.0"
_ERRORS = (av.FFmpegError, OSError, ValueError, TypeError, OverflowError, EOFError)
_MINIMUM = {"": 0, "128K": 128000, "320K": 320000, "FLAC": None}


def _seconds(song):
    if song.seconds:
        return song.seconds
    if re.fullmatch(r"\d{1,2}:[0-5]\d", song.duration):
        minutes, seconds = map(int, song.duration.split(":"))
        return minutes * 60 + seconds
    return 0


def _matches(song, source, title, artist, seconds, album):
    key = song_catalog.key
    return (song.source is source and not song.path and not song.discovery_only and not song.fuzzy
            and not song.clip and song.license in (_CC0, _CC0 + "/")
            and key(song.title) == key(title) and key(song.artist) == key(artist)
            and (not album or key(song.album) == key(album))
            and 0 < _seconds(song) <= 600 and (not seconds or abs(_seconds(song) - seconds) <= 1.5))


def _verify(path: Path, song, seconds, quality, cancel):
    """授权由适配器在下载前复核。入库前再检查音轨标签、实际编码与解码时长。"""
    if not song_import.stamp(path) or path.suffix.lower() not in music_features._FORMATS:
        raise ValueError
    with path.open("rb") as raw, av.open(
        raw, format=music_features._FORMATS[path.suffix.lower()], timeout=5,
        io_open=song_import._deny_external, container_options={"protocol_whitelist": "none", "max_streams": "8"},
    ) as media:
        if len(media.streams.audio) != 1 or any(
                not v.disposition & av.stream.Disposition.attached_pic for v in media.streams.video):
            raise ValueError
        stream = media.streams.audio[0]
        tags = {k.lower(): v for k, v in (stream.metadata | media.metadata).items()}
        for key in ("title", "artist", "album"):
            expected = getattr(song, key)
            if tags.get(key) and expected and song_catalog.key(music_library._field(tags, key)) != song_catalog.key(expected):
                return None
        codec = stream.codec_context
        bitrate = int(codec.bit_rate or 0)
        minimum = _MINIMUM[quality]
        if not (codec.name == "flac" or codec.name.startswith("pcm_")) and (minimum is None or bitrate < minimum):
            return None
        duration = 0.
        for frame in song_import._frames(media, cancel):
            if frame.is_corrupt or not frame.sample_rate:
                raise ValueError
            duration += frame.samples / frame.sample_rate
            if duration > 600:
                raise ValueError
        if not .7 <= duration <= 600 or abs(duration - _seconds(song)) > 1.5:
            raise ValueError
        if seconds and abs(duration - seconds) > 1.5:
            return None
        return bitrate or int(path.stat().st_size * 8 / duration)


def find(title: str, artist: str, cancel: Event, *, seconds=0, album="", quality="") -> song_import.Imported | None:
    """只向已配置的平台发送歌名。未指定歌手、录音有歧义或音质不够时不自动选曲。"""
    song_import._check(cancel)
    if (not all(isinstance(s, str) and s.strip() and song_requests._valid(s) for s in (title, artist))
            or not lx_files.supported(title, artist) or not isinstance(album, str)
            or type(seconds) not in (float, int) or not math.isfinite(seconds) or not 0 <= seconds <= 600
            or not isinstance(quality, str) or quality.upper() not in _MINIMUM):
        return None

    # Openverse 只能查作品页，ccMixter 的适配器仅接受需署名的 CC BY。保留原点歌流程。
    sources = {s.name: s for s in song_sources.sources() if isinstance(s, (WikimediaCommons, Jamendo))}
    for name in music_experience.rank(list(sources)):
        song_import._check(cancel)
        source = sources[name]
        start = monotonic()
        status = "failure"
        try:
            songs = source.search(title, cancel)
            song_import._check(cancel)
            matches = [s for s in songs if _matches(s, source, title, artist, seconds, album)]
            if len(matches) != 1:
                continue
            song = matches[0]
            prepared = song_sources.prepare(song, cancel)
            try:
                song_import._check(cancel)
                status = "corrupt"
                rate = _verify(prepared.path, song, seconds, quality.upper(), cancel)
                if rate is None:
                    continue
                media = song_import.import_media(prepared.path, cancel, labels=(song.title, song.artist))
            finally:
                prepared.close()
        except InterruptedError:
            raise
        except _ERRORS as exc:
            song_import._check(cancel)
            if isinstance(exc, TimeoutError) or isinstance(exc.__cause__, TimeoutError):
                status = "timeout"
            music_experience.record(name, status, monotonic() - start)
            continue
        song_import._check(cancel)
        music_experience.record(name, "success", monotonic() - start)
        music_experience.remember_track(media.track.path, media.stamp, name, rate)
        return media
    return None
