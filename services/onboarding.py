"""首次见面只记录进度。称呼交给长期记忆管理，初遇日期仍由首次聊天确定。"""
import json
from pathlib import Path

from memory import long_term
from services import history_store, storage

STATE = "onboarding.json"
# 日志、进程锁、配置和形象包在见面前就可能存在。
PREVIOUS_USE = (storage.TIME_STATS, storage.HISTORY, history_store.LOCATION,
                storage.MEMORIES, storage.USAGE_STATS, storage.GROWTH, "history.txt")


def _save(path, data):
    try:
        storage.save_json(path, data)
    except (OSError, ValueError):
        raise OSError("未能保存，请检查数据目录的写入权限和可用空间。") from None


def _set_step(root, step):
    _save(root / STATE, {"version": 1, "step": step})


def _previous_step(root):
    return "done" if any((root / name).is_file() for name in PREVIOUS_USE) else "welcome"


def _read(root):
    path = root / STATE
    try:
        if path.is_symlink():
            raise OSError
        state = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    except (ValueError, RecursionError):
        state = None
    except OSError:
        raise OSError("未能读取首次引导进度，请检查数据目录。") from None

    if (isinstance(state, dict) and state.get("version") == 1
            and state.get("step") in ("welcome", "connect", "done")):
        return state
    # 损坏或版本未知时不主动覆盖文件，已有使用记录也不重复欢迎。
    return {"step": _previous_step(root), "local_only": True}


def begin(root: Path) -> str:
    """取得数据锁后、启动聊天前调用。中途退出时优先使用已有进度。"""
    state = _read(root)
    if state is not None:
        return state["step"]
    step = _previous_step(root)
    _set_step(root, step)
    return step


def local_only(root: Path) -> bool:
    """跳过连接时，即使 .env 预先放了密钥也不自动启用模型。"""
    state = _read(root)
    return bool(state and (state["step"] != "done" or state.get("local_only")))


def choose_name(root: Path, nickname: str) -> None:
    """空白表示跳过。手动记忆可以在记忆页修改或删除，不在进度中留副本。"""
    if begin(root) != "welcome":
        return
    if not isinstance(nickname, str):
        raise ValueError("请填写称呼或跳过。")
    nickname = nickname.strip()
    if nickname:
        text = "我希望你叫我" + nickname
        if not long_term.profile_key(text) or not any(c.isalnum() for c in nickname):
            raise ValueError("称呼最多 24 个字，可用文字、数字、空格和 · - _。")
        path = root / storage.MEMORIES
        data = None if path.is_symlink() else long_term.load_memory(path, notify=False)
        if data is None:
            raise OSError("无法读取长期记忆，请检查记忆文件或先跳过。")
        changed, problem = long_term.remember(data, text, data["start"])
        if problem:
            raise ValueError("请换个称呼，避免填写密钥、密码或联系方式。")
        if changed:
            _save(path, data)
    _set_step(root, "connect")


def complete(root: Path, *, skip_connection=False) -> None:
    """连接成功和主动跳过都完成引导。后续重连与首次见面无关。"""
    _save(root / STATE, {"version": 1, "step": "done", "local_only": skip_connection})
