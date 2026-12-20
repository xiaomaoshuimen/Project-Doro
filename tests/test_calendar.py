"""只用临时数据验证相处日历的数据整理、查询路由和离屏界面。"""
import io
import os
import time
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QFont, QFontDatabase, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from core import chat as main
from core import commands, turns
from core.interaction import channel
from memory.calendar_index import (UNKNOWN_DATE, locate, resolve, resolve_from_file, snapshot,
                                   snapshot_from_file)
from memory.conversations import from_old_history, load_book
from services import billing
from services.storage import save_json
from tests.look_fixtures import make_look_pack
from time_system.network_clock import BEIJING
from ui import desktop as pet_desktop
from ui.chat_widgets import Bubble
from ui.pet_ui import ChatPanel
from ui.pet_worker import ChatWorker


def make_book(turns_by_session):
    """直接组装一个 version=2 的聊天记录，供纯数据与界面测试使用。"""
    book = {"version": 2, "active": 1, "next_id": len(turns_by_session) + 1,
            "next_pos": 0, "sessions": []}
    for number, (title, rows) in enumerate(turns_by_session, 1):
        session = {"id": number, "title": title, "turns": []}
        for row in rows:
            turn = {"pos": book["next_pos"]}
            book["next_pos"] += 1
            turn.update(row)
            session["turns"].append(turn)
        book["sessions"].append(session)
    return book


class CalendarDataTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2027, 1, 1, 12, tzinfo=BEIJING)
        self.book = make_book([
            ("答辩前夜", [
                {"user": "明天答辩有点紧张", "assistant": "我陪你过一遍",
                 "sent_at": "2026-12-31T23:55:00+08:00",
                 "replied_at": "2027-01-01T00:05:00+08:00"},
            ]),
            ("元旦", [
                {"user": "新年快乐", "assistant": "新年快乐呀",
                 "sent_at": "2027-01-01T00:10:00+08:00",
                 "replied_at": "2027-01-01T00:10:05+08:00"},
            ]),
        ])

    def test_cross_midnight_uses_user_send_date_and_cross_month_stays_apart(self):
        data = snapshot(self.book, now=self.now)
        self.assertEqual(data["today"], "2027-01-01")
        self.assertEqual(set(data["days"]), {"2026-12-31", "2027-01-01"})
        self.assertEqual(data["days"]["2026-12-31"][0]["user"], "明天答辩有点紧张")
        self.assertEqual(data["days"]["2026-12-31"][0]["time"], "23:55")
        self.assertEqual(data["days"]["2027-01-01"][0]["user"], "新年快乐")
        self.assertEqual(data["unknown"], [])

    def test_multiple_sessions_same_day_are_ordered_by_time_and_located_by_session_and_pos(self):
        book = make_book([
            ("上午", [
                {"user": "早上好", "assistant": "早上好呀",
                 "sent_at": "2026-12-19T08:30:00+08:00"},
            ]),
            ("晚上", [
                {"user": "晚安", "assistant": "晚安啦",
                 "sent_at": "2026-12-19T20:10:00+08:00"},
                {"user": "再说一句", "assistant": "明天见",
                 "sent_at": "2026-12-19T20:12:00+08:00"},
            ]),
        ])
        data = snapshot(book, now=self.now)
        rows = data["days"]["2026-12-19"]
        self.assertEqual([row["user"] for row in rows], ["早上好", "晚安", "再说一句"])
        self.assertEqual([row["session"] for row in rows], [1, 2, 2])
        self.assertEqual([row["title"] for row in rows], ["上午", "晚上", "晚上"])
        first = rows[0]
        self.assertEqual((first["session"], first["pos"]), (1, 0))
        self.assertEqual(resolve(book, 1, 0)["assistant"], "早上好呀")
        self.assertEqual(locate(data, 2, rows[2]["pos"])["user"], "再说一句")
        self.assertIsNone(locate(data, 2, 999))
        self.assertIsNone(resolve(book, 9, 0))

    def test_missing_or_invalid_time_goes_to_unknown_without_guessing(self):
        legacy = from_old_history([
            {"role": "user", "content": "旧问题"},
            {"role": "assistant", "content": "旧回答"},
        ])
        legacy["sessions"][0]["turns"].append(
            {"pos": 2, "user": "坏时间", "assistant": "收到", "sent_at": "not-a-time",
             "replied_at": "2026-12-18T10:00:00+08:00"})
        legacy["sessions"][0]["turns"].append(
            {"pos": 3, "user": "只有回复时间", "assistant": "收到",
             "replied_at": "2026-12-18T10:00:00+08:00"})
        legacy["next_pos"] = 4
        data = snapshot(legacy, now=self.now)
        self.assertEqual(data["days"], {})
        self.assertEqual([row["user"] for row in data["unknown"]],
                         ["旧问题", "坏时间", "只有回复时间"])
        self.assertTrue(all(row["date"] is None and row["time"] == "" for row in data["unknown"]))

    def test_snapshot_is_read_only_and_deleted_turn_cannot_be_resolved(self):
        before = deepcopy(self.book)
        snapshot(self.book, now=self.now)
        self.assertEqual(self.book, before)
        removed = deepcopy(self.book)
        removed["sessions"][0]["turns"].clear()
        fresh = snapshot(removed, now=self.now)
        self.assertIsNone(resolve(removed, 1, 0))
        self.assertIsNone(locate(fresh, 1, 0))
        self.assertEqual(sorted(fresh["days"]), ["2027-01-01"])

    def test_file_snapshot_and_resolve_readonly_check_actual_history(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        path = root / "history.json"
        save_json(path, self.book)
        data = snapshot_from_file(path, now=self.now)
        self.assertEqual(data["history_file"], str(path))
        self.assertEqual(data["days"]["2026-12-31"][0]["user"], "明天答辩有点紧张")
        self.assertEqual(resolve_from_file(path, 1, 0)["assistant"], "我陪你过一遍")
        removed = deepcopy(self.book)
        removed["sessions"][0]["turns"].clear()
        save_json(path, removed)
        self.assertIsNone(resolve_from_file(path, 1, 0))
        self.assertEqual(snapshot_from_file(path, now=self.now)["days"].get("2026-12-31", []), [])
        path.write_text("{", encoding="utf-8")
        for call in (lambda: snapshot_from_file(path, now=self.now),
                     lambda: resolve_from_file(path, 2, 1)):
            with self.assertRaises(ValueError):
                call()
        path.unlink()
        for call in (lambda: snapshot_from_file(path, now=self.now),
                     lambda: resolve_from_file(path, 2, 1)):
            with self.assertRaises(FileNotFoundError):
                call()


class CalendarRoutingTests(unittest.TestCase):
    def test_exact_commands_are_local_read_only_queries(self):
        for command in ("查看相处日历", "相处日历"):
            self.assertTrue(turns.is_local(command))
            self.assertTrue(turns.is_query(command))
            self.assertEqual(turns.page_query(command), ("calendar", ""))
        self.assertIsNone(turns.page_query("查看相处日历之后再说"))
        self.assertFalse(turns.is_query("查看相处日历之后再说"))

    def test_handle_local_command_returns_current_snapshot_without_writing(self):
        book = make_book([("答辩前夜", [{"user": "紧张", "assistant": "我在",
                                           "sent_at": "2026-12-19T23:50:00+08:00"}])])
        root = Path(self.enterContext(TemporaryDirectory()))
        with patch.object(channel, "page", create=True) as page, \
             patch.object(channel, "write", create=True) as write:
            self.assertTrue(commands.handle_local_command("查看相处日历", book, None, root, None))
        write.assert_not_called()
        page.assert_called_once()
        name, data, keyword = page.call_args.args
        self.assertEqual((name, keyword), ("calendar", ""))
        self.assertEqual(data["days"]["2026-12-19"][0]["user"], "紧张")
        self.assertEqual(list(root.iterdir()), [])

    def test_online_calendar_reads_actual_history_file_not_stale_memory(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        path = root / "history.json"
        stale = make_book([("旧记忆", [{"user": "旧卡片内容", "assistant": "旧回答",
                                           "sent_at": "2026-12-19T08:00:00+08:00"}])])
        actual = make_book([("实际记录", [{"user": "现在还在", "assistant": "在的",
                                             "sent_at": "2026-12-19T09:00:00+08:00"}])])
        save_json(path, actual)
        saved = path.read_bytes()
        with patch.object(channel, "page", create=True) as page, \
             patch.object(channel, "write", create=True) as write:
            self.assertTrue(commands.handle_local_command("查看相处日历", stale, None, root, path))
        write.assert_not_called()
        name, data, keyword = page.call_args.args
        self.assertEqual((name, keyword), ("calendar", ""))
        self.assertEqual(data["history_file"], str(path))
        self.assertEqual(data["days"]["2026-12-19"][0]["user"], "现在还在")
        self.assertNotIn("旧卡片内容", str(data))
        self.assertEqual(path.read_bytes(), saved)
        path.write_text("{", encoding="utf-8")
        with patch.object(channel, "page", create=True) as page, \
             patch.object(channel, "write", create=True):
            self.assertTrue(commands.handle_local_command("查看相处日历", stale, None, root, path))
        self.assertIsNone(page.call_args.args[1])
        path.unlink()
        with patch.object(channel, "page", create=True) as page, \
             patch.object(channel, "write", create=True):
            self.assertTrue(commands.handle_local_command("查看相处日历", stale, None, root, path))
        self.assertIsNone(page.call_args.args[1])
        empty = {"version": 2, "active": 1, "next_id": 2, "next_pos": 0,
                 "sessions": [{"id": 1, "title": "对话 1", "turns": []}]}
        with patch.object(channel, "page", create=True) as page, \
             patch.object(channel, "write", create=True):
            self.assertTrue(commands.handle_local_command("查看相处日历", empty, None, root, path))
        data = page.call_args.args[1]
        self.assertEqual((data["days"], data["unknown"]), ({}, []))
        self.assertEqual(data["history_file"], str(path))

    def test_calendar_query_handles_missing_book_and_terminal_summary(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        with patch.object(channel, "page", create=True) as page:
            self.assertTrue(commands.handle_local_command("查看相处日历", None, None, root, None))
        page.assert_called_once_with("calendar", None, "")
        book = make_book([("旧对话", [{"user": "没有时间", "assistant": "嗯"}])])
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertTrue(commands.handle_local_command("查看相处日历", book, None, root, None))
        self.assertIn("日期未知", out.getvalue())
        self.assertIn("请在桌宠聊天窗", out.getvalue())


class CalendarViewTests(unittest.TestCase):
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
        face = QPixmap(32, 32)
        face.fill(Qt.transparent)
        self.panel = ChatPanel(face, (0, 0, 1))
        self.addCleanup(self.panel.deleteLater)
        self.addCleanup(self.panel.close)
        self.panel.dialogue.answered("就绪")
        self.panel.entry.setText("这条草稿先留着")
        self.sent = []
        self.panel.submitted.connect(self.sent.append)
        self.panel.show()
        self.app.processEvents()
        self.view = self.panel.calendar_view
        self.now = datetime(2026, 12, 20, 12, tzinfo=BEIJING)
        self.book = make_book([
            ("答辩准备", [
                {"user": "明天答辩有点紧张", "assistant": "我陪你过一遍",
                 "sent_at": "2026-12-19T08:30:00+08:00"},
                {"user": "跨年夜", "assistant": "新年快乐",
                 "sent_at": "2026-12-31T23:55:00+08:00",
                 "replied_at": "2027-01-01T00:05:00+08:00"},
            ]),
            ("答辩后", [
                {"user": "答辩结束啦", "assistant": "辛苦啦",
                 "sent_at": "2026-12-19T20:10:00+08:00"},
                {"user": "旧记录", "assistant": "旧回答"},
            ]),
        ])

    def display(self, book=None):
        data = snapshot(book or self.book, now=self.now)
        self.panel.show_page("calendar", data)
        self.app.processEvents()
        self.assertTrue(self.view.isVisible())
        return data

    def labels(self):
        return [label.text() for label in self.view.findChildren(QLabel) if label.isVisible()]

    def day_buttons(self):
        return {button.property("date"): button for button in self.view.findChildren(QPushButton)
                if button.isVisible() and button.objectName() == "calendarDay"}

    def entry_buttons(self):
        return [button for button in self.view.findChildren(QPushButton)
                if button.isVisible() and button.objectName() == "calendarEntry"]

    def click(self, widget):
        QTest.mouseClick(widget, Qt.LeftButton)
        self.app.processEvents()

    def assert_chat_unchanged(self):
        self.assertEqual(self.panel.entry.text(), "这条草稿先留着")
        self.assertEqual(self.panel.bubbles.count(), 0)
        self.assertEqual(self.sent, [])

    def assert_chat_intact(self):
        self.assertTrue(self.panel.entry.isVisible())
        self.assert_chat_unchanged()

    def test_month_switch_and_back_to_today(self):
        self.display()
        self.assertIn("2026年12月", self.labels())
        buttons = self.day_buttons()
        self.assertEqual(buttons["2026-12-19"].property("chats"), 2)
        self.assertEqual(buttons["2026-12-31"].property("chats"), 1)
        self.assertTrue(buttons["2026-12-20"].isChecked())
        self.assertNotIn("2027-01-01", buttons)
        self.click(self.view.next_button)
        self.assertIn("2027年1月", self.labels())
        self.assertIn("2027-01-01", self.day_buttons())
        self.click(self.view.previous_button)
        self.assertIn("2026年12月", self.labels())
        self.click(self.view.next_button)
        self.click(self.view.today_button)
        self.assertIn("2026年12月", self.labels())
        self.assertTrue(self.day_buttons()["2026-12-20"].isChecked())
        self.assert_chat_unchanged()

    def test_day_entries_span_sessions_in_time_order_and_locate_original_turn(self):
        self.display()
        buttons = self.day_buttons()
        self.click(buttons["2026-12-19"])
        self.assertIn("2026年12月19日", " ".join(self.labels()))
        entries = self.entry_buttons()
        self.assertEqual(len(entries), 2)
        texts = [" ".join(label.text() for label in entry.findChildren(QLabel)
                          if label.isVisible()) for entry in entries]
        self.assertIn("08:30", texts[0])
        self.assertIn("答辩准备", texts[0])
        self.assertIn("明天答辩有点紧张", texts[0])
        self.assertIn("20:10", texts[1])
        self.assertIn("答辩后", texts[1])
        self.assertIn("答辩结束啦", texts[1])
        self.assertEqual([entry.property("session_id") for entry in entries], [1, 2])
        self.click(entries[0])
        self.assertIn("对话原文", self.labels())
        turn_labels = " ".join(self.labels())
        self.assertNotIn("会话", turn_labels)
        self.assertNotIn("位置", turn_labels)
        self.assertIn("2026-12-19 08:30", turn_labels)
        self.assertIn("答辩准备", turn_labels)
        bubbles = [bubble for bubble in self.view.findChildren(Bubble) if bubble.isVisible()]
        self.assertEqual([bubble.toPlainText() for bubble in bubbles],
                         ["明天答辩有点紧张", "我陪你过一遍"])
        self.assertLess(bubbles[-1].geometry().bottom(), 180)
        self.click(self.view.back)
        self.assertIn("2026年12月19日", " ".join(self.labels()))
        self.assertEqual(len(self.entry_buttons()), 2)
        self.click(self.view.back)
        self.assertTrue(self.day_buttons()["2026-12-19"].isChecked())
        self.assert_chat_unchanged()
        QTest.keyClick(self.view, Qt.Key_Escape)
        self.app.processEvents()
        self.assertTrue(self.panel.entry.isVisible())
        self.assert_chat_intact()

    def test_unknown_date_bucket_is_readable_and_returns_to_calendar(self):
        self.display()
        unknown = self.view.findChild(QPushButton, "unknownDate")
        self.assertIsNotNone(unknown)
        self.assertEqual(unknown.accessibleName(), UNKNOWN_DATE)
        self.click(unknown)
        self.assertIn(UNKNOWN_DATE, self.labels())
        entries = self.entry_buttons()
        self.assertEqual(len(entries), 1)
        self.click(entries[0])
        bubbles = [bubble.toPlainText() for bubble in self.view.findChildren(Bubble) if bubble.isVisible()]
        self.assertEqual(bubbles, ["旧记录", "旧回答"])
        self.click(self.view.back)
        self.assertIn(UNKNOWN_DATE, self.labels())
        self.click(self.view.back)
        self.assertIn("2026年12月", self.labels())
        self.assert_chat_unchanged()
        self.click(self.view.back)
        self.assert_chat_intact()

    def test_empty_day_back_restores_calendar_for_month_switch_and_today(self):
        self.display()
        self.click(self.day_buttons()["2026-12-10"])
        self.assertTrue(self.view.empty.isVisible())
        self.assertEqual(self.view.empty.text(), "这一天没有聊天")
        self.click(self.view.back)
        self.assertFalse(self.view.empty.isVisible())
        self.assertEqual(len(self.day_buttons()), 31)
        self.assertIn("2026-12-19", self.day_buttons())
        self.assertTrue(self.day_buttons()["2026-12-10"].isChecked())
        self.click(self.view.next_button)
        self.assertIn("2027年1月", self.labels())
        self.assertEqual(len(self.day_buttons()), 31)
        self.assertIn("2027-01-01", self.day_buttons())
        self.click(self.view.today_button)
        self.assertIn("2026年12月", self.labels())
        self.assertIn("2026-12-20", self.day_buttons())
        self.assertTrue(self.day_buttons()["2026-12-20"].isChecked())
        self.assert_chat_unchanged()

    def test_history_file_change_and_corruption_drop_stale_cards(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        path = root / "history.json"
        save_json(path, self.book)
        self.panel.show_page("calendar", snapshot_from_file(path, now=self.now))
        self.app.processEvents()
        self.click(self.day_buttons()["2026-12-19"])
        entries = self.entry_buttons()
        self.assertEqual(len(entries), 2)
        deleted = entries[0]
        updated = deepcopy(self.book)
        updated["sessions"][0]["turns"] = [
            turn for turn in updated["sessions"][0]["turns"] if turn["pos"] != 0]
        save_json(path, updated)
        self.click(deleted)
        self.assertEqual(len(self.entry_buttons()), 1)
        self.assertIn("不存在或已被删除", " ".join(self.labels()))
        self.assertNotIn("明天答辩有点紧张", " ".join(self.labels()))
        self.assertEqual([bubble.toPlainText() for bubble in self.view.findChildren(Bubble)
                          if bubble.isVisible()], [])
        self.assert_chat_unchanged()
        remaining = self.entry_buttons()[0]
        path.write_text("{", encoding="utf-8")
        self.click(remaining)
        self.assertTrue(self.view.empty.isVisible())
        self.assertIn("无法读取聊天记录", self.view.empty.text())
        self.assertNotIn("答辩结束啦", " ".join(self.labels()))
        self.assert_chat_unchanged()
        self.click(self.view.back)
        self.assert_chat_intact()
        save_json(path, updated)
        self.panel.show_page("calendar", snapshot_from_file(path, now=self.now))
        self.app.processEvents()
        self.click(self.day_buttons()["2026-12-19"])
        entry = self.entry_buttons()[0]
        path.unlink()
        self.click(entry)
        self.assertTrue(self.view.empty.isVisible())
        self.assertIn("无法读取聊天记录", self.view.empty.text())
        self.assert_chat_unchanged()
        self.click(self.view.back)
        self.assert_chat_intact()

    def test_deleted_content_disappears_after_refresh_and_never_reappears(self):
        self.display()
        self.click(self.day_buttons()["2026-12-19"])
        self.assertEqual(len(self.entry_buttons()), 2)
        deleted = self.entry_buttons()[0]
        deleted_key = (deleted.property("session_id"), deleted.property("turn_pos"))
        updated = deepcopy(self.book)
        updated["sessions"][0]["turns"] = [
            turn for turn in updated["sessions"][0]["turns"] if turn["pos"] != deleted_key[1]]
        self.display(updated)
        self.assertEqual(self.day_buttons()["2026-12-19"].property("chats"), 1)
        self.click(self.day_buttons()["2026-12-19"])
        remaining = self.entry_buttons()
        self.assertEqual(len(remaining), 1)
        shown = " ".join(label.text() for label in remaining[0].findChildren(QLabel) if label.isVisible())
        self.assertNotIn("明天答辩有点紧张", shown)
        self.assertIn("答辩结束啦", shown)
        stale = {"session": deleted_key[0], "pos": deleted_key[1]}
        self.view.open_turn(stale)
        self.app.processEvents()
        self.assertEqual(len(self.entry_buttons()), 1)
        self.assertNotIn("明天答辩有点紧张", " ".join(self.labels()))
        updated["sessions"][1]["turns"].clear()
        self.display(updated)
        self.click(self.day_buttons()["2026-12-19"])
        self.assertTrue(self.view.empty.isVisible())
        self.assertEqual(self.view.empty.text(), "这一天没有聊天")
        self.assert_chat_unchanged()

    def test_long_day_uses_paged_entries_and_menu_preserves_draft(self):
        rows = [{"user": f"片段{i:03d}", "assistant": f"回复{i:03d}",
                 "sent_at": f"2026-12-19T09:{i % 60:02d}:00+08:00"} for i in range(self.view.PAGE + 5)]
        book = make_book([("很长的一天", rows)])
        self.panel.more.click()
        self.panel.menu.items["查看"].click()
        self.assertTrue(self.panel.menu.items["查看相处日历"].isVisible())
        self.assertEqual(self.panel.menu.items["查看相处日历"].accessibleName(), "相处日历")
        self.panel.menu.items["查看相处日历"].click()
        self.assertEqual(self.sent, ["查看相处日历"])
        self.assertFalse(self.panel.menu.isVisible())
        self.assertTrue(self.panel.entry.isVisible())
        self.assertEqual(self.panel.entry.text(), "这条草稿先留着")
        self.assertEqual(self.panel.bubbles.count(), 0)
        self.display(book)
        self.click(self.day_buttons()["2026-12-19"])
        self.assertEqual(len(self.entry_buttons()), self.view.PAGE)
        self.assertTrue(self.view.more.isVisible())
        self.click(self.view.more)
        self.app.processEvents()
        self.assertEqual(len(self.entry_buttons()), len(rows))
        self.assertFalse(self.view.more.isVisible())

    def test_unreadable_data_shows_message_and_recovers(self):
        self.panel.show_page("calendar", None)
        self.app.processEvents()
        self.assertTrue(self.view.empty.isVisible())
        self.assertEqual(self.view.empty.text(), "暂时无法读取相处日历")
        self.display()
        self.assertFalse(self.view.empty.isVisible())
        self.assertIn("2026年12月", self.labels())
        self.click(self.view.back)
        self.assert_chat_intact()


class CalendarPetTests(unittest.TestCase):
    """用临时记录和模拟模型走一遍桌宠菜单到聊天线程的查询。"""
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
        self.enterContext(patch.object(pet_desktop, "ASSETS", self.root / "assets"))
        make_look_pack(self.root)
        self.history = self.root / "history.json"
        self.enterContext(patch.object(main, "HISTORY_FILE", self.history))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / "stats.json"))
        self.enterContext(patch.object(main, "create_client", return_value=Mock()))
        self.enterContext(patch.object(main, "start_auto_update", return_value=Event()))
        self.enterContext(patch("time_system.session.clock.sync", return_value=False))
        self.enterContext(patch.object(main, "get_current_price", return_value=(None, "", None, "")))
        self.enterContext(patch("core.feedback.get_current_price", return_value=(None, "", None, "")))
        self.model = self.enterContext(
            patch.object(main, "generate_reply", return_value=("收到啦", None, [], None)))
        self.worker = ChatWorker()
        self.pet = pet_desktop.Pet(self.worker, self.root / "settings.json")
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
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def wait(self, condition):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            self.app.processEvents()
            if condition():
                return
            time.sleep(.01)
        self.fail("等待界面响应超时")

    def test_menu_browses_history_without_changing_session_draft_or_calling_model(self):
        book = make_book([
            ("答辩前夜", [{"user": "明天答辩", "assistant": "我陪你",
                           "sent_at": "2026-12-19T23:55:00+08:00"}]),
            ("当前对话", [{"user": "现在的话", "assistant": "收到啦",
                           "sent_at": "2026-12-20T09:00:00+08:00"}]),
        ])
        book["active"] = 2
        save_json(self.history, book)
        saved = self.history.read_bytes()
        self.worker.start()
        self.wait(lambda: self.panel.dialogue.online_label and not self.panel.busy)
        self.pet.show_panel()
        self.app.processEvents()
        self.panel.entry.setText("还没发出去的草稿")
        before_bubbles = [self.panel.bubbles.itemAt(i).widget().toPlainText()
                          for i in range(self.panel.bubbles.count())]
        self.panel.more.click()
        self.panel.menu.items["查看"].click()
        self.panel.menu.items["查看相处日历"].click()
        view = self.panel.calendar_view
        self.wait(lambda: view.isVisible() and not self.panel.busy)
        self.assertEqual(self.panel.entry.text(), "还没发出去的草稿")
        self.assertEqual(self.panel.bubbles.count(), len(before_bubbles))
        self.model.assert_not_called()
        self.assertEqual(self.history.read_bytes(), saved)
        self.assertEqual(load_book(self.history)["active"], 2)
        labels = " ".join(label.text() for label in view.findChildren(QLabel) if label.isVisible())
        self.assertIn("2026年12月", labels)
        day = next(button for button in view.findChildren(QPushButton)
                   if button.isVisible() and button.property("date") == "2026-12-19")
        QTest.mouseClick(day, Qt.LeftButton)
        self.app.processEvents()
        entry = next(button for button in view.findChildren(QPushButton)
                     if button.isVisible() and button.objectName() == "calendarEntry")
        QTest.mouseClick(entry, Qt.LeftButton)
        self.app.processEvents()
        bubbles = [bubble.toPlainText() for bubble in view.findChildren(Bubble) if bubble.isVisible()]
        self.assertEqual(bubbles, ["明天答辩", "我陪你"])
        self.assertEqual(self.panel.entry.text(), "还没发出去的草稿")
        self.assertEqual(self.panel.bubbles.count(), len(before_bubbles))
        self.assertEqual(self.history.read_bytes(), saved)
        self.model.assert_not_called()
        for _ in range(3):
            QTest.keyClick(view, Qt.Key_Escape)
            self.app.processEvents()
        self.wait(lambda: not view.isVisible())
        self.wait(lambda: not self.panel.busy)
        self.assertEqual(self.panel.entry.text(), "还没发出去的草稿")
        self.assertEqual(self.panel.bubbles.count(), len(before_bubbles))
        self.assertEqual(self.history.read_bytes(), saved)
        self.assertFalse(self.panel.dialogue.current)

    def test_calendar_reads_actual_file_and_reports_corruption_on_reopen(self):
        initial = make_book([("初始记忆", [{"user": "旧内容", "assistant": "旧回答",
                                             "sent_at": "2026-12-19T08:00:00+08:00"}])])
        save_json(self.history, initial)
        self.worker.start()
        self.wait(lambda: self.panel.dialogue.online_label and not self.panel.busy)
        self.pet.show_panel()
        self.app.processEvents()
        baseline = self.panel.bubbles.count()
        self.panel.entry.setText("草稿不变")
        actual = make_book([("实际文件", [{"user": "文件里的新内容", "assistant": "新回答",
                                           "sent_at": "2026-12-19T09:00:00+08:00"}])])
        save_json(self.history, actual)
        view = self.panel.calendar_view
        self.panel.more.click()
        self.panel.menu.items["查看"].click()
        self.panel.menu.items["查看相处日历"].click()
        self.wait(lambda: view.isVisible() and not self.panel.busy)
        day = next(button for button in view.findChildren(QPushButton)
                   if button.isVisible() and button.property("date") == "2026-12-19")
        QTest.mouseClick(day, Qt.LeftButton)
        self.app.processEvents()
        labels = " ".join(label.text() for label in view.findChildren(QLabel) if label.isVisible())
        self.assertIn("文件里的新内容", labels)
        self.assertNotIn("旧内容", labels)
        for _ in range(2):
            QTest.keyClick(view, Qt.Key_Escape)
            self.app.processEvents()
        self.wait(lambda: not view.isVisible())
        self.wait(lambda: not self.panel.busy)
        self.history.write_text("{", encoding="utf-8")
        self.panel.more.click()
        self.panel.menu.items["查看"].click()
        self.panel.menu.items["查看相处日历"].click()
        self.wait(lambda: view.isVisible() and not self.panel.busy)
        self.assertTrue(view.empty.isVisible())
        self.assertEqual(view.empty.text(), "暂时无法读取相处日历")
        self.assertNotIn("文件里的新内容", " ".join(label.text() for label in view.findChildren(QLabel)
                                                   if label.isVisible()))
        self.assertEqual(self.panel.entry.text(), "草稿不变")
        self.assertEqual(self.panel.bubbles.count(), baseline)
        self.model.assert_not_called()
        QTest.keyClick(view, Qt.Key_Escape)
        self.wait(lambda: not view.isVisible())
        self.wait(lambda: not self.panel.busy)
        self.assertEqual(self.panel.entry.text(), "草稿不变")
        self.assertEqual(self.panel.bubbles.count(), baseline)
        self.model.assert_not_called()


if __name__ == "__main__":
    unittest.main()
