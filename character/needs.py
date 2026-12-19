"""Doro 的五种需求。按真实经过的时间更新，只接收已经完成的活动，不调用模型。"""
import json
from datetime import timedelta
from math import cos, log2, sin, tau
from threading import RLock

from character import emotions
from services import diagnostics, storage
from time_system.network_clock import BEIJING
from time_system.session import parse_time


INITIAL = {"休息": 24, "社交": 40, "探索": 52, "创造": 34, "独处": 20}
# 安静下来时，当前值与目标值之间的差距减半需要多少小时。
HALF_LIFE = {"休息": 1.8, "社交": 4, "探索": 5, "创造": 7, "独处": 1.5}
OFFLINE = {"休息": 12, "社交": 58, "探索": 54, "创造": 42, "独处": 12}
WANT = 60
FRUSTRATED_HOURS = 3
ADAPTED_HOURS = 12

# 负数表示满足，正数表示付出精力或引发另一种需求。每次只传播一层。
EFFECTS = {
    "聊天": {"社交": -12, "独处": 5, "休息": 3},
    "分享": {"社交": -4, "创造": -3, "休息": 1},
    "思考": {"独处": -6, "探索": -8, "创造": -5, "休息": 3, "社交": 2},
    "探索": {"探索": -22, "创造": 8, "社交": 4, "休息": 5},
    "创作": {"创造": -24, "独处": -8, "探索": -5, "休息": 6, "社交": 3},
    "独处": {"独处": -20, "休息": -6, "探索": 3},
    "休息": {"休息": -28, "独处": -8},
}
_LOCK = RLock()


def initial(now):
    return {
        "version": 1, "updated_at": now.isoformat(), "values": INITIAL.copy(),
        "unmet_hours": dict.fromkeys(INITIAL, 0.0),
        "feedback": dict.fromkeys(EFFECTS, 0.0),
    }


def _bounded(value, low=0, high=100):
    return min(high, max(low, value))


