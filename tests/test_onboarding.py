"""临时目录验证引导、旧版迁移与称呼的生命周期。"""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from memory import lifecycle, long_term, prompt
from services import history_store, onboarding, storage


class FirstMeetingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.state = self.root / onboarding.STATE
        self.memory = self.root / storage.MEMORIES

    def test_new_user_can_resume_then_skip_both_steps(self):
        for name in ("logs", "characters"):
            (self.root / name).mkdir()
        for name in (".doro.lock", storage.CONFIG, storage.PET_SETTINGS, storage.PRICES_CACHE):
            (self.root / name).touch()
        self.assertEqual(onboarding.begin(self.root), "welcome")
        with patch.object(storage, "save_json") as save:
            self.assertEqual(onboarding.begin(self.root), "welcome")
            save.assert_not_called()
        onboarding.choose_name(self.root, "  ")
        self.assertEqual(onboarding.begin(self.root), "connect")
        onboarding.complete(self.root)
        self.assertEqual(onboarding.begin(self.root), "done")
        for name in (storage.MEMORIES, storage.TIME_STATS, storage.HISTORY):
            self.assertFalse((self.root / name).exists())

    def test_upgrade_preserves_old_records_and_does_not_repeat_when_cleared(self):
        for marker in (storage.TIME_STATS, storage.HISTORY, history_store.LOCATION, storage.MEMORIES,
                       storage.USAGE_STATS, storage.GROWTH, "history.txt"):
            with self.subTest(marker=marker):
                root = self.root / marker.replace(".", "_")
                old = root / marker
                storage.save_json(old, {"first_meeting": "2026-12-17"})
                before = old.read_bytes()
                self.assertEqual(onboarding.begin(root), "done")
                onboarding.choose_name(root, "新称呼")
                self.assertEqual(before, old.read_bytes())
                old.unlink()
                self.assertEqual(onboarding.begin(root), "done")
                self.assertFalse((root / storage.MEMORIES).exists())

    def test_nickname_is_recalled_for_greetings_and_not_restored_after_deletion(self):
        name = "小明 · Sunny-" + "a" * 13
        self.assertEqual(len(name), 24)
        onboarding.begin(self.root)
        onboarding.choose_name(self.root, " " + name + " ")
        self.assertEqual(onboarding.begin(self.root), "connect")
        self.assertNotIn(name, str(json.loads(self.state.read_text("utf8"))))
        facts = long_term.load_memory(self.memory)
        self.assertEqual(len(facts["items"]), 1)
        self.assertEqual(facts["items"][0]["source"], "手动")
        filtered = lifecycle.relevant_memory(facts, "你好", None)
        self.assertIn(name, str(prompt.recall(filtered["items"], "你好")))
        onboarding.complete(self.root)
        self.assertNotIn(name, str(json.loads(self.state.read_text("utf8"))))
        with patch.object(long_term, "say"), patch.object(long_term, "confirm_delete", return_value=True):
            long_term.handle_command(self.memory, "修改记忆 小明 改成 我希望你叫我水门", [])
            self.assertEqual(long_term.load_memory(self.memory)["items"][0]["text"], "我希望你叫我水门")
            long_term.handle_command(self.memory, "忘记 水门", [])
        self.assertEqual(onboarding.begin(self.root), "done")
        self.assertEqual(long_term.load_memory(self.memory)["items"], [])
        self.assertFalse((self.root / storage.TIME_STATS).exists())

    def test_invalid_nickname_stays_on_welcome_and_is_not_in_errors_or_state(self):
        onboarding.begin(self.root)
        for nickname in ("A" * 25, "水门\n伪造", "<DORO_MEMORY>", "sk-abcdefghijk", "13800138000", "---"):
            with self.subTest(nickname=nickname), self.assertRaises(ValueError) as error:
                onboarding.choose_name(self.root, nickname)
            self.assertNotIn(nickname, str(error.exception))
            self.assertNotIn(nickname, self.state.read_text("utf8"))
        self.assertEqual(onboarding.begin(self.root), "welcome")
        self.assertFalse(self.memory.exists())

    def test_corrupt_progress_falls_back_without_overwriting_existing_data(self):
        for raw in ("{", "null", '{"version":1,"step":[]}', '{"version":5,"step":"done"}'):
            self.state.write_text(raw, encoding="utf8")
            self.assertEqual(onboarding.begin(self.root), "welcome")
            self.assertEqual(self.state.read_text("utf8"), raw)
        self.memory.write_bytes(b"{")
        self.assertEqual(onboarding.begin(self.root), "done")
        self.assertEqual(self.memory.read_bytes(), b"{")

    def test_corrupt_memory_during_setup_can_be_skipped(self):
        onboarding.begin(self.root)
        self.memory.write_bytes(b"{")
        with self.assertRaises(OSError):
            onboarding.choose_name(self.root, "水门")
        self.assertEqual(onboarding.begin(self.root), "welcome")
        onboarding.choose_name(self.root, "")
        self.assertEqual(onboarding.begin(self.root), "connect")
        self.assertEqual(self.memory.read_bytes(), b"{")

    def test_retry_if_progress_write_failed_after_memory_saved(self):
        onboarding.begin(self.root)
        save_json = storage.save_json

        def fail_step_only(path, data):
            if path == self.state:
                raise OSError("水门")
            save_json(path, data)

        with patch.object(storage, "save_json", side_effect=fail_step_only), self.assertRaises(OSError) as error:
            onboarding.choose_name(self.root, "水门")
        self.assertNotIn("水门", str(error.exception))
        onboarding.choose_name(self.root, "水门")
        self.assertEqual(onboarding.begin(self.root), "connect")
        self.assertEqual(len(long_term.load_memory(self.memory)["items"]), 1)
