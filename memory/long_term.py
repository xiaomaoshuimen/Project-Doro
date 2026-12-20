"""长期记忆的读写和本地指令。文件单独存放，所有会话共享长期记忆。"""
import json
import re
from copy import deepcopy
from datetime import date

from character.identity import NAME
from core.interaction import say
from memory.chat_commands import confirm_delete
from memory.conversations import get_last_message, load_book
from time_system.network_clock import beijing_now
from services import diagnostics, history_store
from services.storage import save_json

KINDS = ("基础", "事件", "情感", "共同")
MODES = {"开启自动记忆": "自动", "关闭自动记忆": "手动", "暂停记忆": "暂停"}
HELP = f"""{NAME}：可以这样管理长期记忆
  记住 我喜欢看海    或在聊天后输入「记住这件事」
  保存成功不会另发提示，输入「查看记忆」可核对内容。
  查看记忆          查看记忆 看海
  修改记忆 看海 改成 我更喜欢爬山
  忘记 看海    匹配多条时请用更具体的关键词。
  忘记前请核对内容，再单独输入「确认删除」。其他输入取消。
  关闭自动记忆 / 开启自动记忆 / 暂停记忆
  手动模式仍会参考旧记忆。暂停时不提取也不引用，仍可管理。
  修改、忘记或暂停会让模型从新一段对话开始，原聊天记录仍可在本机查看。"""
# 基础过滤只能减少误存。不要在聊天中输入密钥、密码等隐私。
PRIVATE = re.compile(
    r"密码|口令|验证码|密钥|私钥|身份证|银行卡|手机号|住址|家庭地址|"
    r"api[\s_-]*key|password|secret|access[_ -]?token|sk-[a-z0-9_-]{6,}|"
    r"\d{8,}|1[3-9]\d[ -]?\d{4}[ -]?\d{4}|[\w.+-]+@[\w.-]+\.\w+", re.I
)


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
        if data["next_id"] < 1:
            raise ValueError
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


def profile_key(text):
    """只有明确且通常唯一的资料才允许自动替换，多个爱好可以共存。"""
    if re.fullmatch(r"我希望你叫我[\w· -]{1,24}", text):
        return "名字"
    if re.fullmatch(r"(?:我叫|我的名字是|我改名叫)[\w·-]{1,16}[。！!]?", text):
        return "名字"
    if re.fullmatch(r"我(?:的)?生日(?:是|在)\s*[\d年月日号./-]+[。！!]?", text):
        return "生日"
    if re.fullmatch(r"我(?:现在)?最喜欢的颜色是[\w]{1,8}[。！!]?", text):
        return "颜色"
    return None


def remember(data, text, start, kind="手记", number=None):
    """返回是否有改动和需要提醒的问题。成功时不生成回执。"""
    text = text.strip()
    manual = kind == "手记"
    if not normalized(text) or len(text) > 180 or PRIVATE.search(text):
        return False, "请写 1 到 180 字的内容，避免密码、联系方式等隐私。" if manual else ""
    target = None
    key = profile_key(text)
    for item in data["items"]:
        if number == item["id"]:
            target = item
            continue
        if normalized(item["text"]) == normalized(text):
            if number is not None:
                return False, "这条内容与另一条记忆重复，未修改。"
            if not manual or item["source"] == "手动":
                return False, ""
            target = item  # 同一句话手动确认后，后续自动提取不能改写它。
        elif key and profile_key(item["text"]) == key:
            if number is not None:
                return False, "这项资料已存在，请先查看记忆，找到原来的内容再修改。"
            if not manual and item["source"] == "手动":
                return False, ""  # 手动指定的资料优先。
            target = item

    if target is None:
        if number is not None:
            return False, "没有找到这条记忆，请先查看记忆。"
        target = {"id": data["next_id"]}
        data["next_id"] += 1
        data["items"].append(target)
    elif normalized(target["text"]) != normalized(text):
        data["start"] = start
    target.update(text=text, source="手动" if manual else "自动", kind=kind,
                  date=beijing_now().date().isoformat())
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
    old_texts = {item["id"]: normalized(item["text"]) for item in data["items"]}
    changed, problem = remember(updated, text, updated["start"])
    if problem:
        return False, False, problem
    if not changed:
        return True, False, ""
    replaced = any(old_texts.get(item["id"]) not in (None, normalized(item["text"]))
                   for item in updated["items"])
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
            say(f"  • {item['text']}  "
                  f"（{item['source']} · {item['kind']} · {item['date']}）")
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
    if save_memory(path, data):
        if clear_pending:
            from character import thoughts
            thoughts.clear(path.parent)
        say(f"{NAME}：" + result)
    return True


def can_extract(message):
    """先排除不会存入记忆的话，这样问候和普通问题只需要自然回复。"""
    if "我" not in message or PRIVATE.search(message):
        return False
    skip = r"别记|不要记|不用记|别保存|不要保存|不想被记|不许记|别把|不要把|别存|别记录|不要记录|不记录"
    uncertain = r'[?？“”「」"]|假如|假设|如果|例如|比如|也许|可能|是不是|扮演|翻译|举例|他说|她说'
    return not re.search(skip, message) and not re.search(uncertain, message)


def save_suggestions(path, data, message, suggestions, start):
    """只接收本轮用户原话，不从模型的回复或旧聊天中补写记忆。"""
    if not data or data["mode"] != "自动" or not isinstance(suggestions, list):
        return
    if not suggestions or not can_extract(message):
        return
    # 生成本轮回复期间，用户可能已经从聊天记录保存了手动记忆。
    # 重新读取最新快照，只把本轮建议合并进去，避免把旧快照整份写回。
    latest = load_memory(path, notify=False)
    if latest is None or latest["mode"] != "自动":
        return
    updated = deepcopy(latest)
    changed = False
    for suggestion in suggestions[:2]:
        if not isinstance(suggestion, dict) or suggestion.get("kind") not in KINDS:
            continue
        text = suggestion.get("text")
        if not isinstance(text, str) or not 3 <= len(text.strip()) <= 100 or text not in message:
            continue
        if "我" not in text:
            continue
        # 避免把“我喜欢看海报”截成“我喜欢看海”，或从转述里截出一句话。
        if not re.search(r"(?:^|[\s，,。！!、；;：:])" + re.escape(text.strip().rstrip("。！!.")) +
                         r"(?=$|[\s，,。！!、；;：:.])", message):
            continue
        updated_ok, _ = remember(updated, text, max(start, latest["start"]), suggestion["kind"])
        if updated_ok:
            changed = True
    if changed:
        save_memory(path, updated)
