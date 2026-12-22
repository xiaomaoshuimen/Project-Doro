"""Jamendo 只查公开曲名，取得临时原曲前重新核对下载许可和人声标记。"""
from http.client import HTTPException
import json
import ntpath
import re
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from services.song_audio import check_download
from services.song_catalog import instrumental, ordered_candidates, title_score
from services.song_clips import duration
from services.song_sources import Song


_API = "https://api.jamendo.com/v3.0/tracks/"
_PAGE = re.compile(r"https://www\.jamendo\.com/track/([1-9][0-9]{0,9})")
_FILE = re.compile(r"https://prod-[0-9]{1,3}\.storage\.jamendo\.com/download/track/([1-9][0-9]{0,9})/mp32/?")
_LICENSE = re.compile(r"https?://creativecommons\.org/(?:licenses/by/(?:1\.0|2\.0|2\.5|3\.0|4\.0)|publicdomain/zero/1\.0)/?")
_MAX_AUDIO = 32 * 1024 * 1024
_retry_after = 0.


def _limited(seconds=""):
    global _retry_after
    delay = int(seconds) if re.fullmatch(r"[0-9]{1,6}", seconds) else 60
    _retry_after = max(_retry_after, monotonic() + min(86400, max(1, delay)))
    raise ValueError("Jamendo 查询已限流，请稍后再试。") from None


