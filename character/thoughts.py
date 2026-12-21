"""待分享的短想法与表达欲。只保存话题、摘要和来源指纹，不保存额外的聊天副本。"""
import hashlib
import json
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from threading import RLock

from character import expression, needs, personality, reflection
from memory import lifecycle, topics
from memory.conversations import recent_turns
from memory.long_term import PRIVATE
from memory.prompt import parse_idea
from services import diagnostics, storage
from time_system.session import parse_time


LOCK = RLock()
MAX_IDEAS = 5
MAX_DAILY = 15


def initial():
    return {"version": 1, "scope": "", "previous": None, "items": [], "shared": [],
            "reflection": reflection.new_state(), "attempt": None}


def fingerprint(*values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()[:24]


def _valid(item):
    if not isinstance(item, dict):
        return False
    note = parse_idea({key: item.get(key) for key in ("idea", "importance")})
    return (note and note["idea"] == item["idea"] and topics.valid_name(item.get("topic"))
            and parse_time(item.get("at")) and type(item.get("anchor")) is int
            and item["anchor"] >= -1 and isinstance(item.get("source"), str)
            and len(item["source"]) == 24)


def _read(root):
    try:
        state = json.loads((root / storage.THOUGHTS).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return initial()
    if (not isinstance(state, dict) or state.keys() != initial().keys() or state["version"] != 1
            or not isinstance(state["scope"], str) or not reflection.valid(state["reflection"])
            or not isinstance(state["items"], list) or len(state["items"]) > MAX_IDEAS
            or not all(_valid(i) for i in state["items"])
            or not isinstance(state["shared"], list) or len(state["shared"]) > 24
            or not all(isinstance(i, str) and reflection.SOURCE.fullmatch(i) for i in state["shared"])):
        raise ValueError("想法记录格式异常")
    prev = state["previous"]
    if prev is not None and (
            not isinstance(prev, dict) or not parse_time(prev.get("at"))
            or type(prev.get("score")) is not int or not 0 <= prev["score"] <= 100
            or not (prev.get("topic") == "" or topics.valid_name(prev.get("topic")))):
        raise ValueError("表达记录异常")
    attempt = state["attempt"]
    if attempt is not None and (
            not isinstance(attempt, dict) or not parse_time(attempt.get("at"))
            or type(attempt.get("count")) is not int or not 1 <= attempt["count"] <= MAX_DAILY
            or type(attempt.get("paid")) is not int or not 0 <= attempt["paid"] <= attempt["count"]
            or type(attempt.get("reserved")) not in (float, int) or not 0 <= attempt["reserved"] <= 10):
        raise ValueError("思考次数或预算异常")
    return state


def remaining_exploration(root, now, rules):
    """只读取余额。发请求前仍需持锁预留，期间其他任务可能用掉预算。"""
    with LOCK:
        prior = _read(root)["attempt"]
        count, reserved = 0, 0
        if prior and parse_time(prior["at"]).date() >= now.date():
            count, reserved = prior["count"], prior["reserved"]
        return (rules["daily_limit"] - count,
                Decimal(str(rules["daily_budget"])) - Decimal(str(reserved)))


def reserve_exploration(root, now, rules, cost):
    """浏览与自主思考共用次数和预算，绝不把网页内容放进想法文件。"""
    with LOCK:
        state = _read(root)
        prior = state["attempt"]
        if prior and parse_time(prior["at"]) > now:
            return False
        if not prior or parse_time(prior["at"]).date() != now.date():
            prior = dict(count=0, paid=0, reserved=0)
        total = Decimal(str(prior["reserved"])) + cost
        if prior["count"] >= rules["daily_limit"] or total > Decimal(str(rules["daily_budget"])):
            return False
        state["attempt"] = dict(at=now.isoformat(), count=prior["count"] + 1,
                                paid=prior["paid"] + 1, reserved=float(total))
        save(root, state)
        return True


def save(root, state):
    storage.save_json(root / storage.THOUGHTS, state)


def clear(root, *, reset_growth=False, closed=None):
    """切换对话、清空记录等操作不能重置当天已用次数和费用。"""
    from core import decisions
    from time_system.network_clock import beijing_now
    with LOCK:
        decisions.clear_pending(root, beijing_now(), reset_growth=reset_growth)
        try:
            if not (root / storage.THOUGHTS).exists():
                return True
            state = _read(root)
            if closed:
                labels = topics.detect({}, closed.text)
                state["items"] = [i for i in state["items"]
                                  if i["anchor"] != closed.root and i["topic"] not in labels]
            else:
                state.update(items=[], shared=[], previous=None, scope="")
            if reset_growth:
                state["reflection"] = reflection.new_state()
            save(root, state)
            return True
        except (ValueError, OSError, RecursionError) as error:
            diagnostics.record("thoughts", error)
            return False


def weight(item, now):
    hours = (now - parse_time(item["at"])).total_seconds() / 3600
    lifetime = 4 + 0.68 * item["importance"]
    return (item["importance"] * (1 - hours / lifetime)) if 0 <= hours < lifetime else 0


def remember(state, note, topic, anchor, source, now):
    """一件事只保留一个角度。重要性随时间减弱，最多保留三天。"""
    note = parse_idea(note)
    if not note or note["importance"] < 35 or not topics.valid_name(topic):
        return
    items = state["items"]
    if fingerprint(note["idea"]) in state["shared"] or any(i["idea"] == note["idea"] for i in items):
        return
    entry = dict(note, at=now.isoformat(), topic=topic, anchor=anchor, source=source)
    if any(i["source"] == source and weight(i, now) >= note["importance"] for i in items):
        return
    candidates = [i for i in items if i["source"] != source] + [entry]
    state["items"] = sorted(candidates, key=lambda i: weight(i, now), reverse=True)[:MAX_IDEAS]
    return entry in state["items"]


def consume(state, item):
    """只留最近分享过的摘要指纹，防止同一句联想反复出现。"""
    if item in state["items"]:
        state["items"].remove(item)
        state["shared"] = (state["shared"] + [fingerprint(item["idea"])])[-24:]


def allowed(text):
    return (lifecycle.signal(text) == "活跃" and not lifecycle.is_greeting(text)
            and not lifecycle.playful(text) and not PRIVATE.search(text)
            and not topics.NO_TRACK.search(text) and not personality.DISTRESS.search(text)
            and not personality.BOUNDARY.search(text) and not personality.TIRED.search(text)
            and not lifecycle.VENT.search(text) and not personality.FORMAL.search(text))


def load(root, book, memory, profile, now):
    """每次引用都核对范围、原始对话和话题状态。来源被删、过期、翻篇就不再召回。"""
    state = _read(root)
    active = memory and memory["mode"] == "自动" and profile is not None
    scope = fingerprint(book["active"], memory["start"]) if active else ""
    if not scope or state["scope"] != scope:
        state.update(scope=scope, items=[], shared=[], previous=None)
        return state
    if not state["items"]:
        return state
    rows = recent_turns(book, memory, 64)
    recent = lifecycle.reviewed(rows)
    heads = {t.root: t for _, t in recent}

    def available(item):
        if not weight(item, now) or topics.blocked(profile["topics"], item["topic"]):
            return False
        if any(topics.blocked(profile["topics"], name) for name in topics.detect({}, item["idea"])):
            return False
        if item["anchor"] == -1:
            return True
        head = heads.get(item["anchor"])
        return (head is not None and head.status(now, profile) not in ("结束", "封存")
                and any(row["pos"] == head.root for row, _ in recent))

    valid = [i for i in state["items"] if available(i)]
    if len(valid) < len(state["items"]):
        state["items"] = valid
        save(root, state)
    return state


@dataclass
class Plan:
    score: int
    topic: str
    propose: bool = False
    candidate: dict | None = None
    style: str = ""
    tendency: int = 0


def plan(root, book, memory, profile, now, rows, text, mood, focus, mode):
    names = topics.detect({}, text)
    state = initial()
    with LOCK:
        try:
            state = load(root, book, memory, profile, now)
        except (OSError, ValueError, RecursionError) as error:
            diagnostics.record("thoughts", error)
    can_share = (mode != "暂停" and state["scope"] and allowed(text) and not focus.avoid
                 and not expression.BRIEF.search(text))
    if can_share and not names and rows and (expression.ENGAGED.search(text) or lifecycle.REOPEN.search(text)):
        last = lifecycle.read_turn(rows[-1])
        if last.status(now, profile) == "活跃" and last.kind != "玩笑":
            names = topics.detect({}, last.text)
    choice = None
    if can_share and names:
        matching = [i for i in state["items"] if i["topic"] in names]
        choice = max(matching, key=lambda i: weight(i, now), default=None)
    habits = state["reflection"] if state["scope"] else reflection.new_state()
    tendency = reflection.tendency(habits)
    score = expression.assess(text, now, rows, mood, profile, focus, previous=state["previous"],
                              pending=bool(choice), tendency=tendency + needs.expression_bias(root, now))
    return Plan(score, names[0] if names else "",
                bool(can_share and names and not choice and score >= 25),
                choice if score >= 35 else None, reflection.hint(habits), tendency)


def finish(root, book, memory, profile, now, plan, topic, reply, note):
    """完整回复后再更新表达欲。仅在新想法真正入库时返回 True。"""
    if not plan or not memory or memory["mode"] != "自动" or profile is None:
        return False
    with LOCK:
        try:
            created = False
            state = load(root, book, memory, profile, now)
            state["previous"] = expression.released(plan.score, reply, now, plan.topic)
            if topic.state in ("结束", "封存") and not lifecycle.is_greeting(topic.text):
                labels = set(topics.detect({}, topic.text))
                if not labels:
                    rows = recent_turns(book, memory, 2)
                    if len(rows) == 2:
                        labels.update(topics.detect({}, rows[0]["user"]))
                state["items"] = [i for i in state["items"]
                                  if i["anchor"] != topic.root and i["topic"] not in labels]
            elif plan.candidate and note == {"shared": True}:
                consume(state, plan.candidate)
            elif (plan.propose and topic.state == "活跃" and topic.kind != "玩笑"
                  and note and note.get("idea") and note["idea"] not in reply):
                source = fingerprint(state["scope"], topic.root)
                created = remember(state, note, plan.topic, topic.root, source, now)
            save(root, state)
            return bool(created)
        except (OSError, ValueError, RecursionError) as error:
            diagnostics.record("thoughts", error)
            return False
