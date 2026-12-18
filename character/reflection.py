"""一次想法对心情、兴趣和表达习惯的有限影响。状态中不保留原话。"""
import re
from datetime import date, datetime

from character import emotions, interests
from memory import topics

SOURCE = re.compile(r"[0-9a-f]{24}")
STRENGTH = (3, 1.5, 0.75)
DAILY_LIMIT = 4
MAX_SOURCES = 128  # 即使每天用满，也覆盖最近一个月
EVIDENCE_DAYS = 7
LIVELY = {"开心", "期待", "好奇"}
QUIET = {"害羞", "难过", "担心"}


def new_state():
    return {"day": 0, "count": 0, "seen": {}, "sampled": False, "evidence": 0, "tendency": 0}


def valid(state):
    if not isinstance(state, dict) or state.keys() != new_state().keys():
        return False
    seen = state["seen"]
    return (
        type(state["day"]) is int and 0 <= state["day"] <= date.max.toordinal()
        and type(state["count"]) is int and 0 <= state["count"] <= DAILY_LIMIT
        and type(state["sampled"]) is bool
        and type(state["evidence"]) is int and abs(state["evidence"]) < EVIDENCE_DAYS
        and type(state["tendency"]) is int and abs(state["tendency"]) <= 5
        and isinstance(seen, dict) and len(seen) <= MAX_SOURCES
        and all(isinstance(key, str) and SOURCE.fullmatch(key) and type(n) is int
                and 1 <= n <= len(STRENGTH) for key, n in seen.items())
    )


def tendency(state):
    return state["tendency"]


def hint(state):
    if tendency(state) > 0:
        return "跟熟人聊天时，偶尔会主动分享一个自己的小发现。"
    if tendency(state) < 0:
        return "跟熟人聊天时，更习惯先听一会儿，再温柔地说出自己的想法。"
    return ""


def _learn(state, profile, day, topic, emotion, grounded):
    """兴趣只能轻微调整。表达习惯还需要近期真实交流的支持，每天最多采样一次。"""
    row = profile["topics"].get(topic)
    recent = grounded and row and 0 <= day - datetime.fromisoformat(row["last"]).toordinal() <= 7
    item = profile["interests"].get(topic)
    if (emotion in LIVELY and item and interests._established(topic, item)
            and item["last_day"] <= day):
        # 不调用 interests.update，避免把联想算成新的真实互动。
        item["curiosity"] += (100 - item["curiosity"]) * 0.002
        if recent:
            item["liking"] += (100 - item["liking"]) * 0.002

    if recent and not state["sampled"] and emotion in LIVELY | QUIET:
        state["sampled"] = True
        state["evidence"] += 1 if emotion in LIVELY else -1
        if abs(state["evidence"]) == EVIDENCE_DAYS:
            step = state["evidence"] // EVIDENCE_DAYS
            state["tendency"] = min(5, max(-5, tendency(state) + step))
            state["evidence"] = 0


def apply(state, profile, now, source, topic, emotion, *, grounded=False):
    """原地更新状态和兴趣，返回给 emotions.record_event 的微小变化。平静时无需更新。"""
    day = now.date().toordinal()
    if (not valid(state) or day < state["day"] or not isinstance(source, str)
            or not SOURCE.fullmatch(source) or not topics.valid_name(topic)
            or not isinstance(emotion, str) or emotion not in emotions.BASELINE
            or (profile and topics.blocked(profile["topics"], topic))):
        return {}
    seen = state["seen"]
    visits = seen.get(source, 0)
    if visits >= len(STRENGTH):
        return {}
    if day > state["day"]:
        state.update(day=day, count=0, sampled=False)
    if state["count"] >= DAILY_LIMIT:
        return {}
    state["count"] += 1
    seen[source] = visits + 1
    if len(seen) > MAX_SOURCES:
        del seen[next(iter(seen))]
    # 同一件事即便下次引发不同心情，也不重复影响长期成长。
    if not visits and profile:
        _learn(state, profile, day, topic, emotion, grounded)
    return {emotion: STRENGTH[visits]}
