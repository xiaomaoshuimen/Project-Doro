"""仅在用户开启感知后由界面按需调用。前台信息只在本次分类时使用。"""
import ctypes as ct
import ntpath
import os
import re
import sys
from ctypes import wintypes as wt
from dataclasses import dataclass
from functools import cache

from memory import topics
from memory.long_term import PRIVATE


@dataclass(frozen=True)
class Sample:
    app: str = "未知"
    activity: str = "未知"
    topic: str = ""
    idle_seconds: int = 0
    fullscreen: bool = False
    confidence: float = 0.0


_GROUPS = {
    "开发": "code cursor codex trae windsurf devenv pycharm64 idea64 webstorm64 rider64 "
            "clion64 studio64 eclipse sublime_text",
    "文档": "winword excel powerpnt onenote wps et wpp typora obsidian zotero acrobat "
            "acrord32 sumatrapdf foxitpdfreader comsol matlab origin64",
    "浏览器": "chrome msedge firefox brave vivaldi opera qqbrowser 360se 360chrome",
    "影音": "vlc potplayermini64 potplayermini mpv wmplayer mpc-hc64 bilibili "
            "douyin iqiyi qqlive youku",
    "游戏": "valorant-win64-shipping cs2 dota2 "
            "genshinimpact yuanshen starrail zenlesszonezero minecraft.windows "
            "overwatch eldenring tslgame",
    "Doro": "doro",
}
_APPS = {name + ".exe": group for group, names in _GROUPS.items() for name in names.split()}
_APPS["league of legends.exe"] = "游戏"
_MUSIC = {"cloudmusic.exe", "qqmusic.exe", "spotify.exe", "kugou.exe", "foobar2000.exe"}
_APPS.update(dict.fromkeys(_MUSIC, "影音"))
_SENSITIVE = re.compile(
    r"隐私|无痕|隐身|私密|私人浏览|登录|登陆|账户|账号|支付|银行|账单|钱包|病历|医疗|"
    r"诊断|邮箱|邮件|收件箱|聊天|私信|微信|网银|密保|凭据|\.env\b|"
    r"incognito|inprivate|private|sign[ -]?in|log[ -]?in|account|token|passkey|"
    r"banking|payment|checkout|inbox|gmail|outlook|webmail|medical", re.I
)
_STUDY = re.compile(
    r"课程|教程|网课|公开课|教学|课堂|讲座|入门|备考|习题|高数|慕课|科普|"
    r"tutorial|lecture|course|mooc", re.I
)
_PAPER = re.compile(r"论文|答辩|知网|谷歌学术|google scholar|arxiv|sciencedirect|web of science", re.I)
_CODE = re.compile(r"github|gitlab|stack overflow|程序设计|游戏开发", re.I)
_VIDEO = re.compile(r"哔哩哔哩|抖音|快手|优酷|爱奇艺|腾讯视频|bilibili|youtube|netflix", re.I)
_GAMEPLAY = re.compile(r"游戏实况|游戏攻略|游戏教学|游戏教程|电竞|游戏直播")
_FUN = re.compile(r"番剧|综艺|追剧|影视|电视剧|搞笑|娱乐")
_SUBJECTS = {"编程", "人工智能", "数学", "物理", "天文学", "科学技术", "机器人"}
_TITLE_LIMIT = 1024
_AWAY_SECONDS = 300


def classify(executable, title="", idle_seconds=0, fullscreen=False) -> Sample:
    """只依据传入的前台信息做粗分类。置信度是规则权重。"""
    idle_seconds = max(0, int(idle_seconds))
    if idle_seconds >= _AWAY_SECONDS:
        return Sample(idle_seconds=idle_seconds)
    name = ntpath.basename(executable).casefold()
    app = _APPS.get(name, "未知")

    def result(activity="未知", topic="", confidence=0.0):
        return Sample(app, activity, topic if topics.valid_name(topic) else "",
                      idle_seconds, bool(fullscreen), confidence)

    if app in ("未知", "Doro"):
        return result()
    if (len(title) >= _TITLE_LIMIT or PRIVATE.search(title) or _SENSITIVE.search(title)
            or topics.NO_TRACK.search(title)):
        app = "未知"
        return result()
    if app == "游戏":
        return result("娱乐", "游戏", 0.95)
    if app == "开发":
        return result("工作", "编程", 0.85)
    if name in _MUSIC:
        return result("娱乐", "音乐", 0.85)

    hits = topics.detect({}, title)
    subject = next((hit for hit in hits if hit not in ("学习", "工作", "项目")), "")
    if _PAPER.search(title):
        return result("学习", "论文", 0.9)
    if app != "文档" and _GAMEPLAY.search(title) and not _CODE.search(title):
        return result("娱乐", "游戏", 0.85)
    if _STUDY.search(title) or "学习" in hits or "考试" in hits:
        return result("学习", "编程" if _CODE.search(title) else subject or "学习", 0.9)
    if app == "文档":
        return result("工作", subject, 0.65)
    if _CODE.search(title):
        return result("工作", "编程", 0.75)
    if subject in ("游戏", "电影", "动漫", "音乐") or _FUN.search(title):
        return result("娱乐", subject, 0.85)
    # 学科线索优先于视频平台，只有平台线索时降低权重。
    if app == "影音" or _VIDEO.search(title):
        if subject in _SUBJECTS:
            return result("学习", subject, 0.7)
        return result("娱乐", subject, 0.45)
    return result()


