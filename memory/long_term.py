"""长期记忆的读写和本地指令。文件单独存放，所有会话共享长期记忆。"""
import json
import re
from copy import deepcopy
from datetime import date

from character.emotions import BASELINE
from character.identity import NAME
from core.interaction import say
from memory.chat_commands import confirm_delete
from memory.conversations import get_last_message, load_book
from memory import impressions
from memory.extraction import PRIVATE, blocked, eligible_parts, identity_key, local_kind, match_quote
from memory.facts import fact_state, past_statement, trim_tone
from time_system.network_clock import beijing_now
from services import diagnostics, history_store
from services.storage import save_json

KINDS = ("基础", "事件", "情感", "共同")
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


def mark_previous(items):
    """旧版把相反的喜好存成两条。按记录顺序判断，不以重读时间刷新。"""
    latest = {}
    for item in reversed(items):
        if item.get("ended"):
            continue
        if past_statement(item["text"]):
            item["ended"] = item["date"]
            continue
        state = fact_state(item["text"])
        if state:
            key, value = state
            newer, since = latest.get(key, (value, None))
            if newer != value and item["source"] == "自动":
                item["ended"] = since
            latest[key] = value, item["date"]


def profile_key(text):
    """只有明确且通常唯一的资料才允许自动替换，多个爱好可以共存。"""
    key = identity_key(text)
    if key:
        return key
    state = fact_state(text)
    if state and state[0] == "颜色":
        return "颜色"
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
    state = fact_state(text)
    previous = []
    for item in data["items"]:
        if number == item["id"] or bool(ended) != bool(item.get("ended")):
            continue
        old_state = fact_state(item["text"])
        identical = normalized(item["text"]) == normalized(text)
        if identical or (state and state == old_state and not manual):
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
        elif state and old_state and state[0] == old_state[0]:
            if number is not None:
                return False, "这项资料已存在，请先查看记忆，找到原来的内容再修改。"
            if not manual and item["source"] == "手动":
                return False, ""
            if state == old_state:
                target = item
            else:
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
    # 先检查完整的一轮，再看连发中的最后一次更正，避免更正吞掉「别记」。
    from core.turns import confirmed_text
    return [] if blocked(message) else eligible_parts(confirmed_text(message))


def can_extract(message):
    return bool(_parts(message))


def _model_fact(part):
    """补充规则难以枚举的个人经历。模型不能把日常行为变成喜好。"""
    if not part.startswith(("我", "以前我", "小时候我", "从前我", "过去我")):
        return False
    if re.search(r"请你|帮我|你觉得|猜错了|记错了|误会了|开玩笑|没说过|我想问|我觉得你|^我(?:的)?(?:同事|家人|朋友|同学|亲戚|邻居|室友|妈妈|爸爸)", part):
        return False
    if past_statement(part) or impressions.MILESTONE.search(part):
        return True
    # 日常感受、计划、口头猜测和不完整偏好先不当成长期事实。
    if impressions.observation(part) or re.search(r"今天|这次|刚才|打算|想去|喜欢|讨厌|^我叫|生日|[<>{}]", part):
        return False
    return bool(re.search(r"以前|一直|常常|习惯|每年|每周|从小|长大|搬到|考上|参加|去年|开始|约定|一起|认识|梦想|害怕|在意|难忘|重要|成为|养了|决定|学了|写了|做了|做出|成功|实现", part))


def _candidates(parts, suggestions):
    """合并本地识别和模型摘录。同一个事实只记一次，冲突按用户的语序取最后一句。"""
    local = {part: kind for part in parts if (kind := local_kind(part))}
    proposed = {}
    for suggestion in suggestions[:2]:
        if not isinstance(suggestion, dict) or suggestion.get("kind") not in KINDS + ("线索",):
            continue
        part = match_quote(parts, suggestion.get("text"))
        if part:
            proposed[part] = suggestion["kind"]
    facts = {}
    clues = []
    for index, part in enumerate(parts):
        kind = local.get(part)
        if not kind and proposed.get(part) in KINDS and _model_fact(part):
            kind = proposed[part]
        if kind:
            state = fact_state(part)
            key = (state[0] if state else profile_key(part)) or ("原话", normalized(trim_tone(part)))
            facts[key] = (index, part, kind)
        elif impressions.observation(part):
            clues.append(part)
    # 明确事实优先于补充经历。一轮最多两条，最终仍按说话顺序落盘。
    ranked = sorted(facts.values(), key=lambda row: (row[1] not in local, row[0]))
    stats = dict(local=len(local), model=len(proposed), duplicates=len(local.keys() & proposed.keys()))
    return sorted(ranked[:2]), clues[:2], stats


def save_suggestions(path, data, message, suggestions, start, *, attention=50, changes=None,
                     today=None, book=None, checked=None):
    """只处理已经送达的本轮原话，永远不依赖模型返回记忆标签才能保存明确事实。"""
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
    candidates, clues, stats = _candidates(parts, suggestions)
    emotion = None
    if len(candidates) == 1 and changes and normalized(candidates[0][1]) == normalized(message):
        peak = max(changes.values())
        strongest = [key for key, value in changes.items() if value == peak and value >= 5]
        if len(strongest) == 1:
            emotion = strongest[0]
    today = today or beijing_now().date().isoformat()
    updated = deepcopy(latest)
    count = 0
    for _, text, kind in candidates:
        ok, _ = remember(updated, text, max(start, latest["start"]), kind,
                         attention=attention, emotion=emotion, today=today)
        count += int(ok)
    stats["candidates"] = impressions.update(book, updated, message, clues, today, checked=checked)
    if updated == latest:
        return diagnostics.memory_result(**stats, reason="unchanged" if candidates else "no_match")
    if not save_memory(path, updated):
        return diagnostics.memory_result(**dict(stats, candidates=0), reason="failed")
    diagnostics.memory_result(**stats, saved=count)
