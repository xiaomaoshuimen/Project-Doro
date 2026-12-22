"""用 Windows MCI 异步播放本地翻唱成品。只操作当前播放器打开的设备。"""
import ctypes as ct
from pathlib import Path


class Player:
    def __init__(self):
        self._alias = f"doro{id(self):x}"
        self._send = None
        self._opened = False

    def _command(self, command: str) -> str | None:
        """成功时返回命令结果（可能为空串），系统不支持或执行失败时返回 None。"""
        try:
            if self._send is None:
                send = ct.WinDLL("winmm").mciSendStringW
                send.argtypes = (ct.c_wchar_p, ct.c_wchar_p, ct.c_uint, ct.c_void_p)
                send.restype = ct.c_uint
                self._send = send
            result = ct.create_unicode_buffer(64)
            if self._send(command, result, len(result), None) == 0:
                return result.value
        except (AttributeError, OSError, ValueError, ct.ArgumentError):
            pass
        return None

    def play(self, path: Path) -> bool:
        self.stop()
        if (not path.is_absolute() or str(path).startswith(("\\\\", "//"))
                or path.suffix.lower() != ".mp3" or any(c in str(path) for c in '"\r\n\0')):
            return False
        try:
            if not path.is_file():
                return False
        except OSError:
            return False
        if self._command(f'open "{path}" type mpegvideo alias {self._alias}') is None:
            return False
        self._opened = True
        if self._command(f"play {self._alias}") is None:
            self.stop()
            return False
        return True

    def pause(self) -> bool:
        return self._opened and self._command(f"pause {self._alias}") is not None

    def resume(self) -> bool:
        # 保留同一个设备和当前进度，不重新打开文件。
        return self._opened and self._command(f"resume {self._alias}") is not None

    def _seconds(self, field: str) -> float | None:
        """只读当前 MP3 设备的毫秒值。读不到进度时不猜测，也不停止播放。"""
        if not self._opened:
            return None
        raw = (self._command(f"status {self._alias} {field}") or "").strip()
        if not raw.isascii() or not raw.isdecimal():
            return None
        return int(raw) / 1000

    def played_seconds(self) -> float | None:
        return self._seconds("position")

    def total_seconds(self) -> float | None:
        return self._seconds("length")

    def stop(self) -> None:
        if self._opened:
            self._command(f"stop {self._alias}")
            self._command(f"close {self._alias}")
            self._opened = False

    def playing(self) -> bool:
        if self._opened:
            mode = (self._command(f"status {self._alias} mode") or "").strip().lower()
            if mode == "playing":
                return True
            if mode == "paused":
                return False
            self.stop()
        return False
