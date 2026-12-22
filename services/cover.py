"""桌宠和本地歌声环境之间的接口。这里不导入音频库或模型。"""
import json
import os
import re
from pathlib import Path

HOME = Path(os.getenv("DORO_COVER_HOME") or r"D:\Doro-Voice\Seed-VC")
ENGINE = Path(__file__).resolve().parents[1] / "tools" / "cover_engine" / "sing.py"
MEDIA = (".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".aif", ".aiff",
         ".opus", ".mp4", ".mkv", ".mov", ".webm")
EVENT_MARK = "DORO_COVER "
_ADDRESS = re.compile(r"^doro[,，、\s]*", re.I)
_ENDING = "。？！!?～~ "
_WANT = r"(?:我(?:今天|现在)?|(?:今天|现在)我?)?好?想听听?"
_REQUEST = re.compile(
    rf"(?P<please>{_WANT}你?|"
    r"(?:(?:请|能不能|能否|可不可以|可以|帮我|麻烦你|给我|为我|你|来|再)\s*){0,4})"
    r"(?:(?:翻唱|唱)(?P<count>一下|一段|一首|首|个)?|点一?首|来一?首)\s*(?P<title>.*)"
)
_CONTROLS = {
    "cancel": r"(?:取消|停止)(?:点歌|翻唱|唱歌)|(?:先)?(?:不用|别|不要)唱了",
    "stop": r"停止播放|停歌|(?:关掉|停掉|停止)(?:音乐|这首歌)|别放了|不用放了",
    "pause": r"(?:先)?(?:把(?:音乐|这首歌)暂停(?:一下)?|暂停(?:一下)?(?:播放)?(?:音乐|这首歌)?)",
    "resume": r"(?:(?:继续|接着)(?:播放?|放)|恢复播放)(?:音乐|这首歌)?",
    "replay": r"(?:再放|再播|再播放|再唱)一(?:遍|次)|重播(?:这首歌)?|重新播放(?:这首歌)?",
    "status": r"(?:翻唱|点歌)(?:的)?进度|(?:歌|歌曲)?(?:翻唱|唱|准备)好了吗|(?:翻唱|唱)完了吗",
}


def song_control(text: str) -> str | None:
    """识别整句的音乐控制意图，是否有对应的任务或歌曲由界面判断。"""
    if len(text.splitlines()) != 1:
        return None
    text = _ADDRESS.sub("", text.strip().rstrip(_ENDING))
    for action, pattern in _CONTROLS.items():
        if action in ("pause", "resume"):
            pattern = rf"(?:请|能不能|可以|麻烦你)?(?:帮我)?(?:{pattern})(?:好吗|可以吗|吗|吧|呀|啦|嘛|呗)?"
        else:
            pattern = rf"(?:请|帮我)?(?:{pattern})(?:吧|呀|啦|嘛|呗)?"
        if re.fullmatch(pattern, text):
            return action
    return None


def song_choice(text: str) -> int | None:
    """只有在等用户选歌时才调用。返回从 1 开始的序号。"""
    if len(text.splitlines()) != 1:
        return None
    text = _ADDRESS.sub("", text.strip().rstrip(_ENDING))
    match = re.fullmatch(
        r"(?:我?就?选|我要|就要|就)?\s*第?\s*([1-9][0-9]?|[一二三四五六七八九十])\s*"
        r"(?:个|首|号|条|个版本)?(?:吧|呀|啦|好了)?", text,
    )
    if not match:
        return None
    value = match[1]
    return int(value) if value.isdigit() else "一二三四五六七八九十".index(value) + 1


