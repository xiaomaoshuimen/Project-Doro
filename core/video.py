"""按实际经过的播放时间看视频。媒体只在本机读取，笔记通过校验后进入见闻。"""
import math
import time
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from uuid import uuid4
from decimal import Decimal

from core import explore, video_vision as vision
from services import platforms, video_sources, video_speech
from time_system.network_clock import beijing_now

_LIVE = {}  # 每份数据只允许一个活跃观看任务。暂停、播放速度、原文件路径都不落盘。
MAX_DURATION = 1800


def stamp(seconds):
    seconds = int(seconds)
    return f"{seconds // 60:02}:{seconds % 60:02}"


class Playback:
    def __init__(self):
        self.stop = Event()
        self.manual = Event()
        self.chatting = Event()
        self.position = self.duration = 0
        self.stage = "准备视频"
        self.speed = 1
        self.row = None

    def status(self):
        if self.stop.is_set():
            return "正在停下"
        if self.manual.is_set():
            return "已暂停"
        if self.chatting.is_set():
            return "先陪你聊"
        return self.stage

    def wait(self, end, cancelled):
        """休眠唤醒、推理、暂停和聊天的时间都不推进播放进度。"""
        last = time.monotonic()
        while self.position < end or self.manual.is_set() or self.chatting.is_set():
            if self.stop.wait(.15) or cancelled():
                raise InterruptedError
            now = time.monotonic()
            if not self.manual.is_set() and not self.chatting.is_set():
                self.position = min(end, self.position + min(.3, now - last) * self.speed)
            last = now


def current(root):
    with explore.LOCK:
        playing = _LIVE.get(root)
        return playing.row["id"] if playing and playing.row else None


def context(root, row):
    """不传简介、原文件名和未来情节，即使标题已经泄露结局也不传。"""
    with explore.LOCK:
        playing = _LIVE.get(root) if current(root) == row["id"] else None
        watch = row["watch"]
        notes = watch["parts"]
        status = "已看完" if watch["complete"] else "只看了前面一段"
        if playing and not watch["complete"]:
            status = playing.status() + " " + stamp(playing.position)
        data = {"来源": explore.SOURCES[row["source"]], "观看状态": status, "片长": stamp(watch["duration"]),
                "已看片段": [{"看到": stamp(n["end"]), "内容": n["summary"], "有语音转写": n["speech"]}
                          for n in notes], "感受": row["opinion"], "未发布的草稿": row["comment"]}
        if platforms.supports(row["source"], "attach"):
            data["片源"] = "朋友确认关联的本地片段，进度仅代表所提供的文件"
        if watch["complete"] and platforms.title(row):
            data["标题"] = platforms.title(row)
        if notes and not watch["complete"]:
            data["还好奇"] = notes[-1]["question"]
        return data


def valid_watch(watch):
    if not isinstance(watch, dict):
        return False
    if "at" in watch:
        try:
            if not datetime.fromisoformat(watch["at"]).tzinfo:
                return False
        except (TypeError, ValueError):
            return False
    if "automatic" in watch and type(watch["automatic"]) is not bool:
        return False
    parts, duration = watch.get("parts"), watch.get("duration")
    if (not isinstance(parts, list) or len(parts) > 2 or type(watch.get("complete")) is not bool
            or type(duration) not in (float, int) or not 0 < duration <= MAX_DURATION):
        return False
    end = 0
    for part in parts:
        if (not isinstance(part, dict) or type(part.get("end")) not in (float, int)
                or not end < part["end"] <= duration or type(part.get("speech")) is not bool
                or type(part.get("frames")) is not int or not 1 <= part["frames"] <= 32
                or not all(isinstance(part.get(k), str) and len(part[k]) <= n
                           and not explore.UNSAFE.search(part[k]) for k, n in (("summary", 180), ("question", 90)))
                or not part["summary"].strip()):
            return False
        end = part["end"]
    return watch["complete"] == (end == duration)


def choose_clip(root):
    """手动邀请时从开放片库选片，优先还没看过的主题。"""
    now = beijing_now()
    state = explore.load(root)
    films = video_sources.catalog()
    mood = explore.emotions.load_mood(root, now) or {}
    choices = explore.shortlist(films, state["items"], {}, mood, now)
    return (choices or explore.shortlist(films, [], {}, mood, now))[0]


def _begin(root, source, duration, automatic, player):
    now = beijing_now()
    items = explore.load(root)["items"]
    if source is None:
        source = dict(url="local:" + uuid4().hex, source="local", title=f"一起看的视频 · {now:%m/%d %H:%M}",
                      summary="", author="", topic="影视", category="视频")
    key = explore._id(source["url"])
    row = next((r for r in items if r["id"] == key), None)
    if row is None:
        if automatic or platforms.supports(source["source"], "attach"):
            raise InterruptedError
        row = {k: source[k] for k in (*explore.FIELDS, "topic")}
        number = max((r["number"] for r in items if r["source"] == row["source"]
                      and r["at"][:10] == now.date().isoformat()), default=0) + 1
        row.update(id=key, at=now.isoformat(), when=now.strftime("%m/%d %H:%M"),
                   automatic=False, number=number)
    watch = dict(duration=duration, parts=[], complete=False, at=now.isoformat(), automatic=automatic)
    player.row = dict(row, watch=watch,
                      opinion="", comment="", rating=0)
    # 第一次生成可靠的笔记之前只驻留内存，失败或重看不覆盖已有记录。
    _LIVE[root] = player


