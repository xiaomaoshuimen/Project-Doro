"""用本地参考价格练习时段判断。"""
from pathlib import Path
import json
from datetime import datetime


def load_prices():
    try:
        with open(Path(__file__).resolve().parents[2] / "services" / "prices.json", "r", encoding="utf-8") as f:
            content = f.read()

        prices = json.loads(content)
        return prices

    except FileNotFoundError:
        return {}


def is_peak_period():
    now = datetime.now()

    hour = now.hour
    weekday = now.weekday()

    is_weekday = weekday < 5
    is_peak_time = 9 <= hour < 12 or 14 <= hour < 18

    return is_weekday and is_peak_time


def get_current_price():
    data = load_prices()

    model_prices = data.get("deepseek-flash")

    if not model_prices:
        return None

    if is_peak_period():
        return model_prices["peak"]
    else:
        return model_prices["off_peak"]


if __name__ == "__main__":
    current_price = get_current_price()

    print(current_price)
