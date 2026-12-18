"""桌宠主动问候。只在用户启用后运行。没有触发条件时不请求模型。"""
import json
from datetime import timedelta
from decimal import Decimal

from services.billing import record_usage
from memory.conversations import current, load_book
from memory.long_term import load_memory
from time_system.network_clock import beijing_now
from character.personality import personality_prompt
from services.pricing import get_current_price, load_prices
from services import config, storage
from services.history_store import active_path
from time_system.time_chat import duration
from time_system.session import parse_time

LEDGER = storage.GREETING_STATS
MAX_OUTPUT = 128


def quiet(now, rules=None):
    rules = rules or config.DEFAULTS["initiative"]
    start, end = rules["quiet_start"], rules["quiet_end"]
    if start < end:
        return start <= now.hour < end
    return now.hour >= start or now.hour < end


def latest_turn(book, memory):
    """只允许当前会话最新的完整一轮。删除、切换、暂停后不借用旧话题。"""
    turns = current(book)["turns"]
    if not turns or not memory or memory["mode"] == "暂停":
        return None
    turn = turns[-1]
    if ("user" not in turn or "assistant" not in turn or turn["pos"] < memory["start"]
            or turn["pos"] + 2 != book["next_pos"]):
        return None
    return turn


def read_ledger(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if (not isinstance(data, dict) or not parse_time(data.get("checked"))
            or any(type(data.get(k)) is not int for k in ("pos", "count", "sent"))
            or not 1 <= data["count"] <= config.LIMITS["daily_limit"][1]
            or not 0 <= data["sent"] <= 2
            or type(data.get("reserved", 0)) not in (int, float)
            or not 0 <= data.get("reserved", 0) <= config.LIMITS["daily_budget"][1]):
        raise ValueError("主动聊天的统计记录有误，暂停判断")
    return data


def next_attempt(now, turn, ledger, rules=None):
    """返回今天的尝试序号和连续问候次数。沉默、错误、取消都不重复请求。"""
    rules = rules or config.DEFAULTS["initiative"]
    gap = timedelta(hours=rules["min_interval_hours"])
    if not turn or quiet(now, rules):
        return None
    last = parse_time(turn.get("replied_at"))
    if last is None or now - last < gap:
        return None
    count = sent = 0
    if ledger:
        checked = parse_time(ledger["checked"])
        if checked.date() == now.date():
            count = ledger["count"]
        if count >= rules["daily_limit"] or now - checked < gap:
            return None
        if ledger["pos"] == turn["pos"]:
            sent = ledger["sent"]
            # 未回复时只再给一次机会，等待时间加倍。沉默或失败时 sent 为 0。
            if sent != 1 or now - checked < 2 * gap:
                return None
    return count + 1, sent + 1


def make_messages(now, turn, number):
    elapsed = duration((now - parse_time(turn["replied_at"])).total_seconds())
    occasion = "上次主动问候后还没有回复，优先留出空间，不重复问候。" if number == 2 else ""
    instruction = (
        f"北京时间{now:%m月%d日 %H:%M}，距上轮交流{elapsed}。{occasion}"
        "结合性格和上轮话题判断现在是否适合主动说一句。对方想独处、在忙或没有自然话题就保持沉默。"
        "不猜行踪，不催回复，不施压，不虚构经历。只输出 JSON，沉默时输出 "
        '{"speak":false}，开口时输出 {"speak":true,"message":"一句简短的话"}。'
    )
    return [
        {"role": "system", "content": personality_prompt()},
        {"role": "user", "content": turn["user"][:140]},
        {"role": "assistant", "content": turn["assistant"][:100]},
        {"role": "user", "content": instruction},
    ]


def reserve_budget(messages, model, rules, ledger, count):
    """预估最贵时段、无缓存时的用量。改次数或预算也保留当天已预留的费用。"""
    table = load_prices(model).get(model)
    if not table:
        return None
    size = len(json.dumps(messages, ensure_ascii=False).encode("utf-8")) + 512
    cost = max(size * Decimal(str(table[p]["cache_miss"])) +
               MAX_OUTPUT * Decimal(str(table[p]["output"])) for p in ("peak", "off_peak"))
    cost /= 1_000_000
    budget = Decimal(str(rules["daily_budget"]))
    # 旧版每次至多预留 0.02 元。跨天后从第一条重新统计。
    previous = 0 if count == 1 else ledger.get("reserved", (count - 1) * 0.02)
    total = Decimal(str(previous)) + cost
    if cost * rules["daily_limit"] > budget or total > budget:
        return None
    return float(total)


def load_latest_turn(root):
    """判断和显示问候前，都从同一目录重新核对最新一轮对话和记忆设置。"""
    book = load_book(active_path(root))
    return latest_turn(book, load_memory(root / storage.MEMORIES))


def check(client, root, cancelled):
    """在专用线程判断一次，返回待显示的短句。后台不重试，也不写入聊天历史。"""
    now = beijing_now()
    settings = config.load_config(root)
    rules = settings["initiative"]
    model = settings["model"]["name"]
    if not rules["enabled"] or quiet(now, rules) or cancelled():
        return None
    path = root / LEDGER
    turn = load_latest_turn(root)
    ledger = read_ledger(path)
    attempt = next_attempt(now, turn, ledger, rules)
    if not attempt:
        return None
    count, number = attempt
    messages = make_messages(now, turn, number)
    reserved = reserve_budget(messages, model, rules, ledger, count)
    if reserved is None or cancelled():
        return None
    # 发请求前先占一次额度。只有桌面实际收到后才会把 sent 改成 1 或 2。
    record = dict(checked=now.isoformat(), count=count, pos=turn["pos"], sent=0, reserved=reserved)
    storage.save_json(path, record)
    if cancelled():
        return None
    price = get_current_price(now, model)
    result = client.with_options(max_retries=0, timeout=8).chat.completions.create(
        model=model, messages=messages, max_tokens=MAX_OUTPUT,
        response_format={"type": "json_object"}, extra_body={"thinking": {"type": "disabled"}},
    )
    record_usage(result.usage, price)
    if cancelled() or not result.choices:
        return None
    raw = result.choices[0].message.content
    data = json.loads(raw) if raw else None
    if not isinstance(data, dict) or data.get("speak") is not True:
        return None
    text = data.get("message")
    if not isinstance(text, str) or not 0 < len(text.strip()) <= 100:
        return None
    return record, number, text.strip()


def acknowledge(root, draft):
    """交付前再次核对最新对话，避免与删除、暂停、切换对话等操作交错。"""
    record, number, text = draft
    rules = config.load_config(root)["initiative"]
    turn = load_latest_turn(root)
    path = root / LEDGER
    if (turn is None or turn["pos"] != record["pos"] or read_ledger(path) != record
            or not rules["enabled"] or quiet(beijing_now(), rules)):
        return None
    storage.save_json(path, dict(record, sent=number))
    return turn["pos"], text