def song_request(text: str) -> str | None:
    """明确点歌才返回曲名。缺少曲名时返回空串，普通聊天返回 None。"""
    if len(text.splitlines()) != 1 or len(text) > 160 or song_control(text):
        return None
    text, addressed = _ADDRESS.subn("", text.strip().rstrip(_ENDING))
    if text in ("本地翻唱", "点歌翻唱", "打开翻唱", "翻唱", "点歌", "唱歌", "翻唱歌曲"):
        return ""
    if re.fullmatch(rf"{_WANT}你(?:翻唱|唱)的歌(?:曲)?(?:呀|啦|嘛)?", text):
        return ""
    # 只说“想听”时要求书名号和完整的曲名，不从后面的一段闲聊里猜。
    if listen := re.fullmatch(rf"{_WANT}\s*《([^《》]{{1,80}})》(?:吧|呀|啦|嘛)?", text):
        return listen[1].strip() or None
    # 明确的命令和自然说法共用校验，避免把“点歌 怎么用”当成歌名。
    command = re.fullmatch(r"(?:点歌|翻唱|/cover)(?:\s+|[：:]|(?=《))\s*(.+)", text)
    match = _REQUEST.fullmatch(text)
    if command:
        name = command[1].strip()
    elif match:
        name = match["title"].strip()
    else:
        return None
    name = re.sub(r"(?:好不好|可以吗|好吗|吧|嘛|呀|吗|呗)$", "", name).strip()
    name = re.sub(r"给我听听?$", "", name).strip()
    if name in ("", "歌", "歌曲", "歌给我", "首歌", "一首歌", "首", "一首", "首歌给我"):
        return ""
    quoted = re.fullmatch(r'《([^《》]{1,80})》|"([^"]{1,80})"|“([^“”]{1,80})”', name)
    if quoted:
        return quoted[quoted.lastindex].strip() or None
    if re.fullmatch(r"ccmixter\s+#?[1-9][0-9]{0,9}", name, re.I):
        return name
    # 没有书名号的弱语气，如“你唱歌好听吗”，不能自动发起付费任务。
    if not command and not addressed and not match["count"] and match["please"] in ("", "你"):
        if not text.startswith(("来首", "来一首", "点首", "点一首")):
            return None
    if not re.fullmatch(r"[\w ·\-]{1,80}", name):
        return None
    if re.search(
        r"^(?:歌|得|的|了|过|什么|起来|完|给|着|到|哪|别唱|不要唱|不用唱|好啦|好了|帮助|help$)"
        r"|怎么|为什么|好听|多少钱|什么意思|有什么|能否|要不要|会不会|教程|功能|声音|歌词|是否", name, re.I,
    ):
        return None
    return name


def _local(path: Path) -> bool:
    return path.is_absolute() and not str(path).startswith(("\\\\", "//"))


def library_tracks(title: str) -> list[Path]:
    """只搜索专用曲库。完整文件名优先，其次是「歌手 - 歌名」格式。"""
    title = title.strip()
    library = HOME / "songs"
    if not title or not _local(library) or any(c in title for c in '\\/:*?"<>|\r\n'):
        return []
    try:
        if not library.exists():
            return []
        if library.is_symlink() or library.is_junction():
            raise ValueError("请使用本地曲库文件夹，不支持目录链接。")
        exact, others = [], []
        for path in library.iterdir():
            if path.suffix.lower() not in MEDIA or path.is_symlink() or not path.is_file():
                continue
            if path.stem.casefold() == title.casefold():
                exact.append(path)
            elif path.stem.casefold().rpartition(" - ")[-1] == title.casefold():
                others.append(path)
        return sorted(exact or others)
    except OSError as exc:
        raise ValueError("本地曲库读取失败，请检查文件夹权限。") from exc


def find_song(title: str) -> Path | None:
    """兼容只需要一个确定本地文件的调用者。"""
    try:
        matches = library_tracks(title)
    except ValueError:
        return None
    return matches[0] if len(matches) == 1 else None


def source_filter() -> str:
    return "本地歌曲或视频 (" + " ".join("*" + ext for ext in MEDIA) + ")"


def environment_error() -> str:
    if not _local(HOME) or not all((HOME / part).is_file() for part in (
            ".venv/Scripts/python.exe", "convert.py", "sv_stems.py", "source/inference.py")):
        return "这台电脑还没有准备好本地翻唱环境。聊天和其他功能可以照常使用。"
    if not ENGINE.is_file():
        return "本地翻唱程序不完整，请检查安装文件。"
    if not (HOME / "cover-profile.json").is_file():
        return "还没有配置 Doro 的歌声音色，请先检查本地模型配置。"
    return ""


def cover_command(source: str | Path) -> list[str]:
    if problem := environment_error():
        raise ValueError(problem)
    path = Path(source)
    if not _local(path) or path.suffix.lower() not in MEDIA or not path.is_file():
        raise ValueError("请先选择本机上的歌曲或视频文件。")
    return [str(HOME / ".venv/Scripts/python.exe"), "-I", "-B", "-u", "-X", "utf8",
            str(ENGINE), "--home", str(HOME), "--source", str(path)]


def parse_event(line: str) -> dict:
    """模型也会在控制台打印日志，界面只接收本地翻唱程序的结构化通知。"""
    if not line.startswith(EVENT_MARK):
        return {}
    try:
        obj = json.loads(line[len(EVENT_MARK):])
    except (ValueError, RecursionError):
        return {}
    if not isinstance(obj, dict) or obj.get("kind") not in ("progress", "done", "error"):
        return {}
    if not isinstance(obj.get("message"), str) or type(obj.get("percent")) is not int:
        return {}
    if not 0 <= obj["percent"] <= 100:
        return {}
    if obj["kind"] == "done":
        try:
            folder = Path(obj["folder"]).resolve()
            if folder.parent != (HOME / "output").resolve() or not folder.is_dir():
                return {}
            for k, ext in (("audio", ".wav"), ("dry", ".wav"), ("mp3", ".mp3")):
                path = Path(obj[k])
                if path.resolve().parent != folder or path.suffix.lower() != ext or not path.is_file():
                    return {}
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            return {}
    return obj
