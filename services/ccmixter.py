"""ccMixter 公开曲目。只查歌名，不接收第三方脚本或任意下载网址。"""
import html
import json
import ntpath
import re
import time
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from services.song_audio import check_download
from services.song_catalog import ordered_candidates, title_score
from services.song_sources import Song

_SITE = "https://ccmixter.org"
_MAX_AUDIO = 32 * 1024 * 1024
_VOCALS = {"vocals", "vocal", "male_vocals", "female_vocals", "singing", "acappella", "acapella"}
_LICENSE = re.compile(r"https?://creativecommons\.org/licenses/by/(?:1\.0|2\.0|2\.5|3\.0|4\.0)/")
_PAGE = re.compile(r"https://ccmixter\.org/files/[\w-]+/[0-9]{1,10}", re.ASCII)
_AUDIO = re.compile(r"https://ccmixter\.org/content/[\w-]+/[\w.'(),+!~-]+\.mp3", re.ASCII | re.I)


class _Direct(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _read(url, cancel, *, output=None, page="", size=0):
    # 仅对网络瞬断、超时和网关故障重试一次，不重试拒绝访问或无效音频。
    for attempt in range(2):
        try:
            if attempt and output:
                output.seek(0)
                output.truncate()
            return _receive(url, cancel, output, page, size)
        except InterruptedError:
            raise
        except HTTPError as exc:
            exc.close()
            if attempt or exc.code not in (502, 503, 504):
                raise ValueError(f"ccMixter 暂时无法提供这首歌（HTTP {exc.code}）。可以改选本地文件。") from exc
        except (OSError, HTTPException) as exc:
            if attempt:
                raise ValueError("连接 ccMixter 或保存歌曲失败，可以重试或选择本地文件。") from exc
        if cancel.wait(.5):
            raise InterruptedError


def _receive(url, cancel, output, page, size):
    """同站请求，不带账号和聊天凭据，不跟随跳转，不允许无限下载。"""
    if cancel.is_set():
        raise InterruptedError
    headers = {"User-Agent": "Doro/1.3 (desktop music search)", "Accept-Encoding": "identity"}
    if page:
        headers["Referer"] = page
    data = bytearray()
    limit = size if output else 1024 * 1024
    deadline = time.monotonic() + (90 if output else 28)
    try:
        request = Request(url, headers=headers)
        with build_opener(_Direct()).open(request, timeout=20) as response:
            if response.status != 200 or response.headers.get("Content-Encoding", "identity") != "identity":
                raise ValueError("ccMixter 暂时没有返回可用的内容。")
            if output and response.headers.get_content_type() not in (
                    "audio/mpeg", "audio/mp3", "application/octet-stream"):
                raise ValueError("ccMixter 没有提供可用的 MP3。")
            total = 0
            while True:
                if cancel.is_set():
                    raise InterruptedError
                if time.monotonic() > deadline:
                    raise TimeoutError
                block = response.read1(min(65536, limit - total + 1))
                if not block:
                    break
                total += len(block)
                if total > limit:
                    raise ValueError("ccMixter 返回的内容超出了预期大小。")
                if output:
                    output.write(block)
                else:
                    data.extend(block)
            if output and total != size:
                raise ValueError("下载没有完成，稍后再试试吧。")
    except PermissionError as exc:
        raise ValueError("无法保存临时歌曲，请检查本机目录权限。") from exc
    return data.decode("utf-8-sig", errors="replace")


def _query(cancel, **params):
    raw = _read(_SITE + "/api/query?" + urlencode({"f": "json", **params}), cancel)
    try:
        items = json.loads(raw)
        if not isinstance(items, list):
            raise ValueError
    except (ValueError, RecursionError) as exc:
        raise ValueError("ccMixter 搜索暂时不可用，请稍后再试。") from exc
    return [item for item in items if isinstance(item, dict)]


def _text(value):
    if not isinstance(value, str):
        return ""
    text = " ".join(html.unescape(value).split())
    return text if text.isprintable() and len(text) <= 140 and "�" not in text else ""


def _key(value):
    return _text(value).casefold().rstrip("!！。 ")


def _id(row):
    value = str(row.get("upload_id", ""))
    return value if re.fullmatch("[1-9][0-9]{0,9}", value) else ""


class CCMixter:
    name = "ccMixter"
    retry_variant = True

    def search(self, title, cancel):
        # 标题查询只返回摘要，先排除只在介绍中提到歌名的记录，再批量取文件与逐曲许可。
        by_id = re.fullmatch(r"ccmixter\s+#?([1-9][0-9]{0,9})", title, re.I)
        key = _key(title)
        if by_id:
            ids = [by_id[1]]
        elif key:
            rows = _query(cancel, t="search_uploads", search_type="match", search=title, limit=100)
            # 只用原有的一批详情请求。摘要中的近似候选不能挤掉同名录音。
            scores = {}
            for row in rows[:100]:
                uid = _id(row)
                score = title_score(_text(row.get("upload_name")), title)
                if uid and score:
                    scores[uid] = max(score, scores.get(uid, 0))
            if sum(score == 1 for score in scores.values()) > 20:
                raise ValueError("同名版本太多，请输入 ccMixter 和作品编号来点歌。")
            ids = sorted(scores, key=scores.get, reverse=True)[:20]
        else:
            return []
        if not ids:
            return []
        rows = _query(cancel, ids=",".join(ids), **({"limit": len(ids)} if len(ids) > 1 else {}))
        songs = {}
        for row in rows:
            uid = _id(row)
            if uid in ids and (by_id or title_score(_text(row.get("upload_name")), title)):
                song = self._track(row)
                if song:
                    songs[uid] = song
        if not songs:
            raise ValueError("找到了候选作品，但未确认可改编的 CC BY 人声 MP3。请另选本地文件。")
        return list(songs.values()) if by_id else ordered_candidates(songs.values(), title)

    def _track(self, row):
        title = _text(row.get("upload_name"))
        artist = _text(row.get("user_real_name")) or _text(row.get("user_name"))
        page = _text(row.get("file_page_url")).replace("http://", "https://", 1)
        license_url = _text(row.get("license_url"))
        tags = set(str(row.get("upload_tags", "")).lower().split(","))
        if (not title or not artist or not _LICENSE.fullmatch(license_url)
                or not _PAGE.fullmatch(page) or not page.endswith("/" + _id(row))
                or not tags.intersection(_VOCALS) or "instrumental" in tags):
            return None
        extra = row.get("upload_extra")
        if isinstance(extra, dict) and (guest := _text(extra.get("featuring"))):
            artist += " feat. " + guest
        files = row.get("files")
        if not isinstance(files, list):
            return None
        for file in files:
            if not isinstance(file, dict):
                continue
            url = _text(file.get("download_url")).replace("http://", "https://", 1)
            size = file.get("file_rawsize")
            info = file.get("file_format_info")
            if (not _AUDIO.fullmatch(url) or url.split("/")[4].lower() != page.split("/")[4].lower()
                    or type(size) is not int or not 0 < size <= _MAX_AUDIO or not isinstance(info, dict)):
                continue
            duration = _text(info.get("ps"))
            if not re.fullmatch(r"[0-9]{1,2}:[0-5][0-9]", duration):
                continue
            minutes, seconds = map(int, duration.split(":"))
            if 0 < minutes * 60 + seconds <= 600:
                return Song(self, title, artist, page=page, license=license_url.replace("http:", "https:"),
                            url=url, size=size, duration=duration)
        return None

    def prepare(self, song, folder, cancel):
        if (not _PAGE.fullmatch(song.page) or not _AUDIO.fullmatch(song.url)
                or song.url.split("/")[4].lower() != song.page.split("/")[4].lower()
                or not _LICENSE.fullmatch(song.license) or not 0 < song.size <= _MAX_AUDIO):
            raise ValueError("无法确认歌曲地址和许可。")
        # 访问实际作品页，确认当前授权和所列 MP3 都与 API 一致，才跟随该页的音频链接。
        page = html.unescape(_read(song.page, cancel)).replace("http://", "https://")
        licenses = re.findall(r'rel=["\']license["\']\s+href=["\']([^"\']+)["\']', page)
        if song.license not in licenses or not any(q + song.url + q in page for q in "'\""):
            raise ValueError("作品页与搜索信息不一致，已停止下载。")
        name = re.sub(r'[<>:"/\\|?*]', "_", song.title)[:55].strip(" .")
        path = folder / f"{name or 'ccMixter'}.mp3"
        if ntpath.isreserved(path.name):
            path = folder / "ccMixter.mp3"
        with path.open("xb") as out:
            _read(song.url, cancel, output=out, page=song.page, size=song.size)
        check_download(path)
        return path
