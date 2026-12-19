"""Doro 的长期兴趣。一天内同一话题只取最强的两种感受，重复提及只影响话题热度。"""
import random
from datetime import date

from memory.topics import valid_name


PRESETS = {
    "探索新事物": (70, 90), "音乐": (40, 80), "写日记": (50, 80), "绘画": (20, 70),
    "游戏": (10, 80), "阅读": (20, 70), "科学技术": (10, 60), "运动": (10, 60),
}
# 相近的兴趣提供起点，之后各自发展。用户关心的事务不自动变成爱好。
PARENTS = {
    "钢琴": "音乐", "吉他": "音乐", "小说": "阅读",
    "编程": "科学技术", "人工智能": "科学技术", "机器人": "科学技术",
    "篮球": "运动", "足球": "运动", "羽毛球": "运动", "跑步": "运动",
    "游泳": "运动", "骑行": "运动",
}
EVENTS = {"考试", "毕业", "论文", "项目", "工作", "面试"}
SCORES = ("liking", "dislike", "curiosity", "familiarity")


def _entry(start):
    return {
        "start": start, "liking": start, "dislike": 0, "curiosity": 50, "familiarity": 0,
        "last_day": 0, "days": 0, "feeling_days": 0, "positive": 0, "negative": 0,
    }


def initial():
    """仅第一次建立档案时抽取。"""
    return {name: _entry(random.randint(low, high)) for name, (low, high) in PRESETS.items()}


def reset(state):
    """清除相处中形成的偏好，保留最初的随机起点。"""
    original = {name: _entry(state[name]["start"]) for name in PRESETS}
    state.clear()
    state.update(original)


def _number(value, limit):
    return type(value) in (int, float) and 0 <= value <= limit


def validate(state):
    if not isinstance(state, dict) or not PRESETS.keys() <= state.keys():
        return False
    for name, item in state.items():
        if not valid_name(name) or name in EVENTS:
            return False
        if not isinstance(item, dict) or item.keys() != _entry(0).keys():
            return False
        low, high = PRESETS.get(name, (0, 100))
        if type(item["start"]) is not int or not low <= item["start"] <= high:
            return False
        if not all(_number(item[key], 100) for key in SCORES):
            return False
        if not all(_number(item[key], 1) for key in ("positive", "negative")):
            return False
        if any(type(item[key]) is not int for key in ("last_day", "days", "feeling_days")):
            return False
        if not 0 <= item["feeling_days"] <= item["days"] <= item["last_day"] <= date.max.toordinal():
            return False
    return True


def _advance_day(item, day):
    item["last_day"] = day
    item["days"] += 1
    item["positive"] = item["negative"] = 0
    # 越熟悉，新增的熟悉感越少。旧感受缓慢变淡，保留各自的起点。
    item["familiarity"] += 0.08 * (100 - item["familiarity"])
    item["curiosity"] *= 0.99
    item["liking"] += 0.01 * (item["start"] - item["liking"])
    item["dislike"] *= 0.99


def update(state, names, now, positive=0, negative=0, *, shared=None):
    """共同兴趣只轻微放大 Doro 自己已有的正面反应，沿用每天的上限。"""
    if not _number(positive, 1) or not _number(negative, 1):
        return
    day = now.date().toordinal()
    for name in names:
        if not valid_name(name) or name in EVENTS:
            continue
        if name not in state:
            parent = state.get(PARENTS.get(name))
            state[name] = _entry(parent["start"] if parent else 50)
        item = state[name]
        if day < item["last_day"]:
            continue
        if day > item["last_day"]:
            _advance_day(item, day)

        # 同一天重启或连发消息都不会重复计算。两种感受独立积累，可以同时存在。
        if max(positive, negative) > 0 and not (item["positive"] or item["negative"]):
            item["feeling_days"] += 1
        gain = max(0, positive - item["positive"])
        loss = max(0, negative - item["negative"])
        item["positive"] = max(item["positive"], positive)
        item["negative"] = max(item["negative"], negative)
        # 只看本轮还有多少新增的好感。心情矛盾时不加成，不把对方的偏好写入档案。
        support = shared.get(name) if shared and not item["negative"] and item["dislike"] < 6 else None
        liking_rate = 0.055 if support == "喜欢" else 0.05
        curiosity_rate = 0.084 if support == "可能感兴趣" else 0.08
        item["liking"] += liking_rate * gain * (100 - item["liking"])
        item["dislike"] += 0.05 * loss * (100 - item["dislike"])
        novelty = 1 - item["familiarity"] / 100
        item["curiosity"] += curiosity_rate * gain * novelty * (100 - item["curiosity"])


def _established(name, item):
    return name in PRESETS or (item["days"] >= 3 and item["feeling_days"] >= 2)


def affinity(state, name):
    """话题排序只取一个轻量参考值，完整的矛盾感受留给表达时使用。"""
    item = state.get(name)
    if not item or not _established(name, item):
        item = state.get(PARENTS.get(name))
    if item is None:
        return 50.0
    return item["liking"] * (1 - item["dislike"] / 200)


def _attitude(item):
    if item["dislike"] >= 6:
        return "又喜欢又有点抵触" if item["liking"] >= 55 else "有点抵触"
    if item["liking"] >= 70:
        return "很喜欢"
    if item["liking"] >= 55:
        return "感兴趣"
    return "有些好奇" if item["curiosity"] > 50 else "兴致一般"


def favorite(state, name):
    """只推荐自己确实喜欢的方向，不能靠上级兴趣或尚未站稳的新兴趣。"""
    item = state.get(name)
    return bool(item and _established(name, item) and _attitude(item) == "很喜欢"
                and affinity(state, name) >= 70)


def visible_rows(state):
    """桌宠和终端都只列出已经形成的兴趣。"""
    return [(key, _attitude(item)) for key, item in state.items() if _established(key, item)]


def describe(state, name=""):
    if name:
        if name not in state:
            return "还没有这项兴趣记录。"
        item = state[name]
        status = _attitude(item) if _established(name, item) else "还在接触中"
        return (f"{name} · {status}\n喜欢 {item['liking']:.1f}　抵触 {item['dislike']:.1f}\n"
                f"好奇 {item['curiosity']:.1f}　熟悉 {item['familiarity']:.1f}")
    lines = [f"{key} · {attitude}" for key, attitude in visible_rows(state)]
    return "\n".join(lines) + "\n输入「兴趣详情 音乐」查看详情。"


def hint(state, names):
    """只在对方提到相关话题时带入感受，不提供分数或虚构经历。"""
    cues = [f"对{name}{_attitude(state[name])}" for name in dict.fromkeys(names)
            if name in state and _established(name, state[name])]
    if not cues:
        return ""
    return "你自己" + "，".join(cues[:2]) + "。这只代表你的偏好。"
