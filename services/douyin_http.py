"""匿名读取作品页及其公开媒体。每次跳转分别校验，不使用浏览器登录态。"""
from contextlib import closing
from functools import partial
from http.client import HTTPException, HTTPSConnection
from ipaddress import ip_address
from pathlib import Path
import re
import socket
from threading import Event
from time import monotonic
from urllib.parse import urljoin, urlsplit

from services import douyin

_PAGE_LIMIT = 6 * 1024**2
_VIDEO_LIMIT = 512 * 1024**2
_SITES = {"www.douyin.com", "douyin.com", "iesdouyin.com", "www.iesdouyin.com", "m.douyin.com"}
_MEDIA = ("douyinvod.com", "douyin.com", "iesdouyin.com", "douyinpic.com", "amemv.com", "bytecdn.cn")
_VIDEO = re.compile(r"/(?:share/)?video/([0-9]{1,24})/?", re.ASCII)
_INVALID = "抖音没有提供可用的公开链接。"
_MOBILE = "Mozilla/5.0 (compatible; Doro/1.5; +https://github.com/xiaomaoshuimen/Project-Doro) Mobile"


class _Rejected(ValueError):
    """只将固定提示带回聊天，不显示下载地址、签名或系统异常。"""


def _check(cancel, deadline):
    if cancel.is_set():
        raise InterruptedError
    if monotonic() >= deadline:
        raise _Rejected("读取抖音视频超时了，稍后再试试吧。")


def _connect(cancel, deadline, address, timeout, source_address):
    # 直接连接校验过的数字地址。TLS 仍由 HTTPSConnection 校验原站域名。
    host, port = address
    for _, _, _, _, addr in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        _check(cancel, deadline)
        ip = ip_address(addr[0])
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            continue
        try:
            return socket.create_connection((str(ip), port), min(timeout, deadline - monotonic()), source_address)
        except OSError:
            continue
    raise _Rejected("暂时连不上抖音的公开服务。")


def _address(url, kind):
    if not isinstance(url, str) or len(url) > 8192 or not re.fullmatch(r"[\x21-\x7e]+", url) or "\\" in url:
        raise _Rejected(_INVALID)
    parsed = urlsplit(url)
    host = parsed.netloc.lower()
    if (parsed.scheme != "https" or not re.fullmatch(r"[a-z0-9.-]{1,253}", host) or
            any(not part or len(part) > 63 for part in host.split("."))):
        raise _Rejected(_INVALID)
    path = parsed.path
    if kind == "media":
        watermark = host == "aweme.snssdk.com" and path == "/aweme/v1/playwm/"
        if not watermark and not any(host == suffix or host.endswith("." + suffix) for suffix in _MEDIA):
            raise _Rejected(_INVALID)
        if not path or path.startswith("//"):
            raise _Rejected(_INVALID)
        return host, path + ("?" + parsed.query if parsed.query else ""), ""
    # 访问分享页时丢弃链接跟踪参数。只允许作品页和短链之间的跳转。
    if host in _SITES and (video := _VIDEO.fullmatch(path)):
        return host, path, video[1]
    if kind == "short" and host == "v.douyin.com" and re.fullmatch(r"/[a-zA-Z0-9_-]{1,64}/?", path):
        return host, path, ""
    raise _Rejected(_INVALID)


