"""只访问 DeepSeek 公开价格页，不读取密钥，也不发送聊天内容。"""
import html
import re
import threading
from datetime import timedelta
from http.client import HTTPException
from urllib.request import urlopen

from services import diagnostics, pricing
from services.storage import save_json

URL = "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/"
INTERVAL = timedelta(hours=24)
LOCK = threading.Lock()


def clean(cell):
    text = re.sub(r"<[^>]*>", "", cell)
    return re.sub(r"\s+", "", html.unescape(text)).lower()


def parse_prices(page, model=pricing.MODEL):
    """按模型列和行标题匹配价格。若官网更换单位或时间规则，保留旧缓存。"""
    if "周一至周五（不含中国法定节假日）9:00-12:00、14:00-18:00" not in clean(page):
        raise ValueError("时段规则有变化")
    labels = {
        "百万tokens输入（缓存命中）": "cache_hit",
        "百万tokens输入（缓存未命中）": "cache_miss",
        "百万tokens输出": "output",
    }
    for table in re.findall(r"<table\b[^>]*>(.*?)</table>", page, re.S | re.I):
        rows = []
        for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", table, re.S | re.I):
            cells = re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", row, re.S | re.I)
            rows.append([clean(cell) for cell in cells])
        if not rows or not rows[0] or rows[0][0] != "模型":
            continue
        models = [re.sub(r"\(\d+\)$", "", cell) for cell in rows[0][1:]]
        if models.count(model) != 1:
            raise ValueError("模型列有变化")
        # 价格行左侧有合并单元格，模型列始终在最右侧。
        column = models.index(model) - len(models)
        prices = {"peak": {}, "off_peak": {}}
        category = None
        for row in rows[1:]:
            header = row[:-len(models)]
            for cell in header:
                if cell in labels:
                    category = labels[cell]
            if not header or header[-1] not in ("空闲时段", "高峰时段"):
                category = None
                continue
            period = "peak" if header[-1] == "高峰时段" else "off_peak"
            if category is None or category in prices[period]:
                raise ValueError("缺少或重复价格类别")
            match = re.fullmatch(r"(\d+(?:\.\d+)?)元", row[column])
            if not match:
                raise ValueError("价格单位或格式有变化")
            prices[period][category] = float(match[1])
        if pricing.valid_prices(prices):
            return prices
    raise ValueError("未找到完整价格表")


def fetch_prices(model=pricing.MODEL):
    with urlopen(URL, timeout=5) as response:
        page = response.read(1_000_001)
    if len(page) > 1_000_000:
        raise ValueError("价格页过大")
    return parse_prices(page.decode("utf-8"), model)


def refresh_prices(model=pricing.MODEL):
    """手动和定时更新共用同一条路径，六个价格全部有效才写入。"""
    with LOCK:
        try:
            prices = fetch_prices(model)
            old = pricing.read_table(pricing.CACHE_FILE)
            data = {key: table for key, table in old.items() if pricing.valid_prices(table)}
            stamps = old.get("updated_by_model")
            if not isinstance(stamps, dict):
                stamps = {key: old.get("last_updated") for key in data}
            stamps[model] = pricing.beijing_now().isoformat()
            data[model] = prices
            data["updated_by_model"] = stamps
            save_json(pricing.CACHE_FILE, data)
        except (OSError, HTTPException, ValueError) as error:
            diagnostics.record("prices", error)
            return False
    return True


def update_due(last, now):
    return last is None or last > now or now - last >= INTERVAL


def start_auto_update(root=None):
    """后台等待到上次同步满 24 小时。启动时过期则立即更新，失败后一小时再试。"""
    from services.config import load_config

    stop = threading.Event()

    def worker():
        # 每分钟在本地检查是否换了模型，网络请求仍按每个模型每天一次调度。
        retry_after = {}
        while not stop.is_set():
            model = load_config(root)["model"]["name"] if root else pricing.MODEL
            now = pricing.beijing_now()
            last = pricing.last_update(pricing.load_prices(model))
            if update_due(last, now) and now >= retry_after.get(model, now):
                if not refresh_prices(model):
                    retry_after[model] = now + timedelta(hours=1)
            stop.wait(60)

    threading.Thread(target=worker, name="price-update", daemon=True).start()
    return stop
