"""本地直觉。聊天节奏和音乐听感共用按天验证、对照统计与近邻投票。"""
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
from itertools import combinations

from core.turns import corrects, delay_ms
from memory.conversations import recent_turns
from memory.extraction import blocked
from time_system.network_clock import beijing_now
from time_system.session import parse_time

WINDOW = 240
MAX_AGE = timedelta(days=60)
MAX_TEXT = 200
ENDINGS = str.maketrans("!?,.:;~", "！？，。：；～")
MARKS = "！？，。：；～…、"


def wait_group(message, note):
    """只标记正常送达的桌面消息。等待规则会影响补发机会，不能跨规则比较。"""
    if (not isinstance(note, dict) or note.get("state") != "活跃"
            or note.get("kind") == "玩笑" or len(message) > MAX_TEXT or blocked(message)):
        return None
    lines = message.split("\n")
    # 例如「我跟你说」加换行会命中引述过滤。单行也排除，避免只收集到未补发的反例。
    if blocked(lines[0] + "\n") or any(not line.strip() or corrects(line) for line in lines):
        return None
    return delay_ms(lines[0])


@dataclass(frozen=True)
class Sample:
    day: date
    wait: int
    size: int
    ending: str
    pauses: bool
    repeat: bool
    period: str
    more: bool


