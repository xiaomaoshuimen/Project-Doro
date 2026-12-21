"""只对本轮可见的原话排序。强度随时间变化，查询不会修改文件。"""
import math
import re
from datetime import date

from memory import topics
from memory.facts import fact_states
from memory.extraction import eligible_parts
from memory.long_term import importance, normalized, profile_key
from time_system.network_clock import beijing_now


def terms(text):
    """用相邻两个字匹配主题，例如「编程」「钢琴」，也保留英文单词。"""
    words = set()
    for part in re.findall(r"[\u4e00-\u9fff]+|[a-z0-9]+", text.casefold()):
        if part.isascii():
            words.add(part)
        else:
            words.update(part[i:i+2] for i in range(len(part) - 1))
    return words


PAST = re.compile(r"以前|之前|过去|当年|当时|曾经|最初|一开始|变化|改变|变了|一路走来|一路走过|进步|成长|回顾|从前|最早|历程|过程|第一次|从不会")
REVIEW = re.compile(r"还记得|记得我|回忆|记忆|了解我|关于我|记住了")
CHANGE = re.compile(r"我(?:最近|这些年|这段时间|这一路|和以前比|从前到现在|的|现在|们)?[，, ]*"
                    r"[有了都经历发生哪些什么啥里怎的最大]{0,12}"
                    r"(?:变化|改变|变了|进步|成长)|一路走来|一路走过")
FILLER = {"我在", "我想", "我的", "我是", "我们", "今天", "什么", "怎么", "现在", "以前", "之前",
          "已经", "过去", "喜欢", "不喜", "我喜", "我不", "我会", "我还", "我已", "我现", "我以",
          "还记", "记得", "得我", "学会", "最喜", "欢的", "开始", "学习", "最初", "我最",
          "在喜", "在最", "欢什", "我有", "我之", "前喜", "我学", "不会", "我从"}
SPORTS = {"篮球", "足球", "羽毛球", "跑步", "游泳", "骑行", "登山", "运动"}


def strength(item, today):
    """非手动记忆按天衰减。提及次数的作用逐步减小，避免短时间刷屏压过长期事实。"""
    if item["source"] == "手动" or profile_key(item["text"]) in ("名字", "生日"):
        return 1.0
    last = date.fromisoformat(item.get("last_seen", item["date"]))
    days = max(0, (today - last).days)
    weight = item.get("importance")
    if weight is None:
        weight = importance(item["kind"], item["text"])
    repetition = min(4, math.log2(item.get("mentions", 1)))
    half_life = (15 + weight) * (1 + repetition / 2)
    return min(1.0, weight / 100 + 0.1 * repetition) * 0.5 ** (days / half_life)


def assertions(text):
    """只临时屏蔽与本轮明确表述矛盾的背景，不在提交聊天前改动任何记忆。"""
    result = {}
    for part in eligible_parts(text):
        result.update(fact_states(part))
    return result


def filter_turns(rows, memory, text):
    """旧聊天也可能包含被更新的自述。只过滤给模型的副本，不动聊天文件。"""
    if not memory or memory["mode"] == "暂停":
        return rows
    now = assertions(text)
    expired = {normalized(i["text"]) for i in memory["items"] if i.get("ended")}
    current = {normalized(i["text"]) for i in memory["items"] if not i.get("ended")}
    expired -= current
    if not now and not expired:
        return rows
    kept = []
    for row in rows:
        parts = re.split(r"[，。,！!；;\n]+", row["user"])
        if any(normalized(p) in expired for p in parts):
            continue
        if now and any(k in now and now[k] != value for k, value in assertions(row["user"]).items()):
            continue
        kept.append(row)
    return kept


def _journey(items):
    """宽泛地问起成长时，选一个有多条原话支持的主题，不另存生成的概括。"""
    groups = {}
    for item in items:
        names = topics.detect({}, item["text"])
        if len(names) > 1:
            names = [n for n in names if n not in ("学习", "工作", "项目")]
        if len(names) == 1:
            groups.setdefault(names[0], []).append(item)
    series = [g for g in groups.values() if len(g) >= 2]
    if not series:
        return []
    selected = max(series, key=lambda g: (g[-1]["date"], len(g)))
    return [(1, item["id"], None, item) for item in [selected[0], *selected[1:][-4:]]]


