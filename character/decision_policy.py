"""本地选择下一件想做的事。外层先检查哪些事允许做，这里只比较候选项。"""
import random
from math import exp

from character.emotions import BASELINE
from character.needs import INITIAL


REASONS = {
    "主动交流": "有点想聊天，想找个合适的时机开口。",
    "自主思考": "想静静地把脑子里的点子理一理。",
    "回忆往事": "想回头看看以前的小事。",
    "自主探索": "好奇心冒出来了，想接触点新东西。",
    "自主创作": "想把零散的灵感拼起来试试。",
    "休息": "想歇一会儿，攒点精神。",
    "安静陪伴": "就想这样安安静静地陪一会儿。",
    "发呆": "想放空一会儿，让思绪随便飘飘。",
}
ACTIVITIES = tuple(REASONS)


def _utilities(v, mood, available, tendency, affinity):
    rest, social, explore, create, alone = (v[k] for k in ("休息", "社交", "探索", "创造", "独处"))
    curiosity = mood["好奇"] - BASELINE["好奇"]
    joy = mood["开心"] - BASELINE["开心"]
    anticipation = mood["期待"] - BASELINE["期待"]
    stress = max(mood["担心"], mood["难过"], mood["生气"])
    interest = affinity - 50
    # 还不能探索或创作时，可以先琢磨想法。选中思考也只代表想一想。
    thinking = explore * (.16 if "自主探索" in available else .32)
    thinking += create * (.15 if "自主创作" in available else .30)
    return {
        "主动交流": (19 + .75 * social - .25 * alone - .2 * rest + 1.4 * tendency
                 + .15 * (joy + anticipation) - .16 * mood["害羞"] - .14 * stress),
        "自主思考": (20 + thinking + .25 * alone - .2 * rest + .12 * interest
                 + .12 * curiosity + .08 * mood["无聊"]),
        "回忆往事": 19 + .28 * alone + .26 * social + .1 * mood["无聊"] + .15 * mood["难过"],
        "自主探索": 17 + .74 * explore - .2 * rest + .15 * interest + .18 * curiosity + .15 * mood["无聊"],
        "自主创作": 18 + .72 * create - .2 * rest + .14 * interest + .1 * curiosity + .14 * anticipation,
        "休息": 6 + .93 * rest + .09 * stress + .06 * alone,
        "安静陪伴": 33 + .24 * social + .06 * alone - .7 * tendency + .06 * mood["害羞"],
        "发呆": 29 + .35 * alone + .08 * rest + .08 * stress - .1 * curiosity,
    }


def _temperature(v, mood, tendency):
    """温度越高，越可能选到分数稍低的活动。疲倦、紧张、需求紧迫时收敛。"""
    lively = sum(mood[k] - BASELINE[k] for k in ("好奇", "开心", "期待"))
    tension = max(mood["担心"], mood["生气"], mood["难过"])
    urgency = max(0, max(v.values()) - 65)
    temperature = 11 + .04 * lively + .45 * tendency - .055 * v["休息"] - .06 * tension - .2 * urgency
    return min(18, max(3, temperature))


def _draw(scores, temperature, rng):
    """按分数差计算相对权重。最高分的权重固定为 1。"""
    best = max(scores.values())
    weights = {name: exp((score - best) / temperature) for name, score in scores.items()}
    draw = rng.random() * sum(weights.values())
    for name, weight in weights.items():
        draw -= weight
        if draw < 0:
            return name
    return next(reversed(weights))  # 浮点舍入时也只选已有候选。


def choose(values, mood, *, available, current="", focus=0, intentions=None, feedback=None,
           recent=(), tendency=0, affinity=50, rng=random):
    """返回选中的活动、可用项评分和简短原因。近期记录按完成顺序排列，最新在末尾。"""
    allowed = set(available).intersection(ACTIVITIES)
    if not allowed:
        raise ValueError("没有可选的活动")
    v = {k: (values or {}).get(k, base) for k, base in INITIAL.items()}
    mood = {k: (mood or {}).get(k, base) for k, base in BASELINE.items()}
    intentions, feedback = intentions or {}, feedback or {}
    base = _utilities(v, mood, allowed, tendency, affinity)
    last = tuple(recent)[-3:]
    scores = {}
    exhausted = v["休息"] >= 90 and "休息" in allowed
    for name in ACTIVITIES:
        if name not in allowed:
            continue
        inertia = .24 * focus if name == current else 0
        score = base[name] + inertia + .18 * intentions.get(name, 0) + 9 * feedback.get(name, 0)
        score -= 9 * last.count(name)
        scores[name] = min(99 if exhausted else 100, max(0, round(score)))

    if exhausted:
        scores["休息"] = 100
    scores = dict(sorted(scores.items(), key=lambda item: -item[1]))
    if exhausted:
        return "休息", scores, "已经很累了，先把精力恢复一点。"
    name = next(iter(scores)) if len(scores) == 1 else _draw(scores, _temperature(v, mood, tendency), rng)
    reason = REASONS[name]
    if name == current and focus >= 50:
        reason = "现在的状态挺合适，想再继续一会儿。"
    elif intentions.get(name, 0) >= 60:
        reason = "这个念头挺强烈的，想趁现在试试。"
    elif name == "自主思考":
        if mood["好奇"] >= 45:
            reason = "好奇心起来了，有些问题想多琢磨一下。"
        elif v["独处"] >= 50:
            reason = "这会儿想独处，正好理一理思绪。"
        elif v["创造"] > v["探索"]:
            reason = "有点想创作，先攒些灵感。"
        else:
            reason = "对新鲜事有点好奇，想顺着想想。"
    elif name == "发呆":
        reason = "给自己留一点什么都不用做的时间。"
    elif name == "安静陪伴":
        reason = "眼下没什么急事，不用急着开口。"
    elif name == "主动交流":
        reason = "有些话想分享，也想看看你方不方便。"
    elif name == "休息":
        reason = "先慢下来，待会儿再做别的事。"
    return name, scores, reason
