"""同名音源识别。用户的选择、明确偏好和 Doro 的听感是三类独立证据。"""
from dataclasses import dataclass, replace
from hashlib import sha256
import json
import re
from threading import Lock

import av

from character import music_taste
from memory import song_preferences
from memory.long_term import load_memory
from services import music_experience, music_features, song_import, song_origin, storage
from services.song_catalog import base_title, key
from time_system.network_clock import beijing_now


_LOCK = Lock()
_LIMIT = 240
_ORIGINS = {"douyin": "抖音", "lx": "洛雪"}


@dataclass(frozen=True)
class Edition:
    origin: str
    seconds: float
    kind: str
    identity: str
    count: int = 0
    previous: bool = False
    preference: int = 0
    affinity: int = 0
    reason: str = ""
    reference: str = ""

    @property
    def label(self):
        kind = {"short": "片段", "full": "长版"}.get(self.kind, "")
        seconds = round(self.seconds)
        return self.origin + kind + (f" · {seconds // 60}:{seconds % 60:02}" if seconds else "")


def _group(name):
    return sha256(base_title(name).encode()).hexdigest()


def _identity(song, stamp):
    try:
        return music_experience._track(song.path, stamp).hex()
    except (ValueError, OSError):
        return ""


def _load(root):
    path = root / storage.SONG_VERSIONS
    if not path.exists():
        return {}, {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("plays"), dict):
        raise ValueError
    rows = data["plays"]
    for identity, row in rows.items():
        if (not re.fullmatch("[a-f0-9]{64}", identity) or not isinstance(row, list) or len(row) != 3
                or not isinstance(row[0], str) or not re.fullmatch("[a-f0-9]{64}", row[0])
                or any(type(i) is not int or i < 0 for i in row[1:])):
            raise ValueError
    recordings = data.get("recordings", {})
    if (not isinstance(recordings, dict) or len(rows) > _LIMIT or len(recordings) > _LIMIT
            or any(not re.fullmatch("[a-f0-9]{64}", k) or not isinstance(v, str) or v not in rows
                   for k, v in recordings.items())):
        raise ValueError
    return rows, recordings


def reset(root):
    with _LOCK:
        path = root / storage.SONG_VERSIONS
        if path.exists():
            storage.save_json(path, dict(version=1, plays={}))


def played(root, song, *, replay=False, recording=None):
    """播放器启动成功才记一次。回听只更新先后顺序，不累计点歌次数。"""
    if root is None or not song:
        return
    identity = _identity(song, song.file_stamp) if song.path and song.file_stamp else ""
    output = ""
    if isinstance(recording, dict) and re.fullmatch("[a-f0-9]{64}", str(recording.get("sha256"))):
        # 成品已由播放器校验。只保留其引用的指纹，重启后仍可从语音条追溯原曲。
        output = sha256(f"{recording.get('folder')}\0{recording['sha256']}".encode()).hexdigest()
    if not identity and not (replay and output):
        return
    try:
        with _LOCK:
            if not music_taste._enabled(root):
                return
            rows, recordings = _load(root)
            if not identity:
                identity = recordings.get(output)
                if not identity:
                    return
            seq = max((row[2] for row in rows.values()), default=0) + 1
            group, count, _ = rows.get(identity, [_group(song.title), 0, 0])
            rows[identity] = [group, count + int(not replay), seq]
            if output:
                recordings.pop(output, None)
                recordings[output] = identity
            newest = sorted(rows, key=lambda k: rows[k][2], reverse=True)[:_LIMIT]
            plays = {k: rows[k] for k in newest}
            refs = {k: recordings[k] for k in list(recordings)[-_LIMIT:] if recordings[k] in plays}
            storage.save_json(root / storage.SONG_VERSIONS, dict(version=1, plays=plays, recordings=refs))
    except (OSError, ValueError, RecursionError):
        return  # 观察失败不能打断播放，也不能覆盖损坏的旧文件。


