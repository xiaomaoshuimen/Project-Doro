"""统一见闻来源、可执行操作和内容格式。平台能力与账号授权分开，当前没有公开写入权限。"""
import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass

from services import douyin, public_feed, video_sources


@dataclass(frozen=True)
class Platform:
    name: str
    kind: str
    actions: frozenset[str]
    accepts: Callable[[str], bool]


# browse 为匿名订阅，import 为用户手动提供。attach 只允许用户确认的本地片源。
PLATFORMS = {
    "bili": Platform("B 站", "video", frozenset({"browse", "open", "attach", "draft"}),
                     lambda url: public_feed.valid_url("bili", url)),
    "article": Platform("公开文章", "article", frozenset({"browse", "open", "draft"}),
                        lambda url: public_feed.valid_url("article", url)),
    "clip": Platform("公开短片", "video", frozenset({"catalog", "open", "replay", "draft"}),
                     video_sources.valid),
    "local": Platform("一起看的视频", "video", frozenset({"local", "draft"}),
                      lambda url: bool(re.fullmatch(r"local:[0-9a-f]{32}", url))),
    "douyin": Platform("抖音", "video", frozenset({"import", "open", "attach", "draft"}),
                       douyin.valid),
}
NAMES = {source: spec.name for source, spec in PLATFORMS.items()}
FIELDS = ("title", "summary", "category", "author", "url", "source")


def supports(source, action):
    """未知来源和能力默认拒绝。草稿与发布始终是两种不同操作。"""
    if source == "all":
        return action == "browse"
    spec = PLATFORMS.get(source) if isinstance(source, str) else None
    return bool(spec and action in spec.actions)


def valid_url(source, url):
    spec = PLATFORMS.get(source) if isinstance(source, str) else None
    return bool(spec and isinstance(url, str) and spec.accepts(url))


def content_id(url):
    # 沿用旧版本的标识，升级后原有见闻仍可定位。
    return hashlib.sha256(url.rstrip("/").encode()).hexdigest()[:16]


def understanding(row):
    """以已保存的片段为依据。只关联文件、打开网页或收到链接都不算看过。"""
    watch = row.get("watch")
    if watch and watch["parts"]:
        return "已看完" if watch["complete"] else "看了一段"
    if row["source"] == "douyin" and douyin.link_only(row):
        return "仅链接"
    return "简介" if row.get("summary") else "仅标题"


def label(row):
    source = row["source"]
    level = understanding(row)
    if source == "local":
        return "本地视频"
    if source == "clip":
        return NAMES[source]
    if level == "简介":
        level = {"bili": "视频简介", "article": "摘要", "douyin": "你分享的简介"}.get(source, level)
    return f"{NAMES[source]} · {level}"


def title(row):
    if row["source"] == "douyin" and not douyin.has_title(row):
        return ""
    return row["title"]


def description(row):
    """模型只接收可读文字。链接、短码和本地生成的占位标题不作为内容。"""
    limit = 240 if supports(row["source"], "import") else 180
    return {"标题": title(row), "摘要": row["summary"][:limit]}


def fetch_items(source, *, include_clips=False):
    """共用订阅的网络限时与降级逻辑。手动分享和本地文件永不混入自动候选。"""
    if not supports(source, "browse"):
        return [], ["这个来源不能自动浏览。"]
    rows, notices = public_feed.fetch_items(source)
    rows = [r for r in rows if isinstance(r, dict) and r.get("source") != "all" and supports(r.get("source"), "browse")
            and (source == "all" or r["source"] == source)]
    if include_clips and source == "all":
        rows.extend(video_sources.catalog())
    return rows, notices
