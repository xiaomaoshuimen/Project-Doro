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
_REQUEST = re.compile(
    r"(?:doro[,，、\s]*)?(?:(?:今天|现在|我)?(?:好)?想听(?:听)?(?:你)?|"
    r"(?:(?:请|能不能|可以|帮我|麻烦你|给我|你|来|再)\s*){0,3})"
    r"(?:翻唱|唱)(?:一下|一段|一首|首|个)?\s*(.{0,100})", re.IGNORECASE,
)


def song_request(text: str) -> str | None:
    """只拦截点歌请求。讨论音乐、引用命令或闲聊时保留原有对话流程。"""
    text = text.strip().rstrip("。？！!?～~ ").strip()
    if text in ("本地翻唱", "打开翻唱", "翻唱", "点歌", "唱歌", "翻唱歌曲"):
        return ""
    if text.startswith(("翻唱 ", "点歌 ", "/cover ")):
        name = text.split(maxsplit=1)[-1].strip()
        return name.strip('"《》“”')
    match = _REQUEST.fullmatch(text)
    if not match:
        return None
    name = match.group(1).strip()
    name = re.sub(r"(?:给我听听|给我听|好不好|可以吗|好吗|吧|嘛|呀|吗)$", "", name).strip()
    if name in ("", "歌", "首歌", "一首歌", "首", "一首", "首歌给我"):
        return ""
    quoted = re.fullmatch(r"《([^《》\n]{1,80})》", name)
    if quoted:
        return quoted.group(1).strip() or None
    if not re.match(r"^(?:doro|请|给我|帮我|我想听你|唱一首|唱首|翻唱一首)", text, re.I):
        return None
    if re.fullmatch(r"[\w ·\-]{1,36}", name) and not re.search(
            r"^(?:歌|得|的|了|过|什么|不|起来|一首什么|完|给|着|到|哪个|哪首)|怎么样|为什么|怎么|好听", name):
        return name
    return None


def _local(path: Path) -> bool:
    return path.is_absolute() and not str(path).startswith(("\\\\", "//"))


def find_song(title: str) -> Path | None:
    """只在用户专门留给 Doro 的曲库里按完整歌名匹配。有重名则让用户选。"""
    title = title.strip()
    library = HOME / "songs"
    if not title or not _local(library) or any(c in title for c in '\\/:*?"<>|\r\n'):
        return None
    try:
        matches = [p for p in library.iterdir()
                   if p.suffix.lower() in MEDIA and p.stem.casefold() == title.casefold()
                   and not p.is_symlink() and p.is_file()]
    except OSError:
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
