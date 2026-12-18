"""Doro 的本地价格表和北京时间。价格单位为人民币元 / 百万 Token。"""
import json
from datetime import datetime, timedelta
from pathlib import Path

from character.identity import NAME
from time_system.network_clock import BEIJING, beijing_now
from core.interaction import say
from services.storage import DATA_DIR, PRICES_CACHE

MODEL = "deepseek-flash"
PRICE_FILE = Path(__file__).with_name("prices.json")
CACHE_FILE = DATA_DIR / PRICES_CACHE
PERIODS = {"peak": "高峰", "off_peak": "空闲"}
CATEGORIES = ("cache_hit", "cache_miss", "output")

# 国务院办公厅公布的放假日期，按月日存放，含首尾。周末即使补班也算空闲。
# 2026 https://www.beijing.gov.cn/zhengce/zhengcefagui/202511/t20251104_4258873.html
# 2027 https://www.forestry.gov.cn/lyj/1/szxx/20261105/695102.html
HOLIDAYS = {
    2026: [(101, 103), (215, 223), (404, 406), (501, 505),
           (619, 621), (925, 927), (1001, 1007)],
    2027: [(101, 103), (205, 213), (403, 405), (501, 505),
           (609, 609), (915, 915), (1001, 1007)],
}


def is_peak_period(now):
    now = now.astimezone(BEIJING)
    month_day = now.month * 100 + now.day
    is_holiday = any(start <= month_day <= end for start, end in HOLIDAYS.get(now.year, []))
    peak_hour = 9 <= now.hour < 12 or 14 <= now.hour < 18
    return now.weekday() < 5 and not is_holiday and peak_hour


def valid_prices(table):
    if not isinstance(table, dict):
        return False
    for period in PERIODS:
        rates = table.get(period)
        if not isinstance(rates, dict):
            return False
        for key in CATEGORIES:
            price = rates.get(key)
            if type(price) not in (float, int) or not (0 < price <= 10000):
                return False
        if rates["cache_hit"] > rates["cache_miss"]:
            return False
    return all(table["peak"][k] >= table["off_peak"][k] for k in CATEGORIES)


def read_table(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def available_models():
    """只列出在本地有有效计价表的模型。"""
    return sorted({name for path in (PRICE_FILE, CACHE_FILE)
                   for name, table in read_table(path).items()
                   if name.startswith("deepseek-") and valid_prices(table)})


def load_prices(model=MODEL):
    """每个模型独立选取价格。保留旧版单模型缓存的时间戳。"""
    for path in (CACHE_FILE, PRICE_FILE):
        data = read_table(path)
        if valid_prices(data.get(model)):
            stamps = data.get("updated_by_model")
            stamp = stamps.get(model) if isinstance(stamps, dict) else data.get("last_updated")
            return {model: data[model], "last_updated": stamp}
    return {}


def last_update(data):
    try:
        stamp = datetime.fromisoformat(data["last_updated"])
        if stamp.tzinfo is not None:
            return stamp.astimezone(BEIJING)
    except (KeyError, ValueError, TypeError, OverflowError):
        pass
    return None


def get_current_price(now=None, model=MODEL):
    """锁定本次请求的价格和时段。时段或单价后来改变，也不重算历史费用。"""
    now = (now or beijing_now()).astimezone(BEIJING)
    data = load_prices(model)
    period = "peak" if is_peak_period(now) else "off_peak"
    rates = data.get(model, {}).get(period)
    last = last_update(data)
    notes = []
    if now.year not in HOLIDAYS:
        notes.append("该年假期表待补充，按星期估算")
    if not rates:
        notes.append("无可用价格，请输入“更新价格”")
    elif last is None:
        notes.append("本地参考价，尚未同步")
    elif not timedelta(0) <= now - last < timedelta(days=1):
        notes.append("价格待更新，暂用上次缓存")
    return rates, PERIODS[period], last, "，".join(notes)


def show_prices(model=MODEL):
    rates, period, last, note = get_current_price(model=model)
    say(f"{NAME}：{model} · {period}时段（北京时间）")
    if rates:
        say(f"  每百万 Token（元）  命中 {rates['cache_hit']:g}  "
              f"未命中 {rates['cache_miss']:g}  输出 {rates['output']:g}")
    if last:
        say(f"  上次同步 {last:%Y-%m-%d %H:%M}（北京）")
    if note:
        say("  " + note)
