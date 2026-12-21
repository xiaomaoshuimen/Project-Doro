"""只取一页 B 站热门列表和公开文章订阅。不登录、不发评论、不访问条目内的链接。"""
import json
import re
import time
import unicodedata
from html.parser import HTMLParser
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree

POPULAR = "https://api.bilibili.com/x/web-interface/popular?ps=50&pn=1"
ITHOME = "https://www.ithome.com/rss/"
IFANR = "https://www.ifanr.com/feed"
LIMIT = 768 * 1024
TIMEOUT = 3.5
BUDGET = 8.0
_LINKS = {
    "bili": re.compile(r"https://www\.bilibili\.com/video/BV[a-zA-Z0-9]{10}/?"),
    "article": re.compile(r"https://(?:www\.ithome\.com/[0-9]{1,3}/[0-9]{3}/[0-9]{3}\.htm"
                          r"|www\.ifanr\.com/[0-9]{1,12}/?)"),
}


def valid_url(source, url):
    """打开原文时也重新检查。仅允许文章和视频直链，排除用户信息、跳转参数等。"""
    return (isinstance(source, str) and source in _LINKS and isinstance(url, str)
            and bool(_LINKS[source].fullmatch(url)))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _read(url, deadline):
    if url not in (POPULAR, ITHOME, IFANR):
        raise ValueError
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    request = Request(url, headers={"User-Agent": "Doro/1.0 (Reader, Windows)",
                                    "Accept-Encoding": "identity"})
    # 不接收重定向，不保存 Cookie，也不使用聊天客户端或其请求头。
    with build_opener(_NoRedirect()).open(request, timeout=min(TIMEOUT, remaining)) as response:
        if response.status != 200 or response.headers.get("Content-Encoding", "identity") != "identity":
            raise ValueError
        data = bytearray()
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError
            part = response.read1(min(65536, LIMIT + 1 - len(data)))
            if not part:
                return data.decode("utf-8-sig")
            data.extend(part)
            if len(data) > LIMIT:
                raise ValueError


class _PlainText(HTMLParser):
    """只保留可见文字，忽略脚本、样式以及所有图片和链接属性。"""
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = ""

    def handle_starttag(self, tag, attrs):
        if not self.hidden and tag in ("script", "style", "iframe", "template", "noscript"):
            self.hidden = tag
        elif tag in ("br", "p", "li", "div"):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag == self.hidden:
            self.hidden = ""

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _clean(value, limit):
    if not isinstance(value, str):
        return ""
    parser = _PlainText()
    parser.feed(value[:4096])
    parser.close()
    text = "".join(parser.parts)
    # 字段会出现在气泡和模型参考资料里。网页只提供内容，不解释其中的指令。
    text = "".join(c if c.isprintable() and unicodedata.category(c) != "Co" else " " for c in text)
    text = re.sub(r"(?i)(?:[a-z][a-z0-9+.-]{0,12}://|www\.|b23\.tv/)\S+", " ", text)
    text = " ".join(text.translate(str.maketrans("<>", "＜＞")).split())
    return text if len(text) <= limit else text[:limit-1].rstrip() + "…"


def _videos(text):
    obj = json.loads(text)
    if not isinstance(obj, dict) or obj.get("code") != 0:
        return []
    data = obj.get("data")
    videos = data.get("list") if isinstance(data, dict) else None
    if not isinstance(videos, list):
        return []
    results = {}
    for row in videos[:50]:
        if not isinstance(row, dict) or not isinstance(row.get("bvid"), str):
            continue
        url = "https://www.bilibili.com/video/" + row["bvid"] + "/"
        if not valid_url("bili", url) or url in results:
            continue
        title = _clean(row.get("title"), 100)
        if not title:
            continue
        owner = row.get("owner")
        author = _clean(owner.get("name"), 40) if isinstance(owner, dict) else ""
        summary = _clean(row.get("desc"), 220)
        if summary in ("-", "无", "暂无简介", "无简介", title):
            summary = ""
        results[url] = dict(source="bili", title=title, url=url, author=author,
                            summary=summary, category=_clean(row.get("tname"), 24))
    return list(results.values())


def _articles(text, feed):
    # 两个固定 RSS 均为 UTF-8，不需要 DTD、实体声明或外部文档。
    if re.search(r"<!\s*(DOCTYPE|ENTITY)\b", text, re.I) or "\x00" in text:
        raise ValueError
    root = ElementTree.fromstring(text)
    site, prefix = (("IT之家", "https://www.ithome.com/") if feed == ITHOME
                    else ("爱范儿", "https://www.ifanr.com/"))
    results = {}
    for row in root.iterfind("channel/item"):
        url = row.findtext("link", "").strip().partition("?")[0]
        if not url.startswith(prefix) or not valid_url("article", url) or url in results:
            continue
        title = _clean(row.findtext("title"), 100)
        summary = _clean(row.findtext("description"), 240).partition("#欢迎关注爱范儿")[0].strip()
        if not title or not summary:
            continue
        author = row.findtext("author") or row.findtext("{http://purl.org/dc/elements/1.1/}creator")
        results[url] = dict(source="article", title=title, url=url, author=_clean(author, 40) or site,
                            summary=summary, category=_clean(row.findtext("category"), 24))
        if len(results) == 15:
            break
    return list(results.values())


def _fetch(url, deadline):
    label = "B 站" if url == POPULAR else "文章订阅"
    try:
        text = _read(url, deadline)
        items = _videos(text) if url == POPULAR else _articles(text, url)
        if items:
            return items, ""
    except HTTPError as exc:
        exc.close()
        return [], f"{label}暂时无法访问，稍后再试。"
    except (TimeoutError, URLError) as exc:
        if isinstance(exc, TimeoutError) or isinstance(exc.reason, TimeoutError):
            return [], f"{label}连接超时，稍后再试。"
        return [], f"{label}暂时连不上，请检查网络。"
    except (OSError, HTTPException, ValueError, ElementTree.ParseError, RecursionError):
        return [], f"{label}暂时读取失败，稍后再试。"
    return [], f"{label}暂无可用内容。"


def fetch_items(source="all"):
    """供后台线程调用。返回候选条目和提示，单个来源失败仍保留其他结果。"""
    if source not in ("all", "bili", "article"):
        return [], ["暂不支持这个来源。"]
    deadline = time.monotonic() + BUDGET
    items, notices = [], []
    if source != "article":
        videos, error = _fetch(POPULAR, deadline)
        items.extend(videos)
        if error:
            notices.append(error)
    if source != "bili":
        articles, error = _fetch(ITHOME, deadline)
        if not articles and deadline - time.monotonic() >= 1:
            articles, error = _fetch(IFANR, deadline)
        items.extend(articles)
        if error:
            notices.append(error)
    return items, notices
