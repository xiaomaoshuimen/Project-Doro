"""曲名归一化、多源查询与版本筛选。只有歌曲名会发给平台。"""
import ctypes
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
    r"翻唱|现场|清唱|合唱|慢速|加速|伴奏|纯音乐|副歌|片段)(?:版)?[）)\]】]?\s*$", re.I)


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


def requires_choice(song, order):
    """不同歌手、未证实的歌手、特别版，均不直接发起付费任务。"""
    if order.search_only or order.shared or song.discovery_only:
        return True
    if order.artist and key(order.artist) != key(song.artist):
        return True
    if re.fullmatch(r"ccmixter\s+#?\d+", order.title, re.I):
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


def lookup(providers, title, cancel):
    """各源独立失败。按平台注册顺序去重，网络先后不会决定播放哪个版本。"""
    by_id = re.fullmatch(r"ccmixter\s+#?[1-9][0-9]{0,9}", title, re.I)
    if by_id:
        providers = [s for s in providers if s.name == "ccMixter"]
    if len(providers) == 1:
        return providers[0].search(title, cancel)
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
            if any(not s.discovery_only for s in songs):
                # 有可用结果后只短暂等待慢平台，不让资料查询拖住播放。
                deadline = min(deadline, monotonic() + 2)
    finally:
        stop.set()
    if cancel.is_set():
        raise InterruptedError
    usable, info, errors = {}, {}, []
    for i, source in enumerate(providers):
        songs, error = jobs.get(i, ([], f"{source.name} 查询超时了。"))
        # 资料源不影响已完成的音源搜索。
        if error and not isinstance(source, MusicBrainz) and source.name != "网易云音乐":
            errors.append(error)
        for song in songs:
            if not by_id and not same_title(song.title, title):
                continue
            if song.discovery_only:
                info.setdefault((key(song.title), key(song.artist)), song)
            else:
                usable.setdefault(song.url or song.page or (key(song.title), key(song.artist)), song)
    if usable:
        return sorted(usable.values(), key=lambda s: key(s.title) != key(title))
    if info:
        return list(info.values())[:8]
    if errors:
        raise ValueError(errors[0])
    return []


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
            if key(name) != key(title) or not name.isprintable():
                continue
            artist = " & ".join(item.get("name", "") for item in row.get("artist-credit", []))
            if artist and artist.isprintable():
                songs.append(Song(self, name, artist[:100], page=f"https://musicbrainz.org/recording/{uid}",
                                  discovery_only=True))
        return songs

    def prepare(self, song, folder, cancel):
        raise ValueError("MusicBrainz 仅提供曲目信息。")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None