def _read(response, output, cancel, deadline):
    headers = response.headers
    mime = headers.get("Content-Type", "").partition(";")[0].strip().lower()
    if (response.status != 200 or headers.get("Content-Encoding", "identity").lower() != "identity"
            or "Content-Range" in headers):
        raise _Rejected("抖音暂时没有提供可用的完整内容。")
    if output is not None and mime not in ("video/mp4", "application/mp4", "application/octet-stream",
                                           "binary/octet-stream"):
        raise _Rejected("这条作品没有可下载的 MP4。")
    if output is None and mime not in ("text/html", "application/xhtml+xml", "application/json"):
        raise _Rejected(_INVALID)
    limit = _PAGE_LIMIT if output is None else _VIDEO_LIMIT
    length = headers.get("Content-Length")
    if length is not None and (not re.fullmatch(r"[0-9]{1,12}", length) or "Transfer-Encoding" in headers):
        raise _Rejected(_INVALID)
    expected = int(length) if length is not None else None
    if output is not None and expected is None and not response.chunked:
        raise _Rejected("无法确认视频长度，请直接拖入文件。")
    if expected is not None and expected > limit:
        raise _Rejected("作品页面或视频文件太大啦。")
    body = bytearray()
    received = 0
    while True:
        _check(cancel, deadline)
        chunk = response.read1(min(65536, limit + 1 - received))
        if not chunk:
            break
        received += len(chunk)
        if received > limit:
            raise _Rejected("作品页面或视频文件太大啦。")
        if output is None:
            body.extend(chunk)
        else:
            if len(body) < 8:
                body.extend(chunk[:8 - len(body)])
                if len(body) == 8 and body[4:] != b"ftyp":
                    raise _Rejected("没有收到可用的 MP4 视频。")
            output.write(chunk)
    _check(cancel, deadline)
    if (not received or (output is not None and received < 12)
            or (expected is not None and expected != received)):
        raise _Rejected("视频或页面没有传完整，稍后再试试吧。")
    return bytes(body)


def _fetch(url, kind, cancel, output=None):
    deadline = monotonic() + (150 if output is not None else 20)
    original = ""
    try:
        for _ in range(5):
            _check(cancel, deadline)
            host, path, video = _address(url, kind)
            if kind == "short" and video:
                return f"https://www.douyin.com/video/{video}"
            if original and original != video:
                raise _Rejected("这条链接跳转到了其他作品。")
            original = video
            with closing(HTTPSConnection(host, timeout=7)) as connection:
                connection._create_connection = partial(_connect, cancel, deadline)
                mobile = kind == "page" and host in {"iesdouyin.com", "www.iesdouyin.com"}
                connection.request("GET", path, headers={
                    "User-Agent": _MOBILE if mobile else "Doro/1.5 (desktop music import)",
                    "Accept-Encoding": "identity",
                    "Connection": "close",
                })
                with connection.getresponse() as response:
                    _check(cancel, deadline)
                    if response.status in (301, 302, 303, 307, 308):
                        location = response.headers.get("Location", "")
                        if not location or not location.isprintable() or "\\" in location:
                            raise _Rejected(_INVALID)
                        url = urljoin(url, location)
                        continue
                    if kind == "short":
                        raise _Rejected("没能展开这条分享，试试复制作品页链接吧。")
                    return _read(response, output, cancel, deadline)
        raise _Rejected("这条链接的跳转次数太多了。")
    except (_Rejected, InterruptedError):
        raise
    except (OSError, HTTPException, ValueError, OverflowError):
        _check(cancel, deadline)
        raise ValueError("访问抖音或保存临时文件失败了，请稍后重试。") from None


def expand(url: str, cancel: Event) -> str:
    """仅展开规范短链，找到作品编号后立即停止，不提前取页面。"""
    if not douyin.valid(url) or not url.startswith("https://v.douyin.com/"):
        raise ValueError(_INVALID)
    return _fetch(url, "short", cancel)


def page(url: str, cancel: Event) -> bytes:
    return _fetch(url, "page", cancel)


def download(url: str, target: Path, cancel: Event) -> None:
    """媒体来源由调用方核对，再由本层限制域名、格式及大小。目标必须是新的临时文件。"""
    try:
        file = target.open("xb")
    except OSError:
        raise ValueError("无法创建临时文件，请检查磁盘空间和权限。") from None
    try:
        with file:
            _fetch(url, "media", cancel, file)
    except BaseException as error:
        target.unlink(missing_ok=True)
        if isinstance(error, OSError) and not isinstance(error, InterruptedError):
            raise ValueError("无法保存临时视频，请检查磁盘空间和权限。") from None
        raise
