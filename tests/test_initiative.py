"""模拟北京时间、模型与本地文件，覆盖主动问候的费用和对话边界。"""
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from services import billing, config
from memory import conversations
from core import decisions, initiative
from time_system import network_clock
from character import emotions, needs, personality
from time_system.network_clock import BEIJING
from services.storage import save_json


NOW = datetime(2028, 1, 3, 10, 0, tzinfo=BEIJING)


class InitiativeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / "stats.json"))
        self.clock = self.enterContext(patch.object(network_clock.clock, "now", return_value=NOW))
        self.client = Mock()
        self.create = self.client.with_options.return_value.chat.completions.create
        self.answer = SimpleNamespace(content='{"speak":true,"message":"想听个笑话吗？"}')
        usage = SimpleNamespace(prompt_tokens=250, completion_tokens=16,
                                prompt_cache_hit_tokens=0, prompt_cache_miss_tokens=250)
        self.create.return_value = SimpleNamespace(choices=[SimpleNamespace(message=self.answer)], usage=usage)
        self.history = self.root / "history.json"
        self.path = self.root / initiative.LEDGER
        config.update_option(self.root, "initiative", "enabled", True)
        book = conversations.load_book(self.history)
        sent = NOW - timedelta(hours=4)
        conversations.append_turn(self.history, book, "以前的话", "以前的回答", 0, sent_at=sent, replied_at=sent)
        conversations.append_turn(self.history, book, "最新的话，我明天有一场很重要的考试", "最近的回答", 2,
                                  sent_at=sent, replied_at=sent)
        self.turn = conversations.current(book)["turns"][-1]

    def attempt(self):
        return initiative.check(self.client, self.root, lambda: False)

    def test_desktop_rechecks_intention_at_delivery(self):
        with patch.object(decisions.decision_policy, "choose",
                          return_value=("主动交流", {"主动交流": 75}, "想聊聊天")):
            decisions.tick(self.root, NOW, needs.tick(self.root, NOW), contact=True)
        draft = self.attempt()
        self.assertIsNotNone(draft)
        decisions.interrupt(self.root, NOW, "我很难过", 88)
        self.assertIsNone(initiative.acknowledge(self.root, draft, desktop=True))
        self.assertEqual(initiative.read_ledger(self.path)["sent"], 0)

    def test_quiet_blocks_proactive_only_and_feedback_waits_for_delivery(self):
        def social():
            return next(row["value"] for row in needs.snapshot(self.root, NOW)["items"]
                        if row["name"] == "社交")

        before = social()
        with patch.object(needs, "wants_quiet", return_value=True):
            self.assertIsNone(self.attempt())
        self.client.with_options.assert_not_called()
        self.assertFalse(self.path.exists())
        draft = self.attempt()
        self.assertEqual(social(), before)
        with patch.object(needs, "wants_quiet", return_value=True):
            self.assertIsNone(initiative.acknowledge(self.root, draft))
        self.assertEqual(social(), before)
        self.assertIsNotNone(initiative.acknowledge(self.root, draft))
        after = social()
        self.assertLess(after, before)
        self.assertIsNone(initiative.acknowledge(self.root, draft))
        self.assertEqual(social(), after)

    def test_delivered_and_backoff_across_restart(self):
        before = self.history.read_bytes()
        (self.root / "personality.json").write_text('{"style":"安静温柔"}', encoding="utf8")
        draft = self.attempt()
        self.client.with_options.assert_called_once_with(max_retries=0, timeout=8)
        sent = str(self.create.call_args.kwargs["messages"])
        self.assertNotIn("安静温柔", sent)
        self.assertIn(personality.DEFAULT_STYLE, sent)
        self.assertIn(personality.VOICE, sent)
        self.assertIn(personality.CORE, sent)
        self.assertIn(personality.WORDING, sent)
        self.assertNotIn(personality.TONE_EXAMPLE, sent)
        self.assertIn("最新的话", sent)
        self.assertNotIn("以前的话", sent)
        self.assertNotIn("最近的回答", sent)
        self.assertEqual(initiative.acknowledge(self.root, draft), (2, "想听个笑话吗？"))
        self.assertIsNone(initiative.acknowledge(self.root, draft))
        self.clock.return_value += timedelta(hours=5, minutes=59)
        self.assertIsNone(self.attempt())
        self.clock.return_value += timedelta(minutes=1)
        self.assertIsNotNone(initiative.acknowledge(self.root, self.attempt()))
        self.clock.return_value += timedelta(days=1)
        self.assertIsNone(self.attempt())
        self.assertEqual(self.create.call_count, 2)
        self.assertEqual(billing.load_stats()["rounds"], 2)
        self.assertEqual(self.history.read_bytes(), before)
        self.assertNotIn("最新的话", self.path.read_text(encoding="utf8"))
        self.assertNotIn("笑话", self.path.read_text(encoding="utf8"))

    def test_expired_and_closed_topics_never_reserve_or_request(self):
        for text, reply in (("猜猜我去哪了！", "我猜是电影院？"),
                            ("你好呀", "那猜你去哪儿的事还继续不？到底是哪儿呀？"),
                            ("刚才只是个测试", "还想继续吗？"),
                            ("这件事已经解决了", "好呀。")):
            with self.subTest(text=text), patch.object(initiative, "reserve_budget") as budget:
                book = conversations.load_book(self.history)
                conversations.current(book)["turns"][-1].update(user=text, assistant=reply)
                save_json(self.history, book)
                self.assertIsNone(self.attempt())
                budget.assert_not_called()
                self.client.with_options.assert_not_called()
                self.assertFalse(self.path.exists())

    def test_discard_unsolicited_question_without_refunding_paid_attempt(self):
        self.answer.content = '{"speak":true,"message":"你还没告诉我上次去了哪里呢？"}'
        self.assertIsNone(self.attempt())
        self.assertIsNone(self.attempt())
        self.create.assert_called_once()
        self.assertEqual(initiative.read_ledger(self.path)["sent"], 0)
        self.assertEqual(billing.load_stats()["rounds"], 1)

    def test_recheck_lifecycle_when_draft_arrives(self):
        with patch.object(initiative.lifecycle, "can_follow", side_effect=[True, False]) as allowed:
            draft = self.attempt()
            self.assertIsNotNone(draft)
            self.assertIsNone(initiative.acknowledge(self.root, draft))
        self.assertEqual(allowed.call_count, 2)
        self.create.assert_called_once()
        self.assertEqual(initiative.read_ledger(self.path)["sent"], 0)
        self.assertEqual(billing.load_stats()["rounds"], 1)

    def test_edit_same_position_discards_inflight_greeting(self):
        draft = self.attempt()
        self.assertIsNotNone(draft)
        book = conversations.load_book(self.history)
        conversations.current(book)["turns"][-1]["user"] = "明天有一场重要面试"
        save_json(self.history, book)
        self.assertIsNone(initiative.acknowledge(self.root, draft))
        self.assertEqual(initiative.read_ledger(self.path)["sent"], 0)
        self.create.assert_called_once()

    def test_proactive_prompt_uses_only_corrected_user_input(self):
        book = conversations.load_book(self.history)
        conversations.current(book)["turns"][-1].update(
            user="想逛动物园\n说错了，明天有一场很重要的考试",
            assistant="那猜你去哪儿的事还继续不？")
        save_json(self.history, book)
        with patch.object(initiative.lifecycle, "can_follow", return_value=True):
            self.assertIsNotNone(self.attempt())
        sent = str(self.create.call_args.kwargs["messages"])
        self.assertIn("考试", sent)
        self.assertNotIn("动物园", sent)
        self.assertNotIn("猜你去哪", sent)

    def test_greeting_considers_mood_without_updating_it(self):
        emotions.record_event(self.root, NOW, {"期待": 20})
        state = emotions.read_state(self.root, NOW)
        self.assertIsNotNone(self.attempt())
        self.create.assert_called_once()
        system = self.create.call_args.kwargs["messages"][0]["content"]
        self.assertIn("期待", system)
        self.assertNotIn("<DORO_EMOTION>", system)
        self.assertEqual(emotions.read_state(self.root, NOW), state)

    def test_silence_still_counts_once(self):
        self.answer.content = '{"speak":false}'
        self.assertIsNone(self.attempt())
        self.clock.return_value += timedelta(days=1)
        self.assertIsNone(self.attempt())
        self.assertEqual(self.create.call_count, 1)
        self.assertEqual(billing.load_stats()["input"], 250)

    def test_failed_attempt_stays_reserved(self):
        self.create.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.attempt()
        self.clock.return_value += timedelta(hours=8)
        self.assertIsNone(self.attempt())
        self.assertEqual(self.create.call_count, 1)

    def test_gaps_quiet_hours_and_limits(self):
        for hour in (0, 7, 23):
            self.assertIsNone(initiative.next_attempt(NOW.replace(hour=hour), self.turn, None))
        self.assertIsNone(initiative.next_attempt(NOW - timedelta(minutes=61), self.turn, None))
        self.assertEqual(initiative.next_attempt(NOW - timedelta(hours=1), self.turn, None), (1, 1))
        ledger = dict(pos=0, count=5, sent=1, checked=(NOW-timedelta(hours=6)).isoformat())
        self.assertIsNone(initiative.next_attempt(NOW, self.turn, ledger))
        self.assertEqual(initiative.next_attempt(NOW + timedelta(days=1), self.turn, ledger), (1, 1))
        self.assertIsNone(initiative.next_attempt(NOW, {"replied_at": "bad"}, None))

    def test_no_context_or_no_budget_no_call(self):
        with patch("core.initiative.load_prices", return_value={}):
            self.assertIsNone(self.attempt())
        config.update_option(self.root, "initiative", "daily_budget", 0)
        self.assertIsNone(self.attempt())
        config.update_option(self.root, "initiative", "daily_budget", 0.10)
        for mode, start in (("暂停", 0), ("自动", 4)):
            save_json(self.root / "memories.json", dict(mode=mode, start=start, next_id=1, items=[]))
            self.assertIsNone(self.attempt())
        self.assertFalse(self.path.exists())
        self.client.with_options.assert_not_called()

    def test_never_shows_invalid_or_superseded_greeting(self):
        self.answer.content = '{"speak":"false","message":"不要显示"}'
        self.assertIsNone(self.attempt())
        self.assertIsNone(self.attempt())
        self.create.assert_called_once()

    def test_clear_history_while_waiting(self):
        draft = self.attempt()
        save_json(self.history, [])
        self.assertIsNone(initiative.acknowledge(self.root, draft))
        self.assertIsNone(self.attempt())
        self.create.assert_called_once()

    def test_corrupt_ledger_stops_requests(self):
        self.path.write_text("bad-data", encoding="utf8")
        with self.assertRaises(ValueError):
            self.attempt()
        self.client.with_options.assert_not_called()
        self.assertEqual(self.path.read_text(encoding="utf8"), "bad-data")


    def test_off_switch_and_custom_daytime_quiet_hours(self):
        config.update_option(self.root, "initiative", "enabled", False)
        self.assertIsNone(self.attempt())
        active = dict(enabled=True, quiet_start=10, quiet_end=13)
        config.save_config({"initiative": active}, self.root)
        self.assertTrue(initiative.quiet(NOW, active))
        self.assertFalse(initiative.quiet(NOW.replace(hour=13), active))
        self.assertIsNone(self.attempt())
        self.client.with_options.assert_not_called()

    def test_changing_limits_does_not_reset_paid_decisions(self):
        config.update_option(self.root, "initiative", "min_interval_hours", 5)
        self.assertIsNone(self.attempt())
        config.update_option(self.root, "initiative", "min_interval_hours", 1)
        draft = self.attempt()
        self.assertTrue(initiative.acknowledge(self.root, draft))
        self.clock.return_value += timedelta(hours=2)
        config.update_option(self.root, "initiative", "daily_limit", 1)
        self.assertIsNone(self.attempt())
        config.update_option(self.root, "initiative", "daily_limit", 5)
        second = self.attempt()
        self.assertGreater(second[0]["reserved"], draft[0]["reserved"])
        config.update_option(self.root, "initiative", "daily_limit", 1)
        self.assertIsNone(self.attempt())
        config.update_option(self.root, "initiative", "enabled", False)
        self.assertIsNone(initiative.acknowledge(self.root, second))
        self.assertEqual(self.create.call_count, 2)
