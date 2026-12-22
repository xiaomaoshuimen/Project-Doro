"""Openverse 找作品页，Wikimedia Commons 单独核对原站授权与音频。"""
import hashlib
import html
from http.client import HTTPException
from io import BytesIO
import json
import re
from threading import Lock
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import quote, unquote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

import av

from services.song_audio import _deny_external
from services.song_catalog import ordered_candidates, title_score
from services.song_sources import Song


_COMMONS = "https://commons.wikimedia.org"
_FILES = "https://upload.wikimedia.org/wikipedia/commons/"
_AUDIO_URL = re.compile(re.escape(_FILES) + r"([0-9a-f])/\1[0-9a-f]/([^/?#\\]+)")
_OPENVERSE = "https://api.openverse.org/v1/audio/"
_FORMATS = {"ogg": "ogg", "oga": "ogg", "mp3": "mp3", "wav": "wav", "flac": "flac"}
_VOCALS = re.compile(
    r"\b(?:sung|singing|(?:fe)?male[ _-]?vocals?|vocals?|a\s*cap+ella|choir|choral)\b|清唱|演唱|人声", re.I)
_EXCLUDE = re.compile(
    r"\b(?:instrumental|karaoke|pronunciation|spoken|no vocals?|without vocals?)\b|纯音乐|无人声|伴奏版", re.I)
_AGENT = "Doro/1.3 (https://github.com/xiaomaoshuimen/Project-Doro)"


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class _Pace:
    """所有搜索线程共用每站的限速和 Retry-After，不阻塞主线程。"""
    def __init__(self):
        self.lock = Lock()
        self.next = 0

    def wait(self, cancel):
        with self.lock:
            now = monotonic()
            delay = max(0, self.next - now)
            if delay > 3:
                raise ValueError("这个音源正在限流，请稍后再试。")
            self.next = now + delay + 1.1
        if cancel.wait(delay):
            raise InterruptedError

    def defer(self, value):
        seconds = int(value) if re.fullmatch(r"[0-9]{1,6}", value) else 60
        with self.lock:
            self.next = max(self.next, monotonic() + min(seconds, 86400))


_OV_PACE = _Pace()
_WIKI_PACE = _Pace()


def _fetch(url, cancel, *, download=False, size=0):
    if cancel.is_set():
        raise InterruptedError
    pace = _OV_PACE if url.startswith(_OPENVERSE) else _WIKI_PACE
    if not download:
        pace.wait(cancel)
    request = Request(url, headers={"User-Agent": _AGENT, "Accept-Encoding": "identity",
                                    "Accept": "audio/*, application/ogg" if download else "application/json"})
    limit = size if download else 1024 * 1024
    deadline = monotonic() + (75 if download else 12)
    buf = bytearray()
    try:
        with build_opener(_NoRedirect()).open(request, timeout=12 if download else 7) as response:
            if response.status != 200 or response.headers.get("Content-Encoding", "identity") != "identity":
                raise ValueError("没有收到完整的音源响应。")
            if download and not _audio_mime(response.headers.get_content_type()):
                raise ValueError("原站没有提供音频文件。")
            while True:
                if cancel.is_set():
                    raise InterruptedError
                if monotonic() > deadline:
                    raise TimeoutError
                block = response.read1(min(65536, limit - len(buf) + 1))
                if not block:
                    break
                buf.extend(block)
                if len(buf) > limit:
                    raise ValueError("音源返回的数据量过大。")
    except InterruptedError:
        raise
    except HTTPError as exc:
        exc.close()
        if exc.code == 429:
            pace.defer(exc.headers.get("Retry-After", ""))
            raise ValueError("这个音源查询太频繁，请稍后再试。") from exc
        raise ValueError(f"音源暂时无法访问（HTTP {exc.code}）。") from exc
    except (OSError, HTTPException) as exc:
        raise ValueError("暂时连不上音源，请稍后再试。") from exc
    if cancel.is_set():
        raise InterruptedError
    if download:
        return buf
    try:
        doc = json.loads(buf)
        if not isinstance(doc, dict) or "error" in doc:
            raise ValueError
        return doc
    except (ValueError, RecursionError) as exc:
        raise ValueError("音源暂时没有返回可用的曲目信息。") from exc


