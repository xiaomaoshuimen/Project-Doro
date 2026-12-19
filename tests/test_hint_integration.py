"""在临时会话中，从主动问候的模拟模型响应一直验证到下一轮真实输入。"""
import json
import unittest
from dataclasses import replace
from datetime import timedelta
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from tests import test_pet as desktop
from tests.test_initiative import NOW
from core import decisions, initiative
from memory import conversations
from services import config, pricing
from time_system import network_clock
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest


PREVIEW = "我有一个小点子～"
MESSAGE = "把复习卡片背面画成星空，每背完一张就多一颗星。"
QUESTION = "你刚刚发现什么了？"
ORIGINAL = "明天有一场很重要的考试"


class HintFixture(unittest.TestCase):
    setUpClass = classmethod(desktop.TestPet.setUpClass.__func__)
    dispose = desktop.TestPet.dispose
    wait = desktop.TestPet.wait
    start = desktop.TestPet.start
    send = desktop.TestPet.send
    enter = desktop.TestPet.enter
    bubble_texts = desktop.TestPet.bubble_texts

    def setUp(self):
        self.enterContext(patch.object(network_clock.clock, "now", return_value=NOW))
        desktop.TestPet.setUp(self)
        self.enterContext(patch.object(pricing, "CACHE_FILE", self.root / "prices.json"))
        self.enterContext(patch.object(decisions, "permits", return_value=True))
        config.update_option(self.root, "initiative", "enabled", True)
        self.pet.proactive = True
        sent = NOW - timedelta(hours=4)
        book = conversations.load_book(self.history)
        conversations.append_turn(self.history, book, ORIGINAL, "加油呀！", 0,
                                  sent_at=sent, replied_at=sent)
        self.start()
        self.panel.hide()
        self.before = self.history.read_bytes()
        self.create = self.worker.client.with_options.return_value.chat.completions.create
        content = json.dumps(dict(speak=True, message=MESSAGE, preview=PREVIEW,
                                  importance=62, expects_reply=False), ensure_ascii=False)
        usage = SimpleNamespace(prompt_tokens=250, completion_tokens=48,
                                prompt_cache_hit_tokens=0, prompt_cache_miss_tokens=250)
        choice = SimpleNamespace(message=SimpleNamespace(content=content), finish_reason="stop")
        self.create.return_value = SimpleNamespace(choices=[choice], usage=usage)
        self.worker.check_job = Event()
        self.draft = initiative.check(self.worker.client, self.root, self.worker.check_job.is_set)
        self.assertIsInstance(self.draft, initiative.Draft)
        self.assertEqual(self.draft.hints.preview, PREVIEW)


class TestHintDelivery(HintFixture):
    def test_fullscreen_at_delivery_waits_for_a_fresh_opportunity(self):
        with patch.object(self.pet.awareness, "can_contact", return_value=False):
            self.pet.receive_greeting(self.draft)
            self.assertFalse(self.pet.hint)
            self.assertNotIn(MESSAGE, self.bubble_texts())
            self.assertEqual(initiative.read_ledger(self.root / initiative.LEDGER)["sent"], 0)
        with patch.object(self.worker, "request_greeting") as request:
            self.pet.check_greeting()
            request.assert_not_called()
        self.assertEqual(self.pet.hint, PREVIEW)
        self.assertEqual(initiative.read_ledger(self.root / initiative.LEDGER)["sent"], 1)
        self.create.assert_called_once()

    def test_important_message_is_delivered_quietly_to_chat(self):
        self.draft.hints = replace(self.draft.hints, importance=95)
        self.pet.receive_greeting(self.draft)
        self.assertTrue(self.pet.unread)
        self.assertFalse(self.panel.isVisible())
        self.assertFalse(self.pet.hint)
        self.assertEqual(self.bubble_texts().count(MESSAGE), 1)
        self.assertEqual(self.history.read_bytes(), self.before)

    def test_low_interest_can_be_silent(self):
        self.draft.hints = replace(self.draft.hints, desire=0, importance=10, interest=10)
        self.pet.receive_greeting(self.draft)
        self.assertFalse(self.pet.hint)
        self.assertFalse(self.pet.bubbles.recent)
        self.assertIsNone(self.pet.bubbles.waiting)
        self.assertNotIn(MESSAGE, self.bubble_texts())


