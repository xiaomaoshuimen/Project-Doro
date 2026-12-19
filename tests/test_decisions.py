"""固定时间与临时目录，覆盖决策时机、中断、意愿和隐私。"""
from datetime import datetime, timedelta
import json
from pathlib import Path
import random
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from character import emotions, intentions, needs, thoughts
from core import decisions, decision_review
from services import config, storage
from time_system.network_clock import BEIJING
from time_system.session import parse_time


NOW = datetime(2028, 1, 3, 10, tzinfo=BEIJING)


class DecisionsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / storage.DECISIONS
        self.rng = random.Random(10)
        self.need = needs.initial(NOW)
        self.tick()

    def read(self):
        return json.loads(self.path.read_text(encoding="utf8"))

    def save(self, state):
        storage.save_json(self.path, state)

    def tick(self, minutes=0, **kw):
        decisions.tick(self.root, NOW + timedelta(minutes=minutes), self.need, rng=self.rng, **kw)
        return self.read()

    def force(self, name):
        state = self.read()
        state["active"] = decisions._activity(name)
        state["due"] = (NOW + timedelta(minutes=15)).isoformat()
        self.save(state)

    def test_read_only_and_inertia_between_checks(self):
        before = self.path.read_bytes()
        state = self.read()
        self.assertLessEqual(NOW + timedelta(minutes=3), parse_time(state["due"]))
        self.assertGreaterEqual(NOW + timedelta(minutes=15), parse_time(state["due"]))
        for page in ("decisions", "intentions"):
            self.assertIsNotNone(decisions.snapshot(self.root, NOW, page))
        self.tick(-1)
        self.assertEqual(before, self.path.read_bytes())
        after = self.tick(1)
        self.assertEqual(after["active"]["left"], state["active"]["left"] - 60)
        self.assertEqual(after["due"], state["due"])
        self.assertEqual(after["scores"], state["scores"])

    def test_period_and_events(self):
        self.force("休息")
        for minute in range(1, 16):
            state = self.tick(minute)
        self.assertEqual(state["trigger"], "定时评估")
        self.need["values"]["休息"] = 95
        self.assertEqual(self.tick(16)["trigger"], "需求阶段变化")
        self.assertEqual(self.read()["active"]["name"], "休息")
        with patch.object(needs, "current_mood", return_value=dict(emotions.BASELINE, 开心=89)):
            self.assertEqual(self.tick(17)["trigger"], "心情变化")

    def test_work_quiet_and_disabled_modes_veto_proactive_behaviors(self):
        config.update_option(self.root, "initiative", "enabled", True)
        self.assertIn("主动交流", self.tick(1, contact=True)["available"])
        self.force("主动交流")
        self.assertNotIn("主动交流", self.tick(2)["available"])
        self.assertFalse(decisions.permits(self.root, NOW + timedelta(minutes=2), "主动交流"))
        config.update_option(self.root, "thinking", "mode", "暂停")
        self.assertNotIn("自主思考", self.tick(3)["scores"])
        self.assertTrue(set(self.tick(14 * 60, contact=True)["scores"]).isdisjoint(decisions.WAITING))
        self.assertTrue(set(self.read()["scores"]).isdisjoint(("自主探索", "自主创作", "回忆往事")))

    def test_paused_progress_can_resume_but_cannot_complete_twice(self):
        self.force("自主思考")
        self.tick(1)
        now = NOW + timedelta(minutes=1)
        previous = self.read()["active"]
        self.assertTrue(decisions.permits(self.root, now, "自主思考"))
        cue = decisions.interrupt(self.root, now, "你现在在做什么？", 75)
        self.assertIn("意向", cue)
        self.assertEqual(self.read()["paused"]["item"], previous)
        self.assertFalse(decisions.permits(self.root, now, "自主思考"))
        self.assertEqual(self.tick(1, offline=True)["paused"]["item"], previous)
        with patch.object(decisions.decision_policy, "choose",
                          return_value=("自主思考", {"自主思考": 79}, "接着想")):
            state = self.tick(4)
            self.assertEqual(state["active"], previous)
            self.assertIsNone(state["paused"])
        self.assertFalse(state["recent"])
        decisions.complete(self.root, NOW + timedelta(minutes=4), "自主思考")
        self.assertEqual(self.read()["recent"], ["自主思考"])
        self.assertFalse(decisions.permits(self.root, NOW + timedelta(minutes=4), "自主思考"))

    def test_focus_and_distress(self):
        state = self.read()
        state["active"] = dict(name="自主思考", left=160)
        self.save(state)
        decisions.interrupt(self.root, NOW, "嗨", 35)
        self.assertEqual(self.read()["active"], state["active"])
        decisions.interrupt(self.root, NOW, "帮我看看", 68)
        self.assertIsNotNone(self.read()["paused"])
        decisions.interrupt(self.root, NOW, "我好难过", 45)
        self.assertIsNone(self.read()["paused"])
        self.assertEqual(self.read()["active"]["name"], "聊天")

    def test_sleep_and_restart_do_not_simulate_completed_actions(self):
        self.force("休息")
        self.assertEqual(self.tick(2, offline=True)["active"]["left"], 25 * 60)
        state = self.tick(2 * 24 * 60, offline=True)
        self.assertFalse(state["recent"])
        self.assertFalse(state["items"])
        self.assertIsNone(state["review"]["pending"])
        self.assertEqual(state["trigger"], "重新见面")

    def test_repeated_support_and_expiry(self):
        items = {}
        values = dict(needs.INITIAL, 创造=85)
        practice = {}
        for hour, level in ((0, 0), (2, 1), (24, 1), (48, 1), (72, 1), (96, 2)):
            now = NOW + timedelta(hours=hour)
            if hour >= 72:
                for _ in range(5):
                    intentions.support(practice, "自主创作", now)
            intentions.consider(items, now, values, emotions.BASELINE, 50, practice)
            self.assertEqual(items["自主创作"]["level"], level)
        saved = items["自主创作"]["strength"]
        intentions.satisfy(items, "自主创作")
        self.assertLess(items["自主创作"]["strength"], saved)
        intentions.expire(items, NOW + timedelta(days=65))
        self.assertEqual(items, {})
        intentions.consider(items, NOW, values, emotions.BASELINE, 50, {})
        intentions.consider(items, NOW + timedelta(days=6), values, emotions.BASELINE, 50, {})
        self.assertEqual(items["自主创作"]["days"], 1)

    def test_bad_state_never_overwrites_or_starts_a_job(self):
        state = self.read()
        for change in (dict(version=True), dict(scores={"休息": 25.5}), dict(available=["跑程序"]),
                       dict(items={"主动交流": {}}), dict(weights={"休息": 12}),
                       dict(review=dict(decision_review.initial(), pending={"args": ["私人文字"]}))):
            self.save(dict(state, **change))
            raw = self.path.read_bytes()
            self.tick(1)
            self.assertFalse(decisions.permits(self.root, NOW, "自主思考"))
            self.assertIsNone(decisions.snapshot(self.root, NOW, "decisions"))
            self.assertEqual(raw, self.path.read_bytes())

    def test_no_raw_text_or_repeated_job_on_write_failure(self):
        before = self.path.read_bytes()
        with patch.object(storage, "save_json", side_effect=OSError("disk")):
            self.assertEqual(decisions.interrupt(self.root, NOW, "私人输入", 89), "")
            decisions.complete(self.root, NOW, "聊天", important=True)
        self.assertEqual(before, self.path.read_bytes())
        self.assertIsNone(decisions.due_review(self.root, NOW))

    def test_clear_context_retains_budget_lock(self):
        decisions.complete(self.root, NOW, "聊天", important=True)
        pending = decisions.due_review(self.root, NOW)
        self.assertTrue(decisions.reserve_review(self.root, NOW, pending))
        decisions.complete(self.root, NOW, "聊天", important=True)
        thoughts.clear(self.root, reset_growth=True)
        state = self.read()
        self.assertFalse(state["items"])
        self.assertFalse(state["review"]["pending"])
        self.assertEqual(state["review"]["checked"], NOW.isoformat())
        self.assertFalse(state["weights"])

    def test_accepted_ideas_on_different_days_can_support_creative_goals(self):
        self.need["values"]["创造"] = 80
        for day in range(3):
            now = NOW + timedelta(days=day)
            self.tick(day * 1440, offline=True)
            decisions.complete(self.root, now, "聊天", idea=True, curious=True)
            for minute in range(1, 16):
                self.tick(day * 1440 + minute)
        data = decisions.snapshot(self.root, now + timedelta(minutes=15), "intentions")
        self.assertTrue(any(row["kind"] == "长期目标" and "创作" in row["title"] for row in data["items"]))