def _number(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def _validate(state):
    if (not isinstance(state, dict) or state.keys() != {"version", "updated_at", "values",
                                                       "unmet_hours", "feedback"}
            or type(state["version"]) is not int or state["version"] != 1
            or not parse_time(state["updated_at"])):
        raise ValueError("需求文件格式无效")
    for field, keys, low, high in (("values", INITIAL, 0, 100),
                                  ("unmet_hours", INITIAL, 0, ADAPTED_HOURS),
                                  ("feedback", EFFECTS, -1, 1)):
        group = state[field]
        if (not isinstance(group, dict) or group.keys() != keys.keys()
                or not all(_number(v, low, high) for v in group.values())):
            raise ValueError("需求数值无效")


def stage(state, name):
    if state["values"][name] < WANT:
        return "正常"
    hours = state["unmet_hours"][name]
    if hours + 1e-8 >= ADAPTED_HOURS:
        return "适应"
    return "受挫" if hours + 1e-8 >= FRUSTRATED_HOURS else "渴望"


def _targets(state, now, mood):
    """情绪、昼夜和习得的偏好轻微改变增长方向。重复查询不会重新抽取随机数。"""
    phase = tau * (now.hour + now.minute / 60) / 24
    wave = 2 * sin(phase * 3 + now.toordinal() * .8)
    feelings = {k: (mood or {}).get(k, base) - base for k, base in emotions.BASELINE.items()}
    curiosity = feelings["好奇"]
    tension = max(feelings["担心"], feelings["生气"], feelings["难过"])
    habits = state["feedback"]
    values = state["values"]
    return {
        "休息": 32 + 14 * cos(phase) + wave + .1 * tension,
        "社交": 82 + .13 * feelings["开心"] + .1 * feelings["期待"] + 6 * habits["聊天"] - wave,
        "探索": 78 + .2 * curiosity + 5 * habits["探索"] + 3 * habits["思考"] + wave,
        "创造": 64 + .12 * curiosity + .13 * values["探索"] + 6 * habits["创作"] - wave,
        "独处": 14 + .2 * tension + .18 * values["休息"] + 5 * habits["独处"] + wave,
    }


def _step(state, now, hours, mood, offline):
    targets = OFFLINE if offline else _targets(state, now, mood)
    for name, value in state["values"].items():
        age = state["unmet_hours"][name]
        target = _bounded(targets[name], 0, 95)
        if not offline:
            # 长期没有满足时逐渐适应，不会一直涨到满格，也不把适应当成一次行动。
            relief = _bounded((age - FRUSTRATED_HOURS) / (ADAPTED_HOURS - FRUSTRATED_HOURS), 0, 1)
            target -= max(0, target - 63) * .9 * relief
        remaining = .5 ** (hours / HALF_LIFE[name])
        new = target + (value - target) * remaining
        state["values"][name] = new
        if new < WANT:
            age = 0
        elif offline:
            # 重启本身不会让已适应的需求变回受挫。离线期间不增加压力。
            if age + 1e-8 < ADAPTED_HOURS:
                age *= .5 ** (hours / 4)
        elif value >= WANT:
            age += hours
        elif target > WANT:
            # 跨过阈值时只累计越过后的时间，避免用查询次数代替持续时长。
            crossed = HALF_LIFE[name] * log2((target - value) / (target - WANT))
            age = max(0, hours - crossed)
        state["unmet_hours"][name] = _bounded(age, 0, ADAPTED_HOURS)
    for action in EFFECTS:
        state["feedback"][action] *= .5 ** (hours / (24 * 30))


def advance(state, now, *, mood=None, offline=False):
    """按经过时间推进，处理校时回拨、挂起和长期离线。不会按离线分钟数补跑。"""
    last = parse_time(state["updated_at"])
    now = now.astimezone(BEIJING)
    if now <= last:
        return
    if offline:
        _step(state, now, (now - last).total_seconds() / 3600, None, True)
    else:
        # 正常每分钟一次。大跨度模拟按小段积分，最远只精算最后两天。
        if now - last > timedelta(days=2):
            hours = (now - last).total_seconds() / 3600 - 48
            _step(state, now, hours, mood, False)
            last = now - timedelta(days=2)
        while last < now:
            stop = last + min(timedelta(minutes=5), now - last)
            _step(state, stop, (stop - last).total_seconds() / 3600, mood, False)
            last = stop
    state["updated_at"] = now.isoformat()


def apply_activity(state, activity, *, satisfaction=.5, affinity=50, tendency=0, new_idea=False):
    """已完成行为的统一反馈接口。满意度 0～1、兴趣 0～100、表达习惯 -5～5。"""
    if (activity not in EFFECTS or not _number(satisfaction, 0, 1)
            or not _number(affinity, 0, 100) or not _number(tendency, -5, 5)):
        raise ValueError("无效的活动反馈")
    values = state["values"]
    effect = EFFECTS[activity].copy()
    interest = (affinity - 50) / 50
    if activity == "聊天":
        effect["社交"] -= tendency * .3
        effect["独处"] -= tendency * .25
        if interest > 0:
            effect["探索"] = 4 * interest
            effect["创造"] = 2 * interest
        if new_idea:
            effect["创造"] = -5
    # 久未交流时，独立完成的活动也能带来一些满足。只在活动确实发生时结算。
    if activity in ("思考", "探索", "创作") and stage(state, "社交") in ("受挫", "适应"):
        effect["社交"] = -3 - 1.5 * state["feedback"][activity]
    benefit = .65 + .7 * satisfaction + .1 * interest
    for name, amount in effect.items():
        # 连续活动的边际变化逐渐缩小，避免短时间内反复聊天把数值推到极端。
        if amount < 0:
            change = amount * benefit * (.25 + .75 * values[name] / 100)
        else:
            change = amount * (1 - values[name] / 100)
        values[name] = _bounded(values[name] + change)
        if values[name] < WANT:
            state["unmet_hours"][name] = 0
        elif change < 0 and stage(state, name) != "适应":
            state["unmet_hours"][name] *= .75
    old = state["feedback"][activity]
    state["feedback"][activity] = .92 * old + .08 * (2 * satisfaction - 1)


def _load(root, now):
    path = root / storage.NEEDS
    if path.is_symlink():
        raise ValueError("需求文件不能是链接")
    try:
        state = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return initial(now)
    _validate(state)
    return state


def _update(root, now, *, save=False, offline=None, activity=None, mood=None, **feedback):
    # 计时线程、聊天和独处任务均走同一把锁。查询也按当前时间计算，但不写入。
    with _LOCK:
        try:
            path = root / storage.NEEDS
            state = _load(root, now)
            last = parse_time(state["updated_at"])
            if offline is None:
                offline = now - last > timedelta(minutes=5)
            if mood is None and now > last and not offline:
                mood = emotions.load_mood(root, now)
            advance(state, now, mood=mood, offline=offline)
            if activity:
                apply_activity(state, activity, **feedback)
            if save and (activity or now > last or not path.exists()):
                _validate(state)
                storage.save_json(path, state)
            return state
        except (OSError, ValueError, RecursionError, OverflowError) as error:
            diagnostics.record("needs", error)
            return None


def tick(root, now, *, offline=False):
    return _update(root, now, save=True, offline=offline)


def record(root, now, activity, **feedback):
    return _update(root, now, save=True, activity=activity, **feedback)


def satisfaction(changes):
    """用已有的直接情绪估计反馈，平静或没有信息时取中性值。"""
    pleasant = max(0, *(changes.get(k, 0) for k in ("开心", "好奇", "期待")))
    unpleasant = max(0, *(changes.get(k, 0) for k in ("无聊", "生气", "担心", "难过")))
    return _bounded(.5 + (pleasant - unpleasant) / 50, 0, 1)


def current_mood(root, now):
    """短暂受挫时略有些无聊。影响只叠加在当下，不反复写回情绪文件。"""
    mood = emotions.load_mood(root, now)
    state = _update(root, now, mood=mood)
    if state and mood:
        frustrated = sum(stage(state, k) == "受挫" for k in INITIAL)
        if frustrated:
            mood = dict(mood, 无聊=_bounded(mood["无聊"] + min(4, 2 * frustrated)))
    return mood


def expression_bias(root, now):
    """适应期可以转向独处，不持续提高表达欲。原有倾听、简答和边界规则优先。"""
    state = _update(root, now)
    if not state:
        return 0
    v = state["values"]
    social = max(0, v["社交"] - 45) if stage(state, "社交") != "适应" else 0
    inspiration = max((max(0, v[k] - WANT) for k in ("探索", "创造")
                       if stage(state, k) != "适应"), default=0)
    quiet = max(0, max(v["独处"], v["休息"]) - 45)
    return round(_bounded((social + .5 * inspiration - quiet) / 10, -5, 5))


def wants_quiet(root, now):
    """只约束主动问候，用户发来的消息始终照常处理。"""
    state = _update(root, now)
    if not state:
        return False
    v = state["values"]
    return v["休息"] >= 80 or v["独处"] >= max(75, v["社交"])


def _summary(state):
    main = max(INITIAL, key=state["values"].get)
    if stage(state, main) == "适应":
        return "最近在慢慢调整自己的节奏。"
    if state["values"][main] < 50:
        return "各种需求都挺平稳，顺其自然就好。"
    return {
        "休息": "想歇一会儿，给自己充充电。",
        "社交": "有点想聊聊天，等合适的时候再说。",
        "探索": "有点好奇，想探索些新东西。",
        "创造": "有点想把零散的灵感凑到一起。",
        "独处": "现在想安静一会儿，慢慢放松。",
    }[main]


def snapshot(root, now):
    state = _update(root, now)
    if state is None:
        return None
    items = [{"name": key, "value": int(state["values"][key]), "stage": stage(state, key)}
             for key in INITIAL]
    return {"items": items, "summary": _summary(state)}
