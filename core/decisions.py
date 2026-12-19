"""Doro 的本地决策。时钟只改变意向，真正的联网和交付仍由原来的执行器把关。"""
import json
import random
import re
from datetime import date, timedelta
from functools import wraps
from math import ceil

from character import decision_policy, emotions, growth, intentions, interests, needs, personality, thoughts
from core import decision_review as review
from memory.long_term import load_memory
from services import config, diagnostics, storage
from time_system.session import parse_time


# 选中联网行为表示等待合适的机会，不在此处调用模型。
MINUTES = {"休息": 25, "安静陪伴": 15, "发呆": 6, "自主思考": 28, "主动交流": 12, "聊天": 3}
SUMMARIES = {
    "休息": "歇一会儿，给自己充充电。",
    "安静陪伴": "就在旁边安静地陪一会儿。",
    "发呆": "想放空一下，随便发发呆。",
    "自主思考": "想整理一点灵感，等合适的时机再想。",
    "主动交流": "有点想聊聊，先等合适的机会。",
    "聊天": "先留点时间，听你把话说完。",
}
WAITING = ("主动交流", "自主思考")
ASK_ACTIVITY = re.compile(r"(?:你|最近|刚才|现在|刚刚).{0,5}(?:在干[嘛吗啥]|在做什么|在忙什么|在想什么)")
ERRORS = (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError)


def _activity(name):
    return {"name": name, "left": MINUTES[name] * 60}


def _initial(now):
    return dict(version=1, updated=now.isoformat(), due=(now + timedelta(minutes=3)).isoformat(),
                active=_activity("安静陪伴"), paused=None, trigger="刚刚启动",
                reason="先看看现在的状态，慢慢找节奏。", scores={}, stages={}, mood={},
                available=[], items={}, weights={}, practice={}, recent=[], review=review.initial())


def _valid_activity(item):
    return (isinstance(item, dict) and item.keys() == {"name", "left"} and item["name"] in MINUTES
            and type(item["left"]) in (float, int) and 0 < item["left"] <= MINUTES[item["name"]] * 60)


def _valid(state, now):
    def numbers(table, keys, low=0, high=100):
        return (isinstance(table, dict) and table.keys() <= set(keys)
                and all(type(v) in (float, int) and low <= v <= high for v in table.values()))

    if not isinstance(state, dict) or state.keys() != _initial(now).keys():
        return False
    paused = state["paused"]
    return (type(state["version"]) is int and state["version"] == 1
            and parse_time(state["updated"]) and parse_time(state["due"])
            and _valid_activity(state["active"])
            and (paused is None or (isinstance(paused, dict) and paused.keys() == {"item", "until"}
                 and parse_time(paused["until"]) and _valid_activity(paused["item"])))
            and all(isinstance(state[k], str) and 0 < len(state[k]) <= 80 for k in ("trigger", "reason"))
            and numbers(state["scores"], MINUTES) and all(type(v) is int for v in state["scores"].values())
            and numbers(state["weights"], MINUTES, -1, 1)
            and numbers(state["mood"], emotions.BASELINE)
            and isinstance(state["available"], list) and set(state["available"]) <= MINUTES.keys()
            and isinstance(state["recent"], list) and len(state["recent"]) <= 3
            and set(state["recent"]) <= MINUTES.keys()
            and isinstance(state["stages"], dict) and state["stages"].keys() <= needs.INITIAL.keys()
            and all(v in ("正常", "渴望", "受挫", "适应") for v in state["stages"].values())
            and isinstance(state["practice"], dict) and state["practice"].keys() <= intentions.TITLES.keys()
            and all(isinstance(days, list) and 1 <= len(days) <= 3
                    and all(type(day) is int and 1 <= day <= date.max.toordinal() for day in days)
                    and days == sorted(set(days)) for days in state["practice"].values())
            and intentions.valid(state["items"]) and review.valid(state["review"]))


def _access(*, write=False, create=False, default=None):
    """与想法记录共用可重入锁。只在本地读写时持锁，网络等待期间释放。"""
    def wrap(operation):
        @wraps(operation)
        def run(root, now, *args, **kwargs):
            with thoughts.LOCK:
                try:
                    path = root / storage.DECISIONS
                    if path.is_symlink():
                        raise ValueError("决策记录不能是链接")
                    try:
                        raw = path.read_text(encoding="utf-8-sig")
                    except FileNotFoundError:
                        if not create:
                            return default
                        raw = None
                    state = _initial(now) if raw is None else json.loads(raw)
                    if not _valid(state, now):
                        raise ValueError("无法识别决策记录")
                    old = json.dumps(state) if write and raw else None
                    result = operation(state, root, now, *args, **kwargs)
                    if write and (old is None or old != json.dumps(state)):
                        if not _valid(state, now):
                            raise ValueError("无效的更新")
                        storage.save_json(path, state)
                    return result
                except ERRORS as error:
                    diagnostics.record("decisions", error)
                    return default
        return run
    return wrap


