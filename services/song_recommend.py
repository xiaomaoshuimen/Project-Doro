"""只给出一首待确认的本机候选。试听特征不计为真实播放，也不会写进听感档案。"""
from collections import Counter
from hashlib import sha256
from pathlib import Path
import re
from threading import Event

import av

from character import emotions, growth, music_taste
from memory import song_preferences
from memory.extraction import blocked
from memory.long_term import load_memory
from services import music_features, music_library, song_catalog, song_import, storage
from services.song_audio import _deny_external
from services.song_requests import _valid
from services.song_sources import LocalLibrary, Song
from time_system.network_clock import beijing_now


# 限制为单曲、直接自述。喜欢某个天气、反复点歌和 Doro 的听感都不代表用户喜欢同名的歌。
_PREFERENCE = re.compile(
    r"^我(?:平时|现在|一直)?(?:特别|比较|最|很|非常)?(喜欢|偏爱|不喜欢|不爱|讨厌|爱)"
    r"(?:听?(?:[^《》]{1,25}的)?《([^《》]+)》|听([^，。！？,!?《》]{1,48}))[。.!！]?$"
)
_MOODS = {
    "happy": {"欢快", "快乐", "活泼", "轻快", "happy", "upbeat", "cheerful"},
    "calm": {"安静", "舒缓", "平静", "calm", "relaxed", "peaceful"},
    "comfort": {"温暖", "治愈", "温柔", "舒缓", "soothing", "gentle", "warm"},
}


def _personal(root, now):
    if root is None:
        return {}, [], 0
    memory = load_memory(root / storage.MEMORIES, notify=False)
    if not memory or not music_taste._enabled(root, memory):
        return {}, [], 0
    favorites = {}
    for item in memory["items"]:
        if item.get("ended") or blocked(item["text"]) or song_preferences.parse(item["text"]):
            continue
        match = _PREFERENCE.fullmatch(item["text"].strip())
        if match:
            favorites[song_catalog.base_title(match[2] or match[3])] = not match[1].startswith(("不", "讨厌"))
    today = now.date().toordinal()
    try:
        observations = [row for row in music_taste._load(root) if row["status"] in ("yes", "no")
                        and 0 <= today - row["day"] < music_taste.HORIZON and row["last"] <= today]
    except (OSError, ValueError, RecursionError):
        observations = []
    return favorites, observations, growth.energy(emotions.load_mood(root, now))


def _tags(path):
    """仅使用音频内已标注的心情或风格，不根据歌名臆测。"""
    with path.open("rb") as raw, av.open(
        raw, format=music_features._FORMATS[path.suffix.lower()], io_open=_deny_external,
        container_options={"protocol_whitelist": "none", "max_streams": "8"}, timeout=5,
    ) as media:
        if not media.streams.audio:
            return set()
        tags = media.metadata | media.streams.audio[0].metadata
        return {part.strip().casefold() for name, value in tags.items()
                if name.casefold() in ("mood", "tmoo", "genre") and len(value) <= 160
                for part in re.split(r"[,，、;；/]", value)}


def _style(mood, tags, sound):
    # 明亮度、重音和强弱只提供相对线索，不能证明乐曲的内容。
    brightness, pulse, dynamics = (sound[k] for k in ("brightness", "pulse", "dynamics"))
    if mood == "happy":
        score = .4 * brightness + .45 * pulse + .15 * dynamics
    elif mood == "calm":
        score = 100 - .25 * brightness - .45 * pulse - .3 * dynamics
    elif mood == "comfort":
        score = 100 - .4 * abs(brightness - 42) - .35 * pulse - .25 * dynamics
    else:
        return 0
    return score * .6 + (35 if tags & _MOODS[mood] else 0)


def _affinity(name, observations, heard, energy, today, *, match_title=True):
    signature, opening, later = heard
    # 与 music_taste.begin 采用同一个匿名曲目标识。仅清晰、近期、没有分歧的判断有权重。
    identity = sha256("".join(c for c in name if c.isalnum()).encode()).hexdigest()
    score = {"yes": 4, "no": -4}.get(music_taste._feeling(later or opening, energy), 0)
    for row in observations:
        if (match_title and row["track"] == identity) or row["audio"] == signature:
            return score + (12 if row["status"] == "yes" else -12)
    vote = music_taste._neighbors(observations, dict(day=today, opening=opening, audio=signature))
    return score + {True: 6, False: -6}.get(vote.prediction, 0)


def choose(mood: str, cancel: Event, *, exclude="", root: Path | None = None) -> Song | None:
    """后台检索。只读授权曲库及启用的本地偏好，始终绑定当前文件，不带联网查询词。"""
    song_import._check(cancel)
    tracks, _ = music_library.refresh(cancel)
    now = beijing_now()
    favorites, observations, energy = _personal(root, now)
    skip = song_catalog.base_title(exclude) if exclude else ""
    candidates = []
    for track in tracks:
        song_import._check(cancel)
        name = song_catalog.base_title(track.title)
        if (not name or name == skip or favorites.get(name) is False or not _valid(track.title)
                or (track.artist and not _valid(track.artist)) or not 8 <= track.seconds <= 600
                or track.path.suffix.lower() not in music_features._FORMATS
                or song_catalog.instrumental(track.title + " " + track.path.stem)):
            continue
        candidates.append((track, name))

    # 每天轮换同等条件下的候选，限制一次操作需要解码的音频数量。
    today = now.date().toordinal()
    candidates.sort(key=lambda pair: (not favorites.get(pair[1]), sha256(f"{today}|{pair[1]}".encode()).digest()))
    from services import song_versions
    versions = song_versions.profile(root)
    counts = Counter(name for _, name in candidates)
    best, top = None, float("-inf")
    for track, name in candidates[:24]:
        song_import._check(cancel)
        version = song_import.stamp(track.path)
        if not version:
            continue
        song = Song(LocalLibrary(), track.title, track.artist, path=track.path,
                    seconds=track.seconds, file_stamp=version)
        if counts[name] > 1 or name in versions[0]:
            song = song_versions.enrich(song, cancel, versions)
            if song.edition.preference < 0:
                continue
        try:
            tags = _tags(track.path)
            heard = music_features.listen(track.path, min(24., track.seconds))
        except InterruptedError:
            raise
        except (av.FFmpegError, ValueError, OSError, EOFError, OverflowError):
            continue
        if not heard or song_import.stamp(track.path) != version:
            continue
        score = _style(mood, tags, heard[2] or heard[1]) + (18 if favorites.get(name) else 0)
        score += _affinity(name, observations, heard, energy, today, match_title=counts[name] == 1)
        if song.edition:
            score += 18 * song.edition.preference + (3 if song.edition.count >= 3 else 0)
        if score > top:
            top = score
            best = song
    song_import._check(cancel)
    return best if best and song_import.stamp(best.path) == best.file_stamp else None
