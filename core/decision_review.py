"""在已预留的联网思考机会里复盘一次。只发送固定标签和次数，只接受有限的建议。"""
import json
from datetime import timedelta

from services.billing import record_usage
from services.pricing import get_current_price
from time_system.session import parse_time


MAX_OUTPUT = 128
ACTIVITIES = {
    "主动交流": "分享想法", "自主思考": "独自想想", "回忆往事": "回想往事",
    "自主探索": "探索新东西", "自主创作": "动手创作", "休息": "歇一会儿",
    "安静陪伴": "安静地陪一会儿", "发呆": "发发呆", "聊天": "聊聊天",
}
TRIGGERS = ("重要经历", "反复出现", "明显落差", "意愿冲突", "重新考虑")
OUTCOMES = ("满意", "平常", "不合适")
INSTRUCTION = (
    "你是 Doro。根据活动、反思缘由、结果、出现次数（9 表示至少 9 次）这四项，"
    "为下次活动给出一项暂时的建议。考虑结果是否反复出现，避免因一次体验就下定论。"
    "可选优先考虑、维持节奏、稍后再试。信息不足时维持节奏。"
    '只返回 JSON {"choice":"选项"}，不输出推理过程，不编造经历或用户信息。'
)
SUGGESTIONS = {
    "优先考虑": ("下次时机合适，我想先{}。", 1),
    "维持节奏": ("想{}的时候，先按平时的节奏，再留意一下感受。", 0),
    "稍后再试": ("下次想{}时，可以先等等，换个时机再试。", -1),
}


def _labels(activity, trigger, outcome, repetitions):
    return (type(activity) is str and activity in ACTIVITIES
            and type(trigger) is str and trigger in TRIGGERS
            and type(outcome) is str and outcome in OUTCOMES
            and type(repetitions) is int and repetitions >= 0)


def request(activity, trigger, outcome, repetitions):
    """不接收聊天、窗口标题、意愿正文或模型生成的自由文本。"""
    if not _labels(activity, trigger, outcome, repetitions):
        raise ValueError("反思标签或次数无效")
    data = [activity, trigger, outcome, min(9, repetitions)]
    return [{"role": "system", "content": INSTRUCTION},
            {"role": "user", "content": json.dumps(data, ensure_ascii=False)}]


def generate(client, messages, model, now):
    """发送前再核对一次，拒绝拼接的上下文。无效回复也按实际返回的用量统计。"""
    try:
        activity, trigger, outcome, count = json.loads(messages[1]["content"])
        checked = request(activity, trigger, outcome, count)
    except (TypeError, ValueError, KeyError, IndexError, RecursionError):
        return None
    if messages != checked:
        return None

    price = get_current_price(now, model)
    result = client.with_options(max_retries=0, timeout=8).chat.completions.create(
        model=model, messages=checked, max_tokens=MAX_OUTPUT,
        response_format={"type": "json_object"}, extra_body={"thinking": {"type": "disabled"}},
    )
    record_usage(getattr(result, "usage", None), price)
    choices = getattr(result, "choices", None)
    if not choices or getattr(choices[0], "finish_reason", None) not in (None, "stop"):
        return None

    # 保留键值对以拒绝同一回复里的重复选择。界面文字完全由本地模板生成。
    content = getattr(getattr(choices[0], "message", None), "content", None)
    try:
        pairs = json.loads(content, object_pairs_hook=tuple)
    except (TypeError, ValueError, RecursionError):
        return None
    for choice, (template, adjustment) in SUGGESTIONS.items():
        if pairs == (("choice", choice),):
            return template.format(ACTIVITIES[activity]), adjustment
    return None


# 深度反思每天至多用一个已有思考名额。网络失败也保留冷却。
COOLDOWN = timedelta(hours=24)
MAX_COST = "0.02"


def initial():
    return dict(last=None, repetitions=0, pending=None, checked=None, suggestion=None)


def valid(data):
    if not isinstance(data, dict) or data.keys() != initial().keys():
        return False
    last, pending, suggestion = data["last"], data["pending"], data["suggestion"]
    return (
        type(data["repetitions"]) is int and 0 <= data["repetitions"] <= 9
        and (data["checked"] is None or parse_time(data["checked"]) is not None)
        and (last is None or (isinstance(last, list) and len(last) == 2
             and last[0] in ACTIVITIES and last[1] in OUTCOMES))
        and (pending is None or (isinstance(pending, dict) and pending.keys() == {"args", "at"}
             and parse_time(pending["at"]) and isinstance(pending["args"], list)
             and len(pending["args"]) == 4 and _labels(*pending["args"])))
        and (suggestion is None or (isinstance(suggestion, dict)
             and suggestion.keys() == {"activity", "choice", "at"} and parse_time(suggestion["at"])
             and suggestion["activity"] in ACTIVITIES and suggestion["choice"] in SUGGESTIONS))
    )


def target(name):
    return "主动交流" if name == "聊天" else name


def observe(data, weights, name, satisfaction, now, *, important=False, conflict=False):
    """只看已完成活动的结果。新建议先保留，体验支持后才影响长期权重。"""
    key = target(name)
    old = weights.get(key, 0)
    value = 2 * satisfaction - 1
    outcome = "满意" if value >= .25 else "不合适" if value <= -.25 else "平常"
    last = [name, outcome]
    count = min(9, data["repetitions"] + 1) if data["last"] == last else 1
    data.update(last=last, repetitions=count)
    reason = ""
    if important:
        reason = "重要经历"
    elif abs(old - value) >= .85:
        reason = "明显落差"
    elif conflict:
        reason = "意愿冲突"
    elif count >= 3 and outcome != "平常":
        reason = "反复出现"
    suggestion = data["suggestion"]
    if suggestion and target(suggestion["activity"]) == key and abs(value) >= .25:
        direction = SUGGESTIONS[suggestion["choice"]][1]
        if direction * value > 0:
            value = .7 * value + .3 * direction
        elif direction * value < 0:
            reason = "重新考虑"
        data["suggestion"] = None
    weights[key] = round(.86 * old + .14 * value, 5)
    if reason and (not data["pending"] or reason in ("重新考虑", "重要经历")):
        data["pending"] = dict(args=[name, reason, outcome, count], at=now.isoformat())


def ready(data, now):
    pending, checked = data["pending"], data["checked"]
    if checked and now - parse_time(checked) < COOLDOWN:
        return None
    if pending and timedelta(0) <= now - parse_time(pending["at"]) < COOLDOWN:
        return pending
    return None


def summary(data):
    suggestion = data["suggestion"]
    if not suggestion:
        return ""
    template, _ = SUGGESTIONS[suggestion["choice"]]
    return template.format(ACTIVITIES[suggestion["activity"]])