def _options(root, now, contact):
    from core.initiative import quiet
    options = ["安静陪伴", "休息", "发呆"]
    cfg = config.load_config(root)
    memory = load_memory(root / storage.MEMORIES, notify=False)
    if not memory or memory["mode"] == "暂停" or quiet(now, cfg["initiative"]):
        return options, 0, 50
    if cfg["initiative"]["enabled"] and contact:
        options.append("主动交流")
    tendency = 0
    if memory["mode"] == "自动" and cfg["thinking"]["mode"] != "暂停":
        try:
            tendency = thoughts._read(root)["reflection"]["tendency"]
            options.append("自主思考")
        except ERRORS as error:
            diagnostics.record("thoughts", error)
    profile = growth.load(root, create=False)
    affinity = max((interests.affinity(profile["interests"], k) for k in interests.PRESETS),
                   default=50) if profile else 50
    return options, tendency, affinity


def _focus(item):
    return 35 + 55 * (1 - item["left"] / (60 * MINUTES[item["name"]]))


def _pause(state, now):
    state["paused"] = {"item": state["active"], "until": (now + timedelta(hours=2)).isoformat()}


def _record(state, now, name, satisfaction, important=False):
    """计入实际完成的行为。聊天也能满足想交流的意愿，但不给主动发送增加次数。"""
    target = review.target(name)
    scores = state["scores"]
    conflict = any(other != target and score >= 70 and abs(score - scores.get(target, 0)) <= 6
                   for other, score in scores.items())
    # 一段真实的安静时间已经在需求时钟里计算过，不再扣一遍，也不为发呆触发联网。
    if name not in ("休息", "安静陪伴", "发呆"):
        review.observe(state["review"], state["weights"], name, satisfaction, now,
                       important=important, conflict=conflict)
        if satisfaction >= .5:
            intentions.support(state["practice"], target, now)
    state["recent"] = (state["recent"] + [target])[-3:]
    intentions.satisfy(state["items"], target)


def _choose(state, now, trigger, options, values, mood, tendency, affinity, rng):
    current = state["active"]
    paused = state["paused"]
    resume = paused and paused["item"]["name"] in options
    if resume:
        current = paused["item"]
    strengths = intentions.strengths(state["items"], now)
    # 尚未实现的创作、探索可以激发想法，不能在这里冒充完成了作品。
    strengths["自主思考"] = max(strengths.get("自主思考", 0),
                                  .65 * strengths.get("自主创作", 0), .65 * strengths.get("自主探索", 0))
    name, scores, reason = decision_policy.choose(
        values, mood, available=options, current=current["name"] if current["left"] > 0 else "",
        focus=_focus(current), intentions=strengths, feedback=state["weights"], recent=state["recent"],
        tendency=tendency, affinity=affinity, rng=rng)
    if resume and name == current["name"]:
        state.update(active=current, paused=None)
        reason = "现在时机合适，接着刚才的节奏。"
    elif state["active"]["name"] != name or state["active"]["left"] <= 0:
        state["active"] = _activity(name)
    state.update(scores=scores, reason=reason, trigger=trigger, mood=mood,
                 due=(now + timedelta(minutes=rng.randint(3, 15))).isoformat())


@_access(write=True, create=True)
def tick(state, root, now, need_state, *, offline=False, contact=False, rng=random):
    """每分钟检查触发条件。离线只处理过期，不补做行为，不累积成长。"""
    previous = parse_time(state["updated"])
    if now < previous or not need_state:
        return
    seconds = (now - previous).total_seconds()
    offline = offline or seconds > 300
    state["updated"] = now.isoformat()
    intentions.expire(state["items"], now)
    if state["paused"] and now >= parse_time(state["paused"]["until"]):
        state["paused"] = None
    data = state["review"]
    if data["pending"] and now - parse_time(data["pending"]["at"]) >= review.COOLDOWN:
        data["pending"] = None
    if data["suggestion"] and now - parse_time(data["suggestion"]["at"]) >= timedelta(days=7):
        data["suggestion"] = None
    options, tendency, affinity = _options(root, now, contact)
    values = need_state["values"]
    stages = {k: needs.stage(need_state, k) for k in values}
    mood = needs.current_mood(root, now) or emotions.BASELINE.copy()
    active = state["active"]
    name = active["name"]
    first = not state["stages"]
    if not offline:
        active["left"] -= seconds
    if not first and offline and seconds > 300:
        # 短暂重启保留进度，长时间离开后重新判断，无离线完成记录。
        state.update(active=_activity("安静陪伴"), paused=None)
        active = state["active"]
        name = active["name"]
    if name == "聊天" and active["left"] > 0:
        return

    trigger = ""
    if first:
        trigger = "刚刚启动"
    elif offline and seconds > 300:
        trigger = "重新见面"
    elif active["left"] <= 0:
        if name not in WAITING and name != "聊天":
            _record(state, now, name, .5)
        trigger = "活动结束" if name not in WAITING else "重新考虑"
    elif options != state["available"]:
        trigger = "可用时机变化"
    elif stages != state["stages"]:
        trigger = "需求阶段变化"
    elif any(abs(v - state["mood"].get(k, v)) >= 15 for k, v in mood.items()):
        trigger = "心情变化"
    elif now >= parse_time(state["due"]):
        trigger = "定时评估"
    if not trigger:
        return
    if not offline or first:
        intentions.consider(state["items"], now, values, mood, affinity, state["practice"])
    if name in WAITING and name not in options and active["left"] > 0:
        _pause(state, now)
    state.update(available=options, stages=stages)
    _choose(state, now, trigger, options, values, mood, tendency, affinity, rng)


