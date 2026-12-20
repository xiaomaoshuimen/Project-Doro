"""离屏验证待发消息的修改和撤回。只使用临时目录和模拟模型请求。"""
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from core import chat as main
from services import billing
from tests.look_fixtures import make_look_pack
from ui import desktop as pet
from ui.pet_worker import ChatWorker


class PendingMessageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(pet, "ASSETS", self.root / "assets"))
        make_look_pack(self.root)
        self.history = self.root / "history.json"
        self.enterContext(patch.object(main, "HISTORY_FILE", self.history))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / "stats.json"))
        self.enterContext(patch.object(main, "create_client", return_value=Mock()))
        self.enterContext(patch.object(main, "start_auto_update", return_value=Event()))
        self.enterContext(patch("time_system.session.clock.sync", return_value=False))
        self.enterContext(patch.object(main, "get_current_price", return_value=(None, "", None, "")))
        self.enterContext(patch("core.feedback.get_current_price", return_value=(None, "", None, "")))
        self.requests = []
        self.answer = lambda history: "收到啦"
        self.enterContext(patch.object(main, "generate_reply", side_effect=self.reply))
        self.worker = ChatWorker()
        self.pet = pet.Pet(self.worker, self.root / "settings.json")
        self.addCleanup(self.dispose)
        self.panel = self.pet.panel
        self.pet.show()
        self.app.processEvents()

    def reply(self, client, history, memory, **kwargs):
        self.requests.append([dict(message) for message in history])
        return self.answer(history), None, [], None

    def dispose(self):
        self.pet.shutdown()
        self.pet.hide()
        self.app.processEvents()
        self.panel.deleteLater()
        self.pet.deleteLater()
        from PySide6.QtCore import QEvent
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def wait(self, condition):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            self.app.processEvents()
            if condition():
                return
            time.sleep(.01)
        self.fail("等待界面响应超时")

    def start(self):
        self.worker.start()
        self.wait(lambda: not self.panel.busy)
        self.pet.show_panel()
        self.app.processEvents()

    def enter(self, text):
        self.panel.entry.setText(text)
        QTest.keyClick(self.panel.entry, Qt.Key_Return)
        self.app.processEvents()

    def pending_bubbles(self):
        return [item.bubble for item in self.panel.dialogue.messages]

    def layout_widgets(self):
        layout = self.panel.bubbles
        return [layout.itemAt(i).widget() for i in range(layout.count())]

    def open_menu(self, bubble):
        local = QPoint(4, 4)
        event = QContextMenuEvent(QContextMenuEvent.Mouse, local, bubble.mapToGlobal(local))
        self.app.sendEvent(bubble.viewport(), event)
        self.app.processEvents()
        menu = self.panel.bubble_popup
        self.assertIsNotNone(menu)
        self.assertTrue(menu.isVisible())
        return menu

    def action_texts(self, menu):
        return [action.text() for action in menu.actions() if action.text()]

    def choose(self, bubble, label):
        menu = self.open_menu(bubble)
        self.assertIn(label, self.action_texts(menu))
        action = next(action for action in menu.actions() if action.text() == label)
        action.trigger()
        menu.close()
        self.app.processEvents()

    def edit_text(self, bubble, text):
        self.choose(bubble, "修改")
        self.assertIsNotNone(self.panel.editor)
        self.panel.editor.input.setText(text)
        QTest.mouseClick(self.panel.editor.save_button, Qt.LeftButton)
        self.app.processEvents()

    def test_edit_updates_in_place_and_finish_sends_once_in_order(self):
        self.start()
        with patch("core.turns.delay_ms", return_value=60_000):
            self.enter("明天要答辩")
            self.enter("上午八点")
            self.enter("有点紧张")
            first, second, third = self.pending_bubbles()
            before = self.layout_widgets()
            slot = before.index(second)
            self.panel.entry.setText("还在写的草稿")

            menu = self.open_menu(second)
            texts = self.action_texts(menu)
            self.assertIn("修改", texts)
            self.assertIn("撤回", texts)
            self.assertTrue(any("Copy" in text or "复制" in text for text in texts))
            self.panel.bubble_popup.close()
            self.app.processEvents()
            self.assertFalse(self.panel.dialogue.wait.isActive())

            self.choose(second, "修改")
            self.assertTrue(second.isHidden())
            self.assertIs(self.layout_widgets()[slot], self.panel.editor)
            self.assertTrue(self.panel.editor.input.accessibleName())
            self.panel.editor.input.setText("下午两点")
            QTest.mouseClick(self.panel.editor.save_button, Qt.LeftButton)
            self.app.processEvents()

            self.assertIsNone(self.panel.editor)
            self.assertIs(self.layout_widgets()[slot], second)
            self.assertFalse(second.isHidden())
            self.assertEqual(second.toPlainText(), "下午两点")
            self.assertEqual(first.toPlainText(), "明天要答辩")
            self.assertEqual(third.toPlainText(), "有点紧张")
            self.assertEqual(self.panel.dialogue.lines, ["明天要答辩", "下午两点", "有点紧张"])
            self.assertEqual(self.panel.entry.text(), "还在写的草稿")

            self.panel.entry.clear()
            QTest.mouseClick(self.panel.finish, Qt.LeftButton)
            self.wait(lambda: self.model_done())
        self.assertEqual(self.model_call_count(), 1)
        request = self.requests[0]
        self.assertEqual(request[-1]["content"], "明天要答辩\n下午两点\n有点紧张")
        self.assertNotIn("上午八点", str(request))
        saved = main.load_history()
        self.assertEqual([row for row in saved if row["role"] == "user"][0]["content"],
                         "明天要答辩\n下午两点\n有点紧张")
        self.assertNotIn("上午八点", self.history.read_text(encoding="utf-8"))
        self.assertNotIn("上午八点", [w.toPlainText() for w in self.layout_widgets()])

        submitted = first
        self.assertIsNone(self.panel.dialogue.pending_for(submitted))
        self.assertIsNone(self.panel.dialogue.begin_edit(submitted))
        self.assertIsNone(self.panel.bubble_menu(submitted, QPoint(0, 0)))

    def model_call_count(self):
        return main.generate_reply.call_count

    def model_done(self):
        return self.model_call_count() >= 1 and not self.panel.busy

    def test_duplicate_messages_edit_and_withdraw_only_selected(self):
        self.start()
        with patch("core.turns.delay_ms", return_value=60_000):
            self.enter("好的")
            self.enter("好的")
            first, second = self.pending_bubbles()
            self.assertIsNot(first, second)
            self.assertEqual(self.panel.dialogue.lines, ["好的", "好的"])

            self.choose(first, "撤回")
            self.assertEqual(self.panel.dialogue.lines, ["好的"])
            self.assertNotIn(first, self.layout_widgets())
            self.assertIn(second, self.layout_widgets())
            self.assertEqual(second.toPlainText(), "好的")

            self.enter("好的")
            first, second = self.pending_bubbles()
            self.edit_text(second, "只改第二条")
            self.assertEqual(self.panel.dialogue.lines, ["好的", "只改第二条"])
            self.assertEqual(first.toPlainText(), "好的")
            self.assertEqual(second.toPlainText(), "只改第二条")
            self.assertEqual(self.panel.entry.text(), "")

    def test_withdraw_last_message_removes_only_it_before_sending(self):
        self.start()
        with patch("core.turns.delay_ms", return_value=60_000):
            self.enter("第一条")
            self.enter("第二条")
            self.enter("第三条")
            first, second, third = self.pending_bubbles()
            self.choose(third, "撤回")
            self.assertEqual(self.panel.dialogue.lines, ["第一条", "第二条"])
            self.assertNotIn(third, self.layout_widgets())
            self.assertIn(first, self.layout_widgets())
            self.assertIn(second, self.layout_widgets())
            QTest.mouseClick(self.panel.finish, Qt.LeftButton)
            self.wait(self.model_done)
        self.assertEqual(self.model_call_count(), 1)
        self.assertEqual(self.requests[0][-1]["content"], "第一条\n第二条")
        self.assertNotIn("第三条", str(self.requests[0]))
        self.assertEqual([row["content"] for row in main.load_history() if row["role"] == "user"],
                         ["第一条\n第二条"])
        self.assertNotIn("第三条", self.history.read_text(encoding="utf-8"))

    def test_menu_and_edit_pause_timer_and_expired_timer_cannot_submit(self):
        self.start()
        with patch("core.turns.delay_ms", return_value=120):
            self.enter("早上八点")
            self.assertTrue(self.panel.dialogue.wait.isActive())
            bubble = self.pending_bubbles()[0]
            menu = self.open_menu(bubble)
            self.assertFalse(self.panel.dialogue.wait.isActive())
            QTest.qWait(250)
            self.assertEqual(self.model_call_count(), 0)
            menu.close()
            self.app.processEvents()
            self.assertTrue(self.panel.dialogue.wait.isActive())

            self.choose(bubble, "修改")
            self.assertFalse(self.panel.dialogue.wait.isActive())
            QTest.qWait(250)
            self.panel.dialogue.flush()
            self.app.processEvents()
            self.assertEqual(self.model_call_count(), 0)
            self.assertEqual(self.panel.dialogue.lines, ["早上八点"])

            self.panel.editor.input.setText("下午两点")
            QTest.mouseClick(self.panel.editor.save_button, Qt.LeftButton)
            self.app.processEvents()
            self.wait(self.model_done)
        self.assertEqual(self.model_call_count(), 1)
        self.assertEqual(self.requests[0][-1]["content"], "下午两点")
        self.assertNotIn("早上八点", str(self.requests[0]))
        self.assertEqual([row["content"] for row in main.load_history() if row["role"] == "user"],
                         ["下午两点"])
        self.assertNotIn("早上八点", self.history.read_text(encoding="utf-8"))

    def test_cancel_keeps_original_and_restores_wait(self):
        self.start()
        with patch("core.turns.delay_ms", return_value=60_000):
            self.enter("原句")
            bubble = self.pending_bubbles()[0]
            self.choose(bubble, "修改")
            self.panel.editor.input.setText("临时改动")
            QTest.mouseClick(self.panel.editor.cancel_button, Qt.LeftButton)
            self.app.processEvents()
            self.assertIsNone(self.panel.editor)
            self.assertEqual(bubble.toPlainText(), "原句")
            self.assertEqual(self.panel.dialogue.lines, ["原句"])
            self.assertIn(bubble, self.layout_widgets())
            self.assertTrue(self.panel.dialogue.wait.isActive())
            QTest.mouseClick(self.panel.finish, Qt.LeftButton)
            self.wait(self.model_done)
        self.assertEqual(self.model_call_count(), 1)
        self.assertEqual(self.requests[0][-1]["content"], "原句")
        self.assertNotIn("临时改动", str(self.requests[0]))
        self.assertNotIn("临时改动", self.history.read_text(encoding="utf-8"))

    def test_edit_to_local_command_is_rejected_and_never_sent_or_executed(self):
        self.start()
        with patch("core.turns.delay_ms", return_value=60_000):
            self.enter("明天八点")
            bubble = self.pending_bubbles()[0]
            self.choose(bubble, "修改")
            editor = self.panel.editor
            for command in ("查看设置", "算了", "查看记忆", ""):
                with self.subTest(command=command):
                    editor.input.setText(command)
                    QTest.mouseClick(editor.save_button, Qt.LeftButton)
                    self.app.processEvents()
                    self.assertIs(self.panel.editor, editor)
                    self.assertFalse(editor.error.isHidden())
                    self.assertEqual(self.panel.dialogue.lines, ["明天八点"])
                    self.assertEqual(bubble.toPlainText(), "明天八点")
                    self.assertEqual(self.model_call_count(), 0)
            QTest.mouseClick(editor.cancel_button, Qt.LeftButton)
            self.app.processEvents()
            self.assertIsNone(self.panel.editor)
            self.assertEqual(bubble.toPlainText(), "明天八点")
            QTest.mouseClick(self.panel.finish, Qt.LeftButton)
            self.wait(self.model_done)
        self.assertEqual(self.model_call_count(), 1)
        self.assertEqual(self.requests[0][-1]["content"], "明天八点")
        self.assertNotIn("查看设置", str(self.requests[0]))
        self.assertNotIn("算了", str(self.requests[0]))

    def test_completion_callback_during_edit_waits_for_save(self):
        self.start()
        release = Event()
        self.addCleanup(release.set)

        def answer(history):
            if main.generate_reply.call_count == 1:
                release.wait(3)
                return "原来的回答。"
            return "新的回答。"

        self.answer = answer
        with patch("core.turns.delay_ms", return_value=60_000):
            self.enter("第一句")
            QTest.mouseClick(self.panel.finish, Qt.LeftButton)
            self.wait(lambda: main.generate_reply.called)
            self.assertEqual(self.panel.dialogue.current, "第一句")
            self.enter("第二条")
            self.enter("第三条")
            QTest.mouseClick(self.panel.finish, Qt.LeftButton)
            self.assertTrue(self.panel.dialogue.due)
            bubble = self.pending_bubbles()[-1]
            self.choose(bubble, "修改")
            release.set()
            self.wait(lambda: not self.panel.dialogue.current)
            QTest.qWait(120)
            self.assertEqual(self.model_call_count(), 1)
            self.assertEqual(self.panel.dialogue.lines, ["第二条", "第三条"])
            self.panel.editor.input.setText("第三条改")
            QTest.mouseClick(self.panel.editor.save_button, Qt.LeftButton)
            self.wait(lambda: self.model_call_count() == 2 and not self.panel.busy)
        self.assertEqual(self.requests[1][-1]["content"], "第二条\n第三条改")
        self.assertTrue(all(message.get("content") != "第二条\n第三条" for message in self.requests[1]))
        self.assertEqual([row["content"] for row in main.load_history() if row["role"] == "user"],
                         ["第一句", "第二条\n第三条改"])

    def test_withdraw_correction_does_not_resend_and_restores_reply(self):
        self.start()
        release = Event()
        self.addCleanup(release.set)

        def answer(history):
            if main.generate_reply.call_count == 1:
                release.wait(3)
                return "原来的回答。"
            return "不应该出现的新回答。"

        self.answer = answer
        with patch("core.turns.delay_ms", return_value=60_000):
            self.enter("明早八点")
            QTest.mouseClick(self.panel.finish, Qt.LeftButton)
            self.wait(lambda: main.generate_reply.called)
            self.assertEqual(self.panel.dialogue.current, "明早八点")

            self.enter("说错了，上午十点")
            self.assertEqual(self.panel.dialogue.lines, ["明早八点", "说错了，上午十点"])
            correction = self.panel.dialogue.messages[-1].bubble
            self.choose(correction, "撤回")
            self.assertEqual(self.panel.dialogue.lines, [])
            self.assertFalse(self.panel.dialogue.wait.isActive())
            self.assertEqual(self.panel.dialogue.override, "")
            QTest.qWait(120)
            self.app.processEvents()
            self.assertEqual(self.model_call_count(), 1)

            release.set()
            self.wait(lambda: "原来的回答。" in [w.toPlainText() for w in self.layout_widgets()])
            self.wait(lambda: not self.panel.busy)
        self.assertEqual(self.model_call_count(), 1)
        self.assertEqual([row["content"] for row in main.load_history() if row["role"] == "user"],
                         ["明早八点"])
        self.assertEqual([row["content"] for row in main.load_history() if row["role"] == "assistant"],
                         ["原来的回答。"])
        self.assertNotIn("上午十点", str(self.requests))

    def test_withdraw_after_manual_pause_keeps_paused_state_without_resend(self):
        self.start()
        release = Event()
        self.addCleanup(release.set)

        def answer(history):
            if main.generate_reply.call_count == 1:
                release.wait(3)
                return "原来的回答。"
            return "不应该出现的新回答。"

        self.answer = answer
        with patch("core.turns.delay_ms", return_value=60_000):
            self.enter("明早八点")
            QTest.mouseClick(self.panel.finish, Qt.LeftButton)
            self.wait(lambda: main.generate_reply.called)
            QTest.mouseClick(self.panel.finish, Qt.LeftButton)
            self.app.processEvents()
            self.assertTrue(self.panel.dialogue.held)
            self.assertEqual(self.panel.dialogue.override, "pause")

            self.enter("上午十点")
            self.assertEqual(self.panel.dialogue.lines, ["明早八点", "上午十点"])
            appended = self.panel.dialogue.messages[-1].bubble
            self.choose(appended, "撤回")
            self.assertEqual(self.panel.dialogue.lines, [])
            self.assertTrue(self.panel.dialogue.held)
            self.assertEqual(self.panel.dialogue.override, "pause")
            self.assertFalse(self.panel.dialogue.wait.isActive())
            self.assertEqual(self.panel.finish.text(), "接着说")
            self.assertEqual(self.model_call_count(), 1)

        release.set()
        self.wait(lambda: not self.panel.busy)
        self.assertEqual(self.model_call_count(), 1)
        self.assertEqual(main.load_history(), [])
        self.assertNotIn("原来的回答。", [w.toPlainText() for w in self.layout_widgets()])
        if self.history.exists():
            self.assertNotIn("上午十点", self.history.read_text(encoding="utf-8"))

        QTest.mouseClick(self.panel.finish, Qt.LeftButton)
        self.wait(lambda: not self.panel.busy)
        self.assertEqual(self.model_call_count(), 1)
        self.assertEqual([row["content"] for row in main.load_history() if row["role"] == "user"],
                         ["明早八点"])
        self.assertEqual([row["content"] for row in main.load_history() if row["role"] == "assistant"],
                         ["原来的回答。"])
        self.assertIn("原来的回答。", [w.toPlainText() for w in self.layout_widgets()])
        self.assertNotIn("上午十点", str(self.requests))

    def test_bubble_limit_keeps_pending_then_trims_after_submit(self):
        self.start()
        with patch("core.turns.delay_ms", return_value=60_000), \
                patch.object(self.panel, "MAX_BUBBLES", 3):
            for line in ("待发一", "待发二", "待发三", "待发四", "待发五"):
                self.enter(line)
            pending = self.pending_bubbles()
            self.assertEqual(len(pending), 5)
            widgets = self.layout_widgets()
            for bubble in pending:
                self.assertIn(bubble, widgets)
                self.assertFalse(bubble.isHidden())
            self.assertGreaterEqual(self.panel.bubbles.count(), 5)

            self.panel.entry.clear()
            QTest.mouseClick(self.panel.finish, Qt.LeftButton)
            self.wait(self.model_done)
            self.assertLessEqual(self.panel.bubbles.count(), 3)
        self.assertEqual(self.model_call_count(), 1)
        self.assertEqual(self.requests[0][-1]["content"],
                         "待发一\n待发二\n待发三\n待发四\n待发五")

    def test_bubble_limit_keeps_editing_control_and_pending_message(self):
        self.start()
        with patch("core.turns.delay_ms", return_value=60_000), \
                patch.object(self.panel, "MAX_BUBBLES", 3):
            self.enter("正在改的原句")
            bubble = self.pending_bubbles()[0]
            self.choose(bubble, "修改")
            editor = self.panel.editor
            self.assertIsNotNone(editor)
            for index in range(4):
                self.panel.add_bubble(f"新回复{index}")
            self.assertIs(self.panel.editor, editor)
            self.assertIn(editor, self.layout_widgets())
            self.assertTrue(editor.isVisible())
            self.assertIn(bubble, self.pending_bubbles())
            self.assertEqual(self.panel.dialogue.lines, ["正在改的原句"])

            editor.input.setText("改好的原句")
            QTest.mouseClick(editor.save_button, Qt.LeftButton)
            self.app.processEvents()
            self.assertIsNone(self.panel.editor)
            self.assertIn(bubble, self.layout_widgets())
            self.assertEqual(bubble.toPlainText(), "改好的原句")
            self.panel.entry.clear()
            QTest.mouseClick(self.panel.finish, Qt.LeftButton)
            self.wait(self.model_done)
            self.assertLessEqual(self.panel.bubbles.count(), 3)
        self.assertEqual(self.model_call_count(), 1)
        self.assertEqual(self.requests[0][-1]["content"], "改好的原句")
