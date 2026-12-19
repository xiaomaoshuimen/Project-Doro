"""桌宠本地感知。只保存按天汇总的固定主题。对话线索随用随取，删除后不留副本。"""
import json
from copy import deepcopy
from threading import RLock

from character import user_interests
from core.turns import confirmed_text
from memory import lifecycle, topics
from memory.conversations import load_book, recent_turns
from memory.long_term import load_memory
from services import config, diagnostics, storage
from services.history_store import active_path
from time_system.session import parse_time


_LOCK = RLock()


def _read(root):
    path = root / storage.AWARENESS
    if path.is_symlink():
        raise ValueError("感知记录不能是链接。")
    profile = json.loads(path.read_text(encoding="utf-8-sig"))
    if (not isinstance(profile, dict) or set(profile) != {"version", "start", "observations"}
            or type(profile["version"]) is not int or profile["version"] != 1
            or type(profile["start"]) is not int or profile["start"] < 0
            or not user_interests.validate(profile["observations"])):
        raise ValueError("无法读取感知记录。")
    return profile


def _fresh(root):
    # 启用或重置后只参考新消息。不会回头用测试记录推断兴趣。
    start = load_book(active_path(root))["next_pos"]
    return {"version": 1, "start": start, "observations": {}}


def configure(root, enabled):
    """两个条件缺一不可。关闭时先撤销授权，再移除本模块的统计。"""
    with _LOCK:
        path = root / storage.AWARENESS
        if enabled:
            if path.exists() or path.is_symlink():
                raise ValueError("已有感知记录，请先检查原文件。")
            storage.save_json(path, _fresh(root))
            try:
                config.update_option(root, "awareness", "enabled", True)
            except (OSError, ValueError, RecursionError):
                path.unlink(missing_ok=True)
                raise
        else:
            try:
                config.update_option(root, "awareness", "enabled", False)
            finally:
                # 即使设置文件写入失败，也尽力撤销第二道许可。
                if path.is_symlink():
                    raise ValueError("感知记录不能是链接。")
                path.unlink(missing_ok=True)


def reset(root):
    with _LOCK:
        try:
            if config.load_config(root)["awareness"]["enabled"]:
                _read(root)
                storage.save_json(root / storage.AWARENESS, _fresh(root))
            return True
        except (OSError, ValueError, RecursionError) as error:
            diagnostics.record("awareness", error)
            return False


def resume(root, start):
    """从手动记忆回到自动时，跳过停用期间的聊天，保留原有的活动统计。"""
    with _LOCK:
        try:
            if config.load_config(root)["awareness"]["enabled"]:
                profile = _read(root)
                profile["start"] = max(start, profile["start"])
                storage.save_json(root / storage.AWARENESS, profile)
            return True
        except (OSError, ValueError, RecursionError) as error:
            diagnostics.record("awareness", error)
            return False


def _profile(root):
    if not config.load_config(root)["awareness"]["enabled"]:
        return None
    memory = load_memory(root / storage.MEMORIES, notify=False)
    if not memory or memory["mode"] != "自动":
        return None
    return _read(root), memory


def available(root):
    """每次访问前核对开关、记忆模式和本地授权记录，失败时不读前台。"""
    with _LOCK:
        try:
            return _profile(root) is not None
        except (OSError, ValueError, RecursionError):
            return False


def observe(root, topic, activity, now):
    with _LOCK:
        try:
            pair = _profile(root)
            if not pair:
                return
            profile, _ = pair
            from character import growth
            old = growth.load(root, create=False)
            if ((old is None and (root / storage.GROWTH).exists())
                    or (old and topics.blocked(old["topics"], topic))):
                return
            state = profile["observations"]
            before = deepcopy(state.get(topic))
            user_interests.observe(state, topic, activity, now)
            if before != state.get(topic):
                storage.save_json(root / storage.AWARENESS, profile)
        except (OSError, ValueError, RecursionError) as error:
            diagnostics.record("awareness", error)


def report(root, now):
    """只叠加当前会话里仍可见的完整交流。只读用户发言，Doro 的建议不能给自己加分。"""
    with _LOCK:
        try:
            pair = _profile(root)
            if not pair:
                return {}
            profile, memory = pair
            state = profile["observations"]
            from character import growth
            old = growth.load(root, create=False)
            if old is None and (root / storage.GROWTH).exists():
                return {}
            book = load_book(active_path(root))
            previous = ""
            previous_pos = None
            for turn in recent_turns(book, memory, turns=80):
                when = parse_time(turn.get("sent_at"))
                if turn["pos"] < profile["start"] or not when or when.date() > now.date():
                    continue
                text = confirmed_text(turn["user"])
                subject = lifecycle.read_turn(turn)
                if (subject.state in ("结束", "暂停") or subject.kind == "玩笑"
                        or lifecycle.playful(text) or topics.NO_TRACK.search(text)
                        or topics.PRIVATE.search(text)):
                    previous = ""
                    continue
                if previous_pos is None or turn["pos"] != previous_pos + 2:
                    previous = ""
                user_interests.learn(state, text, when, previous)
                previous = text
                previous_pos = turn["pos"]
            result = {}
            for name in state:
                if old and topics.blocked(old["topics"], name):
                    continue
                item = user_interests.scores(state, name, now)
                if item["status"] != "尚不确定" or any(item[k] for k in ("habit", "task", "interest")):
                    result[name] = item
            return result
        except (OSError, ValueError, RecursionError, OverflowError) as error:
            diagnostics.record("awareness", error)
            return {}


def preferences(root, now):
    return {name: item["status"] for name, item in report(root, now).items()}


def preference(root, topic, now):
    return preferences(root, now).get(topic, "")