@_access(write=True, default="")
def interrupt(state, root, now, text, importance):
    """始终优先回复。轻松短句允许保留专注，重要消息可以让之前的安排让位。"""
    current = state["active"]
    name = current["name"]
    cue = ""
    if ASK_ACTIVITY.search(text) and name != "聊天" and not personality.DISTRESS.search(text):
        cue = "对方问起你的近况。此刻的意向是「" + SUMMARIES[name] + "」仅自然提一句，别编造已经做过的事。"
    urgent = personality.DISTRESS.search(text) or importance >= 85
    if urgent:
        state["paused"] = None
    elif name != "聊天":
        if name in ("安静陪伴", "发呆") or (len(text) <= 14 and importance < 60 and _focus(current) >= 50):
            return cue
        _pause(state, now)
    state.update(active=_activity("聊天"), trigger="收到消息", scores={},
                 reason="你说的事情更要紧，先专心听。" if urgent else "刚才的事可以稍后再继续。",
                 updated=max(now, parse_time(state["updated"])).isoformat(),
                 due=(now + timedelta(minutes=3)).isoformat())
    return cue


@_access(write=True)
def complete(state, root, now, name, *, satisfaction=.5, important=False, idea=False, curious=False):
    if name not in (*WAITING, "聊天") or now < parse_time(state["updated"]):
        return
    _record(state, now, name, satisfaction, important)
    if idea:
        intentions.support(state["practice"], "自主创作", now)
    if curious:
        intentions.support(state["practice"], "自主探索", now)
    if state["active"]["name"] == name and name in WAITING:
        state.update(active=_activity("安静陪伴"), trigger="活动完成", updated=now.isoformat(),
                     due=now.isoformat(), reason="刚忙完，想歇一小会儿。", scores={})
    if name == "聊天" and state["paused"] and state["paused"]["item"]["name"] == "主动交流":
        state["paused"] = None


@_access(default=False)
def permits(state, root, now, name):
    """桌宠的执行器另有冷却、费用、隐私和送达检查。此处只能否决，不能绕过。"""
    elapsed = (now - parse_time(state["updated"])).total_seconds()
    return (state["active"]["name"] == name and name in state["available"]
            and 0 <= elapsed < min(state["active"]["left"], 300))


@_access(write=True)
def clear_pending(state, root, now, *, reset_growth=False):
    """删除或切换对话后不再复盘旧事件，清空兴趣时一并重置行为偏好。"""
    checked = state["review"]["checked"]
    state["review"] = dict(review.initial(), checked=checked)
    if reset_growth:
        state.update(items={}, weights={}, practice={}, recent=[], paused=None, due=now.isoformat())


@_access()
def snapshot(state, root, now, page):
    name = state["active"]["name"]
    paused = state["paused"]
    pending = paused["item"]["name"] if paused and parse_time(paused["until"]) > now else ""
    if page == "intentions":
        return intentions.snapshot(state["items"], now, name, pending, state["available"])
    due = min(parse_time(state["due"]), parse_time(state["updated"]) +
              timedelta(seconds=state["active"]["left"]))
    minutes = ceil((due - now).total_seconds() / 60)
    names = list(state["scores"])[:4]
    if name in state["scores"] and name not in names:
        names[-1] = name
    candidates = [dict(name=k, score=state["scores"][k]) for k in names]
    return dict(summary=SUMMARIES[name], activity=name, paused=pending, candidates=candidates,
                trigger=state["trigger"], reason=state["reason"], reflection=review.summary(state["review"]),
                next=f"约 {minutes} 分钟后" if minutes > 0 else "即将评估")


@_access()
def due_review(state, root, now):
    return review.ready(state["review"], now)


@_access(write=True, default=False)
def reserve_review(state, root, now, pending):
    data = state["review"]
    if not pending or pending != review.ready(data, now):
        return False
    data.update(checked=now.isoformat(), pending=None)
    return True


@_access(write=True, default=False)
def remember_review(state, root, now, started, pending, result):
    data = state["review"]
    if data["checked"] != started.isoformat() or now < started or not result:
        return False
    name = pending["args"][0]
    for choice, (template, direction) in review.SUGGESTIONS.items():
        if result == (template.format(review.ACTIVITIES[name]), direction):
            data["suggestion"] = dict(activity=name, choice=choice, at=now.isoformat())
            return True
    return False
