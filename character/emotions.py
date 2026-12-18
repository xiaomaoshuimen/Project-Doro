"""Doro 的八种情绪。聊天触发联动，时间只负责自然变化。"""
import json
from datetime import datetime, timezone
from math import sin, tau

from services import diagnostics, storage


BASELINE = {
    "开心": 35.0, "难过": 0.0, "生气": 0.0, "害羞": 0.0,
    "好奇": 30.0, "担心": 0.0, "无聊": 12.0, "期待": 18.0,
}
HALF_LIFE_HOURS = 2

# 外层是直接上升的情绪，内层是受影响的情绪及每增加 1 点带来的变化。
WEIGHTS = {
    "开心": {"期待": 0.2, "难过": -0.4, "无聊": -0.3},
    "难过": {"担心": 0.2, "开心": -0.3},
    "生气": {"难过": 0.2, "开心": -0.3},
    "害羞": {"开心": 0.2},
    "好奇": {"期待": 0.3, "无聊": -0.5},
    "担心": {"难过": 0.1, "开心": -0.2},
    "无聊": {"好奇": 0.2, "期待": -0.2},
    "期待": {"开心": 0.2, "好奇": 0.1, "无聊": -0.2},
}


def _limit(value):
    return max(0.0, min(100.0, value))


def apply_event(state, changes, *, praised=False, weights=None):
    """同一轮只传播直接增量。将来可以传入按性格和经历调整的权重表。"""
    if weights is None:
        weights = WEIGHTS
    direct = {key: _limit(value + changes.get(key, 0)) for key, value in state.items()}
    result = direct.copy()
    for source, value in direct.items():
        increase = value - state[source]
        if increase <= 0:
            continue
        for target, weight in weights.get(source, {}).items():
            if source == "害羞" and target == "开心" and not praised:
                continue
            result[target] += increase * weight
    return {key: _limit(value) for key, value in result.items()}


def _baseline(now):
    """缓慢的日内、跨日波动。相同时刻总得到相同结果，重启不会重抽。"""
    elapsed = now - datetime(2000, 1, 1, tzinfo=timezone.utc)
    phase = tau * elapsed.total_seconds() / 86400
    base = BASELINE.copy()
    base["开心"] += 2 * sin(phase) + sin(phase / 7)
    base["好奇"] += 3 * sin(phase * 2.5)
    base["期待"] += 2 * sin(phase / 1.5)
    return base


def _validate(state):
    if not isinstance(state, dict) or state.keys() != BASELINE.keys():
        raise ValueError("情绪字段不完整")
    for value in state.values():
        if type(value) not in (int, float) or not 0 <= value <= 100:
            raise ValueError("无效的情绪数值")


def read_state(root, now):
    """按实际经过的时间恢复，读取不改文件，不触发联动。"""
    try:
        content = (root / storage.EMOTIONS).read_text(encoding="utf-8")
    except FileNotFoundError:
        return _baseline(now)

    try:
        data = json.loads(content)
    except RecursionError as error:
        raise ValueError("情绪文件嵌套过深") from error
    if not isinstance(data, dict) or not isinstance(data.get("updated_at"), str):
        raise ValueError("情绪文件缺少时间")
    saved_at = datetime.fromisoformat(data["updated_at"])
    if saved_at.tzinfo is None:
        raise ValueError("情绪时间缺少时区")
    state = data.get("state")
    _validate(state)
    if now <= saved_at:
        return state

    # 只让上次偏离基线的部分逐渐消退，避免频繁读写叠加自然波动。
    hours = (now - saved_at).total_seconds() / 3600
    remaining = 0.5 ** (hours / HALF_LIFE_HOURS)
    old = _baseline(saved_at)
    new = _baseline(now)
    return {key: _limit(new[key] + (state[key] - old[key]) * remaining) for key in BASELINE}


def save_state(root, state, now):
    """只保存强度与时间，无消息原文。"""
    _validate(state)
    storage.save_json(root / storage.EMOTIONS, {"updated_at": now.isoformat(), "state": state})


def load_mood(root, now):
    try:
        return read_state(root, now)
    except (OSError, ValueError) as error:
        diagnostics.record("emotion", error)
        return None


def record_event(root, now, changes, *, praised=False, weights=None):
    """仅在成功聊天且有反应时更新，读取失败就保留原文件。"""
    if not changes:
        return
    state = load_mood(root, now)
    if state is not None:
        try:
            updated = apply_event(state, changes, praised=praised, weights=weights)
            save_state(root, updated, now)
        except (OSError, ValueError) as error:
            diagnostics.record("emotion", error)
