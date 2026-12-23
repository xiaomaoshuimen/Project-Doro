"""用户主动点歌时读取公开作品。只解析作品数据，不运行网页脚本或读取浏览器。"""
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Event

from services import douyin, douyin_http, song_import, song_link_cache, song_requests


_ROUTER = re.compile(r"(?:window\.)?\b_ROUTER_DATA\s*=\s*")
_UNAVAILABLE = "这条视频暂时没有可用的公开音轨。"
_RESTRICTED = "这条作品限制了访问或下载，没法直接收录。"


def _work(raw, video_id):
    """只接受与分享链接编号相同的主作品，忽略页面中的相关推荐。"""
    try:
        text = raw.decode("utf-8-sig").strip()
        if text.startswith("{"):
            data = json.loads(text)
        else:
            marker = _ROUTER.search(text)
            if not marker:
                raise ValueError
            data, _ = json.JSONDecoder().raw_decode(text, marker.end())
        if "loaderData" in data:
            entries = [entry["videoInfoRes"] for entry in data["loaderData"].values()
                       if isinstance(entry, dict) and "videoInfoRes" in entry
                       and str(entry.get("itemId", video_id)) == video_id]
            if len(entries) != 1:
                raise ValueError
            data = entries[0]
        if data.get("status_code", 0) != 0:
            raise ValueError
        item = data["item_list"][0]
        if str(item["aweme_id"]) != video_id:
            raise ValueError
        return item
    except (LookupError, AttributeError, TypeError, ValueError, RecursionError):
        raise ValueError(_UNAVAILABLE) from None


def _source(item):
    video = item.get("video")
    if not isinstance(video, dict) or item.get("images") or item.get("image_infos"):
        raise ValueError("这条分享没有可提取的普通视频。")
    for flags in (item, video, item.get("status"), item.get("risk_infos"), item.get("video_control"),
                  item.get("aweme_control"), item.get("download_info"), video.get("video_control")):
        if flags is None:
            continue
        if not isinstance(flags, dict):
            raise ValueError(_UNAVAILABLE)
        for key in ("allow_download", "can_download", "is_downloadable", "allow_share", "allow_play"):
            if key in flags and flags[key] not in (True, 1, "1", "true"):
                raise ValueError(_RESTRICTED)
        for key in ("prevent_download", "disable_download", "is_private", "private_status",
                    "is_delete", "is_prohibited", "need_login", "is_pay", "is_paid",
                    "is_drm", "reflow_unplayable", "is_block", "is_restricted", "is_download_forbidden"):
            if flags.get(key) not in (None, False, 0, "0", "false", ""):
                raise ValueError(_RESTRICTED)
    duration = video.get("duration")
    if type(duration) in (float, int) and duration > 600_000:
        raise ValueError("这条视频超过 10 分钟了，请先截取想听的部分。")
    # 保留原地址和水印。没有下载字段时使用分享页实际提供的公开媒体。
    for key in ("download_addr", "play_addr"):
        address = video.get(key)
        if not isinstance(address, dict):
            continue
        links = address.get("url_list")
        if isinstance(links, list):
            for url in links[:8]:
                if isinstance(url, str) and url.startswith("https://"):
                    return url
    raise ValueError(_UNAVAILABLE)


def _title(hint, item, canonical):
    # 不使用整段描述作为标签，避免把分享口令、昵称和营销文本写入曲库。
    desc = item.get("desc")
    titles = re.findall("《([^《》\n]{1,80})》", desc[:1024]) if isinstance(desc, str) else []
    music = item.get("music")
    candidates = [hint, titles[0] if len(titles) == 1 else None,
                  music.get("title") if isinstance(music, dict) else None]
    for value in candidates:
        if isinstance(value, str) and song_requests._valid(value.strip()):
            title = value.strip()
            if ("创作的原声" not in title and title not in ("原声", "原创音乐")
                    and not re.search(r"[#＃＠?*|]|(?:douyin|iesdouyin)\.com", title, re.I)):
                return title
    short = sha256(canonical.encode("ascii")).hexdigest()[:8]
    return f"抖音片段 {short}"


def import_link(request: tuple[str, str], cancel: Event) -> song_import.Imported:
    """命中短链时完全离线。新短链展开后再次按作品编号查找，避免下载同一份视频。"""
    url, title = request
    if not douyin.valid(url):
        raise ValueError("请重新复制一条完整的抖音作品链接。")
    song_import._check(cancel)
    library = song_import._library()
    cached = song_link_cache.lookup(url, cancel)
    if cached:
        return cached
    canonical = url
    if url.startswith("https://v.douyin.com/"):
        canonical = douyin_http.expand(url, cancel)
        if not douyin.valid(canonical) or not canonical.startswith("https://www.douyin.com/video/"):
            raise ValueError(_UNAVAILABLE)
        cached = song_link_cache.lookup(canonical, cancel)
        if cached:
            saved = song_link_cache.remember((url,), cached, cancel)
            return replace(cached, link_saved=saved)
    video_id = canonical.rsplit("/", 1)[1]
    raw = douyin_http.page(f"https://www.iesdouyin.com/share/video/{video_id}/", cancel)
    song_import._check(cancel)
    item = _work(raw, video_id)
    source = _source(item)
    label = _title(title, item, canonical)
    try:
        with TemporaryDirectory(prefix=".douyin-", dir=library) as folder:
            path = Path(folder) / "source.mp4"
            douyin_http.download(source, path, cancel)
            song_import._check(cancel)
            media = song_import.import_media(path, cancel, labels=(label, ""))
    except InterruptedError:
        raise
    except OSError:
        raise ValueError("没能保存音轨，请检查本地曲库和磁盘空间。") from None
    saved = song_link_cache.remember((url, canonical), media, cancel)
    return replace(media, link_saved=saved)