def profile(root):
    if root is None:
        return {}, {}
    memory = load_memory(root / storage.MEMORIES, notify=False)
    if not memory or not music_taste._enabled(root, memory):
        return {}, {}
    votes = {}
    for item in memory["items"]:
        if not item.get("ended") and (fact := song_preferences.parse(item["text"])):
            title, selector, likes = fact
            votes.setdefault(base_title(title), {})[selector] = 1 if likes else -1
    try:
        with _LOCK:
            return votes, _load(root)[0]
    except (OSError, ValueError, RecursionError):
        return votes, {}


def artist_matches(song, name):
    # en (王翊恩) 允许用任一完整别名点选，不能只凭部分字相同来猜。
    return bool(song.artist and key(name) in {key(song.artist), *(
        key(part.strip()) for part in re.split(r"[()（）]+", song.artist) if part.strip())})


def matches(song, selector):
    edition = song.edition
    if not edition:
        return False
    if selector.startswith("artist:"):
        return artist_matches(song, selector[7:])
    if selector in _ORIGINS:
        return edition.origin == _ORIGINS[selector]
    if selector == "previous":
        return edition.previous
    return bool(selector and selector == edition.kind)


def enrich(song, cancel, preferences):
    stamp = song.file_stamp or (song_import.stamp(song.path) if song.path else ())
    origin, seconds = song_origin.describe(song, cancel)
    identity = _identity(song, stamp) if stamp else ""
    # 时长只是长短版的线索。短文件不宣传为完整原唱，长度居中的文件保留未知。
    kind = "short" if 0 < seconds <= 75 else "full" if seconds >= 120 else ""
    if re.search(r"(?:片段版?|剪辑版|短版|副歌版?)[)）】\]]?$", song.title):
        kind = "short"
    votes, plays = preferences
    group = _group(song.title)
    last = max((row[2] for row in plays.values() if row[0] == group), default=0)
    _, count, seq = plays.get(identity, ("", 0, 0))
    edition = Edition(origin, seconds, kind, identity, count, bool(seq and seq == last))
    song = replace(song, edition=edition, file_stamp=stamp)
    # “不喜欢这位歌手”与“喜欢长版”可能同时适用，冲突时不主动推荐。
    vote = min((v for sel, v in votes.get(base_title(song.title), {}).items() if matches(song, sel)), default=0)
    return replace(song, edition=replace(edition, preference=vote))


def _regular(songs):
    eligible = [s for s in songs if s.edition and s.edition.preference >= 0]
    top = max((s.edition.count for s in eligible), default=0)
    return [s for s in eligible if s.edition.count == top] if top >= 3 else []


def selected(songs, selector):
    if selector == "favorite":
        return [s for s in songs if s.edition and s.edition.preference > 0]
    if selector == "frequent":
        return _regular(songs)
    return [s for s in songs if matches(s, selector)]


_CHOOSE = re.compile(
    r"(?:我想听|我要听|就要|就选|就唱|就听|给我唱|选|唱|听|要|来个)?\s*"
    r"(?:(?P<previous>(?:之前|以前|上次|刚才|刚刚)(?:[你我]?[听唱放]过?)?的?(?:[那这]一?)?(?:个|首|版|个版本|版本|的))"
    r"|(?P<favorite>我(?:最|更)?喜欢的(?:那一?)?版)|(?P<frequent>我?常听的(?:那一?)?版)"
    r"|(?P<full>完整版(?:本)?|长版)|(?P<short>短版|片段版|剪辑版)"
    r"|(?P<douyin>抖音(?:上的?|的)?(?:那一?)?版)|(?P<lx>[洛落]雪(?:音乐)?(?:的|那一?)?版)"
    r"|(?P<artist>[\w·. ()（）-]{1,32}?)(?:唱的|的)?(?:那一?)?版)"
    r"(?P<scope>的?(?:副歌|高潮|整首|最后一段副歌))?(?:吧|呀|啦|哦|呗)?[！!。～~ ]*"
)


