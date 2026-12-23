"""只读取翻唱成品和质检报告。聊天记录只保存相对文件名和成品摘要。"""
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import stat

from services import cover, song_audio, song_catalog


# 对应 tools/cover_engine/mix.export 和 services/cloud_cover/audio.save。
_FOLDER = re.compile(r'(Doro-[^<>:"/\\|?*\x00-\x1f]{1,53})-([0-9]{8}-[0-9]{6})-[0-9a-f]{8}')
_MP3 = re.compile(r'Doro-([^<>:"/\\|?*\x00-\x1f]{1,48})\.mp3')
_DIGEST = re.compile(r"[0-9a-f]{64}")
_REPORT_LIMIT = 512 * 1024
_INVALID = "找不到这份录音，或成品校验失败。"
_SECTION = re.compile(
    r"\s*(?:[-－—·_]|[（(【\[])\s*(?:片段|选段|副歌|试唱|试音)(?:版)?"
    r"(?:\s*\d+(?:\.\d+)?\s*秒)?\s*[）)】\]]?$")


def _check(path, limit=None):
    """先检查父目录，再检查子项。拒绝链接、Windows 目录联接和非普通文件。"""
    info = path.lstat()
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(_INVALID)
    if limit is None:
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(_INVALID)
    elif (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
          or not 0 < info.st_size <= limit):
        raise ValueError(_INVALID)


def _root():
    home = cover.HOME
    if not cover._local(home) or ".." in home.parts:
        raise ValueError(_INVALID)
    for part in reversed(home.parents):
        _check(part)
    _check(home)
    _check(home / "output")
    return home / "output"


def _entry(root, name):
    """列表只读小型质检报告和文件属性，播放时才读取整份 MP3。"""
    match = _FOLDER.fullmatch(name)
    if not match:
        raise ValueError(_INVALID)
    prefix, stamp = match.groups()
    when = datetime.strptime(stamp, "%Y%m%d-%H%M%S")
    folder = root / name
    _check(folder)
    path = folder / "质检.json"
    _check(path, _REPORT_LIMIT)
    with path.open("rb") as stream:
        raw = stream.read(_REPORT_LIMIT + 1)
    if len(raw) > _REPORT_LIMIT:
        raise ValueError(_INVALID)
    report = json.loads(raw.decode("utf-8"))
    record = report["mp3"]
    filename, sha = record["file"], record["sha256"]
    title = _MP3.fullmatch(filename)
    if (not title or title[1] != title[1].strip(" .") or not _DIGEST.fullmatch(sha)
            or prefix not in (filename[:-4], filename[:-4] + "-3090", filename[:-4] + "-4090")):
        raise ValueError(_INVALID)
    seconds, frames = report["seconds"], record["frames"]
    if (report["rate"] != 44100 or type(seconds) not in (int, float) or not .7 <= seconds <= 600
            or type(frames) is not int or abs(frames - seconds * 44100) > 2):
        raise ValueError(_INVALID)
    _check(folder / filename, 32 * 1024**2)
    mins, secs = divmod(round(seconds), 60)
    ref = dict(folder=name, mp3=filename, sha256=sha)
    if report.get("kind") == "trial":
        # 导入的试唱只允许去掉文件名里的固定后缀，不用报告任意重命名。
        original = report.get("title")
        if (not isinstance(original, str) or not original or original != original.strip(" .")
                or not original.isprintable() or title[1] != original + "-试唱"):
            raise ValueError(_INVALID)
        return stamp, dict(title=original, detail=f"试唱 · {seconds:.1f} 秒", ref=ref), seconds
    return stamp, dict(title=title[1], detail=f"{when:%m/%d %H:%M} · {mins:02}:{secs:02}", ref=ref), seconds


_BAD_ENTRY = (OSError, KeyError, TypeError, ValueError, OverflowError, RecursionError)


def catalog(*, cancel=None) -> list[dict]:
    """从当前输出目录找回以前的成品，坏记录不影响其他曲目。"""
    found = []
    try:
        root = _root()
        for path in root.iterdir():
            if cancel is not None and cancel.is_set():
                raise InterruptedError
            try:
                found.append(_entry(root, path.name))
            except _BAD_ENTRY:
                continue
    except InterruptedError:
        raise
    except (OSError, ValueError):
        return []
    found.sort(key=lambda pair: (pair[0], pair[1]["ref"]["folder"]), reverse=True)
    return [item for _, item, _ in found]