def _text(raw):
    if not isinstance(raw, str):
        return ""
    clean = " ".join(html.unescape(re.sub("<[^>]*>", " ", raw)).split())
    return clean if clean.isprintable() else ""


def _license(code, url):
    """同时匹配授权名和 CC 官方地址。不能只依赖 BY 前缀。"""
    if code == "cc0":
        path = "publicdomain/zero/1.0/"
    elif re.fullmatch(r"by/(?:1\.0|2\.0|2\.5|3\.0|4\.0)", code):
        path = "licenses/" + code + "/"
    else:
        return ""
    if re.fullmatch(r"https?://creativecommons\.org/" + re.escape(path) + r"(?:deed\.[a-zA-Z_-]+)?", url):
        return "https://creativecommons.org/" + path
    return ""


def _duration(seconds):
    if type(seconds) not in (float, int) or not 0.7 <= seconds <= 600:
        return ""
    return "%d:%02d" % divmod(round(seconds), 60)


class Openverse:
    """仅提供可信原站的曲目信息。流媒体或试听地址不能作为翻唱原曲。"""
    name = "Openverse"
    _PAGES = {
        "jamendo": re.compile(r"https://www\.jamendo\.com/track/[1-9][0-9]{0,11}(?:/[\w-]+)?/?", re.ASCII),
        "freesound": re.compile(r"https://freesound\.org/people/[\w-][\w.-]*/sounds/[1-9][0-9]{0,11}/?", re.ASCII),
    }

    def search(self, title, cancel):
        params = dict(title=title, license="by,cc0", category="music", mature="false", page_size=20)
        rows = _fetch(_OPENVERSE + "?" + urlencode(params), cancel).get("results")
        if not isinstance(rows, list):
            raise ValueError("Openverse 暂时没有返回可用的结果。")
        found = {}
        for row in rows[:20]:
            if cancel.is_set():
                raise InterruptedError
            if not isinstance(row, dict) or row.get("mature") or row.get("category") != "music":
                continue
            origin = self._PAGES.get(_text(row.get("source")))
            page = _text(row.get("foreign_landing_url"))
            name, artist = _text(row.get("title")), _text(row.get("creator"))
            if (not origin or not origin.fullmatch(page) or not name or not artist
                    or not title_score(name, title) or len(artist) > 200):
                continue
            tags = row.get("tags")
            if not isinstance(tags, list):
                continue
            info = name + " " + " ".join(_text(t.get("name")) for t in tags if isinstance(t, dict))
            if not _VOCALS.search(info) or _EXCLUDE.search(info):
                continue
            code = row.get("license")
            if code not in ("by", "cc0"):
                continue
            if code == "by":
                code += "/" + _text(row.get("license_version"))
            license_url = _license(code, _text(row.get("license_url")))
            ms = row.get("duration")
            duration = _duration(ms / 1000) if type(ms) is int and 700 <= ms <= 600000 else ""
            if license_url and duration:
                found[page] = Song(self, name, artist, page=page, license=license_url,
                                   duration=duration, discovery_only=True)
        return ordered_candidates(found.values(), title)

    def prepare(self, song, folder, cancel):
        raise ValueError("Openverse 上的这条结果仅供查阅，不能直接翻唱。")


def _audio_mime(mime):
    return mime in ("application/ogg", "audio/ogg", "audio/mpeg", "audio/mp3",
                    "audio/flac", "audio/x-flac", "audio/wav", "audio/x-wav")


def _wiki(cancel, **kwargs):
    params = dict(action="query", format="json", formatversion=2, prop="imageinfo",
                  iiprop="url|size|mime|sha1|extmetadata", iiextmetadatalanguage="en",
                  iiextmetadatafilter="LicenseShortName|LicenseUrl|Artist|Attribution|Restrictions|"
                                      "Categories|ImageDescription", **kwargs)
    result = _fetch(_COMMONS + "/w/api.php?" + urlencode(params), cancel)
    query = result.get("query", {})
    pages = query.get("pages", []) if isinstance(query, dict) else None
    if not isinstance(pages, list):
        raise ValueError("Wikimedia 暂时没有返回文件信息。")
    return pages


