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
        self.model = self.enterContext(patch.object(main, "generate_reply", return_value=("收到啦", None, [])))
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
        return bubbles.itemAt(bubbles.count()-1).widget().toPlainText()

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
        self.assertNotIn("切换形象", [a.text() for a in menu.actions()])
        self.pet.switch_look("doro_four")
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
        self.pet.toggle_motion()
        self.assertEqual(movie.state(), QMovie.Paused)
        paused = movie.currentFrameNumber()
        QTest.qWait(95)
        self.assertEqual(movie.currentFrameNumber(), paused)
        self.pet.toggle_motion()
        self.wait(lambda: movie.currentFrameNumber() != paused)
        self.pet.hide()
        self.assertEqual(movie.state(), QMovie.Paused)
        self.pet.show()
        self.assertEqual(movie.state(), QMovie.Running)
        self.pet.switch_look("doro_still")
        self.assertNotEqual(movie.state(), QMovie.Running)
        self.pet.switch_look("doro")
        self.assertEqual(movie.state(), QMovie.Running)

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

    def test_settings_has_three_modules_and_can_undo_a_live_preview(self):
        original = self.pet.geometry()
        dialog = SettingsDialog(self.pet)
        dialog.show()
        self.app.processEvents()
        rows = dialog.findChildren(QPushButton, "row")
        self.assertEqual([r.accessibleName() for r in rows], ["聊天背景", "形象大小", "聊天记录"])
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

    def test_enter_draft_and_collapse(self):
        self.start()
        self.panel.entry.setText("你好")
        QTest.keyClick(self.panel.entry, Qt.Key_Return)
        self.assertTrue(self.panel.busy)
        self.assertFalse(self.panel.send("重复发送"))
        self.panel.entry.setText("还没发的草稿")
        self.panel.hide()
        self.wait(lambda: self.pet.unread)
        self.pet.show_panel()
        self.assertFalse(self.pet.unread)
        self.assertEqual(self.panel.entry.text(), "还没发的草稿")
        self.assertEqual(self.model.call_count, 1)
        self.assertEqual([r["content"] for r in main.load_history()], ["你好", "收到啦"])
        self.assertIn("你好", self.send("查看聊天记录"))
        self.assertIn("当前对话", self.send("新建对话 读书"))
        self.assertEqual(self.panel.bubbles.count(), 1)
        self.assertEqual(main.load_history(), [])
        self.assertIn("当前对话", self.send("切换对话 1"))
        self.assertIn("你好", self.send("我刚才说了什么"))
        self.assertEqual(self.model.call_count, 1)

    def test_deletion_confirmation(self):
        self.start()
        self.send("一句测试")
        with patch.object(self.panel, "confirm_delete", return_value=False) as ask:
            self.assertIn("已取消", self.send("清空当前对话"))
            self.assertIn("2 条消息", ask.call_args.args[0])
        self.assertEqual(len(main.load_history()), 2)
        with patch.object(self.panel, "confirm_delete", return_value=True):
            self.assertIn("已删除", self.send("清空当前对话"))
        self.assertEqual(main.load_history(), [])
        self.assertEqual(self.panel.bubbles.count(), 1)
        self.send("记住 我喜欢天文")
        with patch.object(self.panel, "confirm_delete", return_value=False):
            self.assertIn("取消", self.send("忘记 1"))
        self.assertIn("天文", self.send("查看记忆"))
        with patch.object(self.panel, "confirm_delete", return_value=True):
            self.assertIn("已忘记", self.send("忘记 1"))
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
