"""只记录预先定义的事件及代码位置。日志不会接收输入、回复、异常原文或局部变量。"""
import logging
import re
import sys
import threading
from collections import deque
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path

from services.storage import ROOT

LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
LIMIT = 1_000_000
NAMES = ("doro.log", "doro.log.1", "doro.log.2")
EVENTS = {
    "start": ("INFO", "Doro 正在启动"),
    "exit": ("INFO", "Doro 已退出"),
    "ready": ("INFO", "聊天已就绪"),
    "local": ("INFO", "已进入本地模式"),
    "reconnect": ("INFO", "已重新加载客户端"),
    "recovered": ("INFO", "服务地址已恢复连接"),
    "update": ("INFO", "已应用诊断设置"),
    "settings": ("DEBUG", "已读取配置"),
    "reply": ("DEBUG", "已收到模型回复"),
    "probe": ("DEBUG", "正在检查网络连接"),
    "clock": ("WARNING", "联网校时失败，沿用可用时间"),
    "upgrade": ("WARNING", "更新源暂时不可用或未通过校验"),
    "prices": ("WARNING", "价格更新失败，保留原价格"),
    "config": ("WARNING", "部分配置异常，使用安全设置"),
    "config_save": ("ERROR", "无法保存设置"),
    "clock_save": ("ERROR", "相处时间记录读写异常"),
    "usage": ("ERROR", "用量统计读写失败"),
    "conflict": ("WARNING", "聊天文件已在别处变更，取消写入"),
    "history": ("ERROR", "读取聊天记录失败，已暂停相关操作"),
    "history_save": ("ERROR", "保存聊天记录失败"),
    "memory": ("ERROR", "长期记忆读写失败"),
    "growth": ("ERROR", "话题或兴趣读写失败，已跳过本次更新"),
    "awareness": ("WARNING", "本地感知暂不可用，已跳过本次判断"),
    "emotion": ("ERROR", "情绪记录读写失败，保留原文件"),
    "needs": ("WARNING", "本地需求更新失败，已保留上次记录"),
    "decisions": ("WARNING", "自主决策暂不可用，已保留上次记录"),
    "thoughts": ("WARNING", "本轮想法未更新，已保留原有记录"),
    "client": ("ERROR", "模型客户端初始化失败"),
    "close": ("WARNING", "关闭客户端失败"),
    "request": ("ERROR", "模型请求失败"),
    "incomplete": ("WARNING", "未收到完整回复"),
    "greeting": ("WARNING", "主动聊天失败，本轮跳过"),
    "turn": ("ERROR", "处理本轮消息时发生异常"),
    "background": ("ERROR", "后台任务异常"),
    "interface": ("ERROR", "界面操作异常"),
    "worker": ("CRITICAL", "聊天任务中断"),
    "startup": ("CRITICAL", "程序启动失败"),
}

_lock = threading.RLock()
_logger = logging.Logger("doro.local")
_logger.propagate = False
_logger.setLevel(logging.DEBUG)
_root = None
_unavailable = False
_last_memory = None
_MEMORY_REASONS = {
    "ok": "已处理",
    "disabled": "自动记忆未开启",
    "filtered": "本轮未通过记忆筛选",
    "no_match": "没有找到可确认的内容，未收到有效建议，本地也没有明确事实",
    "unverified": "模型建议未通过原话或格式核对",
    "transient": "本轮建议仅作线索或不保存",
    "incomplete": "本轮回复未完成",
    "unavailable": "无法读取长期记忆",
    "unchanged": "已有记录无需更新",
    "failed": "保存失败",
    "changed": "记忆在本轮发生变动，已跳过写入",
}


def memory_result(*, local=0, model=0, duplicates=0, candidates=0, saved=0, reason="ok"):
    """只在本次运行的内存中保留最后一轮计数和原因，不经过日志系统。"""
    global _last_memory
    counts = local, model, duplicates, candidates, saved
    with _lock:
        if _root is None:
            return
        if (type(reason) is not str or reason not in _MEMORY_REASONS
                or any(type(n) is not int or not 0 <= n <= 99999 for n in counts)):
            _last_memory = None
            return
        _last_memory = (*counts, reason)


def _memory_summary(root):
    with _lock:
        result = _last_memory if root == _root else None
    if result is None:
        return ""
    local, model, duplicates, candidates, saved, reason = result
    return (f"\n上一轮自动记忆　{_MEMORY_REASONS[reason]}\n"
            f"本地识别 {local} 条 · 模型建议 {model} 条 · 合并重复 {duplicates} 条\n"
            f"待确认 {candidates} 条 · 新增或更新 {saved} 条")


class LocalLog(RotatingFileHandler):
    def shouldRollover(self, record):
        # 用 UTF-8 字节数计算上限，给 Windows 换行预留两个字节。
        if self.stream is None:
            self.stream = self._open()
        return self.stream.tell() + len(self.format(record).encode("utf-8")) + 2 > self.maxBytes

    def handleError(self, record):
        # 即使磁盘满了，也不要让 logging 把异常栈写入终端。
        global _unavailable
        _unavailable = True


def _paths(root):
    folder = root / "logs"
    if folder.is_symlink() or folder.is_junction():
        raise OSError("日志目录不可用")
    paths = [folder / name for name in NAMES]
    if any(path.is_symlink() for path in paths):
        raise OSError("日志路径不可用")
    return paths


