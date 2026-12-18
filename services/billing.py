"""只保存累计数字，不记录问题、回复或密钥。"""
import json
from threading import Lock
from decimal import Decimal, InvalidOperation

from character.identity import NAME
from core.interaction import say
from services import diagnostics
from services.storage import DATA_DIR, USAGE_STATS, save_json

STATS_FILE = DATA_DIR / USAGE_STATS
STATS_LOCK = Lock()


def money(value):
    return f"¥{value:.8f}"


def is_count(value):
    return type(value) is int and value >= 0


def cache_tokens(usage):
    """兼容 DeepSeek 的命中字段和 SDK 的嵌套字段。缺少明细时不虚构命中量。"""
    total = usage.prompt_tokens
    hits = getattr(usage, "prompt_cache_hit_tokens", None)
    misses = getattr(usage, "prompt_cache_miss_tokens", None)
    if hits is None:
        details = getattr(usage, "prompt_tokens_details", None)
        hits = getattr(details, "cached_tokens", None)
    if hits is None and is_count(misses):
        hits = total - misses
    if misses is None and is_count(hits):
        misses = total - hits
    if is_count(hits) and is_count(misses) and hits + misses == total:
        return hits, misses
    return None


def calculate_cost(usage, rates):
    """返回人民币估算值。用十进制数保留很小的金额，累计前不四舍五入。"""
    if not rates or usage is None:
        return None
    if not is_count(usage.prompt_tokens) or not is_count(usage.completion_tokens):
        return None
    counts = cache_tokens(usage)
    if counts is None:
        return None
    hits, misses = counts
    hit_cost = hits * Decimal(str(rates["cache_hit"]))
    miss_cost = misses * Decimal(str(rates["cache_miss"]))
    output_cost = usage.completion_tokens * Decimal(str(rates["output"]))
    return (hit_cost + miss_cost + output_cost) / 1_000_000


def load_stats():
    stats = {"rounds": 0, "input": 0, "output": 0, "unpriced": 0,
             "missing_usage": 0, "cost": "0"}
    try:
        data = json.loads(STATS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return stats
    if not isinstance(data, dict) or not all(is_count(data.get(k)) for k in stats if k != "cost"):
        raise ValueError("统计文件格式有误")
    if not isinstance(data.get("cost"), str):
        raise ValueError("累计费用格式有误")
    cost = Decimal(data["cost"])
    if not cost.is_finite() or cost < 0:
        raise ValueError("累计费用有误")
    return data


def show_usage(usage, cost, price_info):
    """只在用户开启逐条显示时输出本次用量。"""
    rates, period, _, note = price_info
    if usage is None:
        say("  本次缺少用量数据，无法估算费用。")
        return

    total = usage.prompt_tokens + usage.completion_tokens
    say(f"  Token  输入 {usage.prompt_tokens}  输出 {usage.completion_tokens}  合计 {total}")
    if cost is not None:
        say(f"  本次预估 {money(cost)}（{period}时段）")
    elif rates:
        say("  缓存用量不完整，本次只统计 Token。")
    if note:
        say("  " + note)


def record_usage(usage, price_info, *, show_details=False):
    """显示开关只影响本轮输出，始终记录累计用量。"""
    rates = price_info[0]
    has_usage = (is_count(getattr(usage, "prompt_tokens", None))
                 and is_count(getattr(usage, "completion_tokens", None)))
    cost = calculate_cost(usage, rates) if has_usage else None

    if show_details:
        show_usage(usage if has_usage else None, cost, price_info)

    # 主动问候和用户发起的对话可能同时收到响应，串行保存本机累计值。
    with STATS_LOCK:
        add_usage(usage, has_usage, cost)


def add_usage(usage, has_usage, cost):
    try:
        stats = load_stats()
        stats["rounds"] += 1
        if has_usage:
            stats["input"] += usage.prompt_tokens
            stats["output"] += usage.completion_tokens
        else:
            stats["missing_usage"] += 1
        if cost is None:
            stats["unpriced"] += 1
        else:
            stats["cost"] = str(Decimal(stats["cost"]) + cost)
        save_json(STATS_FILE, stats)
    except (OSError, ValueError, InvalidOperation, RecursionError) as error:
        diagnostics.record("usage", error)
        say("  本次统计未保存，请检查 usage_stats.json 和文件权限。")


def stats_snapshot():
    try:
        with STATS_LOCK:
            return load_stats()
    except (OSError, ValueError, InvalidOperation, RecursionError) as error:
        diagnostics.record("usage", error)
        return None


def show_stats():
    stats = stats_snapshot()
    if stats is None:
        say(f"{NAME}：无法读取 usage_stats.json，已保留原文件。")
        return
    total = stats["input"] + stats["output"]
    say(f"{NAME}：本机累计 {stats['rounds']} 次模型响应")
    say(f"  Token  输入 {stats['input']}  输出 {stats['output']}  合计 {total}")
    say(f"  累计预估 {money(Decimal(stats['cost']))}（以平台账单为准）")
    if stats["unpriced"]:
        say(f"  另有 {stats['unpriced']} 轮未纳入估算，其中 {stats['missing_usage']} 轮缺少用量。")