def _commons_url(url):
    """媒体只取原始单个文件，剔除 imageinfo 的流量统计参数。"""
    match = _AUDIO_URL.fullmatch(url.partition("?")[0])
    if not match:
        return "", ""
    filename = unquote(match[2])
    if (not filename.isprintable() or "�" in filename or re.search(r'[\\/#%?|:<>"]', filename)
            or filename.rpartition(".")[2].lower() not in _FORMATS):
        return "", ""
    return filename, match[0][:match.start(2)] + quote(filename)


class WikimediaCommons:
    """独立查询 Commons。只有文件页和音频一致且授权、人声可核实时才可下载。"""
    name = "Wikimedia Commons"

    def _track(self, page, requested):
        if not isinstance(page, dict) or page.get("ns") != 6:
            return None
        versions = page.get("imageinfo")
        if not isinstance(versions, list) or not versions or not isinstance(versions[0], dict):
            return None
        info = versions[0]
        meta = info.get("extmetadata")
        if not isinstance(meta, dict):
            return None

        def field(key):
            data = meta.get(key)
            return _text(data.get("value")) if isinstance(data, dict) else ""

        filename, url = _commons_url(_text(info.get("url")))
        if not url or _text(page.get("title")).replace(" ", "_") != "File:" + filename:
            return None
        name = filename.rpartition(".")[0].replace("_", " ")
        if not title_score(name, requested):
            return None
        artist = field("Attribution") or field("Artist")
        code = field("LicenseShortName").lower().replace("cc by ", "by/")
        license_url = _license(code, field("LicenseUrl"))
        if not license_url or not artist or len(artist) > 250 or field("Restrictions"):
            return None
        evidence = field("ImageDescription") + " " + field("Categories")
        if not _VOCALS.search(evidence) or _EXCLUDE.search(name + " " + evidence):
            return None
        seconds = _duration(info.get("duration"))
        size = info.get("size")
        if (not seconds or not _audio_mime(info.get("mime")) or type(size) is not int
                or not 0 < size <= 32 * 1024 * 1024 or not re.fullmatch("[a-f0-9]{40}", _text(info.get("sha1")))):
            return None
        site = _COMMONS + "/wiki/File:" + quote(filename)
        return Song(self, name, artist, page=site, license=license_url, url=url, size=size, duration=seconds)

    def search(self, title, cancel):
        if '"' in title:
            return []
        pages = _wiki(cancel, generator="search", gsrnamespace=6, gsrlimit=12,
                      gsrsearch=f'intitle:"{title}" filetype:audio')
        songs = [song for page in pages[:12] if (song := self._track(page, title))]
        return ordered_candidates(songs, title)

    def prepare(self, song, folder, cancel):
        filename, url = _commons_url(song.url)
        if not filename or url != song.url or song.discovery_only:
            raise ValueError("无法确认 Wikimedia 文件。")
        pages = _wiki(cancel, titles="File:" + filename)
        current = self._track(pages[0], song.title) if len(pages) == 1 else None
        if not current or current.title != song.title or (
                current.page, current.url, current.artist, current.license, current.size) != (
                song.page, song.url, song.artist, song.license, song.size):
            raise ValueError("原站的文件、作者或许可已经变化，请重新搜歌。")
        audio = _fetch(url, cancel, download=True, size=current.size)
        digest = hashlib.sha1(audio, usedforsecurity=False).hexdigest()
        if len(audio) != current.size or digest != pages[0]["imageinfo"][0]["sha1"]:
            raise ValueError("音频和 Wikimedia 的文件校验信息不一致。")
        fmt = _FORMATS[filename.rpartition(".")[2].lower()]
        try:
            with av.open(BytesIO(audio), format=fmt, io_open=_deny_external,
                         container_options={"protocol_whitelist": "none", "max_streams": "4"}) as source:
                if len(source.streams.audio) != 1 or source.streams.video or not source.duration:
                    raise ValueError
                frame = next(source.decode(audio=0), None)
                if not 0.7 <= source.duration / av.time_base <= 600 or not frame or frame.is_corrupt:
                    raise ValueError
        except (ValueError, OSError, av.FFmpegError) as exc:
            raise ValueError("这份 Wikimedia 原曲无法正常解码。") from exc
        if cancel.is_set():
            raise InterruptedError
        path = folder / f"Commons-{digest[:10]}.{fmt}"
        with path.open("xb") as stream:
            stream.write(audio)
        return path