class _Direct(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _read(url, cancel, output=None):
    if cancel.is_set():
        raise InterruptedError
    audio = output is not None
    limit = _MAX_AUDIO if audio else 1024 * 1024
    deadline = monotonic() + (75 if audio else 12)
    buf = bytearray()
    request = Request(url, headers={"Accept-Encoding": "identity", "User-Agent": "Doro desktop music search"})
    try:
        with build_opener(_Direct()).open(request, timeout=12 if audio else 7) as response:
            if response.status != 200 or response.headers.get("Content-Encoding", "identity") != "identity":
                raise ValueError("Jamendo 未返回完整响应。")
            if audio and response.headers.get_content_type() not in (
                    "audio/mpeg", "audio/mp3", "application/octet-stream"):
                raise ValueError("Jamendo 未提供 MP3。")
            size = response.headers.get("Content-Length")
            if size is not None and (not re.fullmatch(r"[0-9]{1,10}", size) or not 0 < int(size) <= limit):
                raise ValueError("Jamendo 响应大小异常。")
            total = 0
            while True:
                if cancel.is_set():
                    raise InterruptedError
                if monotonic() > deadline:
                    raise TimeoutError
                block = response.read1(min(65536, limit - total + 1))
                if not block:
                    break
                total += len(block)
                if total > limit:
                    raise ValueError("Jamendo 返回数据过大。")
                if audio:
                    output.write(block)
                else:
                    buf.extend(block)
            if size is not None and int(size) != total:
                raise ValueError("Jamendo 文件不完整。")
    except InterruptedError:
        raise
    except HTTPError as exc:
        exc.close()
        if exc.code == 429:
            _limited((exc.headers or {}).get("Retry-After", ""))
        raise ValueError(f"Jamendo 请求失败（HTTP {exc.code}）。") from None
    except (OSError, HTTPException):
        raise ValueError("暂时无法连接 Jamendo 或写入临时歌曲。") from None
    if cancel.is_set():
        raise InterruptedError
    return buf


def _text(value):
    if not isinstance(value, str) or not value.isprintable() or len(value) > 160:
        return ""
    return " ".join(value.split())


class Jamendo:
    name = "Jamendo"

    def __init__(self, client_id):
        self._client_id = client_id.strip() if isinstance(client_id, str) else ""

    def _query(self, cancel, **filters):
        if cancel.is_set():
            raise InterruptedError
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", self._client_id):
            raise ValueError("未配置有效的 Jamendo Client ID。")
        if monotonic() < _retry_after:
            raise ValueError("Jamendo 查询已限流，请稍后再试。")
        params = dict(client_id=self._client_id, format="json", include="musicinfo",
                      audiodlformat="mp32", limit=50, **filters)
        raw = _read(_API + "?" + urlencode(params), cancel)
        try:
            data = json.loads(raw)
            code = str(data["headers"]["code"])
            status = data["headers"]["status"]
        except (KeyError, TypeError, ValueError, RecursionError):
            # 平台的报错正文和请求地址可能回显 Client ID。
            raise ValueError("Jamendo 查询失败，请检查应用配置或稍后再试。") from None
        if code == "6":
            _limited()
        if code == "11":
            raise ValueError("Jamendo 应用已停用，请检查开发者后台。")
        if code in ("5", "12", "13"):
            raise ValueError("Jamendo 应用标识无效或未获查询权限。")
        if code != "0" or status not in ("success", "succeed") or not isinstance(data.get("results"), list):
            raise ValueError("Jamendo 未返回有效的曲目列表。")
        return [row for row in data["results"][:50] if isinstance(row, dict)]

    def _track(self, row):
        uid = str(row.get("id", ""))
        title, artist = _text(row.get("name")), _text(row.get("artist_name"))
        if not re.fullmatch(r"[1-9][0-9]{0,9}", uid) or not title or not artist:
            return None
        raw = str(row.get("duration", ""))
        seconds = int(raw) if re.fullmatch("[0-9]{1,5}", raw) else 0
        license_url = _text(row.get("license_ccurl")).replace("http:", "https:", 1)
        info = row.get("musicinfo")
        url = row.get("audiodownload")
        link = _FILE.fullmatch(url) if isinstance(url, str) else None
        usable = (row.get("audiodownload_allowed") is True and link and link[1] == uid
                  and _LICENSE.fullmatch(license_url) and 0 < seconds <= 600
                  and isinstance(info, dict) and info.get("vocalinstrumental") == "vocal"
                  and not instrumental(title))
        # 只让作品页进入结果。下载地址在用户选中后重新获取，不使用流媒体或试听链接。
        return Song(self, title, artist, page=f"https://www.jamendo.com/track/{uid}",
                    license=license_url if usable else "", discovery_only=not usable,
                    album=_text(row.get("album_name")), seconds=seconds,
                    duration=f"{seconds // 60:02}:{seconds % 60:02}" if seconds else "")

    def search(self, title, cancel):
        if cancel.is_set():
            raise InterruptedError
        if (not _text(title) or len(title) > 80 or re.search(r"[/\\:@<>|]|(?:www\.|sk-)\S+|\d{11,}", title, re.I)):
            raise ValueError("请只填写歌名。")
        found = {}
        for row in self._query(cancel, namesearch=title):
            if cancel.is_set():
                raise InterruptedError
            song = self._track(row)
            if song and title_score(song.title, title):
                found.setdefault(song.page, song)
        return ordered_candidates(found.values(), title)

    def prepare(self, song, folder, cancel):
        page = _PAGE.fullmatch(song.page)
        if song.discovery_only or not page or not _LICENSE.fullmatch(song.license):
            raise ValueError("未确认 Jamendo 原曲下载及改编许可。")
        rows = self._query(cancel, id=page[1])
        current = self._track(rows[0]) if len(rows) == 1 else None
        if (not current or current.discovery_only or current.page != song.page
                or current.title != song.title or current.artist != song.artist
                or current.license != song.license or current.seconds != song.seconds):
            raise ValueError("Jamendo 曲目或授权有变动，请重新搜索。")
        name = re.sub(r'[<>:"/\\|?*]', "_", song.title)[:55].strip(" .")
        if not name or ntpath.isreserved(name + ".mp3"):
            name = f"Jamendo-{page[1]}"
        path = folder / (name + ".mp3")
        with path.open("xb") as output:
            _read(rows[0]["audiodownload"], cancel, output)
        check_download(path)
        seconds = duration(path)
        if not seconds or abs(seconds - current.seconds) > 2:
            raise ValueError("Jamendo 音频时长与所选曲目不一致。")
        return path
