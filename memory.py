"""长期记忆的读写和本地指令。文件单独存放，所有会话共享长期记忆。"""
import json
import re
from datetime import date

from conversations import get_last_message
from pricing import beijing_now, save_json

KINDS = ("基础", "事件", "情感", "共同")
MODES = {"开启自动记忆": "自动", "关闭自动记忆": "手动", "暂停记忆": "暂停"}
HELP = """汐月：可以这样管理长期记忆
  记住 我喜欢看海    或在聊天后输入「记住这件事」
  查看记忆          查看记忆 看海
  修改记忆 1 我更喜欢爬山    忘记 1
  关闭自动记忆 / 开启自动记忆 / 暂停记忆
  手动模式仍会参考旧记忆。暂停时不提取也不引用，仍可管理。
  修改、忘记或暂停会让模型从新一段对话开始，原聊天记录仍可在本机查看。"""
# 基础过滤只能减少误存。不要在聊天中输入密钥、密码等隐私。
PRIVATE = re.compile(
    r"密码|口令|验证码|密钥|私钥|身份证|银行卡|手机号|住址|家庭地址|"
    r"api[\s_-]*key|password|secret|access[_ -]?token|sk-[a-z0-9_-]{6,}|"
    r"\d{8,}|1[3-9]\d[ -]?\d{4}[ -]?\d{4}|[\w.+-]+@[\w.-]+\.\w+", re.I
)


def load_memory(path):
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
    except (OSError, ValueError, KeyError, TypeError):
        print("  无法读取 memories.json，已保留原文件。本轮不使用长期记忆。")
        return None


def save_memory(path, data):
    try:
        save_json(path, data)
        return True
    except (OSError, ValueError):
        print("  记忆未保存，请检查文件权限和磁盘空间。")
        return False


def normalized(text):
    return re.sub(r"\s+", "", text).rstrip("。！!.").casefold()


def profile_key(text):
    """只有明确且通常唯一的资料才允许自动替换，多个爱好可以共存。"""
    if re.fullmatch(r"(?:我叫|我的名字是|我改名叫)[\w·-]{1,16}[。！!]?", text):
        return "名字"
    if re.fullmatch(r"我(?:的)?生日(?:是|在)\s*[\d年月日号./-]+[。！!]?", text):
        return "生日"
    if re.fullmatch(r"我(?:现在)?最喜欢的颜色是[\w]{1,8}[。！!]?", text):
        return "颜色"
    return None


def remember(data, text, start, kind="手记", number=None):
    """返回操作结果。自动提取永远不能覆盖手动指定的资料。"""
    text = text.strip()
    manual = kind == "手记"
    if not normalized(text) or len(text) > 180 or PRIVATE.search(text):
        return "请写 1 到 180 字的内容，避免密码、联系方式等隐私。" if manual else ""
    target = None
    key = profile_key(text)
    for item in data["items"]:
        if number == item["id"]:
            target = item
            continue
        if normalized(item["text"]) == normalized(text):
            if number is not None or not manual or item["source"] == "手动":
                return f"第 {item['id']} 条已记过了。" if manual else ""
            target = item  # 同一句话手动确认后，后续自动提取不能改写它。
        elif key and profile_key(item["text"]) == key:
            if number is not None:
                return f"这项资料已存在，请修改第 {item['id']} 条。"
            if not manual and item["source"] == "手动":
                return f"已保留手动记忆 {item['id']}，如需更改请用「修改记忆」。"
            target = item

    if target is None:
        if number is not None:
            return "找不到这个编号，请先查看记忆。"
        target = {"id": data["next_id"]}
        data["next_id"] += 1
        data["items"].append(target)
        action = "已记住"
    else:
        action = "已更新"
        if normalized(target["text"]) != normalized(text):
            data["start"] = start
            action = "已更新并开始新对话"
    target.update(text=text, source="手动" if manual else "自动", kind=kind,
                  date=beijing_now().date().isoformat())
    return f"{action} [{target['id']}] {text}"


def show_memory(data, keyword):
    print(f"汐月：长期记忆（当前模式：{data['mode']}）")
    found = False
    for item in data["items"]:
        if keyword.casefold() in item["text"].casefold():
            found = True
            print(f"  [{item['id']}] {item['text']}  "
                  f"（{item['source']} · {item['kind']} · {item['date']}）")
    if not found:
        print("  没有匹配的记忆。" if keyword else "  还没有长期记忆。")


def handle_command(path, message, history, start=None):
    """本地指令不进入聊天记录，也不调用模型。"""
    if start is None:
        start = len(history)
    if message == "记忆帮助":
        print(HELP)
        return True
    # 「忘记带伞了」等日常话语仍走聊天，避免误删。
    match = re.fullmatch(
        r"(?:汐月[，,：:\s]+)?(查看记忆|修改记忆|忘记记忆|忘记(?=[0-9：:\s]|$)|请?记住)[：:，,\s]*(.*)",
        message,
    )
    if not match and message not in MODES:
        return False
    data = load_memory(path)
    if data is None:
        return True
    if message in MODES:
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
                    print("汐月：还没有上一句话，可以直接输入「记住 我喜欢看海」。")
                    return True
            result = remember(data, value, start)
        elif command == "修改记忆":
            edit = re.fullmatch(r"([0-9]{1,9})[：:\s]+(.+)", value)
            if not edit:
                print("汐月：请按这个格式输入「修改记忆 1 我喜欢看海」。")
                return True
            result = remember(data, edit[2], start, number=int(edit[1]))
        else:
            if not re.fullmatch(r"[0-9]{1,9}", value):
                print("汐月：请先查看记忆，再输入「忘记 编号」。")
                return True
            items = [item for item in data["items"] if item["id"] != int(value)]
            if len(items) == len(data["items"]):
                print("汐月：找不到这个编号。")
                return True
            data["items"] = items
            # 不再将旧对话交给模型，避免刚删掉的事实从最近 20 条中再次出现。
            data["start"] = start
            result = f"已忘记第 {value} 条，接下来从新对话开始。旧聊天仍保留在本机。"
    if save_memory(path, data):
        print("汐月：" + result)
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
    changes = []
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
        result = remember(data, text, start, suggestion["kind"])
        if result:
            changes.append(result)
    if changes and save_memory(path, data):
        for change in changes:
            print("  自动记忆 · " + change)
