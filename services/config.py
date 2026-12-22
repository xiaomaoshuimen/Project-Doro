"""Doro 的本地配置。读取时生成独立字典，每轮聊天保留自己的那一份。"""
import json
from copy import deepcopy
from threading import RLock

from services import diagnostics, pricing, storage

DEFAULTS = {
    "history": {"resume_on_start": True},
    "awareness": {"enabled": False},
    "model": {"name": pricing.MODEL, "context_turns": 10, "timeout": 15, "max_retries": 1},
    "thinking": {"mode": "联网", "daily_limit": 15, "daily_budget": 0.10},
    "initiative": {
        "enabled": False, "min_interval_hours": 3, "daily_limit": 5, "daily_budget": 0.10,
        "quiet_start": 23, "quiet_end": 8,
    },
    "time": {"online_sync": True, "sync_interval_hours": 6},
    "diagnostics": {"logging_enabled": True, "level": "INFO"},
}

# 内部运行参数的校验范围。主动聊天预算以元为单位。
LIMITS = {
    "context_turns": (1, 100), "timeout": (1, 120), "max_retries": (0, 3),
    "min_interval_hours": (1, 48), "daily_limit": (1, 24), "daily_budget": (0, 10),
    "quiet_start": (0, 23), "quiet_end": (0, 23), "sync_interval_hours": (1, 24),
}
_LOCK = RLock()


def _valid(key, value, default):
    if key == "mode":
        return value in ("暂停", "本地", "联网")
    if key == "level":
        return isinstance(value, str) and value in diagnostics.LEVELS
    if key == "name":
        return isinstance(value, str) and (value == pricing.MODEL or value in pricing.available_models())
    if type(default) is bool:
        return type(value) is bool
    low, high = LIMITS[key]
    if key == "daily_budget":
        return type(value) in (float, int) and low <= value <= high and round(value, 2) == value
    return type(value) is int and low <= value <= high


def validate_config(raw, issues=None):
    """只接收已知字段。缺项补默认值，坏字段单独回退，绝不把未知内容写入配置。"""
    errors = []
    result = deepcopy(DEFAULTS)
    if not isinstance(raw, dict):
        raw = {}
        errors.append("config.json")
    for group, fields in DEFAULTS.items():
        section = raw.get(group, {})
        if not isinstance(section, dict):
            errors.append(group)
            continue
        for key, default in fields.items():
            value = section.get(key, default)
            if _valid(key, value, default) and not (
                    group == "thinking" and key == "daily_limit" and value > 15):
                result[group][key] = value
            else:
                errors.append(f"{group}.{key}")

    rules = result["initiative"]
    if rules["quiet_start"] == rules["quiet_end"]:
        errors.append("initiative.quiet_start / quiet_end")
        for key in ("quiet_start", "quiet_end"):
            rules[key] = DEFAULTS["initiative"][key]
    # 费用、模型或免打扰规则异常时，不按猜测在后台发请求。
    if any(e.startswith("initiative") or e in ("model", "model.name") for e in errors):
        rules["enabled"] = False
    if errors:
        result["thinking"]["mode"] = "暂停"
        result["awareness"]["enabled"] = False
    if issues is not None:
        issues.extend(errors)
    return result


def _read_legacy(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def load_config(root=storage.DATA_DIR, *, issues=None, pet_path=None):
    """只在没有统一配置时继承旧设置。以后以 config.json 为准。"""
    try:
        raw = json.loads((root / storage.CONFIG).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        old_pet = _read_legacy(pet_path or root / storage.PET_SETTINGS)
        raw = {"initiative": {"enabled": old_pet.get("proactive") is True}}
    except (OSError, ValueError, RecursionError):
        raw = None
    return validate_config(raw, issues)


def save_config(values, root=storage.DATA_DIR):
    """写入完整配置。写失败时由 save_json 保留原文件。"""
    with _LOCK:
        errors = []
        checked = validate_config(values, errors)
        if errors:
            raise ValueError("请检查设置项 " + "、".join(errors))
        try:
            storage.save_json(root / storage.CONFIG, checked)
        except OSError as error:
            diagnostics.record("config_save", error)
            raise
        diagnostics.configure(root, checked["diagnostics"])
        diagnostics.record("update")
        return checked


def reset_config(root=storage.DATA_DIR):
    return save_config(DEFAULTS, root)


def update_option(root, group, key, value):
    """单项快捷设置也走同一条保存路径，不覆盖其他修改。"""
    with _LOCK:
        errors = []
        values = load_config(root, issues=errors)
        if errors:
            raise ValueError("配置有误，请检查 data/config.json。")
        if group not in DEFAULTS or key not in DEFAULTS[group]:
            raise ValueError("未知设置项")
        values[group][key] = value
        return save_config(values, root)


def initialize(root, *, pet_path=None):
    """在取得数据锁后调用。已有文件即使损坏也不自动覆盖。"""
    with _LOCK:
        errors = []
        current = load_config(root, issues=errors, pet_path=pet_path)
        warning = ""
        if errors:
            warning = "部分配置读取失败，已使用安全默认值。请检查 " + "、".join(errors)
        elif not (root / storage.CONFIG).exists():
            try:
                save_config(current, root)
            except OSError:
                warning = "无法保存 config.json，请检查 data 文件夹的写入权限。"
        return current, warning
