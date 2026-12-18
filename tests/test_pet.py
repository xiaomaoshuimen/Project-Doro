"""桌宠离线测试。临时数据和模拟模型与平时聊天隔离。"""
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QContextMenuEvent, QFont, QFontDatabase, QIcon, QMovie
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

from services import billing, config, diagnostics
from core import chat as main
from ui import desktop as pet
from character import personality
from ui.personality_ui import DiagnosticsDialog
from ui.settings.window import SettingsDialog, MODULES
from services import history_store
from ui.pet_worker import ChatWorker


class TestPet(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyle("Fusion")
        if cls.app.platformName() == "offscreen":
            for face in ("msyh", "msyhbd"):
                QFontDatabase.addApplicationFont(f"C:/Windows/Fonts/{face}.ttc")
        cls.app.setFont(QFont("Microsoft YaHei UI", 10))

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.history = self.root / "history.json"
        self.enterContext(patch.object(main, "HISTORY_FILE", self.history))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / "stats.json"))
        self.enterContext(patch.object(main, "create_client", return_value=Mock()))
        self.enterContext(patch.object(main, "start_auto_update", return_value=Event()))
        self.enterContext(patch("time_system.session.clock.sync", return_value=False))
        self.enterContext(patch.object(main, "get_current_price", return_value=(None, "", None, "")))
        self.model = self.enterContext(patch.object(main, "generate_reply", return_value=("收到啦", None, [], None)))
        self.worker = ChatWorker()
        self.pet = pet.Pet(self.worker, self.root / "settings.json")
        self.addCleanup(self.dispose)
        self.panel = self.pet.panel
        self.pet.show()
        self.app.processEvents()

    def dispose(self):
        self.pet.shutdown()
        self.pet.hide()
        self.app.processEvents()
        self.panel.deleteLater()
        self.pet.deleteLater()

    def wait(self, condition):
        end = time.monotonic() + 4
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

    def send(self, text):
        self.assertTrue(self.panel.send(text))
        self.wait(lambda: not self.panel.busy)
        bubbles = self.panel.bubbles
        return bubbles.itemAt(bubbles.count()-1).widget().toPlainText() if bubbles.count() else ""

    def test_desktop_icon_and_sprite(self):
        self.assertEqual(set(pet.LOOKS), {"doro", "doro_still", "doro_four"})
        self.assertEqual(self.pet.windowTitle(), "Doro")
        self.assertEqual(self.panel.windowTitle(), "和 Doro 聊天")
        self.assertIn("Doro", self.panel.entry.placeholderText())
        self.assertFalse(self.pet.art.isNull())
        self.assertTrue(self.pet.art.hasAlphaChannel())
        icon = QIcon(str(pet.ICON))
        self.assertFalse(icon.pixmap(32, 32).isNull())
        self.assertTrue(self.pet.grab().hasAlphaChannel())

    def test_cutout_and_live_look_switch(self):
        self.assertEqual(self.pet.look, "doro")
        self.start()
        self.panel.entry.setText("一条没发出去的草稿")
        self.panel.add("还在窗口的消息")
        before = self.panel.bubbles.count()
        bottom = self.pet.geometry().bottom()
        avatar = self.panel.face.pixmap().cacheKey()
        menu = self.pet.make_menu()
        choices = next(a.menu() for a in menu.actions() if a.text() == "切换形象")
        self.assertEqual(len(choices.actions()), len(pet.LOOKS))
        self.assertEqual([a.text() for a in choices.actions() if a.isChecked()], ["Doro · 摇摆（动态）"])
        next(a for a in choices.actions() if "四脚" in a.text()).trigger()
        self.assertEqual(self.pet.look, "doro_four")
        self.assertEqual(self.pet.geometry().bottom(), bottom)
        self.assertNotEqual(avatar, self.panel.face.pixmap().cacheKey())
        for key in pet.LOOKS:
            self.pet.switch_look(key)
            self.assertTrue(self.pet.art.hasAlphaChannel())
            self.assertEqual(self.pet.art.toImage().pixelColor(0, 0).alpha(), 0)
            self.assertEqual(self.pet.movie.state() == QMovie.Running, key == "doro")
            self.assertEqual(self.pet.geometry().bottom(), bottom)
            self.assertTrue(self.panel.isVisible())
            self.assertEqual(self.panel.bubbles.count(), before)
            self.assertEqual(self.panel.entry.text(), "一条没发出去的草稿")
            self.assertFalse(self.panel.windowIcon().isNull())
        self.assertFalse(self.model.called)
        self.assertFalse(self.history.exists())

    def test_animation_controls_and_transparency(self):
        movie = self.pet.movie
        self.assertTrue(movie.isValid())
        self.assertEqual(movie.loopCount(), -1)
        self.assertGreater(movie.frameCount(), 1)
        self.wait(lambda: movie.currentFrameNumber() > 0)
        self.assertTrue(movie.currentPixmap().hasAlphaChannel())
        self.assertEqual(movie.state(), QMovie.Running)
        menu = self.pet.make_menu()
        next(a for a in menu.actions() if a.text() == "暂停动画").trigger()
        self.assertEqual(movie.state(), QMovie.Paused)
        paused = movie.currentFrameNumber()
        QTest.qWait(95)
        self.assertEqual(movie.currentFrameNumber(), paused)
        menu = self.pet.make_menu()
        next(a for a in menu.actions() if a.text() == "恢复动画").trigger()
        self.wait(lambda: movie.currentFrameNumber() != paused)
        self.pet.hide()
        self.assertEqual(movie.state(), QMovie.Paused)
        self.pet.show()
        self.assertEqual(movie.state(), QMovie.Running)
        self.pet.switch_look("doro_still")
        self.assertNotEqual(movie.state(), QMovie.Running)
        self.pet.switch_look("doro")
        self.assertEqual(movie.state(), QMovie.Running)

    def test_switching_from_static_to_motion_starts_playback_and_keeps_size(self):
        self.pet.set_size(113)
        self.pet.toggle_motion()
        for name in ("歪头（静态）", "四脚（静态）", "摇摆（动态）"):
            menu = self.pet.make_menu()
            choices = next(a.menu() for a in menu.actions() if a.text() == "切换形象")
            next(a for a in choices.actions() if name in a.text()).trigger()
            if "静态" in name:
                self.assertNotEqual(self.pet.movie.state(), QMovie.Running)
                self.assertFalse(any("动画" in a.text() for a in self.pet.make_menu().actions()))
        self.assertEqual(self.pet.movie.state(), QMovie.Running)
        self.wait(lambda: self.pet.movie.currentFrameNumber() > 0)
        prefs = pet.read_settings(self.pet.settings)
        self.assertEqual((prefs["look"], prefs["size"], prefs["motion"]), ("doro", 113, True))
        self.model.assert_not_called()

    def test_look_menu_opens_away_from_pet_and_can_select_animation(self):
        self.pet.switch_look("doro_four")
        self.pet.move_with_panel(self.pet.screen().availableGeometry().bottomRight())
        menu = self.pet.make_menu()
        item = next(a for a in menu.actions() if a.text() == "切换形象")
        choices = item.menu()
        shown = []

        def open_looks():
            menu.setActiveAction(item)
            QTest.keyClick(menu, Qt.Key_Right)

        def select_dynamic():
            shown.append((menu.frameGeometry(), choices.frameGeometry(), choices.isVisible()))
            dynamic = next(a for a in choices.actions() if "动态" in a.text())
            QTest.mouseClick(choices, Qt.LeftButton, pos=choices.actionGeometry(dynamic).center())
            menu.close()

        before = self.pet.frameGeometry()
        center = self.pet.rect().center()
        event = QContextMenuEvent(QContextMenuEvent.Mouse, center, self.pet.mapToGlobal(center))
        with patch.object(self.pet, "make_menu", return_value=menu):
            QTimer.singleShot(10, open_looks)
            QTimer.singleShot(65, select_dynamic)
            self.app.sendEvent(self.pet, event)
        parent, sub, visible = shown[0]
        self.assertTrue(visible)
        self.assertFalse(parent.intersects(sub))
        self.assertFalse(before.intersects(sub))
        self.assertTrue(self.pet.screen().availableGeometry().contains(sub))
        self.assertEqual(self.pet.look, "doro")
        self.assertEqual(self.pet.movie.state(), QMovie.Running)

    def test_saved_look_and_legacy_preferences(self):
        prefs = self.root / "prefs.json"
        pet.save_json(prefs, dict(motion=False, size="小巧", look="xiyue"))
        other = pet.Pet(ChatWorker(), prefs)
        self.assertEqual(other.look, "doro")
        self.assertFalse(other.motion)
        self.assertEqual(other.size_name, "小巧")
        other.switch_look("doro_four")
        other.shutdown()
        other.deleteLater()
        restarted = pet.Pet(ChatWorker(), prefs)
        self.assertEqual(restarted.look, "doro_four")
        self.assertFalse(restarted.motion)
        self.assertEqual(restarted.size_name, "小巧")
        restarted.shutdown()
        restarted.deleteLater()

    def test_missing_image_falls_back(self):
        with patch.dict(pet.LOOKS, {"doro": ("Doro", self.root / "absent.png", (0, 0, 1), 1)}):
            other = pet.Pet(ChatWorker(), self.root / "empty.json")
            self.assertEqual(other.look, "doro_still")
            other.switch_look("doro")
            self.assertEqual(other.look, "doro_still")
            self.assertFalse(other.art.isNull())
            other.shutdown()
            other.deleteLater()

    def test_click_drag_and_preferences(self):
        point = self.pet.rect().center()
        QTest.mouseClick(self.pet, Qt.LeftButton, pos=point)
        self.assertTrue(self.panel.isVisible())
        QTest.keyClick(self.panel.entry, Qt.Key_Escape)
        self.assertFalse(self.panel.isVisible())
        old = self.pet.pos()
        QTest.mousePress(self.pet, Qt.LeftButton, pos=point)
        QTest.mouseMove(self.pet, point-QPoint(36, 30))
        QTest.mouseRelease(self.pet, Qt.LeftButton, pos=point)
        self.assertNotEqual(old, self.pet.pos())
        self.assertFalse(self.panel.isVisible())
        self.pet.toggle_motion()
        self.pet.set_size("小巧")
        prefs = pet.read_settings(self.pet.settings)
        self.assertEqual(prefs, dict(size="小巧", motion=False, look="doro", x=self.pet.x(), y=self.pet.y()))

    def test_time_queries_in_chat_panel(self):
        self.start()
        actions = {act.text() for act in self.panel.menu.actions()}
        self.assertTrue({"查看时间", "查看相处时间", "同步时间"} <= actions)
        self.assertIn("北京时间", self.send("Doro，现在几点了？"))
        self.assertIn("星期", self.send("查看时间"))
        self.assertIn("初遇", self.send("查看相处时间"))
        self.assertIn("生日", self.send("你生日是哪天？"))
        self.assertIn("后台", self.send("同步时间"))
        self.model.assert_not_called()
        self.assertFalse(self.history.exists())

    def test_settings_has_four_modules_and_can_undo_a_live_preview(self):
        original = self.pet.geometry()
        dialog = SettingsDialog(self.pet)
        dialog.show()
        self.app.processEvents()
        rows = dialog.findChildren(QPushButton, "row")
        self.assertEqual([r.accessibleName() for r in rows], ["聊天背景", "形象大小", "聊天记录", "长期记忆"])
        self.assertTrue(all(r.height() >= 70 for r in rows))
        menu = self.pet.make_menu()
        actions = [a.text() for a in menu.actions()]
        self.assertIn("运行诊断", actions)
        self.assertNotIn("调整大小", actions)
        self.assertNotIn("性格设置", actions)
        for size in (150, 50):
            rows[1].click()
            dialog.page.slider.setValue(size)
            self.assertEqual(self.pet.sprite_size.height(), round(212 * size / 100))
            if size == 150:
                dialog.back.click()
            else:
                dialog.reject()
            self.assertEqual(self.pet.geometry(), original)
            self.assertFalse(self.pet.settings.exists())
        self.model.assert_not_called()

    def test_settings_pages_stay_visible_after_opening_near_taskbar(self):
        dialog = SettingsDialog(self.pet)
        dialog.show()
        self.app.processEvents()
        area = dialog.screen().availableGeometry()
        for title, _, _, page in MODULES:
            dialog.move(area.right() - dialog.width() - 5, area.bottom() - dialog.height() - 5)
            dialog.open_page(title, page)
            self.app.processEvents()
            self.assertTrue(area.contains(dialog.frameGeometry()))
            self.assertTrue(dialog.apply.isVisible())
            dialog.back.click()
        dialog.reject()

    def test_size_failed_save_can_be_cancelled(self):
        before = self.pet.geometry()
        dialog = SettingsDialog(self.pet)
        title, _, _, page = MODULES[1]
        dialog.open_page(title, page)
        dialog.page.slider.setValue(140)
        with patch.object(self.pet, "save_settings", return_value=False), \
                patch.object(QMessageBox, "warning") as warning:
            dialog.save()
            warning.assert_called_once()
        self.assertFalse(dialog.result())
        dialog.reject()
        self.assertEqual(before, self.pet.geometry())

    def test_personality_only_appears_on_request(self):
        self.start()
        count = self.panel.bubbles.count()
        self.panel.entry.setText("没发的草稿")
        seen = []

        def read():
            box = self.app.activeModalWidget()
            if isinstance(box, QMessageBox):
                seen.append(box.text())
                box.accept()

        action = next(a for a in self.panel.menu.actions() if a.text() == "查看人格档案")
        QTimer.singleShot(20, read)
        action.trigger()
        self.assertEqual(self.panel.entry.text(), "没发的草稿")
        QTimer.singleShot(20, read)
        self.panel.entry.setText("查看人格档案")
        QTest.keyClick(self.panel.entry, Qt.Key_Return)
        self.assertEqual(seen, [personality.profile_text()] * 2)
        self.assertEqual(self.panel.bubbles.count(), count)
        self.assertFalse(self.panel.busy)
        self.assertFalse(self.history.exists())
        self.model.assert_not_called()

    def test_active_greeting_requires_opt_in_and_respects_drafts(self):
        self.start()
        self.assertFalse(self.pet.proactive)
        self.assertFalse(self.pet.greeting_timer.isActive())
        with patch("ui.desktop.quiet", return_value=False), patch.object(self.worker, "request_greeting") as start:
            self.pet.check_greeting()
            def cancel():
                QTest.keyClick(self.app.activeModalWidget(), Qt.Key_Return)
            QTimer.singleShot(40, cancel)
            self.pet.set_proactive(True)
            self.assertFalse(self.pet.proactive)

            def agree():
                box = self.app.activeModalWidget()
                next(b for b in box.buttons() if b.text() == "开启").click()
            QTimer.singleShot(40, agree)
            self.pet.set_proactive(True)
            self.assertTrue(self.pet.greeting_timer.isActive())
            self.assertTrue(pet.read_settings(self.pet.settings)["proactive"])
            self.panel.entry.setText("我在打字")
            self.pet.check_greeting()
            self.panel.entry.clear()
            self.pet.hide()
            self.pet.check_greeting()
            start.assert_not_called()
            self.pet.show()
            self.pet.check_greeting()
            start.assert_called_once()
            self.pet.set_proactive(False)
            self.assertFalse(self.pet.greeting_timer.isActive())
            self.assertFalse(pet.read_settings(self.pet.settings).get("proactive"))
        self.model.assert_not_called()

    def test_greeting_is_quiet_and_used_once(self):
        self.start()
        self.send("我的问题")
        self.panel.hide()
        self.pet.proactive = True
        draft = ({"pos": 0}, 1, "想听个笑话吗？")
        with patch("ui.desktop.quiet", return_value=False), patch("core.initiative.check", return_value=draft), \
             patch("ui.desktop.acknowledge", return_value=(0, draft[-1])):
            self.pet.check_greeting()
            self.wait(lambda: self.pet.unread)
        self.assertFalse(self.panel.isVisible())
        self.assertEqual(len(main.load_history()), 2)
        self.pet.show_panel()
        self.send("好呀")
        history = self.model.call_args.args[1]
        self.assertEqual(history[-2], {"role": "assistant", "content": draft[-1]})
        self.send("下一句")
        self.assertNotIn(draft[-1], str(self.model.call_args.args[1]))
        self.assertNotIn(draft[-1], str(main.load_history()))

    def test_inflight_greeting_cancelled_if_typing(self):
        self.start()
        self.pet.proactive = True
        self.worker.check_job = Event()
        self.panel.entry.setText("打字")
        self.panel.entry.clear()
        self.assertTrue(self.worker.check_job.is_set())
        with patch("ui.desktop.acknowledge") as deliver:
            self.pet.receive_greeting(({}, 1, "不应出现"))
            deliver.assert_not_called()
        self.assertIsNone(self.worker.check_job)
        self.assertIsNone(self.worker.greeting)

    def test_screen_edges(self):
        area = self.pet.screen().availableGeometry()
        self.pet.show_panel()
        for pos in [area.topLeft(), area.bottomRight(), area.bottomLeft(), area.topRight()]:
            self.pet.move_with_panel(pos)
            self.assertTrue(area.contains(self.pet.geometry()))
            self.assertTrue(area.contains(self.panel.geometry()))
        self.assertEqual(pet.clamp(QPoint(9, -800), QSize(200, 300),
                                   QRect(-1000, -500, 1000, 600)), QPoint(-200, -500))

    def test_context_menu_uses_free_side_on_secondary_screen(self):
        # 副屏在主屏左上方，工作区已经扣除了任务栏。
        area = QRect(-1280, -760, 1280, 720)
        size = QSize(156, 260)
        for x in (area.left(), area.right() - 176):
            body = QRect(x, area.top() + 214, 177, 272)
            menu = QRect(pet.menu_position(body, size, area, body.center()), size)
            self.assertTrue(area.contains(menu))
            if x == area.left():
                self.assertGreater(menu.left(), body.right())
            else:
                self.assertLess(menu.right(), body.left())

    def test_context_menu_beside_chat_when_space_above_is_too_small(self):
        area = QRect(0, 0, 800, 560)
        body = QRect(544, 182, 256, 378)
        panel = QRect(177, 98, 364, 458)
        size = QSize(154, 260)
        menu = QRect(pet.menu_position(body, size, area, body.center(), panel), size)
        self.assertTrue(area.contains(menu))
        self.assertLess(menu.right(), panel.left())
        # 整个屏幕确实放不下三者时，优先保证菜单可用、桌宠可见。
        area = QRect(138, 0, 662, 560)
        menu = QRect(pet.menu_position(body, size, area, body.center(), panel), size)
        self.assertTrue(area.contains(menu))
        self.assertFalse(body.intersects(menu))

    def test_actual_right_click_menu_avoids_pet_panel_and_taskbar(self):
        area = self.pet.screen().availableGeometry()
        self.pet.show_panel()
        for scale in (50, 100, 150):
            self.pet.set_size(scale, save=False)
            for pos in (area.topLeft(), area.topRight(), area.bottomLeft(), area.bottomRight()):
                self.pet.move_with_panel(pos)
                self.app.processEvents()
                menu = self.pet.make_menu()
                shown = []

                def inspect_and_close():
                    shown.append(menu.frameGeometry())
                    menu.close()

                local = self.pet.rect().center()
                event = QContextMenuEvent(QContextMenuEvent.Mouse, local, self.pet.mapToGlobal(local))
                with patch.object(self.pet, "make_menu", return_value=menu):
                    QTimer.singleShot(10, inspect_and_close)
                    self.app.sendEvent(self.pet, event)
                self.assertEqual(len(shown), 1)
                self.assertTrue(area.contains(shown[0]))
                self.assertFalse(shown[0].intersects(self.pet.frameGeometry()))
                self.assertFalse(shown[0].intersects(self.panel.frameGeometry()))
        self.model.assert_not_called()

    def enter(self, text):
        self.panel.entry.setText(text)
        QTest.keyClick(self.panel.entry, Qt.Key_Return)

    def first_bubble(self, text):
        self.assertTrue(self.panel.send(text))
        self.wait(lambda: bool(self.panel.pending_parts))
        return self.bubble_texts()[-1]

    def test_enter_draft_and_collapse(self):
        self.start()
        self.panel.entry.setText("你好")
        QTest.keyClick(self.panel.entry, Qt.Key_Return)
        self.assertTrue(self.panel.busy)
        self.assertFalse(self.panel.send("重复发送"))
        self.panel.entry.setText("还没发的草稿")
        self.panel.hide()
        self.assertFalse(self.panel.dialogue.wait.isActive())
        self.assertFalse(self.model.called)
        self.pet.show_panel()
        self.enter("")  # 明确结束这一组，再写下一条草稿
        self.panel.entry.setText("还没发的草稿")
        self.panel.hide()
        self.wait(lambda: self.pet.unread and not self.panel.busy)
        self.pet.show_panel()
        self.assertFalse(self.pet.unread)
        self.assertEqual(self.panel.entry.text(), "还没发的草稿")
        self.assertEqual(self.model.call_count, 1)
        self.assertEqual([r["content"] for r in main.load_history()], ["你好", "收到啦"])
        self.assertIn("你好", self.send("查看聊天记录"))
        self.assertEqual(self.send("新建对话 读书"), "")
        self.assertEqual(self.panel.bubbles.count(), 0)
        self.assertEqual(main.load_history(), [])
        self.assertEqual(self.send("切换对话 1"), "")
        self.assertIn("你好", self.send("我刚才说了什么"))
        self.assertEqual(self.model.call_count, 1)

    def bubble_texts(self):
        bubbles = self.panel.bubbles
        return [bubbles.itemAt(i).widget().toPlainText() for i in range(bubbles.count())]

    def test_new_chat_menu_is_silent_and_does_not_send_the_draft(self):
        self.start()
        self.panel.entry.setText("未发送的草稿")
        before = self.bubble_texts()
        self.worker.greeting = (0, "上一段对话的问候")
        new_chat = next(a for a in self.panel.menu.actions() if a.text() == "新建对话")
        new_chat.trigger()
        self.assertEqual(self.bubble_texts(), before)  # 不闪现命令气泡
        self.panel.hide()
        self.wait(lambda: not self.panel.busy)
        self.assertEqual(self.bubble_texts(), [])
        self.assertEqual(self.panel.entry.text(), "未发送的草稿")
        self.assertIsNone(self.worker.greeting)
        self.assertFalse(self.pet.unread)
        self.assertFalse(self.pet.hint)
        self.pet.show_panel()
        self.assertIn("[2] 对话 2", self.send("对话列表"))
        self.model.assert_not_called()

    def test_session_errors_keep_bubbles_and_ordinary_replies_are_not_filtered(self):
        self.start()
        reply = "当前对话 [5] 对话 5。"
        self.model.return_value = (reply, None, [], None)
        self.assertEqual(self.send("帮我复述"), reply)
        self.assertIn("没有这个对话", self.send("切换会话 999"))
        with patch("memory.conversations.save_json", side_effect=OSError):
            self.assertIn("未保存", self.send("新建会话"))
            with patch.object(self.panel, "confirm_delete", return_value=True):
                self.assertIn("未保存", self.send("清空全部聊天记录"))
        self.assertIn(reply, self.bubble_texts())
        self.assertEqual(len(main.load_history()), 2)
        self.model.assert_called_once()

    def test_batch_waits_for_ime_draft_and_sends_once(self):
        from PySide6.QtGui import QInputMethodEvent
        self.start()
        with patch("core.turns.delay_ms", return_value=90):
            self.enter("我跟你说")
            self.assertTrue(self.panel.finish.isVisible())
            self.assertEqual(self.panel.finish.text(), "说完了")
            self.app.sendEvent(self.panel.entry, QInputMethodEvent("ni", []))
            QTest.qWait(140)
            self.assertFalse(self.model.called)
            self.app.sendEvent(self.panel.entry, QInputMethodEvent("", []))
            self.panel.entry.setText("今天写了代码")
            QTest.qWait(140)
            self.assertFalse(self.model.called)
            QTest.mouseClick(self.panel.go, Qt.LeftButton)
            self.enter("是 Python")
            self.assertEqual(self.bubble_texts()[-3:], ["我跟你说", "今天写了代码", "是 Python"])
            self.wait(lambda: not self.panel.busy)
        self.model.assert_called_once()
        full = "我跟你说\n今天写了代码\n是 Python"
        self.assertEqual(self.model.call_args.args[1][-1]["content"], full)
        self.assertEqual(main.load_history()[0]["content"], full)
        self.assertIn("共 1 轮", self.send("话题详情 编程"))
        self.model.assert_called_once()

    def test_read_only_shortcut_does_not_apply_queued_chat_to_another_conversation(self):
        self.start()
        self.enter("我跟你说")
        self.enter("查看记忆")
        self.wait(lambda: not self.panel.dialogue.current)
        self.assertFalse(self.model.called)
        self.enter("新建对话 读书")
        self.assertEqual(self.panel.entry.text(), "新建对话 读书")
        self.assertFalse(self.panel.dialogue.wait.isActive())
        self.panel.entry.clear()
        QTest.mouseClick(self.panel.finish, Qt.LeftButton)
        self.wait(lambda: not self.panel.busy)
        self.assertEqual(main.load_history()[0]["content"], "我跟你说")
        self.model.assert_called_once()

    def test_pause_and_resume_only_unseen_bubbles(self):
        self.start()
        self.model.return_value = ("先说第一句。\n再说第二句。\n最后一句。", None, [], None)
        self.first_bubble("聊聊音乐")
        self.assertEqual(self.panel.finish.text(), "等等")
        QTest.mouseClick(self.panel.finish, Qt.LeftButton)
        self.wait(lambda: not self.panel.busy)
        self.assertEqual(main.load_history()[-1]["content"], "先说第一句。")
        self.assertNotIn("最后一句。", self.send("查看聊天记录"))
        self.assertIn("还没有", self.send("查看话题"))
        self.enter("接着说")
        self.wait(lambda: not self.panel.busy)
        self.assertEqual(main.load_history()[-1]["content"], self.model.return_value[0])
        self.assertEqual(len(main.load_history()), 2)
        for line in self.model.return_value[0].splitlines():
            self.assertEqual(self.bubble_texts().count(line), 1)
        self.assertIn("共 1 轮", self.send("话题详情 音乐"))
        self.model.assert_called_once()

    def test_interrupted_reply_never_writes_undelivered_memory(self):
        self.start()
        self.model.return_value = ("噢。\n我也爱蓝色。", None, [{"kind": "基础", "text": "我喜欢蓝色"}], None)
        self.first_bubble("我喜欢蓝色")
        self.enter("别说了")
        self.wait(lambda: not self.panel.busy)
        self.send("接着说")
        self.assertEqual(main.load_history()[-1]["content"], "噢。")
        self.assertNotIn("蓝色", self.send("查看记忆"))
        self.assertNotIn("我也爱蓝色。", self.bubble_texts())
        self.model.assert_called_once()

    def slow_first_reply(self):
        release = Event()
        self.addCleanup(release.set)
        def answer(*args, **kwargs):
            if self.model.call_count == 1:
                release.wait(3)
                return "原来的回答。", None, [], None
            return "新答案。", None, [{"kind": "基础", "text": "我喜欢绘画"}], None
        self.model.side_effect = answer
        self.panel.send("我喜欢绘画")
        self.wait(lambda: self.model.called)
        return release

    def test_correction_while_thinking_discards_stale_reply_but_counts_its_usage(self):
        self.start()
        with patch.object(main, "record_usage") as charge:
            release = self.slow_first_reply()
            self.enter("说错了，是音乐")
            self.enter("")
            release.set()
            self.wait(lambda: not self.panel.busy)
            self.assertEqual(charge.call_count, 2)
        self.assertEqual(self.model.call_count, 2)
        self.assertEqual([r["content"] for r in main.load_history()],
                         ["我喜欢绘画\n说错了，是音乐", "新答案。"])
        self.assertNotIn("原来的回答。", self.bubble_texts())
        self.assertNotIn("绘画", self.send("查看记忆"))
        self.assertNotIn("绘画", self.send("查看话题"))

    def test_correction_to_next_batch_leaves_original_in_flight(self):
        self.start()
        release = self.slow_first_reply()
        self.enter("明天去跑步")
        self.enter("说错了，是后天")
        self.enter("")
        self.assertEqual(self.model.call_count, 1)
        release.set()
        self.wait(lambda: not self.panel.busy)
        self.assertEqual([r["content"] for r in main.load_history()],
                         ["我喜欢绘画", "原来的回答。", "明天去跑步\n说错了，是后天", "新答案。"])
        self.assertEqual(self.model.call_count, 2)

    def test_pause_before_first_reply_then_supplement_keeps_original_input(self):
        self.start()
        release = self.slow_first_reply()
        self.enter("等等")
        release.set()
        self.wait(lambda: not self.panel.busy)
        self.assertFalse(main.load_history())
        self.enter("尤其是水彩")
        self.enter("")
        self.wait(lambda: not self.panel.busy)
        self.assertEqual(main.load_history()[0]["content"], "我喜欢绘画\n尤其是水彩")
        self.assertNotIn("原来的回答。", self.bubble_texts())

    def test_pause_before_first_reply_can_resume_without_retry(self):
        self.start()
        release = self.slow_first_reply()
        self.enter("等等")
        release.set()
        self.wait(lambda: not self.panel.busy)
        self.assertFalse(main.load_history())
        QTest.mouseClick(self.panel.finish, Qt.LeftButton)
        self.wait(lambda: not self.panel.busy)
        self.assertEqual(main.load_history()[-1]["content"], "原来的回答。")
        self.model.assert_called_once()

    def test_lifecycle_query_and_cancelling_drafts_do_not_close_the_previous_turn(self):
        self.start()
        self.send("明天有一场很重要的考试")
        before = self.history.read_bytes()
        self.enter("刚才打错了")
        self.enter("算了")
        self.wait(lambda: not self.panel.busy)
        self.assertIn("活跃", self.send("查看话题状态"))
        self.assertEqual(before, self.history.read_bytes())
        self.enter("算了")
        self.wait(lambda: not self.panel.busy)
        self.assertIn("结束", self.send("查看话题状态"))
        self.assertEqual(len(main.load_history()), 2)
        self.model.assert_called_once()

    def test_greeting_after_guess_drops_stale_bubbles_and_uses_one_call(self):
        self.start()
        self.send("猜猜我去哪了！")
        self.model.return_value = ("嗨！\n那猜你去哪儿的事还继续不？到底是哪儿呀？", None, [], None)
        self.enter("你好呀")
        self.enter("")
        self.wait(lambda: not self.panel.busy)
        self.assertEqual(self.bubble_texts()[-1], "嗨！")
        self.assertEqual(main.load_history()[-1]["content"], "嗨！")
        self.assertNotIn("猜猜我去哪", str(self.model.call_args.args[1]))
        self.assertEqual(self.model.call_count, 2)

    def test_drop_buffered_text_and_mixed_paste_do_not_send(self):
        self.start()
        self.enter("不想发这个")
        self.enter("算了")
        self.wait(lambda: not self.panel.busy)
        self.enter("不该发出去\n查看记忆")
        self.wait(lambda: not self.panel.busy)
        self.assertIn("单独发送", self.bubble_texts()[-1])
        self.model.assert_not_called()
        self.assertEqual(main.load_history(), [])

    def test_short_bubbles_arrive_in_order_and_share_one_turn(self):
        self.start()
        reply = "我猜是火锅！\n猜错了再给我一次机会。"
        self.model.return_value = (reply, None, [], None)
        before = self.panel.bubbles.count()
        self.assertEqual(self.first_bubble("猜猜我吃了啥"), "我猜是火锅！")
        self.assertEqual(self.panel.bubbles.count(), before + 2)
        self.panel.entry.setText("没猜对")
        self.wait(lambda: self.panel.bubbles.count() == before + 3 and not self.panel.busy)
        self.assertEqual(self.bubble_texts()[-2:], reply.splitlines())
        self.assertEqual(self.panel.entry.text(), "没猜对")
        self.model.assert_called_once()
        self.assertEqual([r["content"] for r in main.load_history()], ["猜猜我吃了啥", reply])

    def test_three_paragraphs_stay_separate_at_46_char_boundary(self):
        self.start()
        # 三段分别为 13、46、9 个字符。旧逻辑在第二段超过 45 时把整轮合并。
        lines = ["好，小明，这次换个思路猜。",
                 "我猜你今天出门去了一个有点“计划感”的地方——图书馆、书店，或者去看展了？反正不像随便遛弯。",
                 "这么猜有没有沾边？"]
        self.assertEqual([len(line) for line in lines], [13, 46, 9])
        reply = "\n\n".join(lines)
        self.model.return_value = (reply, None, [], None)
        self.assertEqual(self.first_bubble("猜猜我去哪了！"), lines[0])
        self.wait(lambda: self.bubble_texts()[-3:] == lines and not self.panel.busy)
        self.model.assert_called_once()
        self.assertEqual(main.load_history()[-1]["content"], reply)

    def test_fast_follow_up_shows_immediately_and_waits_for_previous_turn(self):
        self.start()
        self.model.side_effect = [("我猜是火锅！\n再给个提示嘛。", None, [], None),
                                  ("那就是冰淇淋！", None, [], None)]
        self.assertEqual(self.first_bubble("猜猜看"), "我猜是火锅！")
        self.enter("是凉的")
        self.assertEqual(self.bubble_texts()[-1], "是凉的")
        self.enter("")
        self.wait(lambda: not self.panel.busy)
        self.assertEqual(self.bubble_texts()[-4:], ["我猜是火锅！", "是凉的", "再给个提示嘛。", "那就是冰淇淋！"])
        self.assertEqual(self.model.call_count, 2)

    def test_code_and_local_details_stay_in_single_bubbles(self):
        self.start()
        code = "```python\nprint('你好！')\nprint('晚安。')\n```"
        self.model.return_value = (code, None, [], None)
        before = self.panel.bubbles.count()
        self.assertEqual(self.send("给我一个代码示例"), code)
        details = self.send("情绪详情")
        self.assertIn("开心", details)
        self.assertIn("期待", details)
        self.assertEqual(self.panel.bubbles.count(), before + 4)
        self.model.assert_called_once()

    def test_late_bubble_never_reaches_new_conversation(self):
        self.start()
        self.model.return_value = ("第一句。\n旧对话的第二句。", None, [], None)
        self.assertEqual(self.first_bubble("你好"), "第一句。")
        self.enter("等等")
        self.wait(lambda: not self.panel.busy)
        self.assertEqual(self.send("新建对话 读书"), "")
        QTest.qWait(1100)
        self.assertEqual(self.bubble_texts(), [])
        self.assertNotIn("旧对话", self.send("接着说"))
        self.assertEqual(main.load_history(), [])
        self.model.assert_called_once()

    def test_collapsed_chat_notifies_only_once_for_multiple_bubbles(self):
        self.start()
        self.model.return_value = ("别急呀。\n我在听呢。", None, [], None)
        with patch.object(self.pet, "notify", wraps=self.pet.notify) as notify:
            self.assertTrue(self.panel.send("我想说件事"))
            self.panel.hide()
            self.wait(lambda: self.pet.unread and self.bubble_texts()[-1] == "我在听呢。")
            notify.assert_called_once_with("我回复啦")
        self.assertFalse(self.panel.isVisible())
        self.assertEqual(self.bubble_texts()[-2:], ["别急呀。", "我在听呢。"])

    def test_mood_is_only_shown_on_request(self):
        from memory.prompt import Reaction
        self.start()
        self.model.return_value = ("我猜猜！", None, [], Reaction({"好奇": 20}, False))
        self.assertEqual(self.send("出个谜语"), "我猜猜！")
        mood = self.send("查看心情")
        self.assertIn("好奇", mood)
        self.assertNotRegex(mood, r"\d")
        self.assertIn("担心", self.send("情绪详情"))
        self.model.assert_called_once()
        self.assertEqual(len(main.load_history()), 2)

    def test_auto_memory_only_shows_the_reply(self):
        self.start()
        self.model.return_value = ("你喜欢哪种蓝？", None, [{"kind": "基础", "text": "我喜欢蓝色"}], None)
        self.assertEqual(self.send("我喜欢蓝色"), "你喜欢哪种蓝？")
        listed = self.send("查看记忆")
        self.assertIn("我喜欢蓝色", listed)
        self.assertNotIn("[1]", listed)
        self.model.assert_called_once()

    def test_manual_memory_does_not_create_empty_bubble_or_unread_notice(self):
        self.start()
        before = self.panel.bubbles.count()
        self.assertTrue(self.panel.send("记住 我喜欢看海"))
        self.panel.hide()
        self.wait(lambda: not self.panel.busy)
        self.assertFalse(self.pet.unread)
        self.assertNotEqual(self.pet.hint, "我回复啦")
        self.assertEqual(self.panel.bubbles.count(), before + 1)
        self.pet.show_panel()
        self.assertTrue(self.panel.entry.isEnabled())
        listed = self.send("查看记忆")
        self.assertIn("我喜欢看海", listed)
        self.assertNotIn("[1]", listed)
        self.model.assert_not_called()

    def test_deletion_confirmation(self):
        self.start()
        self.send("一句测试")
        with patch.object(self.panel, "confirm_delete", return_value=False) as ask:
            self.assertIn("已取消", self.send("清空当前对话"))
            self.assertIn("2 条消息", ask.call_args.args[0])
        self.assertEqual(len(main.load_history()), 2)
        with patch.object(self.panel, "confirm_delete", return_value=True):
            self.assertEqual(self.send("清空当前对话"), "已删除。")
        self.assertEqual(main.load_history(), [])
        self.assertEqual(self.panel.bubbles.count(), 1)
        self.send("记住 我喜欢天文")
        with patch.object(self.panel, "confirm_delete", return_value=False) as memory_confirm:
            self.assertIn("取消", self.send("忘记 天文"))
            self.assertIn("我喜欢天文", memory_confirm.call_args.args[0])
            self.assertNotIn("第 1 条", memory_confirm.call_args.args[0])
        self.assertIn("天文", self.send("查看记忆"))
        with patch.object(self.panel, "confirm_delete", return_value=True):
            self.assertIn("已忘记", self.send("忘记 天文"))
        self.assertNotIn("我喜欢天文", self.send("查看记忆"))
        self.assertEqual(self.model.call_count, 1)

    def test_modal_defaults_to_cancel(self):
        self.pet.show_panel()
        def press_return():
            box = self.panel.findChild(QMessageBox)
            QTest.keyClick(box, Qt.Key_Return)
        QTimer.singleShot(50, press_return)
        self.assertFalse(self.panel.confirm_delete("模拟一条待删除记录"))

    def test_local_commands_and_no_key(self):
        with patch.object(main, "create_client", return_value=None):
            self.start()
            self.assertIn("本地模式", self.panel.state.text())
            self.assertIn("配置密钥", self.send("你好"))
            self.assertIn("记忆", self.send("记忆帮助"))
            self.assertIn("对话", self.send("对话列表"))
            self.assertFalse(self.history.exists())
            self.assertFalse(self.model.called)

    def test_bad_history_blocks_writes_but_local_tools_still_work(self):
        self.history.write_text("bad-data", encoding="utf8")
        self.start()
        self.assertIn("本地模式", self.panel.state.text())
        self.assertIn("北京时间", self.send("查看时间"))
        self.assertIn("运行诊断", self.send("运行诊断"))
        for message in ("清空全部聊天记录", "你好", "重新连接"):
            self.assertIn("history.json", self.send(message))
        self.assertEqual(self.history.read_text(encoding="utf8"), "bad-data")
        self.assertFalse(self.panel.busy)
        self.model.assert_not_called()

    def test_long_and_literal_text(self):
        self.pet.show_panel()
        text = "<img src='file:///missing'>\n" + "好" * 320 + "a" * 100
        self.panel.add(text)
        self.app.processEvents()
        bubble = self.panel.bubbles.itemAt(0).widget()
        self.assertEqual(bubble.toPlainText(), text)
        self.assertEqual(bubble.verticalScrollBar().maximum(), 0)
        bar = self.panel.scroll.verticalScrollBar()
        self.wait(lambda: bar.maximum() > 0)
        self.panel.add("末尾")
        self.wait(lambda: bar.maximum() == bar.value())

    def test_size_save_preserves_draft_and_round_trips(self):
        self.start()
        values = config.update_option(self.root, "model", "timeout", 49)
        self.panel.entry.setText("草稿")

        def change():
            dialog = self.app.activeModalWidget()
            if isinstance(dialog, SettingsDialog):
                dialog.findChildren(QPushButton, "row")[1].click()
                dialog.page.slider.setValue(123)
                dialog.apply.click()
            elif dialog:
                dialog.reject()

        menu = self.pet.make_menu()
        QTimer.singleShot(50, change)
        next(a for a in menu.actions() if a.text() == "设置").trigger()
        self.assertEqual(self.panel.entry.text(), "草稿")
        self.assertEqual(values, config.load_config(self.root))
        self.assertEqual(self.pet.size_name, 123)
        self.assertEqual(pet.read_settings(self.pet.settings)["size"], 123)
        restored = pet.Pet(ChatWorker(), self.pet.settings)
        self.assertEqual(restored.sprite_size, self.pet.sprite_size)
        restored.shutdown()
        restored.panel.deleteLater()
        restored.deleteLater()
        self.model.assert_not_called()

    def test_history_page_confirm_cancel_and_hot_switch(self):
        self.start()
        self.send("第一条")
        self.panel.entry.setText("保留草稿")
        original = self.history.read_bytes()
        folder = self.root / "新目录"
        folder.mkdir()
        dialog = SettingsDialog(self.pet)
        title, _, _, page = MODULES[2]
        dialog.open_page(title, page)
        dialog.page.select(folder)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
            dialog.save()
        self.assertFalse((folder / "history.json").exists())
        self.assertEqual(history_store.history_path(self.root), self.history)
        self.panel.busy = True
        with self.assertRaises(ValueError):
            dialog.page.save()
        self.panel.busy = False
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            dialog.save()
        self.assertEqual(self.panel.entry.text(), "保留草稿")
        self.assertEqual(history_store.history_path(self.root), folder / "history.json")
        self.assertEqual((folder / "history.json").read_bytes(), original)
        self.send("第二条")
        self.assertEqual(self.history.read_bytes(), original)
        self.assertIn("第二条", (folder / "history.json").read_text(encoding="utf8"))

    def test_diagnostic_page_preview_copy_clear_and_preferences(self):
        with diagnostics.session(self.root):
            diagnostics.record("client", AttributeError("fake-token"))
            dialog = DiagnosticsDialog(self.pet)
            self.assertIn("初始化失败", dialog.report.text())
            with patch("ui.personality_ui.QApplication") as app:
                dialog.copy_report()
                copied = app.clipboard.return_value.setText.call_args.args[0]
                self.assertIn("AttributeError", copied)
                self.assertNotIn("fake-token", copied)
            with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
                dialog.clear_logs()
                self.assertIn("AttributeError", dialog.report.text())
            with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
                dialog.clear_logs()
                self.assertIn("暂无记录", dialog.report.text())
            dialog.level.setCurrentText("WARNING")
            dialog.enabled.setChecked(False)
            dialog.save()
            self.assertEqual(config.load_config(self.root)["diagnostics"],
                             {"logging_enabled": False, "level": "WARNING"})
            self.assertEqual(diagnostics.inspect_logs(self.root)[0], [])
            self.model.assert_not_called()

    def test_local_mode_and_network_recovery_without_replay(self):
        self.start()
        with patch("core.model.Thread"), patch("ui.desktop.quiet", return_value=False):
            self.model.side_effect = main.APIConnectionError(request=Mock(headers={}))
            self.assertIn("本地模式", self.send("第一次"))
            self.assertIn("本地模式", self.panel.state.text())
            self.assertIn("北京时间", self.send("查看时间"))
            self.assertIn("没有发送", self.send("第二次"))
            self.panel.entry.setText("未发送")
            link = self.worker.link
            with patch.object(link.probe, "wait", return_value=False), patch("core.model.reachable", return_value=True):
                link._recover(link.probe, False)
            self.wait(lambda: "我在听" in self.panel.state.text())
            self.assertEqual(self.panel.entry.text(), "未发送")
            self.assertEqual(self.model.call_count, 1)
            self.assertFalse(self.history.exists())
            self.panel.entry.clear()
            self.model.side_effect = None
            self.assertIn("收到啦", self.send("第三次"))
            self.assertEqual(self.model.call_count, 2)
            self.assertEqual(main.load_history()[0]["content"], "第三次")

    def test_client_boot_error_in_real_worker_recovers_after_explicit_reload(self):
        with patch.object(main, "create_client", side_effect=AttributeError("sensitive")):
            self.start()
        self.assertIn("本地模式", self.panel.state.text())
        self.assertIn("北京时间", self.send("查看时间"))
        with patch("core.model.create_client", return_value=Mock()):
            self.assertIn("重新加载", self.send("重新连接"))
        self.assertIn("我在听", self.panel.state.text())
        self.model.assert_not_called()
        self.assertIn("收到啦", self.send("新的问题"))


if __name__ == "__main__":
    unittest.main()
