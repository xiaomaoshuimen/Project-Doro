"""用桌宠后台入口和模拟模型检验决策、联网反思和计费边界。"""
from datetime import datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from character import growth, needs, thoughts
from core import decisions, decision_review, thinking
from core.interaction import channel
from memory import conversations, long_term
from services import billing, config, pricing, storage
from tests.test_memory import response
from time_system.network_clock import BEIJING, clock
from ui.pet_worker import ChatWorker


NOW = datetime(2028, 1, 3, 10, tzinfo=BEIJING)


class ReviewLoopTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / storage.DECISIONS
        self.clock = self.enterContext(patch.object(clock, "now", return_value=NOW))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / storage.USAGE_STATS))
        self.enterContext(patch.object(pricing, "CACHE_FILE", self.root / storage.PRICES_CACHE))
        self.enterContext(patch.object(channel, "write", create=True))
        self.enterContext(patch.object(thinking.random, "random", return_value=0))
        self.enterContext(patch.object(thinking, "choose_seed", return_value=thinking.Seed("音乐", 0, 80, 80)))
        self.job = Event()
        self.worker = ChatWorker()
        self.client = Mock()
        self.create = self.client.with_options.return_value.chat.completions.create
        self.result = response(reply='{"choice":"优先考虑"}')
        self.create.return_value = self.result
        self.history = self.root / storage.HISTORY
        when = NOW - timedelta(hours=1)
        conversations.append_turn(self.history, conversations.load_book(self.history), "私人消息中的音乐",
                                  "这段回答不能上传", 0, sent_at=when, replied_at=when)
        growth.load(self.root)
        decisions.tick(self.root, NOW, needs.tick(self.root, NOW))
        decisions.complete(self.root, NOW, "聊天", important=True)
        self.set_action("自主思考")

    def read(self):
        return json.loads(self.path.read_text(encoding="utf8"))

    def set_action(self, name):
        state = self.read()
        state.update(active=decisions._activity(name), updated=clock.now().isoformat())
        storage.save_json(self.path, state)

    def run_job(self):
        self.worker.check_greeting(self.client, self.root, self.job, thinking=True)

    def test_once_replaces_idle_job_with_bounded_review(self):
        before = self.history.read_bytes()
        self.run_job()
        self.create.assert_called_once()
        sent = str(self.create.call_args.kwargs["messages"])
        for text in ("私人消息", "回答不能上传", "音乐", "data/", "好奇"):
            self.assertNotIn(text, sent)
        self.assertIn("重要经历", sent)
        attempt = thoughts._read(self.root)["attempt"]
        self.assertEqual((attempt["count"], attempt["paid"]), (1, 1))
        self.assertTrue(0 < attempt["reserved"] <= .02)
        self.assertEqual(billing.load_stats()["rounds"], 1)
        self.assertEqual(before, self.history.read_bytes())
        self.assertFalse(thoughts._read(self.root)["items"])
        self.assertIn("聊聊天", decisions.snapshot(self.root, NOW, "decisions")["reflection"])
        self.assertEqual(self.read()["weights"]["主动交流"], 0)
        self.assertFalse(decisions.due_review(self.root, NOW))
        decisions.complete(self.root, NOW, "聊天", satisfaction=.8, important=True)
        self.assertGreater(self.read()["weights"]["主动交流"], .14 * .6)
        decisions.tick(self.root, NOW, needs.tick(self.root, NOW), offline=True)
        self.assertIsNone(decisions.due_review(self.root, NOW + timedelta(hours=23)))
        self.run_job()
        self.create.assert_called_once()

    def test_cancel_or_change_of_activity_discards_reply_but_keeps_charge(self):
        def change(**kwargs):
            self.set_action("休息")
            return self.result
        self.create.side_effect = change
        self.run_job()
        self.create.assert_called_once()
        self.assertFalse(self.read()["review"]["suggestion"])
        self.assertEqual(self.read()["recent"], ["主动交流"])
        self.assertEqual(billing.load_stats()["rounds"], 1)
        self.assertTrue(self.read()["review"]["checked"])

    def test_low_budget_unknown_price_and_cost_cap(self):
        with patch.object(thinking, "estimated_cost", side_effect=[None, Decimal(".021")]):
            self.run_job()
            self.run_job()
        config.update_option(self.root, "thinking", "daily_budget", 0)
        self.run_job()
        self.client.with_options.assert_not_called()
        self.assertFalse(thoughts._read(self.root)["attempt"])
        self.assertTrue(decisions.due_review(self.root, NOW))

    def test_only_selected_action_can_run_and_manual_memory_does_not_send(self):
        for name in ("休息", "发呆", "安静陪伴"):
            self.set_action(name)
            self.run_job()
        self.set_action("自主思考")
        self.job.set()
        self.run_job()
        self.job.clear()
        memory = self.root / storage.MEMORIES
        for mode in ("暂停", "手动"):
            long_term.save_memory(memory, dict(long_term.load_memory(memory), mode=mode))
            self.run_job()
        self.client.with_options.assert_not_called()
        self.assertFalse(thoughts._read(self.root)["attempt"])

    def test_local_thinking_cannot_spend_on_review(self):
        config.update_option(self.root, "thinking", "mode", "本地")
        self.run_job()
        self.client.with_options.assert_not_called()
        self.assertEqual(thoughts._read(self.root)["attempt"]["paid"], 0)
        self.assertTrue(self.read()["review"]["pending"])
        self.assertFalse(self.read()["review"]["checked"])

    def test_invalid_reply_keeps_attempt_and_no_advice(self):
        self.create.return_value = response(reply='{"choice":"无限执行"}')
        self.run_job()
        self.assertFalse(self.read()["review"]["suggestion"])
        self.assertEqual(thoughts._read(self.root)["attempt"]["paid"], 1)
        self.assertTrue(self.read()["review"]["checked"])

    def test_all_five_review_reasons_without_raw_data(self):
        for trigger in decision_review.TRIGGERS:
            with self.subTest(trigger=trigger):
                data = decision_review.initial()
                weights = {}
                if trigger == "重新考虑":
                    data["suggestion"] = dict(activity="聊天", choice="稍后再试", at=NOW.isoformat())
                for _ in range(3 if trigger == "反复出现" else 1):
                    decision_review.observe(data, weights, "聊天", 1 if trigger == "明显落差" else .8,
                                            NOW, important=trigger == "重要经历", conflict=trigger == "意愿冲突")
                self.assertEqual(data["pending"]["args"][1], trigger)
                self.assertTrue(decision_review.valid(data))
                self.assertIsNone(decision_review.ready(data, NOW + timedelta(days=1)))