class TestHintIntegration(HintFixture):
    def setUp(self):
        super().setUp()
        self.pet.receive_greeting(self.draft)
        self.assertEqual(self.pet.hint, PREVIEW)
        self.assertFalse(self.panel.isVisible())
        self.assertNotIn(MESSAGE, self.bubble_texts())
        self.assertEqual(self.history.read_bytes(), self.before)
        self.create.assert_called_once()
        self.model.assert_not_called()

    def ask_about_hint(self):
        self.enter(QUESTION)
        self.enter("")  # 明确说完，不依赖输入等待计时器。
        self.wait(lambda: not self.panel.busy)
        self.create.assert_called_once()
        self.model.assert_called_once()
        return self.model.call_args.args[1]

    def test_click_opens_full_idea_without_fake_input_or_another_request(self):
        point = self.pet.hint_bubble.body.center().toPoint()
        QTest.mouseClick(self.pet, Qt.LeftButton, pos=point)
        self.wait(self.panel.isVisible)
        self.assertEqual(self.bubble_texts().count(MESSAGE), 1)
        self.assertNotIn(PREVIEW, self.bubble_texts())
        self.assertEqual(self.history.read_bytes(), self.before)
        self.assertFalse(self.pet.hint)
        self.model.assert_not_called()
        self.create.assert_called_once()

    def test_follow_up_after_preview_disappears_uses_full_idea(self):
        self.pet.notify("")
        self.pet.show_panel()
        history = self.ask_about_hint()
        self.assertEqual(history[-1], {"role": "user", "content": QUESTION})
        references = [row for row in history if PREVIEW in row["content"] or MESSAGE in row["content"]]
        self.assertEqual(references, [history[-2]])
        self.assertEqual(history[-2]["role"], "assistant")
        self.assertIn(PREVIEW, history[-2]["content"])
        self.assertIn("还没说出口", history[-2]["content"])
        self.assertIn(MESSAGE, history[-2]["content"])
        self.assertNotIn(PREVIEW, self.bubble_texts())
        turns = conversations.current(conversations.load_book(self.history))["turns"]
        self.assertEqual([turn["user"] for turn in turns], [ORIGINAL, QUESTION])
        self.assertNotIn(PREVIEW, str(turns))
        self.assertNotIn(MESSAGE, str(turns))

    def test_new_conversation_cannot_inherit_previous_idea(self):
        self.pet.notify("")
        self.pet.show_panel()
        self.send("新建对话")
        history = self.ask_about_hint()
        self.assertEqual(history, [{"role": "user", "content": QUESTION}])
        self.assertNotIn(MESSAGE, self.bubble_texts())
        self.assertNotIn(PREVIEW, self.bubble_texts())

    def test_idea_query_can_skip_a_later_unrelated_operation(self):
        self.pet.bubbles.operation("larger", "我长高啦！")
        self.pet.show_panel()
        history = self.ask_about_hint()
        self.assertIn(MESSAGE, history[-2]["content"])
        self.assertNotIn("我长高啦", str(history))

    def test_declining_the_idea_drops_the_pending_follow_up(self):
        self.pet.show_panel()
        self.send("算了")
        self.assertFalse(self.pet.bubbles.recent)
        self.assertIsNone(self.pet.bubbles.waiting)
        self.assertNotIn(MESSAGE, str(self.ask_about_hint()))

    def test_body_does_not_reveal_idea_and_typing_elsewhere_drops_it(self):
        QTest.mouseClick(self.pet, Qt.LeftButton, pos=self.pet.rect().center())
        self.assertTrue(self.panel.isVisible())
        self.assertNotIn(MESSAGE, self.bubble_texts())
        self.send("我刚才想去买点水果")
        self.assertNotIn(MESSAGE, str(self.model.call_args.args[1]))
        self.assertIsNone(self.pet.bubbles.waiting)

    def test_drag_or_replacement_cannot_accidentally_accept(self):
        hint = self.pet.hint_bubble
        point = hint.body.center().toPoint()
        QTest.mousePress(self.pet, Qt.LeftButton, pos=point)
        QTest.mouseMove(self.pet, point - QPoint(35, 5))
        QTest.mouseRelease(self.pet, Qt.LeftButton, pos=point)
        self.assertFalse(self.panel.isVisible())
        QTest.mousePress(self.pet, Qt.LeftButton, pos=point)
        self.pet.notify("我回复啦")
        QTest.mouseRelease(self.pet, Qt.LeftButton, pos=point)
        self.assertNotIn(MESSAGE, self.bubble_texts())
        self.create.assert_called_once()

    def test_click_preserves_unsent_draft_and_cannot_duplicate(self):
        self.panel.entry.setText("还没写完")
        point = self.pet.hint_bubble.body.center().toPoint()
        item = self.pet.bubbles.visible
        QTest.mouseClick(self.pet, Qt.LeftButton, pos=point)
        self.pet.bubbles.click(item)
        self.assertEqual(self.panel.entry.text(), "还没写完")
        self.assertEqual(self.bubble_texts().count(MESSAGE), 1)
        self.assertIsNone(self.pet.bubbles.waiting)
        self.create.assert_called_once()
        self.model.assert_not_called()

    def test_expired_or_disabled_idea_cannot_be_revived(self):
        flow = self.pet.bubbles
        item = flow.waiting
        flow.clock = lambda: item.born + item.ttl
        self.pet.show_panel()
        self.assertNotIn(MESSAGE, str(self.ask_about_hint()))
        self.assertFalse(flow.recent)
        self.assertIsNone(flow.waiting)

    def test_disabled_while_bubble_visible_clears_it(self):
        self.pet.set_proactive(False)
        self.assertFalse(self.pet.hint)
        self.assertFalse(self.pet.bubbles.recent)
        self.assertFalse(self.pet.bubbles.waiting)
        self.pet.show_panel()
        self.assertNotIn(MESSAGE, str(self.ask_about_hint()))

    def test_one_silent_follow_up_without_new_request_or_extra_proactive_attempt(self):
        self.pet.notify("")
        flow = self.pet.bubbles
        item = flow.waiting
        item.draft.hints = replace(item.draft.hints, interest=75, importance=75, desire=75)
        flow.clock = lambda: item.shown_at + 310
        with patch.object(self.worker, "request_greeting") as request, \
                patch.object(initiative.needs, "current_mood", return_value={"好奇": 55}), \
                patch.object(initiative.needs, "expression_bias", return_value=3):
            self.panel.entry.setText("正在写")
            self.pet.check_greeting()
            self.panel.entry.clear()
            with patch.object(self.pet.awareness, "can_contact", return_value=False):
                self.pet.check_greeting()
            with patch.object(decisions, "permits", return_value=False):
                self.pet.check_greeting()
            self.assertNotIn(MESSAGE, self.bubble_texts())
            self.pet.check_greeting()
            request.assert_not_called()
        self.assertFalse(self.panel.isVisible())
        self.assertTrue(self.pet.unread)
        self.assertFalse(self.pet.hint)
        self.assertEqual(self.bubble_texts().count(MESSAGE), 1)
        self.assertIsNone(flow.waiting)
        ledger = initiative.read_ledger(self.root / initiative.LEDGER)
        self.assertEqual((ledger["count"], ledger["sent"]), (1, 2))
        self.assertFalse(initiative.acknowledge_follow_up(self.root, item.draft))
        self.assertTrue(initiative.current_hint(self.root, item.draft))
        self.assertEqual(self.history.read_bytes(), self.before)
        self.create.assert_called_once()

    def test_reconsideration_can_end_without_forgetting_or_retrying(self):
        flow = self.pet.bubbles
        item = flow.waiting
        self.pet.notify("")
        flow.clock = lambda: item.shown_at + item.ttl * .55
        with patch.object(self.worker, "request_greeting") as request:
            self.pet.check_greeting()
            request.assert_not_called()
        self.assertIsNone(flow.waiting)
        self.assertNotIn(MESSAGE, self.bubble_texts())
        self.pet.show_panel()
        self.assertIn(MESSAGE, str(self.ask_about_hint()))

    def test_operation_has_a_reason_but_never_sends_an_automatic_chat(self):
        self.pet.bubbles.clear()
        self.pet.bubbles.operation("smaller", "我变成小小一只了。")
        QTest.mouseClick(self.pet, Qt.LeftButton, pos=self.pet.hint_bubble.body.center().toPoint())
        self.assertTrue(self.panel.isVisible())
        self.assertNotIn("我变成小小一只了。", self.bubble_texts())
        self.send("刚才你为什么变小了？")
        history = self.model.call_args.args[1]
        self.assertIn("我的形象被缩小了", history[-2]["content"])
        self.assertNotIn("我的形象被缩小了", self.history.read_text(encoding="utf-8"))
        self.assertNotIn(MESSAGE, str(history))
