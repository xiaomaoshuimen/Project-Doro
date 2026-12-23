"""长期记忆的读写和本地指令。文件单独存放，所有会话共享长期记忆。"""
import json
import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import date

from character.emotions import BASELINE
from character.identity import NAME
from core.interaction import say
from memory.chat_commands import confirm_delete
from memory.conversations import get_last_message, load_book
from memory import impressions
from memory.extraction import PRIVATE, blocked, eligible_parts, identity_key, local_kind, match_quote, model_parts
from memory.facts import fact_states, past_statement, trim_tone
from memory.song_preferences import parse as song_preference
from time_system.network_clock import beijing_now
from services import diagnostics, history_store
from services.storage import save_json

KINDS = ("基础", "事件", "情感", "共同")
# 部分模型直接给出类别说明。只映射已知同义词，落盘沿用原有四类。
_KIND_ALIASES = {
    "自述资料": "基础", "个人资料": "基础", "偏好": "基础", "观点": "基础",
    "经历": "事件", "成长": "事件", "感受": "情感", "约定": "共同", "共同经历": "共同",
}
MODES = {"开启自动记忆": "自动", "关闭自动记忆": "手动", "暂停记忆": "暂停"}
HELP = f"""{NAME}：可以这样管理长期记忆
  记住 我喜欢看海    或在聊天后输入「记住这件事」
  保存成功不会另发提示，输入「查看记忆」可核对内容。
  标有「以前」的记录只供回顾。手动保存的资料优先，想改时可用「修改记忆」。
  查看记忆          查看记忆 看海
  修改记忆 看海 改成 我更喜欢爬山
  忘记 看海    匹配多条时请用更具体的关键词。
  忘记前请核对内容，再单独输入「确认删除」。其他输入取消。
  关闭自动记忆 / 开启自动记忆 / 暂停记忆
  没有明确表达的偏好只作短期线索，切换模式会清除线索。
  手动模式仍会参考旧记忆。暂停时不提取也不引用，仍可管理。
  修改、忘记或暂停会让模型从新一段对话开始，原聊天记录仍可在本机查看。"""


