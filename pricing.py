"""汐月的本地价格表和北京时间。价格单位为人民币元 / 百万 Token。"""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from interaction import say

ROOT = Path(__file__).resolve().parent
MODEL = "deepseek-flash"
BEIJING = timezone(timedelta(hours=8))
PRICE_FILE = ROOT / "prices.json"
CACHE_FILE = ROOT / "prices_cache.json"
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


def beijing_now():
    return datetime.now(BEIJING)


def is_peak_period(now):
    now = now.astimezone(BEIJING)
    month_day = now.month * 100 + now.day
    is_holiday = any(start <= month_day <= end for start, end in HOLIDAYS.get(now.year, []))
    peak_hour = 9 <= now.hour < 12 or 14 <= now.hour < 18
    return now.weekday() < 5 and not is_holiday and peak_hour


def save_json(path, data):
    """先完整写入临时文件，再替换旧文件，避免中途退出损坏记录。"""
    f = NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False,
                           prefix=".xiyue-", suffix=".tmp")
    temp = Path(f.name)
    try:
        with f:
            json.dump(data, f, ensure_ascii=False, indent=4, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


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


def load_prices():
    """优先使用上次验证成功的缓存，缺失或损坏时用项目自带的价格。"""
    for path in (CACHE_FILE, PRICE_FILE):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict) and valid_prices(data.get(MODEL)):
                return data
        except (OSError, ValueError):
            continue
    return {}


def last_update(data):
    try:
        stamp = datetime.fromisoformat(data["last_updated"])
        if stamp.tzinfo is not None:
            return stamp.astimezone(BEIJING)
    except (KeyError, ValueError, TypeError, OverflowError):
        pass
    return None


def get_current_price(now=None):
    """锁定本次请求的价格和时段。时段或单价后来改变，也不重算历史费用。"""
    now = (now or beijing_now()).astimezone(BEIJING)
    data = load_prices()
    period = "peak" if is_peak_period(now) else "off_peak"
    rates = data.get(MODEL, {}).get(period)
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


def show_prices():
    rates, period, last, note = get_current_price()
    say(f"汐月：{MODEL} · {period}时段（北京时间）")
    if rates:
        say(f"  每百万 Token（元）  命中 {rates['cache_hit']:g}  "
              f"未命中 {rates['cache_miss']:g}  输出 {rates['output']:g}")
    if last:
        say(f"  上次同步 {last:%Y-%m-%d %H:%M}（北京）")
    if note:
        say("  " + note)