class _LastInput(ct.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


class _MonitorInfo(ct.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT),
                ("dwFlags", wt.DWORD)]


@cache
def _api():
    """只缓存 API 绑定。显式声明指针类型，避免在 64 位系统截断句柄。"""
    user = ct.WinDLL("user32")
    kernel = ct.WinDLL("kernel32")

    def bind(function, result, *args):
        function.restype = result
        function.argtypes = args

    bind(user.GetForegroundWindow, wt.HWND)
    bind(user.GetWindowThreadProcessId, wt.DWORD, wt.HWND, ct.POINTER(wt.DWORD))
    bind(user.IsWindowVisible, wt.BOOL, wt.HWND)
    bind(user.IsIconic, wt.BOOL, wt.HWND)
    bind(user.GetWindowTextW, ct.c_int, wt.HWND, wt.LPWSTR, ct.c_int)
    bind(user.GetWindowRect, wt.BOOL, wt.HWND, ct.POINTER(wt.RECT))
    bind(user.MonitorFromWindow, wt.HANDLE, wt.HWND, wt.DWORD)
    bind(user.GetMonitorInfoW, wt.BOOL, wt.HANDLE, ct.POINTER(_MonitorInfo))
    bind(user.GetLastInputInfo, wt.BOOL, ct.POINTER(_LastInput))
    bind(kernel.GetTickCount, wt.DWORD)
    bind(kernel.OpenProcess, wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
    bind(kernel.QueryFullProcessImageNameW, wt.BOOL, wt.HANDLE, wt.DWORD, wt.LPWSTR,
         ct.POINTER(wt.DWORD))
    bind(kernel.CloseHandle, wt.BOOL, wt.HANDLE)
    return user, kernel


def _fullscreen(user, window):
    rect = wt.RECT()
    monitor = user.MonitorFromWindow(window, 0)
    info = _MonitorInfo(ct.sizeof(_MonitorInfo))
    if not (monitor and user.GetWindowRect(window, ct.byref(rect))
            and user.GetMonitorInfoW(monitor, ct.byref(info))):
        return None
    screen = info.rcMonitor
    return (rect.left <= screen.left and rect.top <= screen.top
            and rect.right >= screen.right and rect.bottom >= screen.bottom)


def _foreground(user):
    window = user.GetForegroundWindow()
    pid = wt.DWORD()
    if (window and user.IsWindowVisible(window) and not user.IsIconic(window)
            and user.GetWindowThreadProcessId(window, ct.byref(pid)) and pid.value):
        return window, pid.value
    return None


def sample() -> Sample | None:
    """前台切换、无权限或系统信息不可用时跳过本次采样。"""
    if sys.platform != "win32":
        return None
    try:
        user, kernel = _api()
        focus = _foreground(user)
        last = _LastInput(ct.sizeof(_LastInput))
        if not focus or not user.GetLastInputInfo(ct.byref(last)):
            return None
        # 两个时间均为 32 位毫秒计数，处理约 49.7 天一次的回绕。
        idle = ((kernel.GetTickCount() - last.dwTime) & 0xffffffff) // 1000
        if idle >= _AWAY_SECONDS:
            return Sample(idle_seconds=idle)
        window, pid = focus
        fullscreen = _fullscreen(user, window)
        if fullscreen is None:
            return None
        if pid == os.getpid():
            return Sample("Doro", idle_seconds=idle, fullscreen=fullscreen)
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            path = ct.create_unicode_buffer(1024)
            size = wt.DWORD(len(path))
            if not kernel.QueryFullProcessImageNameW(handle, 0, path, ct.byref(size)):
                return None
            name = ntpath.basename(path.value).casefold()
        finally:
            kernel.CloseHandle(handle)
        if _foreground(user) != focus:
            return None
        if _APPS.get(name) in (None, "Doro"):
            return classify(name, "", idle, fullscreen)
        title = ct.create_unicode_buffer(_TITLE_LIMIT + 1)
        length = user.GetWindowTextW(window, title, len(title))
        if not 0 < length < _TITLE_LIMIT or _foreground(user) != focus:
            return None
        return classify(name, title.value, idle, fullscreen)
    except (OSError, AttributeError, ValueError, ct.ArgumentError):
        return None