def _close():
    for handler in _logger.handlers[:]:
        _logger.removeHandler(handler)
        try:
            handler.close()
        except OSError:
            pass


def configure(root, options):
    """仅更新正在运行的程序。设置窗口预览、测试和导入模块都不创建日志。"""
    global _unavailable
    with _lock:
        if root != _root:
            return
        _close()
        _unavailable = False
        if not options["logging_enabled"]:
            return
        try:
            path = _paths(root)[0]
            path.parent.mkdir(parents=True, exist_ok=True)
            handler = LocalLog(path, maxBytes=LIMIT, backupCount=2, encoding="utf-8", delay=True)
            handler.setFormatter(logging.Formatter(
                "%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S"))
            handler.setLevel(options["level"])
            _logger.addHandler(handler)
        except (OSError, ValueError):
            _unavailable = True


def _location(tb):
    """只取项目内最接近错误的栈帧，绝不格式化异常消息或用户目录。"""
    location = ""
    while tb is not None:
        code = tb.tb_frame.f_code
        path = Path(code.co_filename)
        if path.is_relative_to(ROOT):
            name = path.relative_to(ROOT).as_posix()
            if re.fullmatch(r"(?:[a-z_]+/)?[a-z_]+\.py", name) and code.co_name.isidentifier():
                location = f" · {name}:{tb.tb_lineno} {code.co_name}()"
        tb = tb.tb_next
    return location


def record(event, error=None, *, tb=None):
    global _unavailable
    with _lock:
        if not _logger.handlers or event not in EVENTS:
            return
        try:
            level, text = EVENTS[event]
            if error is not None:
                kind = type(error).__name__
                if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,55}", kind):
                    text += " · " + kind
                code = getattr(error, "status_code", None)
                if type(code) is int and 100 <= code <= 599:
                    text += f" · HTTP {code}"
                text += _location(tb or error.__traceback__)
            _logger.log(logging.getLevelName(level), text)
        except Exception:
            _unavailable = True


@contextmanager
def session(root, *, on_ui_error=None):
    """在取得数据锁之后打开日志。退出时还原进程原有的异常处理器。"""
    global _root, _last_memory
    from services.config import load_config
    with _lock:
        _root = root
        _last_memory = None
    configure(root, load_config(root)["diagnostics"])
    original, thread_original = sys.excepthook, threading.excepthook
    showing_alert = False

    def ui_error(kind, error, tb):
        nonlocal showing_alert
        if issubclass(kind, (KeyboardInterrupt, SystemExit)):
            return original(kind, error, tb)
        record("interface", error, tb=tb)
        if on_ui_error and not showing_alert and threading.current_thread() is threading.main_thread():
            showing_alert = True
            try:
                on_ui_error()
            except Exception:
                pass
            finally:
                showing_alert = False

    def thread_error(args):
        if args.exc_type is not SystemExit:
            record("background", args.exc_value, tb=args.exc_traceback)

    sys.excepthook, threading.excepthook = ui_error, thread_error
    record("start")
    try:
        yield
    except Exception as error:
        record("startup", error)
        raise
    finally:
        record("exit")
        sys.excepthook, threading.excepthook = original, thread_original
        with _lock:
            _close()
            _root = None
            _last_memory = None


# 查看和复制只接受本程序的事件格式，忽略外部追加的普通文本。
_LINE = re.compile(
    r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d \[(DEBUG|INFO|WARNING|ERROR|CRITICAL)\] "
    r"([^·\r\n]+?)(?: · [A-Za-z][A-Za-z0-9_]{0,55})?(?: · HTTP [1-5]\d\d)?"
    r"(?: · (?:[a-z_]+/)?[a-z_]+\.py:\d+ \w+\(\))?"
)


def inspect_logs(root):
    """返回最近 200 条、最近错误、总字节数和可用性。最多读取三个受限大小的文件。"""
    lines = deque(maxlen=200)
    latest = None
    size = 0
    with _lock:
        problem = _unavailable and root == _root
        try:
            for path in reversed(_paths(root)):
                if not path.is_file():
                    continue
                size += path.stat().st_size
                with path.open("rb") as stream:
                    data = stream.read(LIMIT + 1024).decode("utf-8", errors="replace")
                for line in data.splitlines():
                    match = _LINE.fullmatch(line)
                    if match and match.groups() in _KNOWN:
                        lines.append(line)
                        if match[1] in ("ERROR", "CRITICAL"):
                            latest = line
        except OSError:
            problem = True
    return list(lines), latest, size, problem


_KNOWN = set(EVENTS.values())


def summary(root):
    """剪贴板只含简短诊断，不含完整日志、聊天内容和机器标识。"""
    from services.config import load_config
    settings = load_config(root)["diagnostics"]
    _, last, size, problem = inspect_logs(root)
    status = settings["level"] if settings["logging_enabled"] else "已关闭"
    if problem:
        status = "读写异常"
    return (f"Doro 运行诊断\n本地日志　{status} · {size / 1000:.1f} KB\n"
            f"最近错误　{last or '暂无记录'}" + _memory_summary(root))


def clear(root):
    """调用方先确认。仅移除三个固定文件，并关闭占用它们的 Windows 文件句柄。"""
    global _unavailable
    with _lock:
        if root == _root:
            for handler in _logger.handlers:
                if handler.stream is not None:
                    handler.stream.close()
                    handler.stream = None
        for path in _paths(root):
            path.unlink(missing_ok=True)
        if root == _root:
            _unavailable = False
