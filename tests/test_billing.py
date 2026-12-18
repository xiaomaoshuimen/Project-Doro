"""运行 python -m unittest discover -s tests。只使用临时文件和模拟数据。"""
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from services import billing, config
from core import chat as main
from services import price_update
from services import pricing
from services.storage import save_json

RATES = {
    "peak": {"cache_hit": 0.04, "cache_miss": 2, "output": 8},
    "off_peak": {"cache_hit": 0.02, "cache_miss": 1, "output": 4},
}


def usage():
    return SimpleNamespace(prompt_tokens=3000, completion_tokens=500,
                           prompt_cache_hit_tokens=1000, prompt_cache_miss_tokens=2000)


def sample_page():
    header = "<tr><td>模型</td><td>another</td><td>deepseek-flash<sup>(1)</sup></td></tr>"
    rows = []
    labels = ["百万tokens输入<br>（缓存命中）", "百万tokens输入（缓存未命中）", "百万tokens输出"]
    for label, key in zip(labels, pricing.CATEGORIES):
        rows.append(f'<tr><td rowspan="2">{label}</td><td>空闲时段</td>'
                    f'<td>99元</td><td>{RATES["off_peak"][key]}元</td></tr>')
        rows.append(f'<tr><td>高峰时段</td><td>99元</td><td>{RATES["peak"][key]}元</td></tr>')
    return ("<table>" + header + "".join(rows) + "</table>"
            "北京时间周一至周五（不含中国法定节假日）9:00 - 12:00、14:00 - 18:00")


