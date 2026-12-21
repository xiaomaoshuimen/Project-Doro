"""抖音手动分享。只在本地提取一条链接，不访问网页或展开短链。"""
import re


_DIRECT = re.compile(r"(?i:https://(?:www\.)?douyin\.com)/video/([0-9]{1,24})/?", re.ASCII)
_SHARE = re.compile(r"(?i:https://(?:www\.)?iesdouyin\.com)/share/video/([0-9]{1,24})/?", re.ASCII)
_SHORT = re.compile(r"(?i:https://v\.douyin\.com)/([A-Za-z0-9_-]{1,64})/?", re.ASCII)
_LINK = re.compile(r"""(?<![a-z0-9_./:@?=&#%\\+-])https://[^\s，。！？、；）】》“”"'<>\])]+""", re.I)
_EXTRA_LINK = re.compile(r"//|www\.|(?:^|\W)(?:[a-z]+\.)?(?:ies)?douyin\.com/", re.I)


def _canonical(link):
    video = _DIRECT.fullmatch(link) or _SHARE.fullmatch(link)
    if video:
        return f"https://www.douyin.com/video/{video[1]}"
    short = _SHORT.fullmatch(link)
    if short:
        return f"https://v.douyin.com/{short[1]}/"
    return None


def valid(url):
    """保存和打开前均要求规范地址，不允许附带参数、片段或额外路径。"""
    return isinstance(url, str) and _canonical(url) == url


def _placeholder(url):
    return "抖音分享 · " + url.rstrip("/").rsplit("/", 1)[-1]


def has_title(row):
    return bool(row.get("title")) and row["title"] != _placeholder(row["url"])


def link_only(row):
    return not row.get("summary") and not has_title(row)


def _field(value, name, limit):
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f"{name}最多填写 {limit} 个字。")
    if (_EXTRA_LINK.search(value) or "<" in value or ">" in value
            or not all(c.isprintable() or c in "\r\n\t" for c in value)):
        raise ValueError(f"{name}只填普通文字，链接请放在分享栏里。")
    return " ".join(value.split())


def parse(text, title="", summary=""):
    """仅保留用户另填的标题与简介，口令中的昵称、文案和跟踪参数都丢弃。"""
    if not isinstance(text, str) or not text.strip() or len(text) > 4096:
        raise ValueError("请粘贴一条抖音作品链接，分享文字最多 4096 个字。")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]", text):
        raise ValueError("分享文字里有异常字符，请单独复制作品链接。")
    match = _LINK.search(text)
    if (not match or text.count("://") != 1 or _EXTRA_LINK.search(text[:match.start()])
            or _EXTRA_LINK.search(text[match.end():])):
        raise ValueError("请只粘贴一条 https 开头的抖音作品链接。")
    path = match[0].partition("?")[0].partition("#")[0]
    url = _canonical(path)
    if not url:
        raise ValueError("请使用抖音视频直链或 v.douyin.com 分享短链。")
    return dict(source="douyin", url=url, author="", category="视频",
                title=_field(title, "标题", 100) or _placeholder(url),
                summary=_field(summary, "简介", 240))
