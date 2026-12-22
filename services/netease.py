"""网易云音乐公开曲目和歌词。只查询资料，不登录、不获取播放地址。"""
from collections import OrderedDict
from http.client import HTTPException
import json
import re
from threading import Lock
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from services.song_catalog import key, ordered_candidates, title_score
from services.song_sources import Song


_HOST = "https://music.163.com"
_PAGE = 120
_MAX_BYTES = 1536 * 1024
_LIMITED = "网易云音乐暂时限制了查询，请稍后再试。"
_INVALID = "网易云音乐暂时没返回有效的曲目信息。"
_CACHE = OrderedDict()
_LOCK = Lock()
_next = 0.


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _download(url, cancel):
    """只允许访问代码构造的网易云地址。遇到重定向、登录要求或限流时停止。"""
    global _next
    request = Request(url, headers={"Accept": "application/json", "Accept-Encoding": "identity",
                                    "User-Agent": "Doro/1.3 (https://github.com/xiaomaoshuimen/Project-Doro)"})
    try:
        with build_opener(_NoRedirect()).open(request, timeout=5) as response:
            if response.status != 200 or response.headers.get("Content-Encoding", "identity") != "identity":
                raise ValueError(_INVALID)
            start = monotonic()
            raw = bytearray()
            while True:
                if cancel.is_set():
                    raise InterruptedError
                if monotonic() - start > 7:
                    raise TimeoutError
                block = response.read1(65536)
                if not block:
                    return bytes(raw)
                raw.extend(block)
                if len(raw) > _MAX_BYTES:
                    raise ValueError(_INVALID)
    except InterruptedError:
        raise
    except HTTPError as exc:
        exc.close()
        if exc.code == 429:
            wait = (exc.headers or {}).get("Retry-After", "")
            _next = monotonic() + (max(1, int(wait)) if re.fullmatch(r"[0-9]{1,6}", wait) else 60)
            raise ValueError(_LIMITED) from exc
        raise ValueError(f"网易云音乐暂时无法访问（HTTP {exc.code}）。") from exc
    except (HTTPException, OSError) as exc:
        raise ValueError("暂时连不上网易云音乐，请稍后再试。") from exc


def _query(path, cancel, **params):
    """桌宠各查询共用短期内存缓存。同一请求并发到达时，只联网一次。"""
    global _next
    url = f"{_HOST}/api/{path}?{urlencode(params)}"
    while not _LOCK.acquire(timeout=.05):
        if cancel.is_set():
            raise InterruptedError
    try:
        if cancel.is_set():
            raise InterruptedError
        now = monotonic()
        while _CACHE and next(iter(_CACHE.values()))[0] <= now:
            _CACHE.popitem(last=False)
        if url in _CACHE:
            return json.loads(_CACHE[url][1])
        if _next - now > 1:
            raise ValueError(_LIMITED)
        if cancel.wait(max(0, _next - now)):
            raise InterruptedError
        _next = monotonic() + .45
        raw = _download(url, cancel)
        if cancel.is_set():
            raise InterruptedError
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise ValueError(_INVALID) from exc
        if not isinstance(data, dict):
            raise ValueError(_INVALID)
        if data.get("code") in (429, -460, -462):
            _next = monotonic() + 60
            raise ValueError(_LIMITED)
        if data.get("code") != 200:
            raise ValueError(_INVALID)
        _CACHE[url] = monotonic() + 180, raw
        if len(_CACHE) > 10:
            _CACHE.popitem(last=False)
        return data
    finally:
        _LOCK.release()


def _valid_id(value):
    return type(value) is int and 0 < value < 10**12


def _text(value):
    return value.strip() if isinstance(value, str) and value.isprintable() and len(value) <= 160 else ""


def _rows(data, field):
    rows = data.get(field, []) if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError(_INVALID)
    return [row for row in rows[:_PAGE] if isinstance(row, dict)]


def _artists(row):
    values = row.get("artists") or row.get("ar")
    return [item for item in values[:20] if isinstance(item, dict)] if isinstance(values, list) else []


def _song(source, row):
    track_id, title = row.get("id"), _text(row.get("name"))
    artist = " & ".join(filter(None, (_text(item.get("name")) for item in _artists(row))))
    if not _valid_id(track_id) or not title or not artist or len(artist) > 160:
        return None
    album = row.get("album") or row.get("al") or {}
    ms = row.get("duration") or row.get("dt")
    seconds = ms / 1000 if type(ms) in (int, float) and 0 < ms <= 86400000 else 0.
    minutes, remaining = divmod(int(seconds), 60)
    return Song(source, title, artist, discovery_only=True, page=f"{_HOST}/song?id={track_id}",
                track_id=track_id, album=_text(album.get("name")) if isinstance(album, dict) else "",
                seconds=seconds, duration=f"{minutes:02d}:{remaining:02d}" if seconds else "")


