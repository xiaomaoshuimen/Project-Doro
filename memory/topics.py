"""本机话题统计。只保存固定词表中的主题、计数和时间，不保存聊天原文。"""
import re
from datetime import datetime
from itertools import combinations

from memory.extraction import PRIVATE


# 左边是唯一允许写入文件的话题名。右边的关键词只用于本地匹配。
KEYWORDS = {
    "探索新事物": "探索新事物 尝鲜 新鲜事", "写日记": "写日记 日记",
    "音乐": "音乐 听歌 歌曲 唱歌 演唱会 乐队", "钢琴": "钢琴", "吉他": "吉他",
    "绘画": "绘画 画画 插画 素描 水彩 油画", "摄影": "摄影 拍照 拍照片",
    "阅读": "阅读 读书 看书", "小说": "小说", "写作": "写作 写文章 写诗",
    "游戏": "游戏 打电动 电竞", "电影": "电影 影片", "动漫": "动漫 动画 漫画",
    "科学技术": "科学技术 科技", "编程": "编程 代码 python 编码 程序开发",
    "人工智能": "人工智能 大模型 机器学习 ai", "机器人": "机器人",
    "天文学": "天文 星空 观星 星系 星云 星座 望远镜 流星雨 行星 月亮 星星 满月 月食",
    "航天": "航天 火箭 宇航", "物理": "物理", "数学": "数学", "历史": "历史",
    "运动": "运动 健身 锻炼", "篮球": "篮球", "足球": "足球", "羽毛球": "羽毛球",
    "跑步": "跑步 马拉松 晨跑", "游泳": "游泳", "骑行": "骑行 骑车",
    "旅行": "旅行 旅游 出游", "登山": "爬山 登山 徒步", "露营": "露营",
    "美食": "美食 好吃的", "烹饪": "做饭 做菜 烹饪 下厨", "烘焙": "烘焙 烤蛋糕",
    "宠物": "宠物 小猫 小狗 猫咪 猫猫 狗狗 养猫 养狗", "园艺": "园艺 养花 种花",
    "学习": "学习 上课 复习", "考试": "考试 考研 高考 期末考", "毕业": "毕业",
    "论文": "论文 答辩", "项目": "项目", "工作": "工作 上班 加班", "面试": "面试",
}
IMPORTANT = {"考试", "毕业", "面试", "论文"}
AVOID = re.compile(r"(?:别|不想|不要|不愿|不许|不准|不再|不用)(?:再|继续|和我|跟我|主动|跟你)*"
                   r"(?:提|说|聊|谈|讨论|问我)|不聊|不谈|换个话题")
NO_TRACK = re.compile(r"(?:别|不要|不用|不许|不准|不想被)(?:保存|记|存)|不记录")
# ai 不能匹配 mail，Python 可以匹配「学Python」。
PATTERNS = {
    name: re.compile("|".join(r"(?<![a-z])" + w + r"(?![a-z])" if w.isascii() else w
                              for w in words.split()), re.I)
    for name, words in KEYWORDS.items()
}


def valid_name(name):
    return isinstance(name, str) and name in KEYWORDS


def silence_requested(text):
    return bool(AVOID.search(text))


def blocked(state, name):
    return state.get(name, {}).get("blocked", False)


def detect(state, text):
    """一组连发最多识别三个话题。同义词和重复消息不增加次数。"""
    if PRIVATE.search(text) or NO_TRACK.search(text):
        return []
    hits = []
    for name, pattern in PATTERNS.items():
        match = pattern.search(text)
        if match:
            hits.append((match.start(), name))
    return [name for _, name in sorted(hits)[:3]]


def _new(now):
    return {
        "count": 0, "own": 0, "days": 0, "last": now.isoformat(), "blocked": False,
        "attention": 0, "today": 0, "value": 0, "emotion": 0, "urgent": 0, "links": {},
    }


def _score(number):
    return type(number) in (int, float) and 0 <= number <= 100


