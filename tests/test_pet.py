"""桌宠离线测试。临时数据和模拟模型与平时聊天隔离。"""
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtGui import (QColor, QContextMenuEvent, QFont, QFontDatabase, QFontMetricsF,
                           QInputMethodEvent, QMovie, QPixmap)
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QMenu, QMessageBox, QPushButton, QSystemTrayIcon

from services import billing, config, diagnostics
from core import chat as main
from ui import desktop as pet
from character import personality
from ui.personality_ui import DiagnosticsDialog
from ui.settings.window import SettingsDialog, MODULES
from services import history_store
from tests.look_fixtures import SWING_GIF, make_look_pack
from ui.pet_worker import ChatWorker
from ui.pet_ui import Bubble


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
        self.enterContext(patch.object(pet, "ASSETS", self.root / "assets"))
        self.pack = make_look_pack(self.root)
        self.history = self.root / "history.json"
        self.enterContext(patch.object(main, "HISTORY_FILE", self.history))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / "stats.json"))
        self.enterContext(patch.object(main, "create_client", return_value=Mock()))
        self.enterContext(patch.object(main, "start_auto_update", return_value=Event()))
        self.enterContext(patch("time_system.session.clock.sync", return_value=False))
        self.enterContext(patch.object(main, "get_current_price", return_value=(None, "", None, "")))
        self.enterContext(patch("core.feedback.get_current_price", return_value=(None, "", None, "")))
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
        # Windows 下要先销毁 QMovie，才能清理临时 GIF。
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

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

    def menu_click(self, group, command):
        self.panel.more.click()
        menu = self.panel.menu
        self.assertTrue(menu.isVisible())
        if group:
            menu.items[group].click()
        self.assertTrue(menu.items[command].isVisible())
        menu.items[command].click()
        self.assertFalse(menu.isVisible())

    def details(self, command, name):
        before = self.bubble_texts()
        self.send(command)
        view = self.panel.info_pages[name]
        self.wait(view.isVisible)
        labels = self.page_labels(view)
        self.back_to_chat(view)
        self.assertEqual(before, self.bubble_texts())
        return labels

    def test_desktop_icon_and_sprite(self):
        self.assertEqual(list(self.pet.looks), ["doro", "doro_still", "doro_four"])
        self.assertEqual(self.pet.windowTitle(), "Doro")
        self.assertEqual(self.panel.windowTitle(), "和 Doro 聊天")
        self.assertIn("Doro", self.panel.entry.placeholderText())
        self.assertFalse(self.pet.art.isNull())
        self.assertTrue(self.pet.art.hasAlphaChannel())
        self.assertFalse(self.pet.windowIcon().pixmap(32, 32).isNull())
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
        self.assertEqual(len(choices.actions()), len(self.pet.looks))
        self.assertEqual([a.text() for a in choices.actions() if a.isChecked()], ["Doro · 摇摆（动态）"])
        next(a for a in choices.actions() if "四脚" in a.text()).trigger()
        self.assertEqual(self.pet.look, "doro_four")
        self.assertEqual(self.pet.geometry().bottom(), bottom)
        self.assertNotEqual(avatar, self.panel.face.pixmap().cacheKey())
        for key in self.pet.looks:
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
        self.assertNotEqual(self.pet.movie.state(), QMovie.Running)
        self.pet.switch_look("doro")
        self.assertEqual(self.pet.movie.state(), QMovie.Running)
        self.wait(lambda: self.pet.movie.currentFrameNumber() > 0)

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

    def another_pet(self, prefs):
        other = pet.Pet(ChatWorker(), prefs)
        self.addCleanup(other.deleteLater)
        self.addCleanup(other.panel.deleteLater)
        self.addCleanup(other.shutdown)
        return other

    def test_missing_image_falls_back(self):
        root = self.root / "missing"
        pack = make_look_pack(root)
        (pack / "swing.gif").unlink()
        prefs = root / "settings.json"
        pet.save_json(prefs, dict(look="doro", size=113))
        other = self.another_pet(prefs)
        self.assertEqual(other.look, "doro_still")
        self.assertEqual(other.size_name, 113)
        self.assertNotIn("doro", other.looks)
        other.switch_look("doro")
        self.assertEqual(other.look, "doro_still")
        self.assertFalse(other.art.isNull())
        other.set_size(125)
        self.assertEqual(pet.read_settings(prefs)["look"], "doro")
        other.switch_look("doro_still")
        self.assertEqual(pet.read_settings(prefs)["look"], "doro_still")

    def test_no_packs_keeps_preference_and_opens_chat_without_an_outfit_menu(self):
        prefs = self.root / "empty" / "settings.json"
        pet.save_json(prefs, dict(look="doro_four", size=110))
        other = self.another_pet(prefs)
        other.show_panel()
        self.assertTrue(other.panel.isVisible())
        self.assertIsNone(other.looks[other.look].path)
        self.assertNotIn("切换形象", [a.text() for a in other.make_menu().actions()])
        self.assertFalse(other.art.isNull())
        self.assertFalse(other.panel.face.pixmap().isNull())
        self.assertEqual(other.movie.state(), QMovie.NotRunning)
        other.set_size(85)
        self.assertEqual(pet.read_settings(prefs)["look"], "doro_four")
        make_look_pack(prefs.parent)
        restored = self.another_pet(prefs)
        self.assertEqual((restored.look, restored.size_name), ("doro_four", 85))

    def add_rain_pack(self):
        folder = self.root / "characters" / "rain"
        folder.mkdir()
        (folder / "drops.gif").write_bytes(SWING_GIF)
        for name, color in (("face.png", "#12bcde"), ("tray.png", "#ffbb22")):
            image = QPixmap(32, 32)
            image.fill(QColor(color))
            self.assertTrue(image.save(str(folder / name)))
        look = dict(id="rain", name="雨滴", file="drops.gif", avatar="face.png", icon="tray.png")
        pet.save_json(folder / "config.json", dict(version=1, name="天气", looks=[look]))
        return folder

    def test_external_pack_changes_face_and_icons_but_keeps_identity_and_draft(self):
        self.add_rain_pack()
        other = self.another_pet(self.root / "extra.json")
        other.tray = QSystemTrayIcon(other)
        other.show_panel()
        other.panel.entry.setText("我还没说完呢")
        profile = personality.profile_text()
        other.switch_look("rain")
        face = other.panel.face.pixmap().toImage()
        self.assertEqual(face.pixelColor(face.rect().center()).name(), "#12bcde")
        for icon in (other.windowIcon(), other.panel.windowIcon(), other.tray.icon(), self.app.windowIcon()):
            self.assertEqual(icon.pixmap(32, 32).toImage().pixelColor(16, 16).name(), "#ffbb22")
        self.assertEqual(other.panel.entry.text(), "我还没说完呢")
        self.assertEqual(other.panel.windowTitle(), "和 Doro 聊天")
        self.assertEqual(personality.profile_text(), profile)

    def test_another_animation_can_pause_and_restore_before_switching_to_still(self):
        folder = self.add_rain_pack()
        prefs = self.root / "extra.json"
        other = self.another_pet(prefs)
        other.show()
        choices = next(a.menu() for a in other.make_menu().actions() if a.text() == "切换形象")
        next(a for a in choices.actions() if a.text() == "天气 · 雨滴（动态）").trigger()
        self.assertEqual(Path(other.movie.fileName()), folder / "drops.gif")
        self.wait(lambda: other.movie.currentFrameNumber() > 0)
        other.toggle_motion()
        self.assertEqual(other.movie.state(), QMovie.Paused)
        other.hide()
        restarted = self.another_pet(prefs)
        restarted.show()
        self.assertEqual(restarted.look, "rain")
        self.assertNotEqual(restarted.movie.state(), QMovie.Running)
        restarted.toggle_motion()
        self.assertEqual(restarted.movie.state(), QMovie.Running)
        restarted.switch_look("doro_four")
        self.assertEqual(restarted.movie.state(), QMovie.NotRunning)
        self.assertEqual(restarted.movie.fileName(), "")

    def test_missing_file_after_menu_opens_keeps_the_current_animation(self):
        menu = self.pet.make_menu()
        choices = next(a.menu() for a in menu.actions() if a.text() == "切换形象")
        item = next(a for a in choices.actions() if "四脚" in a.text())
        (self.pack / "four.png").unlink()
        item.trigger()
        self.assertEqual(self.pet.look, "doro")
        self.assertEqual(self.pet.movie.state(), QMovie.Running)
        self.assertFalse(self.pet.art.isNull())
        self.model.assert_not_called()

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
        self.assertTrue({"查看时间", "查看相处时间"}.isdisjoint(self.panel.menu.items))
        self.assertIn("北京时间", self.send("Doro，现在几点了？"))
        self.assertIn("星期", self.send("查看时间"))
        self.assertIn("初遇", self.send("查看相处时间"))
        self.assertIn("生日", self.send("你生日是哪天？"))
        from character.feedback import LINES
        before = self.bubble_texts()
        self.menu_click("", "同步时间")
        self.wait(lambda: len(self.bubble_texts()) > len(before) and not self.panel.busy)
        self.assertIn(self.bubble_texts()[-1], LINES["sync_failed"])
        self.assertEqual(self.bubble_texts()[:-1], before)
        self.model.assert_not_called()
        self.assertFalse(self.history.exists())

    def test_manual_sync_only_answers_once_after_result_without_sending_draft(self):
        started, release = Event(), Event()

        def delayed():
            started.set()
            return release.wait(3)

        with patch("time_system.session.clock.sync", side_effect=delayed) as sync:
            self.start()
            self.wait(started.is_set)
            self.panel.entry.setText("还在写的草稿")
            before = self.bubble_texts()
            for _ in range(2):
                self.menu_click("", "同步时间")
                self.wait(lambda: not self.panel.busy)
                self.assertIn("核对时间", self.panel.state.text())
                self.assertEqual(before, self.bubble_texts())
            release.set()
            self.wait(lambda: not self.panel.dialogue.sync_pending)
            self.assertEqual(sync.call_count, 1)
            self.assertEqual(self.bubble_texts()[:-1], before)
            self.assertNotIn("核对时间", self.panel.state.text())
            self.assertNotIn("同步时间", self.bubble_texts())
            self.assertEqual(self.panel.entry.text(), "还在写的草稿")
            self.model.assert_not_called()
            self.assertFalse(self.history.exists())

    def test_sync_completion_does_not_interrupt_a_reply_or_follow_a_conversation_switch(self):
        self.start()
        before = self.bubble_texts()
        self.panel.dialogue.sync_pending = True
        self.panel.dialogue.current = "聊聊天"
        self.panel.pending_parts = ["还没说完"]
        self.worker.operation_result.emit("sync_failed")
        self.assertEqual(self.panel.pending_parts, ["还没说完"])
        self.assertEqual(self.bubble_texts(), before)
        self.assertIn("时间", self.pet.hint)
        self.panel.pending_parts.clear()
        self.panel.dialogue.sync_pending = True
        self.pet.clear_chat_view()
        self.worker.operation_result.emit("sync_ok")
        self.assertTrue(self.pet.hint)
        self.assertEqual(self.bubble_texts(), [])
        self.model.assert_not_called()
        self.assertFalse(self.history.exists())

    def test_head_bubble_wraps_at_pause_and_keeps_face_together(self):
        self.pet.set_size(50, save=False)
        bubble = self.pet.hint_bubble
        self.pet.notify("刚才还小小的，这会儿又长高了！")
        self.assertEqual(bubble.lines, ("刚才还小小的，", "这会儿又长高了！"))
        self.pet.notify("我变成小小一只了。 (｡･ω･｡)")
        self.assertIn("(｡･ω･｡)", bubble.lines[-1])
        self.pet.notify("点我聊天吧")
        self.assertEqual(bubble.lines, ("点我聊天吧",))
        self.assertTrue(bubble.decorate)

    def test_head_bubble_fits_every_look_and_resizes_in_place(self):
        text = "一二三四五六七八九十一二" * 2
        bubble = self.pet.hint_bubble
        self.pet.notify(text)
        with patch.object(self.pet, "react"), patch.object(self.pet, "save_settings", return_value=True):
            for look in self.pet.looks:
                self.pet.switch_look(look)
                for scale in (50, 100, 150):
                    with self.subTest(look=look, scale=scale):
                        self.pet.set_size(scale, save=False)
                        self.assertEqual("".join(bubble.lines), text)
                        self.assertEqual(len(bubble.lines), 2)
                        self.assertEqual(bubble.width(), self.pet.width())
                        self.assertLess(bubble.geometry().bottom(), 48)
                        metrics = QFontMetricsF(bubble.ink)
                        for line in bubble.lines:
                            self.assertLessEqual(metrics.horizontalAdvance(line), bubble.body.width() - 10)
                        bubble.animation.setCurrentTime(300)
                        image = self.pet.grab().toImage()
                        self.assertGreater(image.pixelColor(round(image.width() / 2),
                                                            round(20 * image.devicePixelRatio())).alpha(), 220)
        self.model.assert_not_called()

    def test_head_bubble_replacement_expiry_and_click(self):
        bubble = self.pet.hint_bubble
        bounds = self.pet.geometry()
        self.pet.notify("我回复啦")
        self.assertTrue(bubble.isVisible())
        self.assertTrue(bubble.testAttribute(Qt.WA_TransparentForMouseEvents))
        self.assertFalse(bubble.isWindow())
        self.assertEqual(bubble.animation.duration(), 5200)
        bubble.animation.setCurrentTime(5100)
        self.pet.notify("有话想和你说")
        self.assertEqual(self.pet.hint, "有话想和你说")
        self.assertEqual(bubble.animation.currentTime(), 0)
        bubble.animation.setCurrentTime(5200)
        self.assertFalse(bubble.isVisible())
        self.assertFalse(self.pet.hint)
        self.assertEqual(self.pet.geometry(), bounds)
        self.pet.notify("点我聊天吧")
        QTest.mouseClick(self.pet, Qt.LeftButton, pos=bubble.geometry().center())
        self.assertTrue(self.panel.isVisible())
        self.assertFalse(bubble.isVisible())
        self.assertEqual(self.bubble_texts(), [])
        self.assertFalse(self.history.exists())
        self.model.assert_not_called()

    def test_appearance_feedback_is_only_for_real_saved_changes(self):
        self.start()
        self.pet.switch_look(self.pet.look)
        self.assertFalse(self.pet.hint)
        with patch.object(self.pet, "save_settings", return_value=False):
            self.pet.toggle_motion()
        self.assertFalse(self.pet.hint)
        self.pet.toggle_motion()
        self.wait(lambda: bool(self.pet.hint))
        self.pet.notify("")
        self.pet.switch_look("doro_four")
        self.wait(lambda: not self.pet.feedback.waiting)
        self.assertFalse(self.pet.hint)
        self.assertEqual(self.pet.look, "doro_four")
        self.assertFalse(self.history.exists())
        self.model.assert_not_called()

    def feedback_model(self, text):
        create = self.worker.client.with_options.return_value.chat.completions.create
        choice = SimpleNamespace(message=SimpleNamespace(content=text), finish_reason="stop")
        usage = SimpleNamespace(prompt_tokens=58, completion_tokens=12)
        create.return_value = SimpleNamespace(choices=[choice], usage=usage)
        return create

    def test_feedback_burst_uses_recent_changes_and_only_one_model_request(self):
        self.start()
        before = self.bubble_texts()
        line = "刚才还小小的，这会儿又长高了！"
        create = self.feedback_model(line)
        for action in ("smaller", "smaller", "larger"):
            self.pet.react(action)
        create.assert_not_called()
        self.wait(lambda: self.pet.hint == line)
        create.assert_called_once()
        prompt = create.call_args.kwargs["messages"][-1]["content"]
        self.assertEqual(prompt.count("缩小"), 2)
        self.assertIn("放大", prompt)
        self.assertEqual(self.bubble_texts(), before)
        self.assertEqual(billing.load_stats()["rounds"], 1)
        self.assertFalse(self.history.exists())
        self.model.assert_not_called()

    def test_manual_sync_can_use_fresh_wording_and_short_repeats_stay_local(self):
        self.start()
        before = self.bubble_texts()
        line = "滴答，我的小钟已经对好啦～"
        create = self.feedback_model(line)
        self.panel.entry.setText("私密草稿")
        with patch("time_system.session.clock.sync", return_value=True):
            self.menu_click("", "同步时间")
            self.wait(lambda: not self.panel.busy and not self.panel.dialogue.sync_pending)
            self.assertEqual(self.bubble_texts(), before + [line])
            self.menu_click("", "同步时间")
            self.wait(lambda: not self.panel.busy and not self.panel.dialogue.sync_pending)
        create.assert_called_once()
        self.assertNotIn("私密草稿", str(create.call_args))
        self.assertEqual(self.panel.entry.text(), "私密草稿")
        self.assertEqual(len(self.bubble_texts()), len(before) + 2)
        self.assertNotEqual(self.bubble_texts()[-1], line)
        self.assertFalse(self.history.exists())
        self.assertEqual(billing.load_stats()["rounds"], 1)
        self.model.assert_not_called()

    def test_late_setting_reply_does_not_interrupt_chat_but_usage_is_counted(self):
        self.start()
        line = "嘿，我能躲进你口袋啦～"
        create = self.feedback_model(line)
        started, release = Event(), Event()
        self.addCleanup(release.set)

        def respond(**kwargs):
            started.set()
            release.wait(3)
            return create.return_value

        create.side_effect = respond
        self.pet.react("smaller")
        self.wait(started.is_set)
        self.assertEqual(self.send("聊聊天"), "收到啦")
        release.set()
        self.wait(lambda: not self.worker.feedback_thread.is_alive())
        self.assertFalse(self.pet.hint)
        self.assertNotIn(line, self.bubble_texts())
        self.assertNotIn(line, self.history.read_text(encoding="utf-8"))
        self.assertEqual(billing.load_stats()["input"], 58)

    def test_manual_timeout_uses_one_local_reply_and_ignores_late_result(self):
        self.start()
        line = "我的小钟和时间对齐啦！"
        create = self.feedback_model(line)
        started, release = Event(), Event()
        self.addCleanup(release.set)

        def respond(**kwargs):
            started.set()
            release.wait(3)
            return create.return_value

        create.side_effect = respond
        before = self.bubble_texts()
        self.panel.dialogue.sync_pending = True
        self.pet.react("sync_ok")
        self.wait(started.is_set)
        self.pet.feedback.deadline.start(1)
        self.wait(lambda: not self.panel.dialogue.sync_pending)
        release.set()
        self.wait(lambda: not self.worker.feedback_thread.is_alive())
        self.assertNotIn(line, self.bubble_texts())
        self.assertEqual(len(self.bubble_texts()), len(before) + 1)
        self.assertEqual(billing.load_stats()["rounds"], 1)
        self.assertFalse(self.history.exists())

    def size_menu(self):
        menu = self.pet.make_menu()
        self.addCleanup(menu.deleteLater)
        self.addCleanup(menu.hide)
        action = next(a for a in menu.actions() if a.text() == "调整大小")
        sub = action.menu()
        menu.popup(QPoint(300, 180))
        menu.setActiveAction(action)
        QTest.keyClick(menu, Qt.Key_Right)
        self.wait(sub.isVisible)
        return menu, sub, sub.actions()[0].defaultWidget()

    def test_right_click_size_replaces_diagnostics_and_cloud_has_its_own_settings(self):
        dialog = SettingsDialog(self.pet)
        dialog.show()
        self.app.processEvents()
        rows = dialog.findChildren(QPushButton, "row")
        self.assertEqual([r.accessibleName() for r in rows], ["聊天背景", "聊天记录", "长期记忆", "云端显卡", "桌面感知"])
        self.assertTrue(all(r.height() >= 70 for r in rows))
        dialog.reject()
        menu = self.pet.make_menu()
        actions = [a.text() for a in menu.actions()]
        self.assertNotIn("运行诊断", actions)
        self.assertEqual(actions.count("调整大小"), 1)
        self.assertEqual(actions.index("切换形象") + 1, actions.index("调整大小"))
        self.assertNotIn("调整大小", self.panel.menu.items)
        self.assertNotIn("性格设置", actions)
        self.model.assert_not_called()

    def test_slider_drag_only_saves_on_release_and_reset_restores_default(self):
        self.pet.move_with_panel(self.pet.screen().availableGeometry().bottomRight())
        menu, sub, size = self.size_menu()
        self.assertTrue(self.pet.screen().availableGeometry().contains(sub.frameGeometry()))
        self.assertFalse(menu.frameGeometry().intersects(sub.frameGeometry()))
        self.assertFalse(self.pet.frameGeometry().intersects(sub.frameGeometry()))
        slider = size.slider
        self.assertEqual(size.percent.text(), "100%")
        self.assertFalse(size.reset.isEnabled())
        with patch.object(self.pet, "save_settings", wraps=self.pet.save_settings) as save:
            QTest.mousePress(slider, Qt.LeftButton, pos=slider.rect().center())
            for x, percent in ((2, 50), (slider.width() - 2, 150)):
                point = QPoint(x, slider.height() // 2)
                QTest.mouseMove(slider, point)
                self.assertEqual(size.percent.text(), f"{percent}%")
                self.assertEqual(self.pet.sprite_size.height(), round(212 * percent / 100))
                self.assertTrue(self.pet.screen().availableGeometry().contains(self.pet.frameGeometry()))
            self.assertFalse(self.pet.settings.exists())
            save.assert_not_called()
            QTest.mouseRelease(slider, Qt.LeftButton, pos=point)
            save.assert_called_once()
            self.assertEqual(pet.read_settings(self.pet.settings)["size"], 150)
            QTest.mouseClick(size.reset, Qt.LeftButton)
            self.assertEqual(pet.read_settings(self.pet.settings)["size"], 100)
            self.assertEqual(size.percent.text(), "100%")
            self.assertEqual(save.call_count, 2)
            self.assertTrue(sub.isVisible())
            menu.close()
            self.assertEqual(save.call_count, 2)
        self.model.assert_not_called()

    def test_size_menu_close_mid_drag_only_undoes_the_unsaved_part(self):
        menu, sub, size = self.size_menu()
        size.slider.setValue(80)
        saved = self.pet.frameGeometry()
        size.slider.setSliderDown(True)
        size.slider.setValue(150)
        self.assertNotEqual(saved, self.pet.frameGeometry())
        sub.hide()
        self.assertEqual(self.pet.frameGeometry(), saved)
        self.assertEqual(self.pet.size_name, 80)
        self.assertEqual(pet.read_settings(self.pet.settings)["size"], 80)
        menu.close()
        self.model.assert_not_called()

    def test_reversing_size_dismisses_the_old_bubble_even_during_cooldown(self):
        self.start()
        create = self.feedback_model("咦，我长高啦！")
        menu, sub, size = self.size_menu()
        size.slider.setValue(150)
        self.wait(lambda: self.pet.hint == "咦，我长高啦！")
        QTest.mouseClick(size.reset, Qt.LeftButton)
        self.assertEqual(self.pet.size_name, 100)
        self.assertEqual(self.pet.feedback.waiting, "smaller")
        self.assertFalse(self.pet.hint)
        self.wait(lambda: not self.pet.feedback.waiting)
        self.assertFalse(self.pet.hint)
        create.assert_called_once()

    def test_reset_from_150_uses_a_smaller_reply_even_if_model_gets_it_backwards(self):
        self.start()
        create = self.feedback_model("咦，我更大一只啦！")
        self.pet.set_size(150)
        menu, sub, size = self.size_menu()
        QTest.mouseClick(size.reset, Qt.LeftButton)
        self.wait(lambda: bool(self.pet.hint))
        self.assertEqual(self.pet.bubbles.visible.event, "smaller")
        self.assertNotIn("更大", self.pet.hint)
        self.assertEqual(self.pet.size_name, 100)
        self.assertIn("这次：我的形象被缩小了", create.call_args.kwargs["messages"][-1]["content"])
        create.assert_called_once()

    def test_preview_stops_late_size_response_but_preserves_other_hints(self):
        self.start()
        menu, sub, size = self.size_menu()
        with patch.object(self.worker, "request_feedback", return_value=True):
            size.slider.setValue(150)
            self.wait(lambda: bool(self.pet.feedback.pending))
            previous = self.pet.feedback.pending
            size.slider.setSliderDown(True)
            size.slider.setValue(125)
            self.assertTrue(self.worker.feedback_cancel.is_set())
            self.worker.feedback_ready.emit(previous, "我长高啦！")
            self.assertFalse(self.pet.hint)
            self.pet.bubbles.operation("background", "背景好好看～")
            size.slider.setValue(100)
            self.assertEqual(self.pet.hint, "背景好好看～")
            size.slider.setSliderDown(False)
            self.assertEqual(self.pet.feedback.waiting, "smaller")
        menu.close()
        self.model.assert_not_called()

    def test_settings_pages_stay_visible_after_opening_near_taskbar(self):
        self.enterContext(patch("services.compshare.configured", return_value=False))
        self.enterContext(patch("services.cloud_cover.bindings", return_value={}))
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

    def test_size_failed_save_automatically_restores_original(self):
        before = self.pet.geometry()
        menu, sub, size = self.size_menu()
        with patch.object(pet, "save_json", side_effect=OSError):
            size.slider.setValue(140)
        self.assertEqual(self.pet.hint, "设置暂时无法保存")
        self.assertEqual(size.slider.value(), 100)
        self.assertEqual(self.pet.size_name, "标准")
        self.assertFalse(self.pet.feedback.waiting)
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

        QTimer.singleShot(50, read)
        self.menu_click("查看", "查看人格档案")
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

    def test_online_thinking_starts_independently_without_prompts(self):
        with patch.object(QMessageBox, "question") as confirm:
            self.start()
            confirm.assert_not_called()
        self.assertTrue(self.pet.connected)
        self.assertEqual(config.load_config(self.root)["thinking"]["mode"], "联网")
        self.assertFalse(self.pet.proactive)
        self.assertFalse(self.pet.greeting_timer.isActive())
        timer = self.pet.thinking_timer
        self.assertTrue(timer.isSingleShot() and timer.isActive())
        self.assertIn(timer.interval(), range(12 * 60_000, 29 * 60_000, 60_000))
        before = self.bubble_texts()
        with patch("ui.desktop.random.randint", return_value=28) as interval, \
                patch("ui.desktop.quiet", return_value=False), patch("core.thinking.check") as think:
            timer.stop()
            timer.timeout.emit()
            self.wait(lambda: self.worker.check_job is None)
            interval.assert_called_once_with(12, 28)
            self.assertEqual(timer.interval(), 28 * 60_000)
            self.assertTrue(timer.isActive())
            think.assert_called_once()
            self.assertEqual(think.call_args.args[:2], (self.worker.client, self.root))
        self.assertEqual(self.bubble_texts(), before)
        self.assertFalse(self.pet.unread)
        self.model.assert_not_called()

    def test_online_thinking_stops_offline_and_restarts_on_reconnect(self):
        with patch.object(main, "create_client", return_value=None):
            self.start()
        timer = self.pet.thinking_timer
        self.assertFalse(timer.isActive())
        with patch("ui.desktop.quiet", return_value=False), patch.object(self.worker, "request_greeting") as check:
            timer.timeout.emit()  # 断线前已排入队列的计时信号也不能发请求。
            self.assertFalse(timer.isActive())
            check.assert_not_called()
            with patch("core.model.create_client", return_value=Mock()):
                self.send("重新连接")
            self.assertTrue(timer.isActive())
            check.assert_not_called()
            with patch("core.model.create_client", return_value=None):
                self.send("重新连接")
            self.assertFalse(timer.isActive())
        self.model.assert_not_called()

    def test_saved_local_and_paused_thinking_settings_are_respected(self):
        for mode in ("本地", "暂停"):
            with self.subTest(mode=mode):
                config.update_option(self.root, "thinking", "mode", mode)
                other = pet.Pet(ChatWorker(), self.pet.settings)
                try:
                    other.ready("", False)
                    self.assertEqual(other.thinking_timer.isActive(), mode == "本地")
                    other.connection_changed(True, "")
                    self.assertEqual(other.thinking_timer.isActive(), mode == "本地")
                    self.assertEqual(config.load_config(self.root)["thinking"]["mode"], mode)
                finally:
                    other.shutdown()
                    other.panel.deleteLater()
                    other.deleteLater()

    def test_drafts_and_hiding_cancel_thinking_and_prevent_a_second_job(self):
        self.start()
        self.pet.proactive = True
        before = self.bubble_texts()
        with patch("ui.desktop.quiet", return_value=False), patch("core.initiative.check") as greet:
            for action in ("草稿", "输入法", "隐藏"):
                with self.subTest(action=action):
                    started, release, stopped = Event(), Event(), Event()

                    def thinking(client, root, cancelled):
                        started.set()
                        release.wait(4)
                        if cancelled():
                            stopped.set()

                    with patch("core.thinking.check", side_effect=thinking) as check:
                        self.pet.check_thinking()
                        try:
                            self.wait(started.is_set)
                            job = self.worker.check_job
                            self.assertTrue(self.pet.can_greet())
                            self.pet.check_thinking()
                            self.pet.check_greeting()
                            self.assertIs(job, self.worker.check_job)
                            if action == "草稿":
                                self.panel.entry.setText("正在输入")
                            elif action == "输入法":
                                self.app.sendEvent(self.panel.entry, QInputMethodEvent("ni", []))
                            else:
                                self.pet.hide()
                            self.assertTrue(job.is_set())
                        finally:
                            release.set()
                            self.wait(lambda: self.worker.check_job is None)
                        self.assertTrue(stopped.is_set())
                        self.pet.check_thinking()
                        self.assertIsNone(self.worker.check_job)
                        check.assert_called_once()
                    self.panel.entry.clear()
                    self.app.sendEvent(self.panel.entry, QInputMethodEvent())
            greet.assert_not_called()
        self.assertEqual(self.bubble_texts(), before)
        self.assertFalse(self.pet.unread)
        self.model.assert_not_called()

    def test_thinking_queries_are_hidden_but_work_when_typed_without_model_requests(self):
        self.start()
        hidden = {"自主思考", "表达与想法", "查看自主思考", "查看想法", "查看表达欲", "清空想法"}
        menu = self.pet.make_menu()
        self.assertFalse(hidden.intersection(a.text() for a in menu.actions()))
        self.assertTrue(hidden.isdisjoint(self.panel.menu.items))
        with patch("core.thinking.generate") as generate, patch.object(main, "record_usage") as charge:
            for cmd, expected in (("查看自主思考", "联网"), ("查看想法", "待分享"), ("查看表达欲", "表达")):
                self.enter(cmd)
                self.wait(lambda: not self.panel.busy)
                self.assertIn(expected, self.bubble_texts()[-1])
            generate.assert_not_called()
            charge.assert_not_called()
        self.worker.client.with_options.assert_not_called()
        self.model.assert_not_called()
        self.assertFalse(self.history.exists())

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

    def test_right_click_at_66_percent_waits_for_resize_click(self):
        self.pet.switch_look("doro_four")
        self.pet.set_size(66, save=False)
        self.pet.move_with_panel(self.pet.screen().availableGeometry().bottomRight())
        body = self.pet.frameGeometry()
        menu = self.pet.make_menu()
        self.addCleanup(menu.close)
        sub = menu.size_menu
        center = self.pet.rect().center()
        event = QContextMenuEvent(QContextMenuEvent.Mouse, center, self.pet.mapToGlobal(center))
        with patch.object(self.pet, "size_preview_bounds", wraps=self.pet.size_preview_bounds) as preview:
            with patch.object(self.pet, "make_menu", return_value=menu), \
                    patch.object(menu, "exec", side_effect=menu.popup), patch.object(menu, "deleteLater"):
                self.app.sendEvent(self.pet, event)
            initial = menu.frameGeometry()
            self.assertEqual(body.left() - initial.right() - 1, 8)
            looks = next(a for a in menu.actions() if a.text() == "切换形象")
            menu.setActiveAction(looks)
            QTest.keyClick(menu, Qt.Key_Right)
            self.wait(looks.menu().isVisible)
            looks.menu().hide()
            row = menu.actionGeometry(sub.menuAction()).center()
            QTest.mouseMove(menu, row)
            QTest.qWait(350)
            self.assertFalse(sub.isVisible())
            self.assertEqual(menu.frameGeometry(), initial)
            preview.assert_not_called()
            QTest.mouseClick(menu, Qt.LeftButton, pos=row)
            self.wait(sub.isVisible)
            preview.assert_called_once()
            self.assertNotEqual(menu.pos(), initial.topLeft())
            self.assertFalse(menu.frameGeometry().intersects(sub.frameGeometry()))
            QTest.keyClick(sub, Qt.Key_Escape)
            self.wait(lambda: not sub.isVisible())
            self.assertTrue(menu.isVisible())
            self.assertEqual(menu.frameGeometry(), initial)
            menu.close()

    def test_only_size_submenu_reserves_space_for_largest_preview(self):
        area = self.pet.screen().availableGeometry()
        for pos in (area.topLeft(), area.topRight(), area.center(), area.bottomLeft(), area.bottomRight()):
            self.pet.set_size(50, save=False)
            self.pet.move_with_panel(pos)
            menu = self.pet.make_menu()
            menu.ensurePolished()
            sub = menu.size_menu
            body = self.pet.frameGeometry()
            menu.popup(pet.menu_position(body, menu.sizeHint(), area, body.center()))
            self.assertTrue(menu.frameGeometry().intersects(body.adjusted(-9, -9, 9, 9)))
            menu.setActiveAction(sub.menuAction())
            QTest.keyClick(menu, Qt.Key_Right)
            self.wait(sub.isVisible)
            positions = menu.pos(), sub.pos()
            slider = sub.actions()[0].defaultWidget().slider
            slider.setSliderDown(True)
            slider.setValue(150)
            self.assertEqual((menu.pos(), sub.pos()), positions)
            self.assertFalse(menu.frameGeometry().intersects(sub.frameGeometry()))
            for popup in (menu, sub):
                self.assertTrue(area.contains(popup.frameGeometry()))
                self.assertFalse(popup.frameGeometry().intersects(self.pet.frameGeometry()))
            menu.close()
            menu.deleteLater()
        self.assertFalse(self.pet.settings.exists())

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
        self.open_history()
        self.assertEqual(self.history_texts(), ["你好", "收到啦"])
        self.back_to_chat()
        self.assertEqual(self.panel.entry.text(), "还没发的草稿")
        self.assertEqual(self.send("新建对话 读书"), "")
        self.assertEqual(self.panel.bubbles.count(), 0)
        self.assertEqual(main.load_history(), [])
        self.assertEqual(self.send("切换对话 1"), "收到啦")
        self.assertEqual(self.bubble_texts(), ["你好", "收到啦"])
        self.assertEqual(self.panel.entry.text(), "还没发的草稿")
        self.assertIn("你好", self.send("我刚才说了什么"))
        self.assertEqual(self.model.call_count, 1)

    def bubble_texts(self):
        bubbles = self.panel.bubbles
        return [bubbles.itemAt(i).widget().toPlainText() for i in range(bubbles.count())]

    def open_history(self):
        button = next(b for b in self.panel.controls if b.text().strip() == "聊天记录")
        QTest.mouseClick(button, Qt.LeftButton)
        self.wait(self.panel.history_view.isVisible)

    def history_texts(self):
        return [item.toPlainText() for item in self.panel.history_view.findChildren(Bubble)]

    def back_to_chat(self, view=None, *, escape=False):
        if view is None:
            view = self.panel.history_view
        self.assertTrue(view.isVisible())
        if escape:
            QTest.keyClick(view, Qt.Key_Escape)
        else:
            QTest.mouseClick(view.back, Qt.LeftButton)
        self.wait(lambda: not view.isVisible())
        self.assertTrue(self.panel.isVisible())
        self.assertTrue(self.panel.entry.isVisible())

    def test_empty_history_button_and_typed_command_leave_no_bubbles(self):
        self.start()
        for _ in range(6):
            self.send("新建对话")
        saved = self.history.read_bytes()
        view = self.panel.history_view
        for typed in (False, True):
            with self.subTest(typed=typed):
                if typed:
                    self.enter("查看聊天记录")
                    self.wait(view.isVisible)
                else:
                    self.open_history()
                self.assertTrue(view.empty.isVisible())
                self.assertEqual(view.empty.text(), "还没有聊天记录")
                self.assertEqual(self.history_texts(), [])
                self.assertEqual(self.bubble_texts(), [])
                labels = " ".join(label.text() for label in view.findChildren(QLabel) if label.isVisible())
                self.assertNotRegex(labels, r"\[7\]|对话 7|共 0 轮|这段对话还没有消息")
                self.back_to_chat(escape=typed)
                self.assertEqual(self.bubble_texts(), [])
                self.assertFalse(self.panel.busy)
                self.assertFalse(self.pet.unread)
                self.assertEqual(self.history.read_bytes(), saved)
        self.model.assert_not_called()

    def test_history_menu_shows_only_current_saved_messages_without_replaying_them(self):
        from memory.conversations import from_old_history, new_session, current
        book = from_old_history([{"role": "user", "content": "另一段对话"}])
        new_session(book, "不显示的标题")
        messages = ["<b>只当作文字</b>", "第一句。\n第二句。", "再见啦"]
        current(book)["turns"] = [{"pos": 1, "user": messages[0], "assistant": messages[1]},
                                  {"pos": 3, "assistant": messages[2]}]
        book["next_pos"] = 5
        pet.save_json(self.history, book)
        self.start()
        saved, before = self.history.read_bytes(), self.bubble_texts()
        self.panel.entry.setText("还在写的草稿")
        self.panel.controls[1].click()
        view = self.panel.history_view
        self.wait(view.isVisible)
        self.assertFalse(view.empty.isVisible())
        self.assertEqual(self.history_texts(), messages)
        for number, bubble in enumerate(view.findChildren(Bubble), 1):
            self.assertTrue(bubble.isReadOnly())
            self.assertIn(str(number), bubble.toolTip())
        labels = " ".join(label.text() for label in view.findChildren(QLabel) if label.isVisible())
        self.assertNotRegex(labels, r"不显示的标题|\[2\]|共 2 轮")
        self.back_to_chat(escape=True)
        self.assertEqual(self.panel.entry.text(), "还在写的草稿")
        self.assertEqual(self.bubble_texts(), before)
        self.assertEqual(self.history.read_bytes(), saved)
        self.assertFalse(self.panel.busy)
        self.assertFalse(self.pet.unread)
        self.model.assert_not_called()

    def test_history_opens_at_latest_and_loads_older_messages_in_order(self):
        self.start()
        view = self.panel.history_view
        messages = [{"role": "user", "content": f"记录{i}"} for i in range(view.PAGE * 2 + 3)]
        self.panel.show_history(messages)
        bar = view.scroll.verticalScrollBar()
        self.wait(lambda: bar.maximum() > 0 and bar.value() == bar.maximum())
        for size in (view.PAGE, view.PAGE * 2, len(messages)):
            rows = [view.rows.itemAt(i).widget().toPlainText() for i in range(1, view.rows.count())]
            self.assertEqual(rows, [m["content"] for m in messages[-size:]])
            if size < len(messages):
                old_max = bar.maximum()
                bar.setValue(0)
                QTest.mouseClick(view.earlier, Qt.LeftButton)
                self.wait(lambda: bar.maximum() > old_max)
                self.assertLess(bar.value(), bar.maximum() - old_max)
        self.assertFalse(view.earlier.isVisible())
        self.back_to_chat()
        self.assertFalse(view.records)
        self.model.assert_not_called()

    def page_labels(self, view):
        return " ".join(label.text() for label in view.findChildren(QLabel) if label.isVisible())

    def memory_texts(self):
        return [b.toPlainText() for b in self.panel.memory_view.findChildren(Bubble) if b.isVisible()]

    def listed_memories(self):
        view = self.panel.memory_view
        before = self.bubble_texts()
        self.enter("查看记忆")
        self.wait(lambda: view.isVisible() and not self.panel.dialogue.current)
        listed = "\n".join([self.page_labels(view), *self.memory_texts()])
        self.back_to_chat(view)
        self.assertEqual(self.bubble_texts(), before)
        return listed

    def test_empty_memory_and_usage_shortcuts_preserve_chat_and_draft(self):
        self.start()
        self.panel.entry.setText("不发送的草稿")
        before = self.bubble_texts()
        for title, view, empty in (("长期记忆", self.panel.memory_view, "还没有长期记忆"),
                                   ("用量统计", self.panel.stats_view, "还没有用量记录")):
            with self.subTest(title=title):
                button = next(b for b in self.panel.controls if b.text().strip() == title)
                QTest.mouseClick(button, Qt.LeftButton)
                self.wait(lambda: view.isVisible() and not self.panel.busy)
                self.assertTrue(view.empty.isVisible())
                self.assertEqual(view.empty.text(), empty)
                self.assertNotRegex(self.page_labels(view), r"共 0 条|本机累计 0 次|¥0")
                self.back_to_chat(view, escape=True)
                self.assertEqual(self.panel.entry.text(), "不发送的草稿")
                self.assertEqual(self.bubble_texts(), before)
                self.assertFalse(self.pet.unread)
        self.assertFalse(self.history.exists())
        self.assertFalse((self.root / "memories.json").exists())
        self.assertFalse(billing.STATS_FILE.exists())
        self.model.assert_not_called()

    def test_memory_search_filters_locally_and_starts_fresh_from_menu(self):
        self.start()
        path = self.root / "memories.json"
        texts = ["我喜欢 <b>Python</b>", "我喜欢天文"]
        items = [dict(id=i, text=t, kind="基础", source="手动", date="2026-01-05")
                 for i, t in enumerate(texts, 17)]
        pet.save_json(path, dict(items=items, next_id=19, start=0, mode="自动"))
        saved, before = path.read_bytes(), self.bubble_texts()
        view = self.panel.memory_view
        self.enter("查看记忆 python")
        self.wait(lambda: view.isVisible() and not self.panel.busy)
        self.assertEqual(view.search.text(), "python")
        self.assertEqual(self.memory_texts(), [texts[0]])
        self.assertNotRegex(self.page_labels(view), r"\[17\]|第 17 条")
        view.search.setText("天文")
        self.wait(lambda: self.memory_texts() == [texts[1]])
        view.search.setText("没有这个关键词")
        self.wait(view.empty.isVisible)
        self.assertEqual(view.empty.text(), "没有匹配的记忆")
        self.assertEqual(self.memory_texts(), [])
        self.back_to_chat(view)
        self.menu_click("查看", "查看记忆")
        self.wait(lambda: view.isVisible() and not self.panel.busy)
        self.assertEqual(view.search.text(), "")
        self.assertCountEqual(self.memory_texts(), texts)
        self.back_to_chat(view)
        self.assertEqual(path.read_bytes(), saved)
        self.assertEqual(self.bubble_texts(), before)
        self.model.assert_not_called()

    def test_memory_search_includes_older_pages_and_resets_on_reopen(self):
        self.start()
        view = self.panel.memory_view
        items = [dict(id=i, text=f"往事{i:03d}", kind="事件", source="手动", date="2026-01-05")
                 for i in range(1, view.PAGE + 4)]
        pet.save_json(self.root / "memories.json", dict(items=items, next_id=len(items) + 1,
                                                      start=0, mode="手动"))
        self.enter("Doro，查看记忆")
        self.wait(lambda: view.isVisible() and not self.panel.busy)
        self.assertEqual(len(self.memory_texts()), view.PAGE)
        self.assertTrue(view.more.isVisible())
        view.search.setText("往事001")
        self.wait(lambda: self.memory_texts() == ["往事001"])
        self.assertFalse(view.more.isVisible())
        view.search.clear()
        bar = view.scroll.verticalScrollBar()
        self.wait(lambda: view.more.isVisible() and view.more.height() > 0 and bar.maximum() > 0)
        bar.setValue(bar.maximum())
        QTest.mouseClick(view.more, Qt.LeftButton)
        self.wait(lambda: len(self.memory_texts()) == len(items))
        self.assertFalse(view.more.isVisible())
        view.search.setFocus()
        QTest.keyClick(view.search, Qt.Key_Escape)
        self.wait(self.panel.entry.isVisible)
        self.assertEqual(view.items, [])
        self.assertEqual(view.matches, [])
        self.enter("查看记忆")
        self.wait(lambda: view.isVisible() and not self.panel.busy)
        self.assertEqual(len(self.memory_texts()), view.PAGE)
        self.assertTrue(view.more.isVisible())
        self.model.assert_not_called()

    def test_no_price_or_token_data_is_not_shown_as_zero_cost(self):
        self.start()
        pet.save_json(billing.STATS_FILE, dict(rounds=1, input=0, output=0, cost="0",
                                               unpriced=1, missing_usage=1))
        self.enter("查看费用")
        view = self.panel.stats_view
        self.wait(lambda: view.isVisible() and not self.panel.busy)
        labels = self.page_labels(view)
        self.assertIn("暂无数据", labels)
        self.assertIn("暂无估算", labels)
        self.assertIn("缺少用量数据", labels)
        self.assertNotIn("¥0", labels)
        self.model.assert_not_called()

    def test_usage_menu_and_cost_alias_show_real_totals_without_chat_bubbles(self):
        self.start()
        pet.save_json(billing.STATS_FILE, dict(rounds=63, input=1724, output=2301, cost="0.00540000",
                                               unpriced=2, missing_usage=1))
        saved, before = billing.STATS_FILE.read_bytes(), self.bubble_texts()
        view = self.panel.stats_view
        for command in ("查看统计", "查看费用"):
            with self.subTest(command=command):
                if command == "查看统计":
                    self.menu_click("查看", command)
                else:
                    self.enter(command)
                self.wait(lambda: view.isVisible() and not self.panel.busy)
                self.assertFalse(view.empty.isVisible())
                labels = self.page_labels(view)
                for number in ("63", "1,724", "2,301", "4,025"):
                    self.assertIn(number, labels)
                self.assertRegex(labels, r"¥\s*0\.0054")
                self.back_to_chat(view)
                self.assertEqual(self.bubble_texts(), before)
        self.assertEqual(billing.STATS_FILE.read_bytes(), saved)
        self.assertFalse(self.history.exists())
        self.model.assert_not_called()

    def test_damaged_memory_and_usage_show_errors_on_page_and_keep_original_files(self):
        self.start()
        before = self.bubble_texts()
        for cmd, view, path, error in (
            ("查看记忆", self.panel.memory_view, self.root / "memories.json", "暂时无法读取长期记忆"),
            ("查看统计", self.panel.stats_view, billing.STATS_FILE, "暂时无法读取用量统计"),
        ):
            with self.subTest(command=cmd):
                path.write_bytes(b"{")
                self.enter(cmd)
                self.wait(lambda: view.isVisible() and not self.panel.busy)
                self.assertTrue(view.empty.isVisible())
                self.assertEqual(view.empty.text(), error)
                self.back_to_chat(view)
                self.assertEqual(self.bubble_texts(), before)
                self.assertEqual(path.read_bytes(), b"{")
        self.model.assert_not_called()

    def session_buttons(self):
        view = self.panel.sessions_view
        self.wait(lambda: view.isVisible() and not self.panel.busy)
        return {button.property("session_id"): button for button in view.findChildren(QPushButton)
                if button.isVisible() and button.property("session_id") is not None}

    def remove_from_list(self, number, *, confirm):
        button = self.session_buttons()[number]
        self.assertEqual(button.contextMenuPolicy(), Qt.CustomContextMenu)
        with patch.object(self.panel, "confirm_delete", return_value=confirm) as ask:
            center = button.rect().center()
            event = QContextMenuEvent(QContextMenuEvent.Mouse, center, button.mapToGlobal(center))
            self.app.sendEvent(button, event)
            self.wait(lambda: isinstance(self.app.activePopupWidget(), QMenu))
            menu = self.app.activePopupWidget()
            action = next(a for a in menu.actions() if a.text() == "删除这段对话")
            ask.assert_not_called()
            QTest.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(action).center())
            self.wait(lambda: ask.called and not self.panel.busy)
            ask.assert_called_once()
        return ask.call_args.args[0]

    def test_session_menu_cancel_and_delete_another_chat_keep_current_draft(self):
        self.start()
        self.send("新建对话 读书")
        self.send("想看一本书")
        self.send("新建对话 旅行")
        self.send("周末去海边")
        self.panel.entry.setText("记得带伞")
        before, saved = self.bubble_texts(), self.history.read_bytes()
        self.send("对话列表")
        preview = self.remove_from_list(2, confirm=False)
        self.assertIn("读书", preview)
        self.assertEqual(set(self.session_buttons()), {1, 2, 3})
        self.assertEqual(self.history.read_bytes(), saved)
        self.assertEqual(self.bubble_texts(), before)
        self.remove_from_list(2, confirm=True)
        self.assertEqual(set(self.session_buttons()), {1, 3})
        book = main.load_book(self.history)
        self.assertEqual(book["active"], 3)
        self.assertEqual([s["id"] for s in book["sessions"]], [1, 3])
        self.back_to_chat(self.panel.sessions_view)
        self.assertEqual(self.bubble_texts(), before)
        self.assertEqual(self.panel.entry.text(), "记得带伞")
        self.assertEqual(self.model.call_count, 2)

    def test_session_menu_delete_current_restores_remaining_chat_then_creates_empty_one(self):
        self.start()
        self.send("看看星星")
        self.send("新建对话 旅行")
        self.send("对话列表")
        self.remove_from_list(2, confirm=True)
        self.assertEqual(set(self.session_buttons()), {1})
        self.assertEqual(main.load_book(self.history)["active"], 1)
        self.assertEqual(self.bubble_texts(), ["看看星星", "收到啦"])
        self.remove_from_list(1, confirm=True)
        self.assertEqual(set(self.session_buttons()), {3})
        self.assertEqual(main.load_book(self.history)["active"], 3)
        self.assertEqual(main.load_history(), [])
        self.back_to_chat(self.panel.sessions_view)
        self.assertEqual(self.bubble_texts(), [])
        self.model.assert_called_once()

    def test_session_menu_write_failure_keeps_chat_and_session_list(self):
        self.start()
        self.send("新建对话 读书")
        self.send("读什么书好")
        before, saved = self.bubble_texts(), self.history.read_bytes()
        self.send("对话列表")
        with patch("memory.conversations.save_json", side_effect=OSError) as save, \
                patch.object(QMessageBox, "warning"):
            self.remove_from_list(2, confirm=True)
            save.assert_called_once()
        self.assertEqual(set(self.session_buttons()), {1, 2})
        self.assertEqual(self.history.read_bytes(), saved)
        self.assertEqual(self.bubble_texts(), before)
        self.model.assert_called_once()

    def test_session_menu_does_not_overwrite_changes_made_during_confirmation(self):
        self.start()
        self.send("很早以前的话")
        self.send("新建对话")
        self.send("对话列表")
        updated = main.load_book(self.history)
        updated["sessions"][0]["title"] = "另一个窗口做的修改"

        def confirm(preview):
            self.assertIn("很早以前的话", preview)
            pet.save_json(self.history, updated)
            return True

        button = self.session_buttons()[1]
        with patch.object(self.panel, "confirm_delete", side_effect=confirm), \
                patch.object(QMessageBox, "warning") as warning:
            button.customContextMenuRequested.emit(button.rect().center())
            self.wait(lambda: isinstance(self.app.activePopupWidget(), QMenu))
            menu = self.app.activePopupWidget()
            QTest.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(menu.actions()[0]).center())
            self.wait(lambda: warning.called and not self.panel.busy)
        self.assertIn("未保存", warning.call_args.args[2])
        self.assertEqual(main.load_book(self.history), updated)
        self.assertEqual(set(self.session_buttons()), {1, 2})
        self.assertEqual(self.bubble_texts(), [])
        self.model.assert_called_once()

    def test_new_chat_menu_is_silent_and_does_not_send_the_draft(self):
        self.start()
        self.panel.entry.setText("未发送的草稿")
        before = self.bubble_texts()
        self.worker.greeting = (0, "上一段对话的问候")
        self.menu_click("对话", "新建对话")
        self.assertEqual(self.bubble_texts(), before)  # 不闪现命令气泡
        self.panel.hide()
        self.wait(lambda: not self.panel.busy)
        self.assertEqual(self.bubble_texts(), [])
        self.assertEqual(self.panel.entry.text(), "未发送的草稿")
        self.assertIsNone(self.worker.greeting)
        self.assertFalse(self.pet.unread)
        self.assertFalse(self.pet.hint)
        self.pet.show_panel()
        saved = self.history.read_bytes()
        self.menu_click("对话", "对话列表")
        buttons = self.session_buttons()
        self.assertEqual(set(buttons), {1, 2})
        self.assertIn("2", buttons[2].toolTip())
        self.assertNotRegex(buttons[2].text(), r"\[2\]|对话\s*2")
        self.back_to_chat(self.panel.sessions_view, escape=True)
        self.assertEqual(self.bubble_texts(), [])
        self.assertEqual(self.panel.entry.text(), "未发送的草稿")
        self.assertEqual(self.history.read_bytes(), saved)
        self.model.assert_not_called()

    def test_history_session_picker_restores_old_chat_and_continues_in_it(self):
        self.start()
        self.send("想去海边")
        self.send("新建对话 读书")
        self.assertEqual(self.bubble_texts(), [])
        self.open_history()
        self.assertTrue(self.panel.history_view.empty.isVisible())
        QTest.mouseClick(self.panel.history_view.sessions, Qt.LeftButton)
        buttons = self.session_buttons()
        self.assertEqual(set(buttons), {1, 2})
        self.assertIn("想去海边", buttons[1].text())
        self.assertIn("读书", buttons[2].text())
        self.assertEqual(self.bubble_texts(), [])
        QTest.mouseClick(buttons[1], Qt.LeftButton)
        self.wait(lambda: self.panel.entry.isVisible() and not self.panel.busy)
        self.assertEqual(self.bubble_texts(), ["想去海边", "收到啦"])
        self.assertEqual([r["content"] for r in main.load_history()], self.bubble_texts())
        self.model.assert_called_once()
        self.send("想看看日出")
        self.assertEqual([r["content"] for r in main.load_history()],
                         ["想去海边", "收到啦", "想看看日出", "收到啦"])
        self.send("切换会话 2")
        self.assertEqual(main.load_history(), [])
        self.assertEqual(self.bubble_texts(), [])
        self.assertEqual(self.model.call_count, 2)

    def test_switching_from_session_list_preserves_current_chat_on_save_failure(self):
        self.start()
        self.send("新建对话 读书")
        self.send("读什么书好")
        before, saved = self.bubble_texts(), self.history.read_bytes()
        self.enter("查看会话列表")
        buttons = self.session_buttons()
        self.assertEqual(self.bubble_texts(), before)
        with patch("memory.conversations.save_json", side_effect=OSError):
            QTest.mouseClick(buttons[1], Qt.LeftButton)
            self.wait(lambda: self.panel.entry.isVisible() and not self.panel.busy)
        self.assertEqual(self.bubble_texts()[:-1], before)
        self.assertIn("未保存", self.bubble_texts()[-1])
        self.assertEqual(self.history.read_bytes(), saved)
        self.model.assert_called_once()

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
        self.wait(lambda: self.panel.memory_view.isVisible() and not self.panel.dialogue.current)
        self.back_to_chat(self.panel.memory_view)
        self.assertFalse(self.model.called)
        self.enter("新建对话 读书")
        self.assertEqual(self.panel.entry.text(), "新建对话 读书")
        self.assertFalse(self.panel.dialogue.wait.isActive())
        self.panel.entry.clear()
        QTest.mouseClick(self.panel.finish, Qt.LeftButton)
        self.wait(lambda: not self.panel.busy)
        self.assertEqual(main.load_history()[0]["content"], "我跟你说")
        self.model.assert_called_once()

    def test_intuition_opens_read_only_page_without_chat_bubbles(self):
        self.start()
        labels = self.details("查看直觉", "intuition")
        self.assertIn("聊天直觉", labels)
        self.assertNotIn("无法读取", labels)
        self.model.assert_not_called()
        self.assertFalse(self.history.exists())

    def test_music_taste_opens_read_only_page_without_chat_bubbles(self):
        self.start()
        labels = self.details("查看音乐审美", "music_taste")
        self.assertIn("音乐审美", labels)
        self.assertNotIn("无法读取", labels)
        self.model.assert_not_called()
        self.assertFalse(self.history.exists())

    def test_pause_and_resume_only_unseen_bubbles(self):
        self.start()
        self.model.return_value = ("先说第一句。\n再说第二句。\n最后一句。", None, [], None)
        self.first_bubble("聊聊音乐")
        self.assertEqual(self.panel.finish.text(), "等等")
        QTest.mouseClick(self.panel.finish, Qt.LeftButton)
        self.wait(lambda: not self.panel.busy)
        self.assertEqual(main.load_history()[-1]["content"], "先说第一句。")
        self.open_history()
        self.assertEqual(self.history_texts(), ["聊聊音乐", "先说第一句。"])
        self.back_to_chat()
        self.assertTrue(self.panel.dialogue.held)
        self.assertIn("还没有", self.details("查看话题", "topics"))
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
        self.assertNotIn("蓝色", self.listed_memories())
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
        self.assertNotIn("绘画", self.listed_memories())
        self.assertNotIn("绘画", self.details("查看话题", "topics"))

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

    def test_code_stays_in_one_bubble_and_mood_details_open_separately(self):
        self.start()
        code = "```python\nprint('你好！')\nprint('晚安。')\n```"
        self.model.return_value = (code, None, [], None)
        before = self.panel.bubbles.count()
        self.assertEqual(self.send("给我一个代码示例"), code)
        details = self.details("情绪详情", "mood")
        self.assertIn("开心", details)
        self.assertIn("期待", details)
        self.assertEqual(self.panel.bubbles.count(), before + 2)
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
        self.assertIn("担心", self.details("情绪详情", "mood"))
        self.model.assert_called_once()
        self.assertEqual(len(main.load_history()), 2)

    def test_auto_memory_only_shows_the_reply(self):
        self.start()
        self.model.return_value = ("你喜欢哪种蓝？", None, [{"kind": "基础", "text": "我喜欢蓝色"}], None)
        self.assertEqual(self.send("我喜欢蓝色"), "你喜欢哪种蓝？")
        listed = self.listed_memories()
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
        listed = self.listed_memories()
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
        self.assertIn("天文", self.listed_memories())
        with patch.object(self.panel, "confirm_delete", return_value=True):
            self.assertIn("已忘记", self.send("忘记 天文"))
        self.assertNotIn("我喜欢天文", self.listed_memories())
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
            self.assertIn("记忆", self.details("记忆帮助", "memory_help"))
            before = self.bubble_texts()
            self.enter("对话列表")
            self.assertEqual(set(self.session_buttons()), {1})
            self.back_to_chat(self.panel.sessions_view)
            self.assertEqual(self.bubble_texts(), before)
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

        menu, sub, size = self.size_menu()
        size.slider.setValue(123)
        sub.close()
        menu.close()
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
        title, _, _, page = next(row for row in MODULES if row[0] == "聊天记录")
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

    def test_diagnostic_dialog_remains_accessible_by_command(self):
        self.start()
        before = self.bubble_texts()
        with patch.object(DiagnosticsDialog, "exec", return_value=0) as show:
            self.assertTrue(self.panel.send("查看诊断"))
            show.assert_called_once()
        self.assertEqual(self.bubble_texts(), before)
        self.assertIn("运行诊断", self.send("运行诊断"))
        self.assertFalse(self.history.exists())
        self.model.assert_not_called()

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
