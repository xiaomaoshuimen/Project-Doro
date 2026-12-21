"""只用用户自己说过的经历形成暂时印象。磁盘只记出处，引用时重新核对。"""
import hashlib
import re
from datetime import date

from memory import topics
from memory.extraction import PRIVATE, blocked, eligible_parts, local_kind
from memory.facts import fact_state, past_statement

LIMIT = 32
LIFETIME = 30
COOLDOWN = 7
HOBBIES = frozenset("音乐 钢琴 吉他 绘画 摄影 阅读 小说 写作 游戏 电影 动漫 编程 篮球 足球 羽毛球 跑步 游泳 骑行 "
                    "旅行 登山 露营 烹饪 烘焙 园艺".split())
WHY = re.compile(r"为什么|怎么知道|怎么觉得|怎么会觉得|依据|凭什么|哪里看出|根据什么|怎么猜|怎么判断|怎么发现")
REJECT = re.compile(r"^(?:你)?(?:猜错了|想错了|误会了|理解错了|记错了|不是这样|没有啊|并没有|不喜欢|不是的|不对)[呀啊哦啦。！!，, ]*$")
ALTERNATIVE = re.compile(r"碰巧|恰好|刚好|巧合|只能|没办法|不得不|被迫|要求|为了|作业|任务|工作|无聊|没法出门|只是")
NEGATIVE = re.compile(r"不喜欢|讨厌|不爱|难受|烦|不想|不太|没兴趣|不开心|不舒服|不放松|不快乐|没感觉")
POSITIVE = re.compile(r"放松|开心|喜欢|享受|治愈|幸福|惬意|快乐|心情好|舒服|自在|期待|很有趣")
MILESTONE = re.compile(r"第一次|首次|第一个|第一行|终于|完成了|实现了|获奖|拿到了|毕业|通过了")
PRIORITY = {"提及": 0, "正向感受": 1, "其他原因": 2, "反例": 3}


def validate(data):
    if "last_check" in data:
        date.fromisoformat(data["last_check"])
    clues = data.get("clues", [])
    if not isinstance(clues, list) or len(clues) > LIMIT:
        raise ValueError
    for ref in clues:
        if (not isinstance(ref, dict) or ref.keys() != {"day", "pos", "digest"}
                or type(ref["pos"]) is not int or ref["pos"] < 0
                or not re.fullmatch("[a-f0-9]{64}", ref["digest"])):
            raise ValueError
        date.fromisoformat(ref["day"])


def clear(data):
    data.pop("clues", None)
    data.pop("last_check", None)


def labels(text):
    found = HOBBIES.intersection(topics.detect({}, text))
    if re.search(r"雨声|听雨|雨滴声", text):
        return found | {"雨声"}
    if re.search(r"雨天|下雨|下着雨|下起了?雨|下大雨", text):
        return found | {"雨天"}
    return found


def observation(part):
    """多个可能对象、他人经历和一次性成就都不用于推测偏好。"""
    names = labels(part)
    if (len(names) != 1 or local_kind(part) or past_statement(part) or MILESTONE.search(part)
            or re.search(r"他|她|别人|朋友|室友|同学|我们|家人|爸|妈|计划|打算|指令|[<>{}]", part)
            or ("你" in part and not ALTERNATIVE.search(part))):
        return None
    subject = next(iter(names))
    if NEGATIVE.search(part):
        return subject, "反例"
    if ALTERNATIVE.search(part):
        return subject, "其他原因"
    if POSITIVE.search(part) and not re.search(r"不|没|无|但|并非|然而", part):
        return subject, "正向感受"
    return subject, "提及"


def reference(pos, day, part):
    return dict(pos=pos, day=day, digest=hashlib.sha256(part.encode()).hexdigest())


def evidence(book, data, today, *, active_only=False):
    """删除对话、更改原文、跨越遗忘边界或过期后，旧索引立即失效。"""
    refs = {(r["pos"], r["digest"]): r for r in data.get("clues", ()) if r["pos"] >= data["start"]
            and 0 <= (today - date.fromisoformat(r["day"])).days < LIFETIME}
    if not refs:
        return
    positions = {r["pos"] for r in refs.values()}
    for session in book["sessions"]:
        if active_only and session["id"] != book["active"]:
            continue
        for row in session["turns"]:
            if (row["pos"] not in positions or not row.get("assistant")
                    or not isinstance(row.get("replied_at"), str)):
                continue
            day = row["replied_at"][:10]
            for part in dict.fromkeys(eligible_parts(row.get("user", ""))):
                ref = reference(row["pos"], day, part)
                if refs.get((ref["pos"], ref["digest"])) != ref:
                    continue
                pair = observation(part)
                if pair:
                    name, kind = pair
                    if ALTERNATIVE.search(row["user"]) and kind != "反例":
                        kind = "其他原因"
                    yield session["id"], ref, part, name, kind


