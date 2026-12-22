"""仅使用临时会话与虚构成品引用；无需播放器、网络或真实录音。"""
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from core import commands
from core.interaction import channel
from memory import chat_commands, conversations as history
from services import history_store, storage


def card(title="晴天", pos=0):
    ref = {"folder": "Doro-晴天-20261201-120000-abcde123", "mp3": "Doro-晴天.mp3", "sha256": "a" * 64}
    return {"id": uuid4().hex, "pos": pos, "title": title, "detail": "整首", "ref": ref}


class SongHistoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.path = self.root / storage.HISTORY
        self.book = history.load_book(self.path)
        self.output = []
        self.enterContext(patch.object(channel, "write", self.output.append, create=True))
        self.page = self.enterContext(patch.object(channel, "page", create=True))

    def text(self, message="你好", reply="嗨"):
        now = datetime(2026, 12, 1, 18)
        self.assertTrue(history.append_turn(self.path, self.book, message, reply, self.book["next_pos"],
                                            sent_at=now, replied_at=now))

    def command(self, text, answer="确认删除"):
        with patch.object(channel, "read", create=True, return_value=answer):
            self.assertTrue(chat_commands.handle_chat_command(self.path, self.book, text))

    def test_cards_keep_original_place_and_never_take_text_positions(self):
        self.text()
        first, second = card("第一首", 2), card("第二首", 2)
        self.text("再聊聊", "好呀")
        original = history.messages(self.book)
        for item in (first, second, card("最早的一首"), card("最后一首", 4), first):
            self.assertTrue(history.save_song_card(self.path, self.book, 1, item))
        book = history.load_book(self.path)
        self.assertEqual(book["next_pos"], 4)
        self.assertEqual(history.messages(book), original)
        self.assertEqual(history.context(book, {"start": 0}, 2), original)
        self.assertEqual(history.get_last_message(original), "再聊聊")
        records = history.display_records(book)
        self.assertEqual([row["content"] for row in records],
                         ["最早的一首", "你好", "嗨", "第一首", "第二首", "再聊聊", "好呀", "最后一首"])
        self.assertEqual(records[3], {"role": "song", "content": "第一首", "song": first})
        records[3]["song"]["ref"]["folder"] = "改动快照"
        self.assertEqual(book, history.load_book(self.path))
        commands.show_page(("history", ""), book, self.root)
        self.page.assert_called_once_with("history", history.display_records(book), "")

    def test_switch_late_results_delete_session_and_clear_all(self):
        self.command("新建对话")
        saved = card()
        self.assertTrue(history.save_song_card(self.path, self.book, 1, saved))
        self.assertEqual(history.display_records(self.book), [])
        row = chat_commands.session_rows(self.book)[1]
        self.assertIn(saved["title"], row["title"])
        self.assertIn(saved["title"], row["last"])
        self.command("切换对话 1")
        records = history.display_records(self.book)
        self.page.assert_called_with("chat", records, "")
        self.command("切换对话 2")
        self.command("删除对话 2")
        self.page.assert_called_with("session_removed", (chat_commands.session_rows(self.book), records), "")
        self.assertFalse(history.save_song_card(self.path, self.book, 2, card()))
        self.command("清空全部聊天记录")
        self.assertNotIn("song_cards", self.path.read_text(encoding="utf-8"))
        self.assertFalse(history.save_song_card(self.path, self.book, 1, saved))

    def test_numbered_and_recent_deletes_leave_cards_until_confirmed_clear(self):
        cleared = self.enterContext(patch.object(channel, "history_cleared", create=True))
        self.assertTrue(history.save_song_card(self.path, self.book, 1, card()))
        self.text()
        self.command("查看聊天记录")
        self.assertIn("  [1] 你：你好", self.output)
        self.assertNotIn("Doro-晴天.mp3", str(self.output))
        self.command("删除消息 1")
        self.assertEqual([r["content"] for r in history.display_records(self.book)], ["晴天", "嗨"])
        self.command("删除最近 1 轮")
        self.assertEqual(history.messages(self.book), [])
        before = self.path.read_bytes()
        self.command("清空当前对话", "取消")
        self.assertIn("1 张歌曲卡片", str(self.output))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(len(history.display_records(self.book)), 1)
        cleared.assert_not_called()
        self.command("清空当前对话")
        cleared.assert_called_once_with(1)
        self.assertEqual(history.display_records(history.load_book(self.path)), [])
        self.assertEqual(self.book["next_pos"], 2)

    def test_untrusted_cards_are_skipped_without_damaging_existing_messages(self):
        self.text()
        good = card()
        bad = [None, [], {}, dict(good, pos=True), dict(good, pos=-1), dict(good, pos=3),
               dict(good, title=""), dict(good, id=None), dict(good, detail="a\nb"),
               dict(good, url="https://example.org"), dict(good, ref=None)]
        for key, value in (("folder", ".."), ("folder", "C:outside"), ("mp3", r"..\other.mp3"),
                           ("mp3", "track.mp3:alternate"), ("mp3", ["file.mp3"]), ("sha256", "oops")):
            bad.append(dict(good, ref={**good["ref"], key: value}))
        for item in bad:
            self.assertFalse(history.save_song_card(self.path, self.book, 1, item))
        for broken in ("无效", bad + [good]):
            history.current(self.book)["song_cards"] = broken
            storage.save_json(self.path, self.book)
            raw = self.path.read_bytes()
            self.book = history.load_book(self.path)
            records = history.display_records(self.book)
            self.assertEqual(len(records), 2 if isinstance(broken, str) else 3)
            self.assertEqual(records[-2:], history.messages(self.book))
            self.assertEqual(self.path.read_bytes(), raw)
        self.text("仍可写入", "嗯")

    def test_legacy_relocation_and_conflict_do_not_overwrite_other_writes(self):
        storage.save_json(self.path, [{"role": "user", "content": "旧消息"}])
        self.book = history.load_book(self.path)
        self.assertTrue(history.save_song_card(self.path, self.book, 1, card(pos=1)))
        folder = self.root / "迁移"
        folder.mkdir()
        moved = history_store.relocate(self.root, folder)
        self.assertEqual(history.load_book(moved), self.book)
        elsewhere = history.load_book(moved)
        self.assertTrue(history.save_song_card(moved, elsewhere, 1, card("外部修改", 1)))
        self.assertFalse(history.save_song_card(moved, self.book, 1, card("不应保存", 1)))
        self.assertEqual(history.load_book(moved), elsewhere)
        self.assertEqual(history.load_book(self.path), self.book)
