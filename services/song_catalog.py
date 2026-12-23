"""曲名归一化、多源查询与版本筛选。只有歌曲名会发给平台。"""
import ctypes
from dataclasses import replace
from functools import lru_cache
import json
from queue import Empty, Queue
import re
from threading import BoundedSemaphore, Event, Lock, Thread
from time import monotonic
import unicodedata
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


_SLOTS = BoundedSemaphore(6)
_VERSION = re.compile(
    r"\s*(?:[-·]\s*|[(（\[【])(?:live|remix|dj|cover|a\s*cap+ella|sung with full lyrics|vocals?|"
    r"翻唱|现场|清唱|合唱|慢速|加速|伴奏|纯音乐|副歌|片段|完整|短|长|抖音|剪辑)(?:版)?[）)\]】]?\s*$", re.I)
_EDITION = re.compile(
    r"(?:\s*[(\[【](?:原唱|翻唱|现场|演唱会|抖音|伴奏|纯音乐|live|remix|cover|feat\.?|dj|acoustic|"
    r"instrumental|karaoke|remaster)[^)\]】]{0,50}[)\]】]|"
    r"[\s._\-—–·]+(?:live|remix|dj|cover|instrumental|karaoke|acoustic|mv|hq|sq|flac|无损|高音质|"
    r"完整版|原版|原唱|加速|慢速|清唱|合唱|现场|翻唱|伴奏|纯音乐)(?:版)?|"
    r"(?:伴奏|纯音乐|翻唱|现场|清唱|合唱|加速|慢速|钢琴|吉他|无损|完整|短|长|抖音|剪辑|片段)版)$")
_INSTRUMENTAL = re.compile(r"伴奏|纯音乐|純音樂|无人声|消音|instrumental|karaoke|off[\s_-]*vocal", re.I)
_CC_ID = re.compile(r"ccmixter\s+#?[1-9][0-9]{0,9}", re.I)


def _convert(text, flag):
    """沿用 Windows 的简繁映射，非 Windows 平台仍可按原文匹配。"""
    if not re.search(r"[\u3400-\u9fff]", text):
        return text
    try:
        out = ctypes.create_unicode_buffer(len(text) * 2 + 3)
        if ctypes.windll.kernel32.LCMapStringW(0x0804, flag, text, -1, out, len(out)):
            return out.value
    except (AttributeError, OSError, ValueError):
        pass
    return text


@lru_cache(maxsize=256)
def key(text):
    title = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(_convert(title, 0x02000000).split()).rstrip("!。 ")


def variants(title):
    return tuple(dict.fromkeys([title, _convert(title, 0x02000000), _convert(title, 0x04000000)]))


def same_title(name, requested):
    return key(name) == key(requested) or key(_VERSION.sub("", name)) == key(requested)


@lru_cache(maxsize=512)
def base_title(text):
    """识别末尾的版本说明，保留其余文字和标点。"""
    base = key(text)
    while shorter := _EDITION.sub("", _VERSION.sub("", base)).strip():
        if shorter == base:
            break
        base = shorter
    return base


@lru_cache(maxsize=512)
def _compact(text):
    return "".join(c for c in base_title(text) if c.isalnum())


@lru_cache(maxsize=256)
def _pinyin(text):
    # 首次遇到可能的同音字才加载字典。缺少可选库时仍保留文字匹配。
    try:
        from pypinyin import lazy_pinyin
    except ImportError:
        return text
    return tuple(lazy_pinyin(text))