def known(data):
    result = set()
    for item in data["items"]:
        if item.get("ended"):
            continue
        state = fact_state(item["text"])
        if (state and state[0].startswith("喜好:")) or item["source"] == "手动":
            result.update(labels(item["text"]))
    return result


def update(book, data, message, parts, today, *, checked=None):
    """只在消息已保存后登记出处。助手的话只用于定位被否认的猜测。"""
    if not book:
        return 0
    rows = next(s for s in book["sessions"] if s["id"] == book["active"])["turns"]
    if not rows or rows[-1].get("user") != message or not rows[-1].get("assistant"):
        return 0
    if checked and checked in labels(rows[-1]["assistant"]) and re.search(r"[？?]|吗", rows[-1]["assistant"]):
        data["last_check"] = today
    remove = known(data)
    first = re.split(r"[，,。！!\n]", message.strip(), maxsplit=1)[0]
    if len(rows) > 1 and REJECT.fullmatch(first) and rows[-2]["pos"] >= data["start"]:
        previous = rows[-2].get("assistant", "")
        names = labels(previous)
        if len(names) == 1 and re.search(r"喜欢|爱好|我猜|你爱|感兴趣", previous):
            remove.update(names)
    if re.search(r"猜错了|误会了|记错了|并不喜欢|没说过我喜欢|从没喜欢过", message):
        remove.update(labels(message))
    # 先按天合并再应用总数上限。反例不能被同日刷屏挤掉。
    refs = data.get("clues", []) + [reference(rows[-1]["pos"], today, p) for p in parts]
    kept = {}
    for session, ref, _, label, kind in evidence(book, dict(data, clues=refs), date.fromisoformat(today)):
        key = session, ref["day"], label
        if label not in remove and (key not in kept or PRIORITY[kind] >= kept[key][0]):
            kept[key] = PRIORITY[kind], ref
    if kept:
        data["clues"] = sorted((r for _, r in kept.values()), key=lambda r: r["pos"])[-LIMIT:]
    else:
        data.pop("clues", None)
    return sum(ref["pos"] == rows[-1]["pos"] for ref in data.get("clues", ()))


def context(book, data, message, today, *, can_ask=False, graph=None):
    """置信度只控制是否可以轻轻求证，永远不能把猜测升级成事实。"""
    if not data or data["mode"] != "自动" or not data.get("clues") or PRIVATE.search(message):
        return None
    why = WHY.search(message)
    names = labels(message)
    if len(names) != 1 or blocked(message):
        return None
    name = next(iter(names))
    if (topics.blocked(graph or {}, name) or name in known(data)
            or (not why and (NEGATIVE.search(message) or ALTERNATIVE.search(message) or REJECT.fullmatch(message)))
            or any(local_kind(p) for p in eligible_parts(message))):
        return None
    # 同一天只计一次，反例和其他原因优先，单纯提及永远不能证明偏好。
    days = {}
    for _, ref, part, subject, kind in evidence(book, data, today, active_only=True):
        day = ref["day"]
        if subject == name:
            days[day] = (kind, part)
    if not days:
        return None
    weights = {"提及": 0, "正向感受": 1, "反例": -2, "其他原因": -1}
    support = sum(weights[kind] * 0.5 ** ((today - date.fromisoformat(day)).days / 14)
                  for day, (kind, _) in days.items())
    confidence = max(0, support) / (2 + max(0, support))
    tentative = len(days) >= 3 and confidence >= 0.45
    if why:
        # 解释时优先给出反例，防止只挑能印证猜想的话。
        ordered = sorted(days, key=lambda d: (PRIORITY[days[d][0]], d), reverse=True)
        return {"话题": name, "判断": "有一点迹象，尚未确认" if tentative else "依据不足",
                "依据": [{"日期": d, "原话": days[d][1]} for d in ordered[:2]]}
    if not can_ask or not tentative or re.search(r"喜欢|猜错|误会|[?？]", message):
        return None
    if "last_check" in data and (today - date.fromisoformat(data["last_check"])).days < COOLDOWN:
        return None
    return {"话题": name, "判断": "未确认，可以顺着话题轻轻问一句，也可以不问"}
