"""模拟模型和价格，验证反思的输入范围、建议和计费。"""
import json
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core import decision_review as review
from services import billing
from time_system.network_clock import BEIJING


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / "stats.json"))
        self.price = self.enterContext(patch.object(
            review, "get_current_price", return_value=({"cache_hit": 1, "cache_miss": 2, "output": 4},
                                                      "高峰", None, "")))
        self.now = datetime(2028, 1, 3, 10, tzinfo=BEIJING)
        self.client = Mock()
        self.create = self.client.with_options.return_value.chat.completions.create
        self.answer = SimpleNamespace(content='{"choice":"优先考虑"}')
        self.choice = SimpleNamespace(message=self.answer, finish_reason="stop")
        self.create.return_value = SimpleNamespace(
            choices=[self.choice], usage=SimpleNamespace(prompt_tokens=20, completion_tokens=5,
                                                        prompt_cache_hit_tokens=0, prompt_cache_miss_tokens=20))
        self.messages = review.request("自主思考", "反复出现", "满意", 3)

    def ask(self):
        return review.generate(self.client, self.messages, "test-model", self.now)

    def test_request_includes_only_allowlisted_labels_and_capped_count(self):
        messages = review.request("安静陪伴", "意愿冲突", "平常", 345)
        self.assertEqual([m["role"] for m in messages], ["system", "user"])
        self.assertEqual(json.loads(messages[1]["content"]), ["安静陪伴", "意愿冲突", "平常", 9])
        for i, bad in enumerate(["聊天记录", "窗口标题", "私人原话", -1, True, 1.3, "1"]):
            fields = ["休息", "明显落差", "不合适", 1]
            fields[min(i, 3)] = bad
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                review.request(*fields)

    def test_modified_context_never_reaches_client(self):
        self.messages[1]["content"] = '["休息","重要经历","用户的原话",1]'
        self.assertIsNone(self.ask())
        self.messages = review.request("休息", "重要经历", "平常", 1)
        self.messages.append({"role": "user", "content": "原始意愿"})
        self.assertIsNone(self.ask())
        self.client.with_options.assert_not_called()
        self.price.assert_not_called()
        self.assertFalse(billing.STATS_FILE.exists())

    def test_one_budgeted_request_without_retry_or_reasoning(self):
        summary, adjustment = self.ask()
        self.assertEqual(adjustment, 1)
        self.assertIn("独自想想", summary)
        self.price.assert_called_once_with(self.now, "test-model")
        self.client.with_options.assert_called_once_with(max_retries=0, timeout=8)
        self.create.assert_called_once_with(
            model="test-model", messages=self.messages, max_tokens=review.MAX_OUTPUT,
            response_format={"type": "json_object"}, extra_body={"thinking": {"type": "disabled"}})
        self.assertLessEqual(review.MAX_OUTPUT, 128)
        self.assertEqual(billing.load_stats()["cost"], "0.00006")

    def test_every_suggestion_is_local_and_bounded(self):
        for activity in review.ACTIVITIES:
            self.messages = review.request(activity, "重新考虑", "平常", 0)
            for label, expected in (("优先考虑", 1), ("维持节奏", 0), ("稍后再试", -1)):
                self.answer.content = json.dumps({"choice": label})
                summary, adjustment = self.ask()
                self.assertEqual(adjustment, expected)
                self.assertTrue(0 < len(summary) <= 38)
                self.assertIn(review.ACTIVITIES[activity], summary)

    def test_broken_or_extra_fields_and_truncation_are_billed_but_ignored(self):
        invalid = [None, "", "{}", "[]", '{"choice":true}', '{"choice":"绝对不要"}',
                   '{"choice":"优先考虑","note":"私人信息"}', '{"choice":"稍后再试","choice":"优先考虑"}']
        for raw in invalid:
            self.answer.content = raw
            self.assertIsNone(self.ask())
        self.answer.content = '{"choice":"稍后再试"}'
        self.choice.finish_reason = "length"
        self.assertIsNone(self.ask())
        self.create.return_value.choices = []
        self.assertIsNone(self.ask())
        self.assertEqual(billing.load_stats()["rounds"], len(invalid) + 2)
        self.assertNotIn("私人信息", billing.STATS_FILE.read_text(encoding="utf-8"))

    def test_request_failure_propagates_to_the_background_worker(self):
        self.create.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.ask()
        self.create.assert_called_once()
        self.assertFalse(billing.STATS_FILE.exists())
