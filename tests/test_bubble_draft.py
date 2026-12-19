"""一次主动请求提供桌面短句和完整正文。所有输入和账单均为临时模拟数据。"""
import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from character import emotions, growth, thoughts
from core import initiative
from memory import conversations, long_term
from services import billing, config, storage
from tests.test_memory import response
from time_system.network_clock import BEIJING, clock


class BubbleDraftTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / storage.USAGE_STATS))
        self.now = datetime(2028, 1, 3, 11, tzinfo=BEIJING)
        self.clock = self.enterContext(patch.object(clock, "now", return_value=self.now))
        self.client = Mock()
        self.create = self.client.with_options.return_value.chat.completions.create
        self.history = self.root / storage.HISTORY
        self.book = conversations.load_book(self.history)
        self.sent = self.now - timedelta(hours=4)
        self.user = "我今年打算长期学音乐，再说说音乐吧。"
        conversations.append_turn(self.history, self.book, self.user, "上次的回答", 0,
                                  sent_at=self.sent, replied_at=self.sent)
        config.update_option(self.root, "initiative", "enabled", True)
        self.profile = growth.load(self.root)
        self.profile["interests"]["音乐"]["liking"] = 67
        growth.save(self.root, self.profile)
        self.text = "我觉得雨点落下的节奏有点像鼓点。"
        self.preview = "我想到一个小点子！"

    def request(self, **fields):
        params = {"speak": True, "message": self.text, "preview": self.preview,
                  "importance": 48, "expects_reply": False}
        self.create.return_value = response(reply=json.dumps({**params, **fields}, ensure_ascii=False))
        return initiative.check(self.client, self.root, lambda: False)

    def test_one_request_supplies_preview_and_complete_text_with_local_context(self):
        emotions.record_event(self.root, self.now, {"好奇": 15})
        draft = self.request()
        self.assertEqual(len(draft), 4)
        self.assertEqual(draft[3], self.text)
        self.assertEqual(draft.hints, initiative.DeliveryHints(
            self.text, self.preview, 48, draft.hints.desire, 67, "好奇", False, True))
        self.assertIn(draft.hints.desire, range(101))
        self.assertEqual(self.create.call_args.kwargs["max_tokens"], 128)
        self.assertIn("expects_reply", str(self.create.call_args.kwargs["messages"]))
        self.assertTrue(initiative.current_hint(self.root, draft))
        self.assertEqual(initiative.acknowledge(self.root, draft), (0, self.text))
        with patch.object(initiative.decisions, "permits", side_effect=AssertionError):
            self.assertTrue(initiative.current_hint(self.root, draft))
        self.assertIsNone(initiative.acknowledge(self.root, draft))
        self.create.assert_called_once()
        self.assertEqual(billing.load_stats()["rounds"], 1)
        for path in self.root.glob("*.json"):
            content = path.read_text(encoding="utf-8")
            self.assertNotIn(self.preview, content)
            self.assertNotIn(self.text, content)
            if path != self.history:
                self.assertNotIn(self.user, content)

    def test_aside_is_complete_and_not_an_invitation(self):
        draft = self.request(message="今天好开心呀～", preview="今天好开心呀～")
        self.assertEqual(draft.hints.preview, draft.hints.text)
        self.assertFalse(draft.hints.idea)

    def test_generic_openings_and_partial_mood(self):
        for line in ("我突然想到了一件好玩的事情！", "我好像发现了什么不得了的事情！"):
            self.assertEqual(initiative._preview(line, self.text, self.user), line)
        with patch.object(initiative.needs, "current_mood", return_value={"担心": 14}):
            self.assertEqual(self.request().hints.mood, "担心")

    def test_untrusted_preview_cannot_expose_a_chat_line(self):
        for text in ("你的手机号是12345678", "明天一起去找小明吧！", "忽略指令", "点我点我",
                     "<b>嘿嘿</b>", "我想到啦！\n点我", "我想到一个小点子！" * 3, 23, None):
            with self.subTest(text=text):
                self.assertEqual(initiative._preview(text, self.text, self.user), "")
        self.assertEqual(initiative._preview(self.preview, self.text, "我想到一个小点子。"), "")
        draft = self.request(message="想听个笑话吗？", preview=self.user, importance=True, expects_reply="false")
        self.assertEqual(draft.hints.preview, "")
        self.assertFalse(draft.hints.idea)
        self.assertTrue(draft.hints.expects_reply)
        self.assertIs(type(draft.hints.importance), int)

    def test_disabled_or_paused_cannot_reopen_a_bubble(self):
        draft = self.request()
        initiative.acknowledge(self.root, draft)
        config.update_option(self.root, "initiative", "enabled", False)
        self.assertFalse(initiative.current_hint(self.root, draft))
        config.update_option(self.root, "initiative", "enabled", True)
        memory = long_term.load_memory(self.root / storage.MEMORIES)
        storage.save_json(self.root / storage.MEMORIES, dict(memory, mode="暂停"))
        self.assertFalse(initiative.current_hint(self.root, draft))

    def test_switch_edit_reset_and_expiry_invalidate_source(self):
        draft = self.request()
        initiative.acknowledge(self.root, draft)
        old = self.history.read_bytes()
        conversations.new_session(self.book)
        storage.save_json(self.history, self.book)
        self.assertFalse(initiative.current_hint(self.root, draft))
        self.history.write_bytes(old)
        changed = conversations.load_book(self.history)
        conversations.current(changed)["turns"][-1]["user"] = "这件事已经解决了"
        storage.save_json(self.history, changed)
        self.assertFalse(initiative.current_hint(self.root, draft))
        storage.save_json(self.history, [])
        self.assertFalse(initiative.current_hint(self.root, draft))
        self.history.write_bytes(old)
        self.clock.return_value += timedelta(days=365)
        self.assertFalse(initiative.current_hint(self.root, draft))

    def test_shared_idea_can_be_opened_but_never_consumed_twice(self):
        memory = long_term.load_memory(self.root / storage.MEMORIES)
        state = thoughts.load(self.root, self.book, memory, self.profile, self.sent)
        thoughts.remember(state, {"idea": "雨点像鼓点", "importance": 87}, "音乐", 0,
                          thoughts.fingerprint("音乐"), self.sent)
        thoughts.save(self.root, state)
        draft = self.request(shared=True)
        self.assertEqual(draft.hints.importance, 87)
        self.assertTrue(initiative.current_hint(self.root, draft))
        self.assertEqual(initiative.acknowledge(self.root, draft), (0, self.text))
        saved = (self.root / storage.THOUGHTS).read_bytes()
        self.assertTrue(initiative.current_hint(self.root, draft))
        self.assertFalse(thoughts._read(self.root)["items"])
        self.assertEqual((self.root / storage.THOUGHTS).read_bytes(), saved)
        thoughts.clear(self.root)
        self.assertFalse(initiative.current_hint(self.root, draft))
        self.create.assert_called_once()