def validate(state):
    """拒绝异常字段、文件中的陌生标签和断开的双向关联。"""
    if not isinstance(state, dict):
        return False
    for name, row in state.items():
        if not valid_name(name) or not isinstance(row, dict) or row.keys() != _new(datetime.min).keys():
            return False
        if not isinstance(row["blocked"], bool) or not isinstance(row["links"], dict):
            return False
        try:
            if datetime.fromisoformat(row["last"]).tzinfo is None:
                return False
        except (TypeError, ValueError):
            return False
        for field in ("count", "own", "days"):
            if type(row[field]) is not int or not 0 <= row[field] <= row["count"]:
                return False
        if not all(_score(row[k]) for k in ("attention", "today", "value", "emotion", "urgent")):
            return False
        for other, weight in row["links"].items():
            if other == name or other not in state or not _score(weight):
                return False
    return all(state[other]["links"].get(name) == weight for name, row in state.items()
               for other, weight in row["links"].items())


def _age(row, now):
    """距上次提到的天数。电脑时钟倒退不会放大权重。"""
    last = datetime.fromisoformat(row["last"])
    return max(0, (now - last).total_seconds() / 86400)


def _segments(names, text, previous):
    """「明天考试紧张，想聊聊音乐」中，紧张属于考试。无话题的补充沿用前一句。"""
    parts = {}
    current = []
    for part in re.split(r"[\n。！？!?，,；;]+", text):
        current = [name for name in names if PATTERNS[name].search(part)] or current
        # 「别聊这个了，聊聊音乐吧」的「这个」回指上一轮，不能把音乐也暂停。
        default = previous if silence_requested(part) and previous else names[:1]
        for name in current or default:
            parts.setdefault(name, []).append(part)
    return {name: " ".join(phrases) for name, phrases in parts.items()}


def update(state, names, now, text, previous=""):
    """只在一次成功聊天后更新。用户主动提及、多天重提、深入聊都更有分量。"""
    if PRIVATE.search(text) or NO_TRACK.search(text):
        return
    names = list(dict.fromkeys(name for name in names if valid_name(name)))[:3]
    prompted = detect(state, previous or "")
    parts = _segments(names, text, prompted)
    if silence_requested(text):
        for name, phrase in parts.items():
            if silence_requested(phrase):
                state.setdefault(name, _new(now))["blocked"] = True
        return

    active = []
    for name, phrase in parts.items():
        row = state.setdefault(name, _new(now))
        if blocked(state, name):
            if not re.search(r"可以再?(?:聊|提|谈)|想再?(?:聊|谈)|继续(?:聊|谈)", phrase):
                continue
            row["blocked"] = False

        age = _age(row, now)
        first = not row["count"]
        new_day = first or now.date() > datetime.fromisoformat(row["last"]).date()
        own = name not in prompted
        row["count"] += 1
        row["own"] += int(own)
        row["days"] += int(new_day)

        # 近两周内频繁提起会累积。同一天连续重复和跟着 Doro 接话只加一点。
        gain = (15 + min(10, len(phrase) / 4)) * (1 if own else 0.25)
        if new_day:
            row["today"] = 0
        else:
            gain *= 0.15 + 0.35 * min(age, 1)
        gain = min(gain, max(0, 30 - row["today"]))
        row["today"] += gain
        row["attention"] = min(100, row["attention"] * 0.5 ** (age / 14) + gain)
        if re.search(r"不重要|无所谓|不在乎", phrase):
            row["value"] = 5
        elif re.search(r"重要|很在意|很在乎|很重视|特别关心|最喜欢", phrase):
            row["value"] = 100
        elif first:
            row["value"] = 75 if name in IMPORTANT else 25
        strong = re.search(r"激动|开心|期待|难过|担心|害怕|紧张|焦虑|生气|兴奋|崩溃", phrase)
        row["emotion"] = max(row["emotion"] * 0.5 ** age, 90 if strong else 0)
        if re.search(r"不急|结束了|已经过了|解决了", phrase):
            row["urgent"] = 0
        elif re.search(r"紧急|着急|马上|立刻|赶紧|截止", phrase):
            row["urgent"] = 100
        elif name in IMPORTANT and re.search(r"今天|今晚|明天", phrase):
            row["urgent"] = 75
        else:
            row["urgent"] = urgency(state, name, now)
        if first or age > 0:
            row["last"] = now.isoformat()
        active.append(name)

    for left, right in combinations(active, 2):
        links = state[left]["links"]
        gain = 4 if left in prompted or right in prompted else 10
        weight = min(100, links.get(right, 0) + gain)
        links[right] = state[right]["links"][left] = weight