def reply(text, songs):
    """只接受明确短答。问句、否定和陈述偏好都不能授权新任务。"""
    if len(text) > 64 or re.search(r"[?？]|不想|不要|别唱|不听|不喜欢|取消", text):
        return None
    match = _CHOOSE.fullmatch(text)
    if not match:
        who = text.strip("。！!～~ ")
        if who and not re.search(r"^(?:我|你|他|她|好|对|嗯|行|是|可以|喜欢|不)", who):
            if any(s.edition and artist_matches(s, who) for s in songs):
                return "artist:" + who, ""
        return None
    selector = next(k for k, v in match.groupdict().items() if v)
    if selector == "artist":
        selector = "artist:" + match["artist"].strip()
        if not selected(songs, selector):
            return None
    return selector, (match["scope"] or "").removeprefix("的")


def _listen(song, observations, energy, today):
    from services.song_recommend import _affinity
    if not song.file_stamp or not 8 <= song.seconds <= 600 or song.path.suffix.lower() not in music_features._FORMATS:
        return 0
    try:
        heard = music_features.listen(song.path, min(24., song.seconds))
        if heard and song_import.stamp(song.path) == song.file_stamp:
            return _affinity(base_title(song.title), observations, heard, energy, today, match_title=False)
    except InterruptedError:
        raise
    except (av.FFmpegError, OSError, ValueError, EOFError, OverflowError):
        pass
    return 0


def rank(songs, order, root, cancel):
    """后台标注并稳定排序。保留所有候选，绝不通过排序自动确认计费任务。"""
    from services.song_recommend import _personal
    group = [s for s in songs if s.path and base_title(s.title) == base_title(order.title)]
    if not group:
        return songs
    if len(group) < 2 and not order.edition and not order.artist:
        return [replace(s, file_stamp=s.file_stamp or song_import.stamp(s.path)) if s.path else s for s in songs]
    now = beijing_now()
    preferences = profile(root)
    eligible = root is not None and music_taste._enabled(root)
    _, observations, energy = _personal(root, now) if eligible else ({}, [], 0)
    versions = []
    for index, song in enumerate(group):
        song_import._check(cancel)
        s = enrich(song, cancel, preferences)
        if eligible and index < 5 and len(group) > 1:
            affinity = _listen(s, observations, energy, now.date().toordinal())
            s = replace(s, edition=replace(s.edition, affinity=affinity))
        versions.append(s)
    song_import._check(cancel)
    requested = selected(versions, order.edition)
    regular = _regular(versions)

    def priority(s):
        e = s.edition
        return (s in requested, bool(order.artist and artist_matches(s, order.artist)), e.preference,
                s in regular, e.previous, e.affinity, not s.fuzzy)

    versions.sort(key=priority, reverse=True)
    for i, s in enumerate(versions):
        e = s.edition
        reason = ""
        if s in requested and order.edition in ("full", "short", "douyin", "lx"):
            reason = "符合你点的版本"
        elif order.edition == "previous" and e.previous:
            reason = "上次听的"
        elif e.preference > 0:
            reason = "你说过喜欢"
        elif e.preference < 0:
            reason = "你说过不喜欢"
        elif s in regular:
            reason = "你常点的"
        elif e.previous:
            reason = "上次听的"
        elif (i == 0 and len(versions) > 1 and e.affinity > 0
              and all(e.affinity > other.edition.affinity for other in versions[1:])):
            reason = "我更想唱这版"
        # 只引用用户点名的曲名和可唯一定位的类别，不把私有路径、内部标签拼进记忆。
        reference = ""
        if eligible and not order.shared and not order.provider and key(s.title) == key(order.title):
            for selector, label in (("douyin", "抖音版"), ("lx", "洛雪版"),
                                    ("short", "短版"), ("full", "长版")):
                if matches(s, selector) and len(selected(versions, selector)) == 1:
                    reference = f"《{order.title}》的{label}"
                    break
        versions[i] = replace(s, edition=replace(e, reason=reason, reference=reference))
    return versions + [s for s in songs if s not in group]