class TestBilling(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for mod, attr, filename in [(pricing, "CACHE_FILE", "cache.json"),
                                    (pricing, "PRICE_FILE", "prices.json"),
                                    (billing, "STATS_FILE", "usage.json"),
                                    (main, "HISTORY_FILE", "history.json")]:
            switch = patch.object(mod, attr, root / filename)
            switch.start()
            self.addCleanup(switch.stop)
        save_json(pricing.PRICE_FILE, {pricing.MODEL: RATES})
        self.now = datetime(2026, 12, 17, 10, tzinfo=pricing.BEIJING)

    def test_beijing_time(self):
        for hour, expected in [(8, False), (9, True), (11, True), (12, False),
                               (13, False), (14, True), (17, True), (18, False)]:
            moment = self.now.replace(hour=hour).astimezone(timezone.utc)
            self.assertEqual(pricing.is_peak_period(moment), expected)
        self.assertFalse(pricing.is_peak_period(self.now.replace(day=19)))

    def test_holidays(self):
        for year, month, day in [(2026, 2, 18), (2026, 10, 1), (2027, 2, 5),
                                 (2027, 9, 15), (2026, 2, 14)]:
            self.assertFalse(pricing.is_peak_period(self.now.replace(year, month, day)))
        self.assertIn("待补充", pricing.get_current_price(self.now.replace(year=2028))[3])

    def test_exact_cost_and_details(self):
        u = usage()
        self.assertEqual(billing.calculate_cost(u, RATES["peak"]), Decimal("0.00804"))
        self.assertEqual(billing.calculate_cost(u, RATES["off_peak"]), Decimal("0.00402"))
        del u.prompt_cache_hit_tokens
        self.assertEqual(billing.cache_tokens(u), (1000, 2000))
        del u.prompt_cache_miss_tokens
        self.assertIsNone(billing.calculate_cost(u, RATES["peak"]))
        u.prompt_tokens_details = SimpleNamespace(cached_tokens=0)
        self.assertEqual(billing.cache_tokens(u), (0, 3000))

    def test_parse_and_reject_wrong_units(self):
        page = sample_page()
        self.assertEqual(price_update.parse_prices(page), RATES)
        for changed in (page.replace("百万", "万"), page.replace("元", "美元"),
                        page.replace("18:00", "19:00"), page.replace("0.02元", "-2元")):
            with self.assertRaises(ValueError):
                price_update.parse_prices(changed)

    def test_updates_and_fallback(self):
        with patch("services.price_update.urlopen", return_value=io.BytesIO(sample_page().encode())):
            self.assertTrue(price_update.refresh_prices())
        saved = pricing.CACHE_FILE.read_bytes()
        for err in (ValueError(), OSError()):
            with patch("services.price_update.fetch_prices", side_effect=err):
                self.assertFalse(price_update.refresh_prices())
            self.assertEqual(pricing.CACHE_FILE.read_bytes(), saved)
        pricing.CACHE_FILE.write_text("broken")
        self.assertEqual(pricing.get_current_price(self.now)[0], RATES["peak"])

    def test_manual_and_auto_timing(self):
        with patch("services.pricing.beijing_now", return_value=self.now), \
             patch("services.price_update.fetch_prices", return_value=RATES) as fetch:
            price_update.refresh_prices()
            self.assertEqual(fetch.call_count, 1)
            price_update.refresh_prices()
            self.assertEqual(fetch.call_count, 2)
            stamp = pricing.last_update(pricing.load_prices())
            self.assertFalse(price_update.update_due(stamp, self.now + timedelta(hours=23)))
            self.assertTrue(price_update.update_due(stamp, self.now + timedelta(hours=24)))
            self.assertTrue(price_update.update_due(None, self.now))

    def test_unchanged_totals_after_price_change(self):
        with redirect_stdout(io.StringIO()):
            billing.record_usage(usage(), pricing.get_current_price(self.now))
            billing.record_usage(usage(), pricing.get_current_price(self.now.replace(hour=22)))
            billing.record_usage(None, pricing.get_current_price(self.now))
        pricing.PRICE_FILE.unlink()
        with redirect_stdout(io.StringIO()):
            billing.record_usage(usage(), pricing.get_current_price(self.now))
        stats = billing.load_stats()
        self.assertEqual(Decimal(stats["cost"]), Decimal("0.01206"))
        self.assertEqual((stats["rounds"], stats["unpriced"], stats["missing_usage"]), (4, 2, 1))
        self.assertEqual(stats["input"] + stats["output"], 10500)

    def test_chat_and_local_commands(self):
        client = Mock()
        create = client.chat.completions.create
        answer = SimpleNamespace(message=SimpleNamespace(content="收到"))
        create.return_value = SimpleNamespace(choices=[answer], usage=usage())
        out = io.StringIO()
        with patch("services.price_update.fetch_prices", return_value=RATES), redirect_stdout(out):
            with patch("builtins.input", side_effect=["查看价格", "更新价格", "你好", "查看统计", "再见"]):
                main.chat(client)
            with patch("builtins.input", side_effect=["查看费用", "我刚才说了什么", "再见"]):
                main.chat(client)
        self.assertEqual(create.call_count, 1)
        self.assertEqual([x["content"] for x in main.load_history()], ["你好", "收到"])
        self.assertNotIn("你好", billing.STATS_FILE.read_text(encoding="utf-8"))
        self.assertEqual(billing.load_stats()["rounds"], 1)
        self.assertIn("更新成功", out.getvalue())
        self.assertIn("3500", out.getvalue())
        self.assertLess(out.getvalue().index("收到"), out.getvalue().index("3500"))

    def test_quiet_by_default_with_totals_on_demand(self):
        client = Mock()
        create = client.chat.completions.create
        answer = SimpleNamespace(message=SimpleNamespace(content="你好呀"))
        create.return_value = SimpleNamespace(choices=[answer], usage=usage())
        out = io.StringIO()
        with patch("services.pricing.beijing_now", return_value=self.now), redirect_stdout(out):
            with patch("builtins.input", side_effect=["你好", "再见"]):
                main.chat(client)
        self.assertIn("你好呀", out.getvalue())
        for text in ("Token", "本次预估", "¥", "本地参考价"):
            self.assertNotIn(text, out.getvalue())
        self.assertEqual(Decimal(billing.load_stats()["cost"]), Decimal("0.00804"))
        for command in ("查看统计", "查看费用"):
            out = io.StringIO()
            with redirect_stdout(out), patch("builtins.input", side_effect=[command, "再见"]):
                main.chat(client)
            self.assertIn("3500", out.getvalue())
            self.assertIn("¥0.00804000", out.getvalue())
        self.assertEqual(create.call_count, 1)

    def test_usage_toggle_and_restart(self):
        client = Mock()
        create = client.chat.completions.create
        answer = SimpleNamespace(message=SimpleNamespace(content="收到"))
        create.return_value = SimpleNamespace(choices=[answer], usage=usage())
        out = io.StringIO()
        with redirect_stdout(out):
            for turns in (["显示用量", "第一句", "隐藏用量", "第二句", "显示用量", "再见"],
                          ["第三句", "再见"]):
                with patch("builtins.input", side_effect=turns):
                    main.chat(client)
        self.assertEqual(out.getvalue().count("本次预估"), 1)
        self.assertEqual(out.getvalue().count("Token  输入"), 1)
        self.assertEqual(create.call_count, 3)
        self.assertEqual(len(main.load_history()), 6)
        self.assertEqual(billing.load_stats()["rounds"], 3)

    def test_quiet_when_usage_missing_or_reply_empty(self):
        client = Mock()
        create = client.chat.completions.create
        answer = SimpleNamespace(message=SimpleNamespace(content="收到"))
        create.side_effect = [SimpleNamespace(choices=[answer], usage=None),
                              SimpleNamespace(choices=[], usage=usage())]
        out = io.StringIO()
        with redirect_stdout(out), patch("builtins.input", side_effect=["你好", "在吗", "再见"]):
            main.chat(client)
        self.assertIn("没有收到完整回复", out.getvalue())
        for text in ("Token", "本次预估", "缺少用量数据"):
            self.assertNotIn(text, out.getvalue())
        stats = billing.load_stats()
        self.assertEqual((stats["rounds"], stats["missing_usage"], stats["input"]), (2, 1, 3000))

    def test_failed_request_no_usage(self):
        client = Mock()
        client.chat.completions.create.side_effect = main.APIConnectionError(request=Mock(headers={}))
        with redirect_stdout(io.StringIO()), patch("builtins.input", side_effect=["你好", "再见"]):
            main.chat(client)
        self.assertFalse(main.HISTORY_FILE.exists())
        self.assertFalse(billing.STATS_FILE.exists())

    def test_chat_survives_stats_failure(self):
        client = Mock()
        answer = SimpleNamespace(message=SimpleNamespace(content="收到"))
        client.chat.completions.create.return_value = SimpleNamespace(choices=[answer], usage=usage())
        out = io.StringIO()
        with patch("services.billing.save_json", side_effect=OSError()), redirect_stdout(out):
            with patch("builtins.input", side_effect=["你好", "我刚才说了什么", "再见"]):
                main.chat(client)
        self.assertEqual(len(main.load_history()), 2)
        self.assertIn("未保存", out.getvalue())
        self.assertIn("你刚才说的是", out.getvalue())

    def test_damaged_totals_not_overwritten(self):
        billing.STATS_FILE.write_text("not json")
        out = io.StringIO()
        with redirect_stdout(out):
            billing.record_usage(usage(), pricing.get_current_price(self.now))
        self.assertIn("未保存", out.getvalue())
        self.assertEqual(billing.STATS_FILE.read_text(), "not json")


    def test_model_switch_during_request_keeps_original_price_and_separate_cache(self):
        second = "deepseek-test"
        high = {k: {field: price * 2 for field, price in rates.items()} for k, rates in RATES.items()}
        save_json(pricing.PRICE_FILE, {pricing.MODEL: RATES, second: high})
        client = Mock()
        answer = SimpleNamespace(message=SimpleNamespace(content="收到"))

        def response(**kwargs):
            config.update_option(main.HISTORY_FILE.parent, "model", "name", second)
            return SimpleNamespace(choices=[answer], usage=usage())

        create = client.chat.completions.create
        create.side_effect = response
        with patch("services.pricing.beijing_now", return_value=self.now), redirect_stdout(io.StringIO()):
            with patch("builtins.input", side_effect=["第一句", "第二句", "再见"]):
                main.chat(client)
            with patch("services.price_update.fetch_prices", side_effect=[RATES, high]):
                self.assertTrue(price_update.refresh_prices(pricing.MODEL))
                self.assertTrue(price_update.refresh_prices(second))
        self.assertEqual([c.kwargs["model"] for c in create.call_args_list], [pricing.MODEL, second])
        self.assertEqual(Decimal(billing.load_stats()["cost"]), Decimal("0.02412"))
        pricing.PRICE_FILE.unlink()
        self.assertEqual(pricing.load_prices(second)[second], high)
        self.assertEqual(pricing.load_prices()[pricing.MODEL], RATES)