def urgency(state, name, now):
    """时效单独计算，每八小时减半。紧急程度不会永久抬高话题地位。"""
    if name not in state or blocked(state, name):
        return 0
    row = state[name]
    return row["urgent"] * 0.5 ** (3 * _age(row, now))


def importance(state, name, now, affinity=50):
    if name not in state or blocked(state, name):
        return 0
    row = state[name]
    age = _age(row, now)
    attention = row["attention"] * 0.5 ** (age / 14)
    emotion = row["emotion"] * 0.5 ** age
    score = (0.40 * attention + 0.20 * row["value"] + 0.15 * emotion +
             0.15 * urgency(state, name, now) + 0.10 * min(100, max(0, affinity)))
    return score * 0.5 ** (age / 60)


def related(state, name, now):
    """关联是共同出现的次数和新鲜程度。至少两轮有关联才用于联想。"""
    if name not in state or blocked(state, name) or _age(state[name], now) >= 30:
        return []
    choices = []
    for other, weight in state[name]["links"].items():
        if weight >= 20 and not blocked(state, other) and _age(state[other], now) < 30:
            choices.append((weight * importance(state, other, now), other))
    return [other for _, other in sorted(choices, reverse=True)[:3]]


def hint(state, names, now, *, allowed=None, liking=None):
    """内部提示仅限本轮涉及的活跃话题，不提供人物、事件或原话。"""
    cues = []
    for name in names[:3]:
        if name not in state or blocked(state, name) or _age(state[name], now) >= 30:
            continue
        score = importance(state, name, now, liking(name) if liking else 50)
        if score >= 40:
            cues.append(f"留心「{name}」")
        links = related(state, name, now)
        if allowed is not None:
            links = [item for item in links if item in allowed]
        if links:
            cues.append(f"「{name}」常与「{links[0]}」一起出现")
    if not cues:
        return ""
    return "、".join(cues) + "。仅供理解本轮，不推断喜好或经历，不主动转移话题。\n"


def visible_rows(state, now, *, liking=None):
    """终端和桌宠共用话题排序，封存的话题不参与展示。"""
    def score(label):
        return importance(state, label, now, liking(label) if liking else 50)

    names = sorted((n for n in state if not blocked(state, n)), key=score, reverse=True)
    return [(n, f"{state[n]['count']} 轮 · {state[n]['days']} 天" +
             ("（已沉寂）" if _age(state[n], now) >= 30 else "")) for n in names[:10]]


def describe(state, now, name="", *, liking=None):
    """只在用户主动查询时显示。"""
    if name:
        if name not in state:
            name = next((key for key in state if PATTERNS[key].fullmatch(name)), name)
        if name not in state:
            return "还没有这个话题的记录。"
        if blocked(state, name):
            return "这个话题已封存。明确说「可以聊" + name + "了」可恢复。"
        row = state[name]
        links = "、".join(related(state, name, now)) or "暂无"
        score = importance(state, name, now, liking(name) if liking else 50)
        return (f"{name} · 共 {row['count']} 轮，主动提起 {row['own']} 轮，涉及 {row['days']} 天\n"
                f"重要度 {score:.0f}，紧急度 {urgency(state, name, now):.0f}\n"
                f"近期关联 · {links}")
    rows = visible_rows(state, now, liking=liking)
    if not rows:
        return "还没有可显示的话题。"
    lines = [f"{title} · {text}" for title, text in rows]
    return "\n".join(lines) + "\n输入「话题详情 " + rows[0][0] + "」查看详情。"
