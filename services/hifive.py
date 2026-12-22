"""HIFIVE 音加加免审核测试。仅查询曲目，不调用试听、购买或授权传输接口。"""
from base64 import b64encode
from collections import OrderedDict
from hashlib import md5, sha256
import html
import hmac
from http.client import HTTPException
import json
import re
from threading import Lock
from time import monotonic, time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from services.song_catalog import ordered_candidates
from services.song_sources import Song


_GATEWAY = "https://gateway-open.haifanwu.com/"
_INTRO = "https://open.haifanwu.com/api/base/V4.1.2/startIntro"
_TEST_ID_DIGEST = "e48335ec9fa00846ff1eb579f02f1472b15b6cd64e80bae5524e7dbb6b81de0d"
_trial = None
_CLIENT = uuid4().hex  # 进程内的匿名测试用户，不发送机器名或账户信息。
_LIMIT = 1024 * 1024
_INVALID = "HIFIVE 测试曲库暂时没返回有效资料。"
_LIMITED = "HIFIVE 免费测试查询已限流，请稍后再试。"
_LOCK = Lock()
_CACHE = OrderedDict()
_next = 0.
_day, _count = 0, 0


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _request(title, app_id, server_code):
    # 官方 Python SDK 4.1.2 对未转义参数签名，传输时才编码表单。
    # https://open.haifanwu.com/api/base/V4.1.2/service/search/searchMusic
    params = sorted(dict(Keyword=title, Page="1", PageSize="30",
                         SearchFiled="musicName", SearchSmart="0").items())
    nonce = uuid4().hex
    stamp = str(int(time() * 1000))
    method = "HF3-HMAC-SHA1"
    headers = {"X-HF-Action": "SearchMusic", "X-HF-Version": "V4.1.2",
               "X-HF-AppId": app_id, "X-HF-Nonce": nonce, "X-HF-ClientId": _CLIENT}
    base = " ".join(["POST", *headers.values(), method, stamp])
    form = "&".join(k + "=" + v for k, v in params)
    payload = b64encode(form.encode() + b"&" + b64encode(base.encode()))
    signature = md5(hmac.digest(server_code.encode(), payload, "sha1")).hexdigest().upper()
    headers.update({"X-HF-Timestamp": stamp, "Authorization": f"{method} Signature={signature}",
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json", "Accept-Encoding": "identity"})
    return Request(_GATEWAY, data=urlencode(params).encode("ascii"), headers=headers)


def _download(request, cancel):
    global _next
    try:
        with build_opener(_NoRedirect()).open(request, timeout=5) as response:
            if response.status != 200 or response.headers.get("Content-Encoding", "identity") != "identity":
                raise ValueError(_INVALID)
            deadline = monotonic() + 6
            data = bytearray()
            while True:
                if cancel.is_set():
                    raise InterruptedError
                if monotonic() > deadline:
                    raise TimeoutError
                chunk = response.read1(65536)
                if not chunk:
                    return data
                data.extend(chunk)
                if len(data) > _LIMIT:
                    raise ValueError(_INVALID)
    except InterruptedError:
        raise
    except HTTPError as exc:
        exc.close()
        if exc.code == 429:
            _next = monotonic() + 60
            raise ValueError(_LIMITED) from None
        raise ValueError(f"HIFIVE 测试曲库暂时无法访问（HTTP {exc.code}）。") from None
    except (HTTPException, OSError):
        raise ValueError("暂时无法连接 HIFIVE 测试曲库。") from None


def _text(value):
    return value.strip() if isinstance(value, str) and len(value) <= 160 and value.isprintable() else ""


def hifive_trial(cancel):
    """只接受官方文档当前明示开放的免审核联调应用，不读个人/付费凭据。"""
    global _trial
    if cancel.is_set():
        raise InterruptedError
    if _trial and monotonic() < _trial[0]:
        return _trial[1]
    raw = _download(Request(_INTRO, headers={"Accept-Encoding": "identity"}), cancel)
    page = " ".join(html.unescape(re.sub("<[^>]*>", " ", raw.decode("utf-8", "replace"))).split())
    block = re.search(r"免审核测试联调(.{1,600}?)注册HIFIVE", page)
    if block:
        app = re.search(r"AppId\s*[:：]\s*([a-z0-9]+)", block[1], re.I)
        code = re.search(r"ServerCode\s*[:：]\s*([a-z0-9]+)", block[1], re.I)
        if app and code and sha256(app[1].encode()).hexdigest() == _TEST_ID_DIGEST:
            provider = HiFive(app[1], code[1])
            _trial = monotonic() + 1800, provider
            return provider
    raise ValueError("HIFIVE 暂时无法确认官方免费测试配置，这次未查询。")


def _records(raw):
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        raise ValueError(_INVALID) from None
    if not isinstance(payload, dict):
        raise ValueError(_INVALID)
    code = payload.get("code")
    if type(code) is not int or not 100 <= code <= 999999:
        raise ValueError(_INVALID)
    if code not in (200, 10200):
        raise ValueError(f"HIFIVE 测试曲库未完成查询（代码 {code}）。")
    data = payload.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("record"), list):
        raise ValueError(_INVALID)
    rows = []
    for row in data["record"][:30]:
        if not isinstance(row, dict) or not (name := _text(row.get("musicName"))):
            continue
        artists = row.get("artist")
        names = []
        if isinstance(artists, list):
            names = [_text(item.get("name")) for item in artists[:12] if isinstance(item, dict)]
        duration = row.get("duration")
        seconds = duration if type(duration) is int and 0 < duration < 86400 else 0
        rows.append((name, " & ".join(filter(None, names))[:160], _text(row.get("albumName")), seconds))
    return rows


class HiFive:
    name = "HIFIVE 音加加"

    def __init__(self, app_id, server_code):
        if not (isinstance(app_id, str) and re.fullmatch("[a-zA-Z0-9]{32}", app_id)
                and isinstance(server_code, str) and re.fullmatch("[a-zA-Z0-9]{18}", server_code)):
            raise ValueError("HIFIVE 试用配置无效。")
        self._app_id = app_id
        self._server_code = server_code

    def _query(self, title, cancel):
        """同一进程共用限额和短缓存，不持久化搜索词或试用凭据。"""
        global _next, _day, _count
        while not _LOCK.acquire(timeout=.05):
            if cancel.is_set():
                raise InterruptedError
        try:
            if cancel.is_set():
                raise InterruptedError
            now = monotonic()
            while _CACHE and next(iter(_CACHE.values()))[0] <= now:
                _CACHE.popitem(last=False)
            if title in _CACHE:
                return _CACHE[title][1]
            day = int(time() + 8 * 3600) // 86400
            if _day != day:
                _day, _count = day, 0
            delay = _next - now
            if delay > 1 or _count >= 100:
                raise ValueError(_LIMITED)
            if cancel.wait(max(0., delay)):
                raise InterruptedError
            _next = monotonic() + .3
            _count += 1
            raw = _download(_request(title, self._app_id, self._server_code), cancel)
            if cancel.is_set():
                raise InterruptedError
            rows = _records(raw)
            _CACHE[title] = monotonic() + 300, rows
            if len(_CACHE) > 32:
                _CACHE.popitem(last=False)
            return rows
        finally:
            _LOCK.release()

    def search(self, title, cancel):
        if (not title or title != _text(title) or len(title) > 80
                or re.search(r'[/\\:@<>|]|(?:www\.|sk-)\S+|\d{11,}', title, re.I)):
            raise ValueError("请只输入歌名。")
        songs = []
        for name, artist, album, seconds in self._query(title, cancel):
            if cancel.is_set():
                raise InterruptedError
            page = "https://open.haifanwu.com/musicHall/search?" + urlencode({"keyword": name})
            songs.append(Song(self, name, artist, album=album, seconds=seconds,
                              duration=f"{seconds // 60:02}:{seconds % 60:02}" if seconds else "",
                              page=page, discovery_only=True))
        return ordered_candidates(songs, title)

    def prepare(self, song, folder, cancel):
        raise ValueError("HIFIVE 测试曲库只查询资料，不能用作翻唱原曲。")