def live_row(root):
    with explore.LOCK:
        player = _LIVE.get(root)
        return player.row if player else None


def _save(root, player, result, end, count, speech, cancelled):
    with explore.LOCK:
        state = explore.load(root)
        row = player.row
        if cancelled() or _LIVE.get(root) is not player:
            raise InterruptedError
        note = dict(end=end, frames=count, speech=speech, summary=result["summary"], question=result["question"])
        watch = dict(row["watch"], parts=[*row["watch"]["parts"], note], complete=end == player.duration)
        updated = dict(row, watch=watch, opinion=result["opinion"], rating=result["rating"], comment=result["comment"])
        current_row = next((r for r in state["items"] if r["id"] == row["id"]), None)
        if current_row and "edited_comment" in current_row:
            updated["edited_comment"] = current_row["edited_comment"]
        items = [r for r in state["items"] if r["id"] != row["id"]]
        explore.change(root, items=[updated] + items[:explore.LIMIT-1])
        player.row = updated


def _transcript(media, path, start, end, cancelled):
    if not video_speech.available():
        return ""
    lines = []
    while start < end:
        boundary = min(end, start + 120)
        try:
            audio = media.audio(path, start, boundary, cancelled)
        except InterruptedError:
            raise
        except ValueError:
            break  # 音轨不支持时仍能看画面
        if audio:
            line = video_speech.transcribe(audio, cancelled)
            if line:
                lines.append(line)
        start = boundary
        if cancelled():
            raise InterruptedError
    return "\n".join(lines)


def _watch(root, client, path, row, automatic, player, cancelled):
    from services import video_media as media
    original = path.stat()
    duration = media.probe(path)
    if not 0 < duration <= MAX_DURATION:
        raise vision.Unavailable("先选一部 30 分钟以内的视频吧。")
    with explore.LOCK:
        if cancelled() or root in _LIVE:
            raise InterruptedError
        settings, state, now = vision.check(root, client, automatic)
        player.duration = duration
        _begin(root, row, duration, automatic, player)
    # 余量只有一次时留给片尾，不为每段单独发请求。
    remaining = explore.MAX_DAILY - (state["count"] if state["day"] == now.date().isoformat() else 0)
    attempts, funds = explore.thoughts.remaining_exploration(root, now, settings["thinking"])
    if duration >= 30 and remaining >= 2 and attempts >= 2 and funds >= Decimal("0.04"):
        ends = [min(60, duration / 2), duration]
    else:
        ends = [duration]
    start = 0
    previous = ""
    replay = []
    for end in ends:
        player.stage = "快进中" if player.speed > 1 else "正在看"
        player.wait(end, cancelled)
        player.stage = "在想刚才的画面"
        if cancelled() or not original.st_size or _changed(path, original):
            raise InterruptedError
        vision.check(root, client, automatic)
        # 小片段多保留镜头；长片限制帧数，避免费用随时长无限上涨。
        limit = min(24, max(3, math.ceil((end-start) / (4 if duration < 120 else 12))))
        frames = media.sample(path, start, end, limit, cancelled)
        if not frames:
            raise vision.Unavailable("没读到新画面，先停在这里。")
        words = _transcript(media, path, start, end, cancelled)
        player.wait(end, cancelled)
        if _changed(path, original):
            raise InterruptedError
        result = vision.understand(root, client, replay + frames, words, previous, end,
                                   end == duration, automatic, cancelled)
        player.wait(end, cancelled)
        _save(root, player, result, end, result.get("frames", len(frames)), bool(words), cancelled)
        if end == duration:
            return "看完啦，感想在这条视频里。"
        if result["action"] == "停下" and automatic:
            return "这次看到这里就好啦。"
        previous = result["summary"] + " " + result["question"]
        start = end
        if result["action"] == "快进":
            player.speed = 2
        elif result["action"] == "回看":
            player.stage = "回看刚才的片段"
            player.position = max(0, end - 8)
            player.wait(end, cancelled)
            # 回看新发现的不同画面随下次请求发出，不重复发原图和转写。
            extra = media.sample(path, max(0, end - 8), end, 3, cancelled)
            seen = {jpeg for _, jpeg in frames}
            replay = [(t, jpeg) for t, jpeg in extra if jpeg not in seen]


def _changed(path, original):
    current = path.stat()
    return (original.st_dev, original.st_ino, original.st_size, original.st_mtime_ns) != (
        current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns)


def watch(root, client, player, *, path=None, row=None, automatic=False, disconnected=lambda: False):
    """本地文件必须从明确选择和确认的入口传入；自动观看只接受白名单公开短片。"""
    def cancelled():
        return player.stop.is_set() or disconnected()

    try:
        vision.check(root, client, automatic)
        if cancelled():
            raise InterruptedError
        if path is not None:
            if automatic or (row is not None and (
                    not platforms.supports(row.get("source"), "attach")
                    or not platforms.valid_url(row.get("source"), row.get("url")))):
                raise ValueError
            return _watch(root, client, Path(path), row, False, player, cancelled)
        if row is None:
            row = choose_clip(root)
        if not platforms.supports(row["source"], "replay") or not platforms.valid_url(row["source"], row["url"]):
            raise ValueError
        player.stage = "正在取公开短片"
        with TemporaryDirectory(dir=root, prefix=".clip-") as folder:
            path = video_sources.download(row["url"], Path(folder), cancelled)
            return _watch(root, client, path, row, automatic, player, cancelled)
    finally:
        with explore.LOCK:
            if _LIVE.get(root) is player:
                del _LIVE[root]