def _catalog_artist(rows, title, artist, cancel):
    # 翻唱标题里的「原唱」只是一条线索。它必须对应本次返回的歌手，不直接认定为原版。
    if not artist:
        hints = set()
        for row in rows:
            match = re.match(r"(.+?)\s*[(（](?:原唱|翻自)[:： ]*([^()（）]+)[)）]", _text(row.get("name")))
            if match and key(match[1]) == key(title):
                hints.add(key(match[2]))
        if len(hints) != 1:
            return None
        hint = hints.pop()
    else:
        hint = key(artist)
    for row in rows:
        for item in _artists(row):
            if key(_text(item.get("name"))) == hint and _valid_id(item.get("id")):
                return item["id"]
    if artist:
        result = _query("search/get/web", cancel, s=artist, type=100, limit=5, offset=0)
        for item in _rows(result.get("result"), "artists"):
            if key(_text(item.get("name"))) == hint and _valid_id(item.get("id")):
                return item["id"]
    return None


def _album_hits(rows, matches, title, artist, cancel):
    """单曲检索可能只有翻唱。按发行时间补查至多两页，核对歌手 ID。"""
    if artist and any(key(song.title) == key(title) for song in matches.values()):
        return []
    aid = _catalog_artist(rows, title, artist, cancel)
    if not aid:
        return []

    def belonging(entries):
        return [row for row in entries if any(a.get("id") == aid for a in _artists(row))
                and title_score(_text(row.get("name")), title)]

    hits = belonging(rows)
    for offset in (0, _PAGE):
        if any(key(_text(row.get("name"))) == key(title) for row in hits):
            break
        data = _query("v1/artist/songs", cancel, id=aid, limit=_PAGE, offset=offset, order="time")
        hits.extend(belonging(_rows(data, "songs")))
        if data.get("more") is not True:
            break
    return hits


class Netease:
    name = "网易云音乐"

    def search(self, title, cancel, artist="") -> list[Song]:
        for text in (title, artist):
            if (text != _text(text) or len(text) > 80 or
                    re.search(r'[/\\:@<>|]|(?:www\.|sk-)\S+|\d{11,}', text, re.I)):
                raise ValueError("请只填写歌名和歌手。")
        if not title:
            raise ValueError("请填写歌名。")
        result = _query("search/get/web", cancel, s=title, type=1, limit=30, offset=0)
        rows = _rows(result.get("result"), "songs")
        matches = {}

        def add(row):
            score = title_score(_text(row.get("name")), title)
            if not score:
                return
            if artist and not any(key(_text(a.get("name"))) == key(artist) for a in _artists(row)):
                return
            song = _song(self, row)
            if song and (song.track_id not in matches or score > title_score(matches[song.track_id].title, title)):
                matches[song.track_id] = song

        for row in rows:
            add(row)
        preferred = set()
        try:
            for row in _album_hits(rows, matches, title, artist, cancel):
                if _valid_id(row.get("id")):
                    preferred.add(row["id"])
                    add(row)
        except ValueError:
            if not matches:
                raise
        if cancel.is_set():
            raise InterruptedError
        ranked = sorted(matches.values(), key=lambda s: s.track_id not in preferred)
        return ordered_candidates(ranked, title)[:12]

    def by_id(self, track_id: int, cancel) -> Song:
        if not _valid_id(track_id):
            raise ValueError("请检查网易云曲目编号。")
        data = _query("song/detail/", cancel, ids=f"[{track_id}]")
        for row in _rows(data, "songs"):
            if row.get("id") == track_id and (song := _song(self, row)):
                return song
        raise ValueError("没找到这个编号对应的网易云曲目。")

    def lyric(self, song, cancel) -> str:
        if not isinstance(song.source, Netease) or not _valid_id(song.track_id):
            raise ValueError("请先选择一首网易云歌曲。")
        data = _query("song/lyric", cancel, id=song.track_id, lv=-1, tv=-1, kv=-1)
        lrc = data.get("lrc")
        text = lrc.get("lyric") if isinstance(lrc, dict) else None
        if not isinstance(text, str) or data.get("nolyric") or data.get("uncollected"):
            raise ValueError("网易云还没有这版的歌词。")
        if (re.search(r"[\x00\ud800-\udfff]", text) or len(text.encode("utf-8")) > 512 * 1024
                or "纯音乐，请欣赏" in text or "纯音乐，请您欣赏" in text
                or not re.search(r"\[\d{1,3}:[0-5]\d(?:[.:]\d{1,3})?\][^\r\n]*\w", text)):
            raise ValueError("网易云没有返回可用的带时间歌词。")
        return text

    def prepare(self, song, folder, cancel):
        raise ValueError("网易云只提供曲目信息和歌词，请另选可用于翻唱的音频。")