def recall(items, query, *, today=None):
    """先看是否有关，再比较重要性、提及次数和时间。回顾时只用选中的原话重建时间线。"""
    today = today or beijing_now().date()
    items = [i for i in items if not i.get("corrected")]
    keywords = terms(query) - FILLER
    past = bool(PAST.search(query))
    review = past or bool(REVIEW.search(query))
    preferences = bool(re.search(r"爱好|兴趣|喜欢什么[呀呢啊嘛吗么？?！!。]*$|喜欢的东西|喜好", query))
    overview = bool(re.search(r"了解我|关于我|记得我什么|记住了什么|记得什么|对我的印象|我是个什么样的人", query))
    changes = bool(CHANGE.search(query))
    sports = "运动" in query
    current = assertions(query)
    ranked = []
    for item in items:
        text = item["text"]
        old = bool(item.get("ended"))
        if old and not past:
            continue
        states = fact_states(text)
        if any(current[k] != states[k] for k in states.keys() & current.keys()):
            continue
        key = profile_key(text)
        matches = len(keywords & terms(text))
        if key and key in query:
            matches += 4
        if key == "年龄" and re.search(r"几岁|多大|多少岁", query):
            matches += 4
        if "颜色" in query and any(k.startswith("喜好:") and k.endswith("色") for k in states):
            matches += 2
        if sports and SPORTS.intersection(topics.detect({}, text)):
            matches += 2
        if any(":" in k and k.split(":", 1)[1] in query.casefold() for k in states):
            matches += 2  # 包括“猫”等无法组成双字词的主题。
        related = bool(matches)
        general = overview or (preferences and ("喜欢" in text or any(k.startswith("喜好:") for k in states)))
        if not (related or general or key == "名字" or (old and changes)):
            continue
        power = strength(item, today)
        if power < 0.12 and not (related or review):
            continue
        group = next(iter(states)) if len(states) == 1 else None
        score = 3 * matches + power + (1.5 if key == "名字" else 0)
        ranked.append((score, item["id"], group, item))

    # 问及具体主题时，不能因为别的事情也发生过变化就一同翻出。
    if past:
        matched = [row for row in ranked if row[0] >= 3]
        if changes and not any(row[3].get("ended") for row in ranked):
            ranked = _journey(items) or matched
        elif matched:
            ranked = matched
        elif changes or preferences:
            ranked = [row for row in ranked if row[3].get("ended")]
        groups = {row[2] for row in ranked if row[2] and row[3].get("ended")}
        if groups:
            # 配对时仍只使用本轮通过话题与隐私筛选的记忆，按同一个键找对应的新阶段。
            selected_ids = {row[1] for row in ranked}
            for item in items:
                if item["id"] in selected_ids or item.get("ended"):
                    continue
                states = fact_states(item["text"])
                group = next((k for k in states if k in groups), None)
                if group and all(current.get(k, v) == v for k, v in states.items()):
                    ranked.append((1.0, item["id"], group, item))

    ordered = sorted(ranked, reverse=True)
    if past:
        # 优先让一个主题的起点和最近状态一起进入有限的上下文。
        for _, _, group, item in ordered:
            if group and item.get("ended"):
                series = [r for r in ordered if r[2] == group]
                ordered = sorted(series, key=lambda r: r[1])
                if len(ordered) > 2:
                    ordered.insert(1, ordered.pop())
                ordered.extend(r for r in sorted(ranked, reverse=True) if r[2] != group)
                break
    selected = []
    remaining = 500
    for _, _, _, item in ordered:
        if len(item["text"]) <= remaining:
            selected.append(item)
            remaining -= len(item["text"])
        if len(selected) == 5:
            break
    if past:
        selected.sort(key=lambda item: item["id"])
    result = []
    for item in selected:
        record = {"日期": item["date"], "原话": item["text"]}
        if past:
            record["阶段"] = "以前" if item.get("ended") else "最近记录"
        if review and item.get("emotion") and profile_key(item["text"]) not in ("名字", "生日"):
            record["当时Doro的感受"] = item["emotion"]
        result.append(record)
    return result