def load_memory(path, *, notify=True):
    """缺少文件表示首次使用。损坏的文件不能当空文件覆盖。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if data["mode"] not in MODES.values() or not isinstance(data["items"], list):
            raise ValueError
        for key in ("next_id", "start"):
            if type(data[key]) is not int or data[key] < 0:
                raise ValueError
        seen = set()
        for item in data["items"]:
            number = item["id"]
            if type(number) is not int or not 0 < number < data["next_id"] or number in seen:
                raise ValueError
            seen.add(number)
            if item["source"] not in ("手动", "自动") or item["kind"] not in KINDS + ("手记",):
                raise ValueError
            if not isinstance(item["text"], str) or not 0 < len(item["text"].strip()) <= 180:
                raise ValueError
            date.fromisoformat(item["date"])
            for field in ("last_seen", "ended"):
                if field in item:
                    date.fromisoformat(item[field])
            count = item.get("mentions", 1)
            weight = item.get("importance", 50)
            if type(count) is not int or not 1 <= count <= 999999:
                raise ValueError
            if type(weight) is not int or not 0 <= weight <= 100:
                raise ValueError
            if "emotion" in item and item["emotion"] not in BASELINE:
                raise ValueError
            if "corrected" in item and (type(item["corrected"]) is not bool or not item.get("ended")):
                raise ValueError
        impressions.validate(data)
        if data["next_id"] < 1:
            raise ValueError
        # 兼容只有原话和日期的旧档。只在内存中标明过往，读取本身不写盘。
        mark_previous(data["items"])
        return data
    except FileNotFoundError:
        return {"next_id": 1, "mode": "自动", "items": [], "start": 0}
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
        diagnostics.record("memory", error)
        if notify:
            say("  无法读取 memories.json，已保留原文件。本轮不使用长期记忆。")
        return None


def save_memory(path, data, *, notify=True):
    try:
        save_json(path, data)
        return True
    except (OSError, ValueError) as error:
        diagnostics.record("memory", error)
        if notify:
            say("  记忆未保存，请检查文件权限和磁盘空间。")
        return False


def normalized(text):
    return re.sub(r"\s+", "", text).rstrip("。！!.").casefold()


def _memory_states(text):
    """每首歌只保留一个首选。不喜欢某个版本只排除这一版，其他版本不受影响。"""
    preference = song_preference(text)
    if not preference:
        return fact_states(text)
    title, version, liked = preference
    title, version = normalized(title), normalized(version)
    states = {f"歌曲版本:{title}:{version}": "喜欢" if liked else "不喜欢"}
    if liked:
        states[f"首选版本:{title}"] = version
    return states


def mark_previous(items):
    """旧版把相反的喜好存成两条。按记录顺序判断，不以重读时间刷新。"""
    latest = {}
    for item in reversed(items):
        if item.get("ended"):
            continue
        if past_statement(item["text"]):
            item["ended"] = item["date"]
            continue
        states = _memory_states(item["text"])
        for key, value in states.items():
            if key in latest and latest[key][0] != value and item["source"] == "自动":
                item["ended"] = latest[key][1]
                break
        else:
            latest.update({key: (value, item["date"]) for key, value in states.items()})


def profile_key(text):
    """只有明确且通常唯一的资料才允许自动替换，多个爱好可以共存。"""
    key = identity_key(text)
    if key:
        return key
    for name in fact_states(text):
        if name in ("年龄", "颜色"):
            return name
    return None


def importance(kind, text, attention=50):
    """首次权重来自记忆种类、在意程度和现有的话题判断。重复与时间在召回时另算。"""
    if kind == "手记" or profile_key(text) in ("名字", "生日"):
        return 100
    base = {"基础": 60, "共同": 70, "事件": 38, "情感": 52}[kind]
    if re.search(r"很重要|最重要|很在意|第一次|一直|梦想|永远|毕业", text):
        base += 20
    return min(100, max(1, base + round((attention - 50) * 0.3)))


def remember(data, text, start, kind="手记", number=None, *, attention=50, emotion=None, today=None):
    """返回是否有改动和需要提醒的问题。成功时不生成回执。"""
    text = text.strip()
    manual = kind == "手记"
    if not normalized(text) or len(text) > 180 or PRIVATE.search(text):
        return False, "请写 1 到 180 字的内容，避免密码、联系方式等隐私。" if manual else ""
    today = today or beijing_now().date().isoformat()
    target = next((i for i in data["items"] if i["id"] == number), None)
    if number is not None and target is None:
        return False, "没有找到这条记忆，请先查看记忆。"
    # 改正以前的记录仍然是改历史。手动修正文字时不保留被替换的原文和旧统计。
    ended = (target or {}).get("ended") or (today if past_statement(text) else None)
    key = profile_key(text)
    states = _memory_states(text)
    previous = []
    for item in data["items"]:
        if number == item["id"] or bool(ended) != bool(item.get("ended")):
            continue
        old_states = _memory_states(item["text"])
        identical = normalized(item["text"]) == normalized(text)
        if identical or (states and states == old_states and not manual):
            if number is not None:
                return False, "这条内容与另一条记忆重复，未修改。"
            if item["source"] == "手动":
                return False, ""
            if not manual:
                item["mentions"] = min(999999, item.get("mentions", 1) + 1)
                item["last_seen"] = max(today, item.get("last_seen", item["date"]))
                item["importance"] = max(item.get("importance", 0), importance(item["kind"], text, attention))
                return True, ""
            target = item  # 同一句话手动确认后，后续自动提取不能改写它。
        elif ended:
            continue
        elif key and (manual or key != "颜色") and profile_key(item["text"]) == key:
            if number is not None:
                return False, "这项资料已存在，请先查看记忆，找到原来的内容再修改。"
            if not manual and item["source"] == "手动":
                return False, ""  # 手动指定的资料优先。
            target = item
        elif states and (states == old_states or any(
                states[k] != old_states[k] for k in states.keys() & old_states.keys())):
            if number is not None:
                return False, "这项资料已存在，请先查看记忆，找到原来的内容再修改。"
            if not manual and item["source"] == "手动":
                return False, ""
            if states == old_states:
                target = item
            else:
                # 并列原话里有一项反转时，整句转入历史，绝不拆写出用户没说过的句子。
                previous.append(item)

    if manual and (number is not None or target or previous):
        impressions.clear(data)
    for old in previous:
        old["ended"] = today
        if re.search(r"从来|从没|一直都?不喜欢|没喜欢过|没有喜欢过", text):
            old["corrected"] = True
        data["start"] = max(data["start"], start)
    if target is None:
        target = {"id": data["next_id"]}
        data["next_id"] += 1
        data["items"].append(target)
    elif normalized(target["text"]) != normalized(text):
        data["start"] = max(data["start"], start)
    original_date = target.get("date") if ended else None
    item_id = target["id"]
    target.clear()
    target.update(id=item_id, text=text, source="手动" if manual else "自动", kind=kind,
                  date=original_date or today, importance=importance(kind, text, attention))
    if ended:
        target["ended"] = ended
    if not manual and emotion in BASELINE:
        target["emotion"] = emotion
    return True, ""


def save_manual(path, data, text, start, number=None):
    old_start = data["start"]
    changed, problem = remember(data, text, start, number=number)
    if problem:
        say(f"{NAME}：" + problem)
    elif changed:
        if save_memory(path, data) and (number is not None or data["start"] != old_start):
            from character import thoughts
            thoughts.clear(path.parent)


def save_selected(path, text):
    """把聊天记录中确认的一句话保存为手动记忆，返回 (成功, 是否写入, 失败原因)。

    先在副本上校验和修改，只有成功写入磁盘后才算保存，失败时磁盘和文件内容保持一致。
    同一句话已经手动保存时安静返回成功，不重复写入。
    """
    if not isinstance(text, str):
        return False, False, "请写 1 到 180 字的内容，避免密码、联系方式等隐私。"
    data = load_memory(path, notify=False)
    if data is None:
        return False, False, "无法读取长期记忆，原文件已保留。"
    updated = deepcopy(data)
    changed, problem = remember(updated, text, updated["start"])
    if problem:
        return False, False, problem
    if not changed:
        return True, False, ""
    replaced = any(normalized(old["text"]) != normalized(new["text"]) or old.get("ended") != new.get("ended")
                   for old, new in zip(data["items"], updated["items"]))
    if replaced:
        try:
            book = load_book(history_store.active_path(path.parent))
        except (OSError, ValueError, RecursionError):
            return False, False, "无法核对聊天记录，记忆未修改。请检查当前保存位置。"
        updated["start"] = max(book["next_pos"], data["start"])
    if not save_memory(path, updated, notify=False):
        return False, False, "记忆未保存，请检查文件权限和磁盘空间。"
    if replaced:
        from character import thoughts
        thoughts.clear(path.parent)
    return True, True, ""


EMPTY_HINT = "还没有长期记忆。可以输入「记住 我喜欢看海」保存一条。"


def find_memory(data, query):
    """优先匹配整句，关键词必须唯一。兼容旧指令，内部编号不对外显示。"""
    items = data["items"]
    if not items:
        say(f"{NAME}：" + EMPTY_HINT)
        return None
    query = query.strip().casefold()
    if re.fullmatch(r"[0-9]{1,9}", query):
        matches = [item for item in items if item["id"] == int(query)]
    else:
        matches = [item for item in items if item["text"].casefold() == query]
        if not matches and query:
            matches = [item for item in items if query in item["text"].casefold()]
    if len(matches) == 1:
        return matches[0]
    if matches:
        say(f"{NAME}：匹配到多条记忆，请用更具体的关键词或完整原话。")
    else:
        say(f"{NAME}：没有找到这条记忆。输入「查看记忆」核对内容。")
    return None


def show_memory(data, keyword):
    say(f"{NAME}：长期记忆（当前模式：{data['mode']}，共 {len(data['items'])} 条）")
    if not data["items"]:
        say("  " + EMPTY_HINT)
        return
    found = False
    for item in data["items"]:
        if keyword.casefold() in item["text"].casefold():
            found = True
            details = [item["source"], item["kind"], item["date"]]
            if item.get("ended"):
                details.insert(0, "已纠正" if item.get("corrected") else "以前")
            if item.get("mentions", 1) > 1:
                details.append(f"提过 {item['mentions']} 次")
            say(f"  • {item['text']}  （{' · '.join(details)}）")
    if not found:
        say("  没有匹配的记忆。输入「查看记忆」可列出全部内容。")


def command_match(message):
    """连发判断和记忆管理共用这条规则，识别时不读写文件。"""
    # 「忘记带伞了」等日常话语仍走聊天，避免误删。
    return re.fullmatch(
        rf"(?:(?i:{re.escape(NAME)})[，,：:\s]+)?(查看记忆|修改记忆|忘记记忆|忘记(?=[0-9：:\s]|$)|请?记住)[：:，,\s]*(.*)",
        message,
    )


def handle_command(path, message, history, start=None):
    """本地指令不进入聊天记录，也不调用模型。"""
    if start is None:
        start = len(history)
    if message == "记忆帮助":
        say(HELP)
        return True
    match = command_match(message)
    if not match and message not in MODES:
        return False
    data = load_memory(path)
    if data is None:
        return True
    if message in MODES:
        clear_pending = MODES[message] != data["mode"]
        if data["mode"] == "手动" and MODES[message] == "自动":
            from services import awareness
            if not awareness.resume(path.parent, start):
                # 感知文件故障不阻塞记忆开关，用原有的遗忘边界保护手动期间的对话。
                data["start"] = max(start, data["start"])
                say(f"{NAME}：桌面感知记录暂不可用，自动记忆将从新消息开始。")
        if MODES[message] != data["mode"] and "暂停" in (MODES[message], data["mode"]):
            data["start"] = start
        data["mode"] = MODES[message]
        result = f"长期记忆已切换到{data['mode']}模式。"
    else:
        command, value = match.groups()
        if command == "查看记忆":
            show_memory(data, value)
            return True
        if command in ("记住", "请记住"):
            value = re.sub(r"^这(?:件事|句话)[：:，,\s]+", "", value)
            if value in ("这件事", "这句话", "上一句"):
                value = get_last_message(history)
                if not value:
                    say(f"{NAME}：还没有上一句话，可以直接输入「记住 我喜欢看海」。")
                    return True
            save_manual(path, data, value, start)
            return True
        elif command == "修改记忆":
            edit = re.fullmatch(r"(.+?)\s*(?:改成|改为)\s*(.+)", value)
            if not edit:
                # 兼容此前使用数字的写法。
                edit = re.fullmatch(r"([0-9]{1,9})[：:\s]+(.+)", value)
            if not edit:
                say(f"{NAME}：请按这个格式输入「修改记忆 看海 改成 我更喜欢爬山」。")
                return True
            target = find_memory(data, edit[1])
            if target is not None:
                save_manual(path, data, edit[2], start, number=target["id"])
            return True
        else:
            if not value:
                say(f"{NAME}：请先查看记忆，再输入「忘记 看海」这样的指令。")
                return True
            target = find_memory(data, value)
            if target is None:
                return True
            description = f"删除所有会话共享的长期记忆「{target['text']}」"
            if not confirm_delete(description, kept="其他记忆、聊天记录和用量统计"):
                return True
            # 等待确认时，其他窗口可能已经修改了这条记忆。
            if load_memory(path) != data:
                say(f"{NAME}：无法核对原来的记忆，未删除。请重新查看记忆。")
                return True
            data["items"].remove(target)
            clear_pending = True
            # 不再将旧对话交给模型，避免刚删掉的事实从最近 20 条中再次出现。
            data["start"] = start
            result = "已忘记这条记忆，接下来从新对话开始。旧聊天仍保留在本机。"
    if clear_pending:
        impressions.clear(data)
    if save_memory(path, data):
        if clear_pending:
            from character import thoughts
            thoughts.clear(path.parent)
        say(f"{NAME}：" + result)
    return True


def _parts(message):
    # 先检查整轮授权，再取最后更正。寒暄、猜谜和封存的话题不向模型征求记忆。
    from core.turns import confirmed_text
    from memory.lifecycle import is_greeting, playful, signal
    if blocked(message) or is_greeting(message) or playful(message):
        return []
    text = confirmed_text(message)
    return [] if signal(text) == "封存" else model_parts(text)


def can_extract(message):
    return bool(_parts(message))


@dataclass(frozen=True)
class _Choice:
    index: int
    text: str
    kind: str
    value: int = 3
    suggested: bool = False


def _proposals(parts, suggestions):
    """模型只决定取舍和重要性。所有文字都重新从本轮原话中取，拒绝多余字段与矛盾标签。"""
    choices = {}
    for hint in suggestions[:2]:
        if not isinstance(hint, dict) or hint.keys() - {"text", "kind", "importance"}:
            continue
        kind = hint.get("kind")
        if not isinstance(kind, str):
            continue
        kind = _KIND_ALIASES.get(kind, kind)
        value = hint.get("importance", 3)
        if kind not in KINDS + ("线索", "不记") or type(value) is not int or not 1 <= value <= 5:
            continue
        part = match_quote(parts, hint.get("text"))
        if not part:
            continue
        if value == 1 and kind != "不记":
            kind = "线索"
        if part in choices and choices[part][0] != kind:
            kind = "不记"
        choices[part] = kind, value
    return choices


def _weak_signal(part, observation):
    """拦住明显的短暂状态和偶然活动。无需用关键词证明一段经历值得被记住。"""
    if re.fullmatch(r"(?:(?:今天|昨天)?又?下雨了?[，,]\s*)?我?(?:今天|这次|刚刚|现在|刚才)?我?"
                    r"(?:心情)?(?:有点|很|好|挺|太|非常|特别)?"
                    r"(?:好|不好|累|困|饿|烦|开心|难过|不开心|高兴|紧张|无聊|生气|想睡觉)了?", trim_tone(part)):
        return True
    if re.search(r"碰巧|恰好|刚好|只是为了|被迫|临时需要", part) and not impressions.MILESTONE.search(part):
        return True
    if not observation:
        return False
    # 已知兴趣的短暂感受、日常活动保留在有过期时间的线索里。
    return bool(re.search(r"(?:开心|放松|舒服|快乐|治愈|惬意|幸福|好烦|好累)了?$", trim_tone(part))
                or re.fullmatch(r"我?(?:今天|昨天|刚才|刚刚|最近)?我?又?(?:下(?:了|起了?)?雨|"
                                r"(?:去|在|正|正在|刚去|刚)?(?:听|看|打|玩|练|跑|踢|读)[\w]{1,6})了?", trim_tone(part)))


def _candidates(parts, suggestions, message):
    """模型优先，漏标时只补明确资料。一个分句最多使用一次，保留用户表达顺序。"""
    from core.turns import confirmed_text
    eligible = set(eligible_parts(confirmed_text(message))).intersection(parts)
    local = {part: kind for part in eligible if (kind := local_kind(part))}
    proposed = _proposals(parts, suggestions)
    stats = dict(local=len(local), model=len(proposed), duplicates=len(local.keys() & proposed.keys()))

    # 合并摘录可能包含多条独立事实。完整可拆的按分句核对，否则只用整句，避免重复写入。
    covered = set()
    for quote, decision in list(proposed.items()):
        split = [p.strip() for p in re.split("[，,]", quote)]
        if len(split) < 2:
            continue
        if all(p in local for p in split) or any(profile_key(p) or song_preference(p) for p in split if p in local):
            del proposed[quote]
            for part in split:
                if part in local and (part not in proposed or decision[0] in ("不记", "线索")):
                    proposed[part] = decision
        else:
            if any(proposed.get(p, (None,))[0] in ("不记", "线索") for p in split):
                del proposed[quote]
                continue
            covered.update(p for p in split if p in parts)
    facts = {}
    clues = []
    for index, part in enumerate(parts):
        if part in covered:
            continue
        kind, value = proposed.get(part, (local.get(part), 3))
        if kind == "不记":
            continue
        observation = impressions.observation(part) if part in eligible and part not in local else None
        if kind not in KINDS or (part not in local and _weak_signal(part, observation)):
            if observation and part not in clues:
                clues.append(part)
            continue
        states = _memory_states(part)
        key = tuple(sorted(states)) or profile_key(part) or ("原话", normalized(trim_tone(part)))
        facts[key] = _Choice(index, part, kind, value, part in proposed)

    ranked = sorted(facts.values(), key=lambda c: (not c.suggested, -c.value, c.index))
    return sorted(ranked[:2], key=lambda c: c.index), clues[:2], stats


def save_suggestions(path, data, message, suggestions, start, *, attention=50, changes=None,
                     today=None, book=None, checked=None):
    """只处理完整送达的本轮原话。模型漏标时，本地仍可保存明确事实。"""
    if not data or data["mode"] != "自动":
        return diagnostics.memory_result(reason="disabled" if data else "unavailable")
    if not isinstance(suggestions, list):
        return diagnostics.memory_result(reason="incomplete")
    if blocked(message):
        return diagnostics.memory_result(reason="filtered")
    parts = _parts(message)
    if not parts and not data.get("clues"):
        return diagnostics.memory_result(reason="filtered")
    latest = load_memory(path, notify=False)
    # 等待期间允许另一个窗口追加手记，修改、清空或切换模式则取消本轮写入。
    if (latest is None or latest["mode"] != "自动" or latest["start"] != data["start"]
            or latest["items"][:len(data["items"])] != data["items"]
            or latest.get("clues") != data.get("clues")):
        return diagnostics.memory_result(reason="unavailable" if latest is None else "changed")
    candidates, clues, stats = _candidates(parts, suggestions, message)
    emotion = None
    if len(candidates) == 1 and changes and normalized(candidates[0].text) == normalized(message):
        peak = max(changes.values())
        strongest = [key for key, value in changes.items() if value == peak and value >= 5]
        if len(strongest) == 1:
            emotion = strongest[0]
    today = today or beijing_now().date().isoformat()
    updated = deepcopy(latest)
    count = 0
    for choice in candidates:
        # 模型评分只能有限调整已有权重。提及次数、时间衰减、手动优先级仍由本机控制。
        weight = max(0, min(100, attention + 15 * (choice.value - 3)))
        ok, _ = remember(updated, choice.text, max(start, latest["start"]), choice.kind,
                         attention=weight, emotion=emotion, today=today)
        count += int(ok)
    stats["candidates"] = impressions.update(book, updated, message, clues, today, checked=checked)
    if updated == latest:
        if candidates:
            reason = "unchanged"
        elif not parts:
            reason = "filtered"
        elif suggestions and not stats["model"]:
            reason = "unverified"
        elif stats["model"]:
            reason = "transient"
        else:
            reason = "no_match"
        return diagnostics.memory_result(**stats, reason=reason)
    if not save_memory(path, updated):
        return diagnostics.memory_result(**dict(stats, candidates=0), reason="failed")
    diagnostics.memory_result(**stats, saved=count)
