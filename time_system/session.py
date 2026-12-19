"""一次启动的时间记录。统计文件只含时间和秒数，生日另存于 identity.py。"""
import json
import math
import threading
import time
from datetime import date, datetime, timedelta

from time_system.network_clock import BEIJING, beijing_now, clock
from services import diagnostics
from services.storage import save_json

CHAT_GAP = 5 * 60
RETRY_INTERVAL = 5 * 60
CHECKPOINT = 60


def _sync_result(ok, previous, current):
    """按同一个单调时钟比较两次校时，排除网络请求自身的耗时。"""
    if not ok:
        return "sync_failed"
    if previous is not None and current is not None and current is not previous:
        old_time, old_tick = previous
        new_time, new_tick = current
        if abs(new_time - (old_time + new_tick - old_tick)) <= 1:
            return "sync_accurate"
    return "sync_ok"


def parse_time(value):
    """旧版对话没有时间戳。缺失或损坏时不猜测。"""
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is not None:
            return stamp.astimezone(BEIJING)
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def read_record(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("无法识别时间记录")
    meeting = data.get("first_meeting")
    if meeting is not None:
        if not isinstance(meeting, str):
            raise ValueError("初遇日期有误")
        date.fromisoformat(meeting)
    if set(data) == {"version", "first_meeting"}:
        return data
    for key in ("total_runtime", "total_chat_time"):
        n = data.get(key)
        if type(n) not in (int, float) or not 0 <= n <= 1e11 or not math.isfinite(n):
            raise ValueError("时长有误")
    for key in ("last_start_time", "last_checkpoint"):
        if not parse_time(data.get(key)):
            raise ValueError("时间有误")
    if data.get("last_exit_time") is not None and not parse_time(data["last_exit_time"]):
        raise ValueError("退出时间有误")
    return data


class TimeSession:
    def __init__(self, path, *, online=True, sync_settings=None, on_tick=None, on_sync_result=None):
        from services.config import DEFAULTS
        settings = sync_settings or DEFAULTS["time"]
        self.path = path
        self.on_tick = on_tick
        self.on_sync_result = on_sync_result
        self._manual_sync = False
        self.background = online
        self.online = online and settings["online_sync"]
        self.sync_interval = settings["sync_interval_hours"] * 3600
        self.started = time.monotonic()
        self.reset_streak()
        self.warning = ""
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.closed = False
        try:
            self.saved = read_record(path)
        except (OSError, ValueError, RecursionError) as error:
            diagnostics.record("clock_save", error)
            self.warning = "无法读取时间记录，已保留原文件。本次只统计当前运行时间。"
            self.saved = {}
        self.runtime_before = self.saved.get("total_runtime", 0)
        self.chat_seconds = self.saved.get("total_chat_time", 0)
        self.previous_exit = parse_time(self.saved.get("last_exit_time"))
        self.interrupted = "last_checkpoint" in self.saved and self.previous_exit is None
        first = self.saved.get("first_meeting")
        self.first_meeting = date.fromisoformat(first) if first is not None else None

    def elapsed(self):
        return max(0, time.monotonic() - self.started)

    def request_sync(self):
        """桌宠只登记一次请求。已有校时进行时，直接等待它的结果。"""
        if self.on_sync_result is None:
            return False
        with self.lock:
            if not self.closed and not self._manual_sync:
                if not self.online:
                    self._notify_sync("sync_disabled")
                else:
                    self._manual_sync = True
                    self.wake.set()
        return True

    def _notify_sync(self, result):
        try:
            self.on_sync_result(result)
        except Exception as error:
            # 即使界面已经关闭，也不能让通知异常中断后续的时间统计。
            diagnostics.record("interface", error)

    def offline_duration(self):
        if self.previous_exit is None:
            return None
        start = beijing_now() - timedelta(seconds=self.elapsed())
        gap = (start - self.previous_exit).total_seconds()
        return gap if gap >= 0 else None

    def reset_streak(self):
        """切换或清空对话时，不把上一段接到新对话里。累计时长保留。"""
        self.last_reply = None
        self.streak_start = None
        self.streak_turns = 0

    def streak(self):
        """只算到最近一次成功回复，等待下一条消息的时间暂不计入。"""
        if self.last_reply is None:
            return None
        active = 0 <= time.monotonic() - self.last_reply <= CHAT_GAP
        return self.streak_turns, max(0, self.last_reply - self.streak_start), active

    def record_chat(self, sent, received, replied_at):
        # 只累计成功的对话。两轮相隔太久，跳过中间的空闲时间。
        with self.lock:
            if self.last_reply is not None and 0 <= sent - self.last_reply <= CHAT_GAP:
                sent = self.last_reply
            else:
                self.streak_start = sent
                self.streak_turns = 0
            self.streak_turns += 1
            self.chat_seconds += max(0, received - sent)
            self.last_reply = received
            if self.first_meeting is None:
                self.first_meeting = replied_at.date()
        self.checkpoint()

    def checkpoint(self, exiting=False):
        with self.lock:
            if self.closed:
                return
            self.closed = exiting
            if exiting:
                self._manual_sync = False
            if self.warning:
                return
            now = beijing_now()
            elapsed = self.elapsed()
            record = {
                "version": 1,
                "first_meeting": self.first_meeting.isoformat() if self.first_meeting else None,
                "last_start_time": (now - timedelta(seconds=elapsed)).isoformat(),
                "last_checkpoint": now.isoformat(),
                "last_exit_time": now.isoformat() if exiting else None,
                "total_runtime": round(self.runtime_before + elapsed, 3),
                "total_chat_time": round(self.chat_seconds, 3),
            }
            try:
                if read_record(self.path) != self.saved:
                    raise ValueError("时间记录已被其他进程修改")
                save_json(self.path, record)
                self.saved = record
            except (OSError, ValueError, RecursionError) as error:
                diagnostics.record("clock_save", error)
                self.warning = "时间记录写入失败或已在别处修改，已保留原文件。"

    def __enter__(self):
        if self.on_tick:
            self.on_tick(beijing_now(), offline=True)
        self.checkpoint()
        if self.background:
            threading.Thread(target=self.run, name="doro-clock", daemon=True).start()
        return self

    def __exit__(self, *_):
        self.checkpoint(exiting=True)
        self.wake.set()
        if self.on_tick:
            self.on_tick(beijing_now())

    def run(self):
        next_sync = 0
        while not self.closed:
            if self.online and (time.monotonic() >= next_sync or self.wake.is_set()):
                if self.closed:
                    return
                previous = clock.anchor
                try:
                    ok = clock.sync()
                except Exception as error:
                    diagnostics.record("clock", error)
                    ok = False
                else:
                    if not ok:
                        diagnostics.record("clock")
                with self.lock:
                    if self.closed:
                        return
                    # 一次网络结果同时满足在出发前和等待期间收到的所有手动请求。
                    self.wake.clear()
                    if self._manual_sync:
                        self._manual_sync = False
                        self._notify_sync(_sync_result(ok, previous, clock.anchor))
                next_sync = time.monotonic() + (self.sync_interval if ok else RETRY_INTERVAL)
                self.checkpoint()
            tick, wall = time.monotonic(), time.time()
            self.wake.wait(CHECKPOINT)
            if self.closed:
                return
            # 长时间挂起或电脑时间突然改变时，提前校时。
            passed = time.monotonic() - tick
            suspended = passed > CHECKPOINT + 30 or abs(time.time() - wall - passed) > 30
            if suspended:
                next_sync = 0
            self.checkpoint()
            if self.on_tick and not self.closed:
                self.on_tick(beijing_now(), offline=suspended)
