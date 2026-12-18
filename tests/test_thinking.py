"""临时数据、可控时间和假客户端。模拟一整天也不发出实际请求。"""
import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

from character import emotions, growth, thoughts
from core import initiative, thinking
from memory import conversations, long_term, topics
from services import billing, config, storage
from tests.test_memory import response
from time_system.network_clock import BEIJING, clock


class ThinkingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.now = self.enterContext(patch.object(clock, "now", return_value=datetime(
            2028, 1, 3, 8, 10, tzinfo=BEIJING)))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / storage.USAGE_STATS))
        self.draw = self.enterContext(patch.object(thinking.random, "random", return_value=0))
        self.client = Mock()
        self.create = self.client.with_options.return_value.chat.completions.create
        self.create.return_value = response(reply='{"idea":"雨点像鼓点","importance":72,"emotion":"开心"}')
        self.path = self.root / storage.HISTORY
        self.book = conversations.load_book(self.path)
        sent = self.now.return_value - timedelta(hours=1)
        self.line = "星羽的长期目标是学音乐，我也喜欢音乐，再说说音乐"
        conversations.append_turn(self.path, self.book, self.line, "用户回答的秘密", 0,
                                  sent_at=sent, replied_at=sent)
        profile = growth.load(self.root)
        topics.update(profile["topics"], ["音乐"], sent, self.line)
        growth.save(self.root, profile)
        self.event = Event()
        self.seed = thinking.Seed("音乐", 0, 70, 90)

    def check(self):
        with patch.object(thinking, "choose_seed", return_value=self.seed):
            thinking.check(self.client, self.root, self.event.is_set)

    def online(self):
        config.update_option(self.root, "thinking", "mode", "联网")

    def read(self):
        return thoughts._read(self.root)

    def advance(self, minutes):
        self.now.return_value += timedelta(minutes=minutes)

    def test_local_only_never_sends_or_touches_chat_or_long_term_memory(self):
        config.update_option(self.root, "thinking", "mode", "本地")
        original = self.path.read_bytes()
        self.check()
        self.assertEqual(self.read()["attempt"]["paid"], 0)
        self.assertEqual(len(self.read()["items"]), 1)
        self.client.with_options.assert_not_called()
        self.assertEqual(original, self.path.read_bytes())
        self.assertFalse((self.root / storage.MEMORIES).exists())
        self.assertFalse((self.root / storage.USAGE_STATS).exists())

    def test_online_limit_restarts_reset_and_midnight(self):
        for _ in range(19):
            self.check()
            self.advance(45)
        self.assertEqual(self.create.call_count, 15)
        self.assertEqual(billing.load_stats()["rounds"], 15)
        self.assertLessEqual(self.read()["attempt"]["reserved"], .1)
        self.client.with_options.assert_called_with(max_retries=0, timeout=8)
        request = str(self.create.call_args.kwargs["messages"])
        self.assertIn("音乐", request)
        for token in ["星羽", "用户回答", "雨点像鼓点"]:
            self.assertNotIn(token, request)
        self.assertNotIn("星羽", (self.root / storage.THOUGHTS).read_text(encoding="utf-8"))
        thoughts.clear(self.root)
        self.check()
        self.assertEqual(self.create.call_count, 15)
        self.now.return_value += timedelta(hours=10)
        self.check()
        self.assertEqual(self.create.call_count, 16)
        self.assertEqual(self.read()["attempt"]["count"], 1)

    def test_failure_counts_and_rollback_never_bypasses_cooldown(self):
        self.online()
        self.create.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.check()
        self.assertEqual(self.read()["attempt"]["paid"], 1)
        self.advance(-2)
        self.check()
        self.advance(46)
        self.check()
        self.create.assert_called_once()
        self.assertFalse(self.read()["items"])

    def test_constraints_fail_closed(self):
        self.online()
        self.draw.return_value = .99
        self.check()
        self.draw.return_value = 0
        with patch.object(thinking, "estimated_cost", return_value=None):
            self.check()
        config.update_option(self.root, "thinking", "daily_budget", 0)
        self.check()
        config.update_option(self.root, "thinking", "daily_budget", .1)
        self.advance(-30)
        self.check()
        self.advance(30)
        config.update_option(self.root, "thinking", "mode", "暂停")
        self.check()
        self.online()
        self.event.set()
        self.check()
        self.event.clear()
        data = long_term.load_memory(self.root / storage.MEMORIES)
        for mode in ("暂停", "手动"):
            long_term.save_memory(self.root / storage.MEMORIES, dict(data, mode=mode))
            self.check()
        self.assertIsNone(self.read()["attempt"])
        self.client.with_options.assert_not_called()
        for bad in (16, True, -3, "1"):
            result = config.validate_config({"thinking": {"daily_limit": bad, "mode": "联网"}})
            self.assertEqual(result["thinking"]["mode"], "暂停")

    def test_cancel_or_delete_while_waiting_counts_cost_without_influence(self):
        self.online()
        result = self.create.return_value
        def cancel(**kwargs):
            self.event.set()
            return result
        self.create.side_effect = cancel
        self.check()
        self.event.clear()
        self.advance(45)
        def delete(**kwargs):
            storage.save_json(self.path, [])
            return result
        self.create.side_effect = delete
        self.check()
        self.assertEqual(billing.load_stats()["rounds"], 2)
        self.assertFalse(self.read()["items"])
        self.assertFalse((self.root / storage.EMOTIONS).exists())

    def test_incomplete_sensitive_invalid_notes_do_not_change_mood(self):
        self.online()
        for raw in ('{}', 'not json', '{"idea":"记录密码","importance":80}',
                    '{"idea":"星辰","importance":80,"emotion":"暴躁"}'):
            self.create.return_value = response(reply=raw)
            self.check()
            self.advance(45)
        self.create.return_value = response(reply='{"idea":"星辰","importance":80,"emotion":"好奇"}')
        self.create.return_value.choices[0].finish_reason = "length"
        self.check()
        self.assertEqual(self.read()["attempt"]["count"], 5)
        self.assertFalse(self.read()["items"])
        self.assertFalse((self.root / storage.EMOTIONS).exists())

    def test_source_is_stable_across_checks_and_new_events_are_independent(self):
        self.online()
        with patch.object(emotions, "record_event") as apply:
            for _ in range(4):
                self.check()
                self.advance(45)
        self.assertEqual([call.args[2] for call in apply.call_args_list],
                         [{"开心": 3}, {"开心": 1.5}, {"开心": .75}])
        self.assertEqual(len(self.read()["items"]), 1)
        self.assertEqual(growth.load(self.root)["topics"]["音乐"]["count"], 1)

    def test_choose_safe_sources(self):
        self.assertGreater(thinking.chance(self.seed, emotions.BASELINE, self.now.return_value, 0),
                           thinking.chance(self.seed, emotions.BASELINE, self.now.return_value, 10))
        now = self.now.return_value
        profile = growth.load(self.root)
        rows = conversations.current(self.book)["turns"]
        with patch.object(thinking.random, "choices", side_effect=lambda seeds, **kw: seeds):
            self.assertEqual(thinking.choose_seed(rows, profile, now).anchor, 0)
            for text in ("别再提音乐了", "我听音乐好累啊", "听音乐，别记录", "猜猜我去哪了！"):
                rows[0]["user"] = text
                seed = thinking.choose_seed(rows, profile, now)
                self.assertEqual(seed.anchor, -1)
                self.assertNotEqual(seed.topic, "音乐")

    def test_capacity_and_replacement(self):
        state = thoughts.initial()
        now = self.now.return_value
        for i in range(8):
            thoughts.remember(state, {"idea":f"月亮和星星{i}", "importance":40+i},
                              "天文学", i, thoughts.fingerprint(i), now)
        self.assertEqual([i["importance"] for i in state["items"]], [47, 46, 45, 44, 43])
        self.assertTrue(all(thoughts.weight(i, now + timedelta(days=3)) == 0 for i in state["items"]))
        chosen = state["items"][0]
        thoughts.consume(state, chosen)
        thoughts.remember(state, {"idea": chosen["idea"], "importance": 100},
                          "天文学", 99, thoughts.fingerprint(99), now)
        self.assertNotIn(chosen["idea"], str(state))

    def test_independent_timer_to_model_path_uses_real_seed_picker(self):
        self.assertEqual(config.load_config(self.root)["thinking"]["mode"], "联网")
        with patch.object(thinking.random, "choices", side_effect=lambda seeds, **kw: seeds):
            thinking.check(self.client, self.root, self.event.is_set)
        self.create.assert_called_once()
        self.assertEqual(self.read()["items"][0]["anchor"], 0)
        self.assertEqual(self.read()["items"][0]["topic"], "音乐")
        self.assertEqual(self.read()["reflection"]["evidence"], 1)

    def test_proactive_sharing_needs_separate_permission_and_delivery(self):
        self.check()
        self.assertEqual(self.read()["attempt"]["paid"], 1)
        self.advance(180)
        self.assertIsNone(initiative.check(self.client, self.root, lambda: False))
        self.create.assert_called_once()
        config.update_option(self.root, "initiative", "enabled", True)
        self.create.return_value = response(reply='{"speak":true,"message":"雨点也有节奏呢。","shared":true}')
        draft = initiative.check(self.client, self.root, lambda: False)
        self.assertIsNotNone(draft)
        self.assertIn("雨点像鼓点", str(self.create.call_args.kwargs["messages"]))
        self.assertTrue(self.read()["items"])
        self.assertIsNotNone(initiative.acknowledge(self.root, draft))
        self.assertFalse(self.read()["items"])
        self.assertTrue(self.read()["previous"])

    def test_existing_config_without_thinking_keeps_other_preferences(self):
        path = self.root / storage.CONFIG
        previous = {"model": {"timeout": 24}, "initiative": {"enabled": False, "daily_limit": 2}}
        storage.save_json(path, previous)
        settings, warning = config.initialize(self.root)
        self.assertEqual(warning, "")
        self.assertEqual(settings["thinking"], {"mode": "联网", "daily_limit": 15, "daily_budget": .1})
        self.assertEqual(settings["model"]["timeout"], 24)
        self.assertEqual(settings["initiative"]["daily_limit"], 2)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), previous)
        thinking.check(None, self.root, self.event.is_set)
        self.assertIsNone(self.read()["attempt"])
        self.check()
        self.create.assert_called_once()
        self.assertEqual(self.read()["attempt"]["paid"], 1)

    def test_corrupt_ledger_kept(self):
        self.online()
        path = self.root / storage.THOUGHTS
        state = thoughts.initial()
        state["attempt"] = {"count": -1}
        path.write_text(json.dumps(state), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.check()
        self.client.with_options.assert_not_called()
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), state)
