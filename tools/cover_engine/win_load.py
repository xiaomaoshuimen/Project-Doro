"""只在翻唱进程内同步采样。无需额外依赖，不读取窗口、程序名或按键内容。"""

import ctypes as ct
import math
import os
import sys
import time


def _adapter(memory, pid):
    """按本进程的专用显存选择适配器。不存在或并列时等待下一帧。"""
    prefix = f"pid_{pid}_"
    cards = [(v, n[len(prefix):]) for n, v in memory.items()
             if n.startswith(prefix + "luid_") and math.isfinite(v) and v > 0]
    cards.sort(reverse=True)
    if not cards or (len(cards) > 1 and cards[0][0] == cards[1][0]):
        return None
    return cards[0][1]


def _other_gpu(engines, pid, adapter):
    """同一引擎的其他进程可相加，不同引擎可能并行，取其中最忙的。"""
    own_seen = False
    totals = {}
    for name, value in engines.items():
        owner, sep, engine = name.partition(f"_{adapter}_eng_")
        if not sep or not owner.startswith("pid_") or not owner[4:].isdigit():
            continue
        if owner == f"pid_{pid}":
            own_seen = True
            continue
        if not math.isfinite(value) or value < 0:
            return None
        totals[engine] = totals.get(engine, 0.) + value
    if not own_seen:
        return None
    return min(100., max(totals.values(), default=0.))


def _idle_seconds(now, last):
    # GetLastInputInfo 使用 32 位毫秒计数，每 49.7 天回绕一次。
    elapsed = (now - last) & 0xffffffff
    return elapsed / 1000 if elapsed < 0x80000000 else None


def _running_delta(previous, current):
    """同一进程、同一适配器上最忙引擎的运行秒数。计数器变更时重新建立基线。"""
    if not previous or previous.keys() != current.keys():
        return None
    ticks = [current[k] - v for k, v in previous.items()]
    if any(not math.isfinite(t) or t < 0 for t in ticks):
        return None
    return max(ticks) / 10_000_000


_DWORD, _HANDLE = ct.c_uint32, ct.c_void_p


class _Value(ct.Structure):
    _fields_ = [("status", _DWORD), ("number", ct.c_double)]


class _Item(ct.Structure):
    _fields_ = [("name", ct.c_wchar_p), ("value", _Value)]


class _Input(ct.Structure):
    _fields_ = [("size", _DWORD), ("last", _DWORD)]


def _check(status):
    if status:
        raise OSError(f"Windows PDH 0x{status:08x}")


class WindowsLoad:
    """同卡其他进程 GPU 百分比、全机 CPU 百分比、输入空闲秒数。"""

    def __init__(self):
        if sys.platform != "win32":
            raise OSError("需要 Windows 性能计数器")
        self.pid = os.getpid()
        self.query = _HANDLE()
        self._timer_query = _HANDLE()
        self._previous = {}
        pdh = ct.WinDLL("pdh.dll", winmode=0x800)
        self._input = ct.WinDLL("user32.dll", winmode=0x800).GetLastInputInfo
        self._input.argtypes = [ct.POINTER(_Input)]
        self._ticks = ct.WinDLL("kernel32.dll", winmode=0x800).GetTickCount
        self._ticks.argtypes, self._ticks.restype = [], _DWORD

        def bind(name, *args):
            func = getattr(pdh, name)
            func.argtypes, func.restype = args, _DWORD
            return func

        handle_ptr = ct.POINTER(_HANDLE)
        num_ptr = ct.POINTER(_DWORD)
        open_query = bind("PdhOpenQueryW", ct.c_wchar_p, ct.c_size_t, handle_ptr)
        add = bind("PdhAddEnglishCounterW", _HANDLE, ct.c_wchar_p, ct.c_size_t, handle_ptr)
        self._get = bind("PdhGetFormattedCounterArrayW", _HANDLE, _DWORD, num_ptr, num_ptr, _HANDLE)
        self._collect = bind("PdhCollectQueryData", _HANDLE)
        self._close = bind("PdhCloseQuery", _HANDLE)
        _check(open_query(None, 0, ct.byref(self.query)))
        try:
            def counter(path):
                h = _HANDLE()
                _check(add(self.query, path, 0, ct.byref(h)))
                return h

            self.memory = counter(r"\GPU Process Memory(*)\Dedicated Usage")
            self.engines = counter(r"\GPU Engine(*)\Utilization Percentage")
            self.cpu = counter(r"\Processor(*)\% Processor Time")
            # CPU 和 GPU 利用率需要两帧，先建立基线。
            self.adapter = self._take()
        except BaseException:
            self.close()
            raise
        # 独立查询，频繁检查本进程时不重置整机负载的采样窗口。
        try:
            _check(open_query(None, 0, ct.byref(self._timer_query)))
            self._timer = _HANDLE()
            _check(add(self._timer_query, r"\GPU Engine(*)\Running Time", 0, ct.byref(self._timer)))
        except OSError:
            if self._timer_query.value:
                self._close(self._timer_query)
                self._timer_query = _HANDLE()

    def running_seconds(self):
        """两个同步点之间的本进程 GPU 工作量，不固定显卡型号或计算引擎编号。"""
        previous, self._previous = self._previous, {}
        if not self._timer_query.value or not self.adapter:
            return None
        _check(self._collect(self._timer_query))
        prefix = f"pid_{self.pid}_{self.adapter}_eng_"
        rows = self._read(self._timer, uncapped=True)
        self._previous = {k: v for k, v in rows.items() if k.startswith(prefix)}
        return _running_delta(previous, self._previous)

    def _read(self, counter, *, uncapped=False):
        size, count = _DWORD(), _DWORD()
        fmt = 0x200 | (0x8000 if uncapped else 0)  # PDH_FMT_DOUBLE，累计运行时间不截断到 100
        args = counter, fmt, ct.byref(size), ct.byref(count)
        status = self._get(*args, None)
        if status != 0x800007d2:  # PDH_MORE_DATA
            _check(status)
        buf = ct.create_string_buffer(size.value + 4096)
        size.value = ct.sizeof(buf)
        _check(self._get(*args, buf))
        rows = ct.cast(buf, ct.POINTER(_Item))
        return {row.name.lower(): row.value.number for row in rows[:count.value]
                if row.name and row.value.status in (0, 1)}

    def _take(self):
        _check(self._collect(self.query))
        self.at = time.monotonic()
        return _adapter(self._read(self.memory), self.pid)

    def sample(self) -> tuple[float, float, float] | None:
        if not self.query.value or time.monotonic() - self.at < .1:
            return None
        previous, self.adapter = self.adapter, None
        self.adapter = self._take()
        if not self.adapter or self.adapter != previous:
            return None
        gpu = _other_gpu(self._read(self.engines), self.pid, self.adapter)
        cpu = self._read(self.cpu).get("_total")
        if gpu is None or cpu is None or not 0 <= cpu <= 100:
            return None
        event = _Input(ct.sizeof(_Input), 0)
        if not self._input(ct.byref(event)):
            return None
        idle = _idle_seconds(self._ticks(), event.last)
        return None if idle is None else (gpu, cpu, idle)

    def close(self):
        if getattr(self, "_timer_query", None):
            self._close(self._timer_query)
            self._timer_query = _HANDLE()
        if self.query.value:
            self._close(self.query)
            self.query = _HANDLE()
