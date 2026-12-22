"""聊天记录独立选址。配置、记忆、时间、用量和进程锁仍在原 data 目录。"""
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from uuid import uuid4

from memory.conversations import load_book, save_song_card
from services import storage

LOCATION = "history_location.json"
_LOCK = RLock()


def _location(root):
    """只有从未切换过位置时才允许 history.json 尚未创建。"""
    try:
        raw = (root / LOCATION).read_bytes()
    except FileNotFoundError:
        return root / storage.HISTORY, {}, False
    except OSError as error:
        raise OSError("无法读取聊天记录位置，请检查 data 文件夹权限。") from error

    try:
        data = json.loads(raw.decode("utf-8-sig"))
        name, copies = data["directory"], data["copies"]
        folder = root if name == "." else Path(name)
        if (data["version"] != 1 or not isinstance(copies, dict)
                or not folder.is_absolute() or "\0" in name or name.startswith(("\\\\", "//"))):
            raise ValueError
    except (KeyError, TypeError, ValueError, RecursionError):
        raise ValueError("聊天记录位置配置有误，请检查 data/history_location.json。") from None
    return folder / storage.HISTORY, copies, True


def history_path(root):
    """供设置页显示，即使磁盘暂时离线也能显示之前的选择。"""
    with _LOCK:
        return _location(root)[0]


def active_path(root):
    """读写前确认选定的文件仍在，避免磁盘离线时切回旧记录或创建空记录。"""
    with _LOCK:
        path, _, selected = _location(root)
        if path.is_symlink() or (selected and not path.is_file()):
            raise OSError("目前找不到原聊天记录，请检查保存目录和 history.json。")
        return path


def save_song(root, book, session_id, card):
    """和迁移记录共用锁，避免卡片写回已经移走的旧目录。"""
    with _LOCK:
        return save_song_card(active_path(root), book, session_id, card)


def _read(path):
    if path.is_symlink():
        raise ValueError("为保护原文件，请选择不含 history.json 链接的目录。")
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _publish(source, target):
    """同一文件系统中发布完整文件。若其他程序抢先创建目标，绝不覆盖。"""
    if os.name == "nt":
        source.rename(target)
    else:
        os.link(source, target)
        source.unlink()


def _key(folder, root):
    return "." if folder == root else os.path.normcase(str(folder))


def relocate(root, target_dir):
    """在聊天空闲时调用。先验证副本，最后以原子写入切换位置，源文件始终保留。"""
    with _LOCK:
        try:
            return _relocate(root.resolve(), target_dir)
        except (OSError, RuntimeError) as error:
            raise OSError("未能切换记录位置，请检查目录、磁盘空间和读写权限。原记录仍保留。") from error


def _relocate(root, target_dir):
    if not target_dir.is_absolute() or "\0" in str(target_dir) or str(target_dir).startswith(("\\\\", "//")):
        raise ValueError("请选择本机上的文件夹。")
    folder = target_dir.resolve(strict=True)
    if str(folder).startswith(("\\\\", "//")):
        raise ValueError("请选择本机上的文件夹。")
    if not folder.is_dir():
        raise ValueError("请选择已有的文件夹。")
    target = folder / storage.HISTORY
    source, copies, selected = _location(root)
    original = _read(source)
    if original is None and selected:
        raise ValueError("找不到当前 history.json，请先恢复原文件。")
    try:
        load_book(source)
    except (ValueError, RecursionError) as error:
        raise ValueError("当前聊天记录格式有误，原文件已保留。") from error
    if source == target:
        return source

    # 切换空白账户时也建立空记录，后续即可识别文件意外丢失。
    content = original if original is not None else b"[]\n"
    existing = _read(target)
    target_key = _key(folder, root)
    if existing is not None and existing != content:
        if copies.get(target_key) != hashlib.sha256(existing).hexdigest():
            raise ValueError("所选目录已有不同的 history.json。为避免覆盖，请选择其他目录。")
    if original is not None:
        copies[_key(source.parent, root)] = hashlib.sha256(original).hexdigest()
    copies.pop(target_key, None)
    location = {"version": 1, "directory": "." if folder == root else str(folder), "copies": copies}

    backup = None
    published = False
    handle = NamedTemporaryFile("wb", dir=folder, prefix=".xiyue-", suffix=".tmp", delete=False)
    temp = Path(handle.name)
    try:
        with handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if temp.read_bytes() != content or _read(source) != original or _read(target) != existing:
            raise ValueError("迁移时聊天记录发生变化，请重新检查后再试。")
        if existing != content:
            # 切回曾用目录时只归档经指纹校验的旧副本。外部改过的文件不会被替换。
            if existing is not None:
                backup = folder / f"history-backup-{uuid4().hex}.json"
                _publish(target, backup)
                if _read(backup) != existing:
                    raise ValueError("迁移时目标文件发生变化，已取消切换。")
            _publish(temp, target)
            published = True
        else:
            temp.unlink()
        temp = None
        if _read(target) != content or _read(source) != original:
            raise ValueError("迁移时聊天记录发生变化，已取消切换。")
        storage.save_json(root / LOCATION, location)
    except Exception:
        if published and _read(target) == content:
            target.unlink()
        if backup is not None and backup.exists() and not target.exists():
            _publish(backup, target)
        raise
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return target