def samples(book, memory, now):
    """只取当前会话及遗忘边界内的完整轮次。去重用的原句止于本函数。"""
    if not book or not memory or memory.get("mode") != "自动":
        return ()
    rows = recent_turns(book, memory, WINDOW)
    closed = {note["root"] for row in rows if isinstance(note := row.get("topic"), dict)
              and type(note.get("root")) is int and note.get("state") in ("封存", "暂停", "结束")}
    found, seen = [], set()
    for row in rows:
        wait = row.get("rhythm_ms")
        note = row.get("topic")
        if (type(wait) is not int or not row["assistant"].strip() or not isinstance(note, dict)
                or type(note.get("root")) is not int or note["root"] in closed):
            continue
        sent = parse_time(row.get("sent_at"))
        replied = parse_time(row.get("replied_at"))
        if not sent or not replied or not now - MAX_AGE <= sent <= replied <= now:
            continue
        text = row["user"]
        if wait_group(text, note) != wait:
            continue
        first, _, extra = text.partition("\n")
        line = first.strip().translate(ENDINGS)
        key = (sent.date(), line.casefold())
        if key in seen:
            continue
        seen.add(key)
        ending = f"以「{line[-1]}」结尾" if line[-1] in MARKS else "末尾没有常用标点"
        body = line.rstrip(MARKS)
        found.append(Sample(
            sent.date(), wait, len(line), ending, any(c in MARKS for c in body),
            bool(re.search(r"(\w)\1", body)),
            ("凌晨", "上午", "下午", "晚上")[sent.hour // 6], bool(extra.strip()),
        ))
    return tuple(sorted(found, key=lambda item: item.day))


@dataclass(frozen=True)
class Contrast:
    count: int
    hits: int
    other: int
    other_hits: int

    @property
    def difference(self):
        return self.hits / self.count - self.other_hits / self.other


@dataclass(frozen=True)
class Finding:
    labels: tuple[str, ...]
    before: Contrast
    after: Contrast
    gain: float
    wait: int | None


@dataclass(frozen=True)
class Outcome:
    day: date
    positive: bool


def _features(row, cuts):
    # 同一维度可以有多个分界，但不能互相组合。标签里不包含原话。
    for cut in cuts:
        yield "长度", f"首句不超过 {cut} 个字符" if row.size <= cut else f"首句超过 {cut} 个字符"
    yield "结尾", row.ending
    yield "停顿", "句中有标点" if row.pauses else "句中没有标点"
    yield "重复", "有连续重复字" if row.repeat else "没有连续重复字"
    yield "时段", row.period


def _compare(rows, pool, match, minimum):
    if min(len(match), len(pool) - len(match)) < minimum:
        return None
    other = pool - match
    if any(len({rows[i].day for i in group}) < 2 for group in (match, other)):
        return None
    return Contrast(len(match), sum(rows[i].positive for i in match),
                    len(other), sum(rows[i].positive for i in other))


def _loss(count, hits, probability):
    # 二元预测的平方误差总和，预测概率只能从较早的记录估计。
    return hits * (1 - probability) ** 2 + (count - hits) * probability ** 2


def _error(train, test):
    yes = (train.hits + 1) / (train.count + 2)
    no = (train.other_hits + 1) / (train.other + 2)
    return (_loss(test.count, test.hits, yes) + _loss(test.other, test.other_hits, no)
            ) / (test.count + test.other)


def _consistent(early, late):
    return (early and late and abs(early.difference) >= .25 and abs(late.difference) >= .20
            and early.difference * late.difference > 0)


def cut_points(values):
    """只用早期样本的中位数和上下四分位提名候选分界。"""
    sizes = sorted(values)
    return sorted({sizes[(len(sizes) - 1) * q // 4] for q in (1, 2, 3)} - {sizes[-1]})


def discover(rows):
    def features(train):
        cuts = cut_points(rows[i].size for i in train)
        return (_features(row, cuts) for row in rows)

    return patterns([Outcome(row.day, row.more) for row in rows], features,
                    wait=rows[0].wait if rows else None)


def patterns(rows, features, *, wait=None):
    """分日期先提名一条单项和一条组合。留出的整天只做复核，不在里面反复挑赢家。"""
    days = sorted({row.day for row in rows})
    if len(days) < 4 or len(rows) < 16:
        return []
    split = days[2 * len(days) // 3]
    train = {i for i, row in enumerate(rows) if row.day < split}
    test = set(range(len(rows))) - train
    groups = defaultdict(set)
    dimensions = {}
    for i, observations in enumerate(features(train)):
        for dimension, feature in observations:
            dimensions[feature] = dimension
            groups[feature].add(i)

    rate = (sum(rows[i].positive for i in train) + 1) / (len(train) + 2)

    def baseline(pool):
        return _loss(len(pool), sum(rows[i].positive for i in pool), rate) / len(pool)

    singles = {}
    for label, members in groups.items():
        early = _compare(rows, train, train & members, 5)
        if early:
            singles[label] = early

    nominees = {}
    base = baseline(train)

    def nominate(labels, members, early, reference):
        gain = reference - _error(early, early)
        if abs(early.difference) >= .25 and gain > nominees.get(len(labels), (.02,))[0]:
            nominees[len(labels)] = (gain, labels, members, early)

    for label, early in singles.items():
        nominate((label,), groups[label], early, base)
    for a, b in combinations(singles, 2):
        if dimensions[a] == dimensions[b]:
            continue
        both = groups[a] & groups[b]
        early = _compare(rows, train, train & both, 5)
        if not early or abs(early.difference) < .25:
            continue
        # 同时具备这两点，必须比只具备其中一点更有用。相互重复的标记没有对照。
        parents = (a, b)
        controls = [_compare(rows, train & groups[p], train & both, 3) for p in parents]
        if all(_consistent(early, control) for control in controls):
            reference = min(base, *(_error(singles[p], singles[p]) for p in parents))
            nominate(parents, both, early, reference)

    findings = []
    for _, labels, members, early in nominees.values():
        late = _compare(rows, test, test & members, 3)
        if not _consistent(early, late):
            continue
        reference = baseline(test)
        if len(labels) == 2:
            controls = [_compare(rows, test & groups[p], test & members, 2) for p in labels]
            if not all(_consistent(early, control) for control in controls):
                continue
            for p in labels:
                parent = _compare(rows, test, test & groups[p], 2)
                if not parent:
                    reference = 0
                    break
                reference = min(reference, _error(singles[p], parent))
        gain = reference - _error(early, late)
        if gain >= .02:
            findings.append(Finding(labels, early, late, gain, wait))
    return findings


@dataclass(frozen=True)
class Vote:
    count: int
    continued: int
    prediction: bool | None


def neighbors(rows):
    """回看最后一轮。只和更早日期的首句比较，每天最多一票，分歧大时放弃判断。"""
    last = rows[-1]
    candidates = []
    for row in rows[:-1]:
        if row.wait != last.wait or row.day >= last.day:
            continue
        size = min(row.size, last.size) / max(row.size, last.size)
        score = (3 * size + 3 * (row.ending == last.ending) + 2 * (row.period == last.period)
                 + (row.pauses == last.pauses) + (row.repeat == last.repeat))
        if score >= 7.5:
            candidates.append((row.day, score, row.more))
    return daily_vote(candidates)


def daily_vote(candidates):
    """同一天只取最相似的一次，避免集中刷同类样本压过其他日期的经历。"""
    by_day = {}
    for day, score, result in candidates:
        if day not in by_day or score > by_day[day][0]:
            by_day[day] = (score, result)
    closest = sorted(by_day, key=lambda day: (by_day[day][0], day), reverse=True)[:7]
    count = len(closest)
    hits = sum(by_day[day][1] for day in closest)
    prediction = None
    if count >= 4 and max(hits, count - hits) / count >= .75:
        prediction = hits > count - hits
    return Vote(count, hits, prediction)


@lru_cache(maxsize=1)
def _study(rows):
    # 仅缓存最近一次匿名结构统计。每次读取仍先核对当前会话、遗忘边界与有效记录。
    groups = defaultdict(list)
    for row in rows:
        groups[row.wait].append(row)
    results = [item for group in groups.values() for item in discover(group)]
    return tuple(results), neighbors(rows) if rows else None


def observe(book, memory, now):
    rows = samples(book, memory, now)
    results, vote = _study(rows)
    return rows, results, vote


def _card(item):
    phase = "单项" if len(item.labels) == 1 else "组合"
    direction = "更常补发" if item.after.difference > 0 else "较少补发"

    def counts(part):
        return f"符合时 {part.hits}/{part.count} 轮补发，其他 {part.other_hits}/{part.other} 轮。"

    return {"title": f"{phase}观察 · {direction}（{item.wait / 1000:g} 秒档）",
            "text": f"{' + '.join(item.labels)}\n"
                    f"早期　{counts(item.before)}\n后来　{counts(item.after)}"}


def snapshot(book, memory):
    """桌面和终端共用。只展示计数，不写记忆，也不改变等待时间。"""
    if book is None or memory is None:
        return None
    if memory["mode"] != "自动":
        return {"summary": "自动记忆已关闭，聊天节奏观察已暂停。", "items": []}
    rows, results, vote = observe(book, memory, beijing_now())
    if not rows:
        return {"summary": "还没有可参考的记录。开启自动记忆后，我会留意桌面聊天里同一轮有没有补发。", "items": []}
    summary = (f"当前对话有 {len(rows)} 轮可参考，其中 {sum(r.more for r in rows)} 轮有补发。"
               "只看同一轮有没有接着说，不推断心情。")
    items = []
    for depth in (1, 2):
        best = max((item for item in results if len(item.labels) == depth),
                   key=lambda item: item.gain, default=None)
        if best:
            items.append(_card(best))
    if not items:
        items.append({"title": "还在观察",
                      "text": "同一等待档至少要有 4 天、16 轮记录，还要有足够的对照。\n"
                              "我会用后来的几天再核对，前后不一致就先不采纳。"})
    if vote.prediction is None:
        reason = "相似经历还少" if vote.count < 4 else "以前的结果有分歧"
        guess = f"{reason}，暂不判断"
    else:
        guess = "可能还有下一句" if vote.prediction else "可能只发一句"
    actual = "有补发" if rows[-1].more else "只发了一句"
    detail = (f"从 {vote.count} 个不同日期各取一轮，{vote.continued} 轮有补发。"
              if vote.count else "此前几天没有足够相似的开头。")
    items.append({"title": "最近一轮回看", "text": f"{detail}\n只看开头，{guess}。实际{actual}。"})
    return {"summary": summary, "items": items}