def _recording_title(label, requested):
    """本地截取会带「片段-」前缀，也兼容早期的「歌手 - 歌名（副歌）」等命名。"""
    name = _SECTION.sub("", label.removeprefix("片段-")).strip()
    section = name != label
    if song_catalog.same_title(name, requested):
        return "", name, section
    singer, sep, track = name.rpartition(" - ")
    if not sep:
        singer, sep, track = name.partition("-")
    if sep and singer.strip() and track.strip():
        return singer.strip(), track.strip(), section
    return "", name, section


def find_recordings(title, cancel, artist="") -> list[dict]:
    """仅提议回听。优先曲名、歌手吻合的成品，同级时保留目录的新到旧顺序。"""
    if cancel.is_set():
        raise InterruptedError
    if not title or not song_catalog.key(title):
        return []
    wanted_artist = song_catalog.key(artist or "")
    ranked = []
    for item in catalog(cancel=cancel):
        if cancel.is_set():
            raise InterruptedError
        singer, name, section = _recording_title(item["title"], title)
        score = song_catalog.title_score(name, title)
        if not 0 < score <= 1:
            continue
        detail = item["detail"]
        trial = detail.startswith("试唱 · ")
        if not trial:
            label = "片段" if section else "旧录音"
            detail = label + " · " + detail.rpartition(" · ")[2]
        candidate = dict(item, title=name, detail=detail)
        if singer:
            candidate["artist"] = singer
        preferred = bool(wanted_artist and song_catalog.key(singer) == wanted_artist)
        rank = (score, preferred, not trial, not section)
        ranked.append((rank, candidate))
    if cancel.is_set():
        raise InterruptedError
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in ranked[:3]]


def capture(output: dict) -> dict:
    """生成成品后的轻量登记。只接受本地输出目录的直接子目录。"""
    return capture_with_duration(output)[0]


def capture_with_duration(output: dict) -> tuple[dict, float]:
    """播放时长取自已校验的成品报告，录音引用和旧存档格式保持不变。"""
    try:
        root = _root()
        folder, mp3 = Path(output["folder"]), Path(output["mp3"])
        if folder.parent != root or mp3.parent != folder:
            raise ValueError(_INVALID)
        _, item, seconds = _entry(root, folder.name)
        if item["ref"]["mp3"] != mp3.name:
            raise ValueError(_INVALID)
        return item["ref"], seconds
    except _BAD_ENTRY as exc:
        raise ValueError(_INVALID) from exc


def _checked_recording(ref):
    if type(ref) is not dict or ref.keys() != {"folder", "mp3", "sha256"}:
        raise ValueError(_INVALID)
    if not all(type(value) is str for value in ref.values()):
        raise ValueError(_INVALID)
    root = _root()
    _, item, seconds = _entry(root, ref["folder"])
    if item["ref"] != ref:
        raise ValueError(_INVALID)
    return root / ref["folder"] / ref["mp3"], seconds


def available(ref: dict) -> bool:
    """快速判断记录是否仍在，对内容被替换的检查留给 resolve。"""
    return duration(ref) is not None


def duration(ref: dict) -> float | None:
    try:
        return _checked_recording(ref)[1]
    except _BAD_ENTRY:
        return None


def resolve(ref: dict) -> dict:
    """重听前核验成品，找不到录音时不得自动重新生成。"""
    try:
        mp3, _ = _checked_recording(ref)
        with mp3.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != ref["sha256"]:
                raise ValueError(_INVALID)
        song_audio.check_download(mp3)
    except _BAD_ENTRY as exc:
        raise ValueError(_INVALID) from exc

    result = {"folder": str(mp3.parent), "mp3": str(mp3)}
    for key, ending in (("audio", ".wav"), ("dry", "-清唱.wav")):
        wav = mp3.with_name(mp3.stem + ending)
        try:
            _check(wav, 160 * 1024**2)
            result[key] = str(wav)
        except (OSError, ValueError):
            result[key] = str(mp3)
    return result