def title_score(name, requested):
    """仅 1 表示原来的精确命中。模糊分数只用于候选排序，不能授权自动翻唱。"""
    if not all(isinstance(s, str) and 0 < len(s) <= 300 for s in (name, requested)):
        return 0.
    if key(name) and key(name) == key(requested):
        return 1.
    a, b = _compact(name), _compact(requested)
    if not a or not b:
        return 0.
    if a == b:
        return .96 if same_title(name, requested) else .93
    # 「胡66的浪人琵琶」也可能是完整歌名。只在已有候选能对上后半段时提示，
    # 不把「夏天的风」直接拆成歌手和歌名，也不据此自动点唱。
    prefix, sep, tail = key(requested).partition("的")
    if sep and 2 <= len(prefix) <= 16 and len(a) >= 3 and a == _compact(tail):
        return .84
    if a.isdecimal() or b.isdecimal() or re.findall(r"\d+", a) != re.findall(r"\d+", b):
        return 0.
    short, long = sorted((a, b), key=len)
    n = len(short)
    if n < 2:
        return 0.
    if len(a) == len(b):
        differences = [i for i in range(n) if a[i] != b[i]]
        if (len(differences) <= min(2, n // 2) and re.fullmatch(r"[\u3400-\u9fff]+", a + b)
                and _pinyin(a) == _pinyin(b)):
            return .91
        if n >= 4 and len(differences) == 1:
            return .85
        if n >= 4 and len(differences) == 2:
            i, j = differences
            if i + 1 == j and a[i:j+1] == b[i:j+1][::-1]:
                return .83
        return 0.
    # 两字只放宽到较长中文歌名的结尾，如「琵琶」；不扩展「星光」到「星光下」。
    if n == 2:
        if 4 <= len(a) <= 6 and a.endswith(b) and re.fullmatch(r"[\u3400-\u9fff]+", a):
            return .64
        return 0.
    if len(long) == n + 1:
        i = next((i for i in range(n) if short[i] != long[i]), n)
        if short[i:] == long[i + 1:]:
            return .87
    if b in a and len(a) <= 2 * n and (n >= 5 or re.search(r"[\u3400-\u9fff]", b)):
        return .65 + .15 * n / len(a)
    return 0.


def instrumental(name):
    return bool(_INSTRUMENTAL.search(name))


def ordered_candidates(songs, title):
    """同名和已知版本优先；没有同名时仅列最接近的五个结果。"""
    if _CC_ID.fullmatch(title):
        return list(songs)
    matches, similar = [], []
    for song in songs:
        score = title_score(song.title, title)
        if not score:
            continue
        if not song.fuzzy and (score < 1 or instrumental(song.title)):
            song = replace(song, fuzzy=True)
        target = matches if same_title(song.title, title) else similar
        target.append((score, song))
    selected = sorted(matches or similar, key=lambda item: item[0], reverse=True)
    return [song for _, song in (selected if matches else selected[:5])]


def requires_choice(song, order):
    """不同歌手、未证实的歌手、特别版，均不直接发起付费任务。"""
    if (order.natural or order.search_only or order.shared or getattr(order, "edition", "")
            or song.discovery_only or song.fuzzy or instrumental(song.title)):
        return True
    if order.artist and key(order.artist) != key(song.artist):
        return True
    if _CC_ID.fullmatch(order.title):
        return False
    return key(song.title) != key(order.title)


def _search_one(source, title, stop, out, index):
    if not _SLOTS.acquire(blocking=False):
        out.put((index, [], "搜歌请求有点多，请稍后重试。"))
        return
    try:
        items = source.search(title, stop)
        # 只有明确支持变体重试的平台才会多查一次。
        if not items and getattr(source, "retry_variant", False) is True and not stop.is_set():
            for alternative in variants(title)[1:2]:
                items = source.search(alternative, stop)
        out.put((index, items, ""))
    except ValueError as exc:
        out.put((index, [], str(exc) or "暂时无法确认作品信息。"))
    except Exception:
        out.put((index, [], f"{source.name} 暂时连不上，请稍后重试。"))
    finally:
        _SLOTS.release()


def _rank_online(songs, title):
    """音频和资料分开排。相同下载地址优先保留曲名更准确的记录。"""
    usable, info = {}, {}
    by_id = _CC_ID.fullmatch(title)
    for song in songs:
        score = 1. if by_id else title_score(song.title, title)
        if not score:
            continue
        identity = (key(song.title), key(song.artist))
        pool = info if song.discovery_only else usable
        if not song.discovery_only:
            identity = song.url or song.page or identity
        if identity not in pool or score > pool[identity][0]:
            pool[identity] = score, song
    results = ordered_candidates((song for _, song in (usable or info).values()), title)
    return results if usable else results[:8]


def lookup(providers, title, cancel):
    """各源独立失败。按平台注册顺序去重，网络先后不会决定播放哪个版本。"""
    if cancel.is_set():
        raise InterruptedError
    if _CC_ID.fullmatch(title):
        providers = [s for s in providers if s.name == "ccMixter"]
    if len(providers) == 1:
        songs = providers[0].search(title, cancel)
        if cancel.is_set():
            raise InterruptedError
        return _rank_online(songs, title)
    jobs = {}
    result = Queue()
    stop = Event()
    deadline = monotonic() + 18
    try:
        for i, source in enumerate(providers):
            if cancel.is_set():
                raise InterruptedError
            Thread(target=_search_one, args=(source, title, stop, result, i), daemon=True).start()
        while len(jobs) < len(providers) and monotonic() < deadline:
            if cancel.is_set():
                raise InterruptedError
            try:
                i, songs, error = result.get(timeout=.08)
            except Empty:
                continue
            jobs[i] = (songs, error)
            if any(not s.discovery_only and not s.fuzzy and key(s.title) == key(title) for s in songs):
                # 只有可唱的精确命中才缩短等待时间，避免模糊结果抢先。
                deadline = min(deadline, monotonic() + 2)
    finally:
        stop.set()
    if cancel.is_set():
        raise InterruptedError
    collected, errors = [], []
    for i, source in enumerate(providers):
        songs, error = jobs.get(i, ([], f"{source.name} 查询超时了。"))
        # 资料源不影响已完成的音源搜索。
        if error and not isinstance(source, MusicBrainz) and source.name != "网易云音乐":
            errors.append(error)
        collected.extend(songs)
    found = _rank_online(collected, title)
    if not found and errors:
        raise ValueError(errors[0])
    return found


class MusicBrainz:
    """只返回录音资料，不把网页或预览当作翻唱原曲。"""
    name = "MusicBrainz"
    _lock = Lock()
    _next = 0

    def search(self, title, cancel):
        from services.song_sources import Song
        with self._lock:
            if cancel.wait(max(0, type(self)._next - monotonic())):
                raise InterruptedError
            type(self)._next = monotonic() + 1.1
        words = [s.replace('"', ' ') for s in variants(title)]
        query = " OR ".join(f'recording:"{s}"' for s in words)
        params = urlencode(dict(query=query, fmt="json", limit=25))
        req = Request("https://musicbrainz.org/ws/2/recording/?" + params,
                      headers={"User-Agent": "Doro/1.3 (https://github.com/xiaomaoshuimen/Project-Doro)",
                               "Accept": "application/json", "Accept-Encoding": "identity"})
        with build_opener(_NoRedirect()).open(req, timeout=7) as response:
            raw = response.read(524289)
        if len(raw) > 524288 or cancel.is_set():
            return []
        songs = []
        for row in json.loads(raw).get("recordings", [])[:25]:
            uid = row.get("id", "")
            name = row.get("title", "")
            if not re.fullmatch("[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", uid):
                continue
            if not title_score(name, title) or not name.isprintable():
                continue
            artist = " & ".join(item.get("name", "") for item in row.get("artist-credit", []))
            if artist and artist.isprintable():
                songs.append(Song(self, name, artist[:100], page=f"https://musicbrainz.org/recording/{uid}",
                                  discovery_only=True))
        return ordered_candidates(songs, title)

    def prepare(self, song, folder, cancel):
        raise ValueError("MusicBrainz 仅提供曲目信息。")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None
