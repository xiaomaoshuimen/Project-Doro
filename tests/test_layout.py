"""两个启动入口共用一套文件位置。全部测试用临时数据或模拟服务。"""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import main
import pet
from core import chat, model
from services import billing, config, pricing, storage
from ui import desktop


class LayoutTests(unittest.TestCase):
    def test_entry_points(self):
        self.assertIs(main.main, chat.main)
        self.assertIs(pet.main, desktop.main)

    def test_code_assets_and_personal_data_are_separate(self):
        project = Path(__file__).resolve().parents[1]
        data = project / "data"
        self.assertEqual(storage.ROOT, project)
        self.assertEqual(desktop.ASSETS, project / "assets")
        self.assertNotEqual(desktop.ASSETS / "characters", data / "characters")
        self.assertEqual(chat.HISTORY_FILE, data / "history.json")
        self.assertEqual(desktop.SETTINGS, data / "pet_settings.json")
        self.assertEqual(billing.STATS_FILE, data / "usage_stats.json")
        self.assertEqual(pricing.CACHE_FILE, data / "prices_cache.json")
        self.assertEqual(pricing.PRICE_FILE, project / "services" / "prices.json")
        self.assertTrue(pricing.valid_prices(json.loads(pricing.PRICE_FILE.read_text("utf8"))[pricing.MODEL]))

    def test_env_stays_at_project_root(self):
        with patch.object(model, "dotenv_values", return_value={}) as read_config, \
             patch.object(model, "say"):
            self.assertIsNone(model.create_client())
        read_config.assert_called_once_with(storage.ROOT / ".env")

    def test_configured_key_uses_model_defaults_at_startup(self):
        with patch.object(model, "dotenv_values", return_value={"DEEPSEEK_API_KEY": "offline-test"}), \
             patch.object(model, "OpenAI") as constructor:
            self.assertIs(model.create_client(), constructor.return_value)
        constructor.assert_called_once_with(
            api_key="offline-test",
            base_url="https://api.deepseek.com",
            timeout=config.DEFAULTS["model"]["timeout"],
            max_retries=config.DEFAULTS["model"]["max_retries"],
        )

    def test_fresh_install_creates_data_on_first_save(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "data" / "history.json"
            storage.save_json(path, [])
            self.assertEqual(json.loads(path.read_text("utf8")), [])
            self.assertEqual(list(path.parent.iterdir()), [path])


class DataSessionTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory())) / "data"

    def test_other_process_cannot_open_same_folder_and_crash_releases_lock(self):
        # 子进程只操作临时目录，直接退出模拟程序未能执行清理。
        code = """
import os, sys
from pathlib import Path
from services.storage import DataSessionError, data_session
try:
    with data_session(Path(sys.argv[1])):
        os._exit(0)
except DataSessionError:
    sys.exit(2)
"""

        def attempt():
            return subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-c", code, str(self.folder)],
                cwd=storage.ROOT, timeout=10,
            ).returncode

        with storage.data_session(self.folder):
            self.assertEqual(attempt(), 2)
            with storage.data_session(self.folder.parent / "other"):
                self.assertTrue((self.folder.parent / "other").is_dir())
        self.assertEqual((self.folder / ".doro.lock").read_bytes(), b"")
        self.assertEqual(attempt(), 0)
        with storage.data_session(self.folder):
            self.assertFalse((self.folder / storage.HISTORY).exists())

    def test_session_does_not_swallow_application_errors(self):
        with self.assertRaisesRegex(OSError, "模拟写入失败"):
            with storage.data_session(self.folder):
                raise OSError("模拟写入失败")
        with storage.data_session(self.folder):
            self.assertTrue(self.folder.is_dir())

    def test_invalid_folder_stops_before_client_setup(self):
        self.folder.write_bytes(b"original")
        with patch.object(chat, "HISTORY_FILE", self.folder / storage.HISTORY), \
             patch.object(chat, "chat_client") as client, patch.object(chat, "say") as say:
            self.assertEqual(chat.main(), 1)
            self.assertIn("读写权限", say.call_args.args[0])
            client.assert_not_called()
        self.assertEqual(self.folder.read_bytes(), b"original")


class EntryPointTests(unittest.TestCase):
    """测试两个入口的启动顺序。窗口和模型均用替身，数据放在临时目录。"""
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(chat, "HISTORY_FILE", folder / storage.HISTORY))
        self.enterContext(patch.object(desktop, "SETTINGS", folder / storage.PET_SETTINGS))
        self.client = self.enterContext(patch.object(chat, "chat_client"))
        self.chat = self.enterContext(patch.object(chat, "chat"))
        self.say = self.enterContext(patch.object(chat, "say"))
        for name in ("QApplication", "QIcon", "QFont"):
            self.enterContext(patch.object(desktop, name))
        self.dialog = self.enterContext(patch.object(desktop, "QMessageBox"))
        self.instance = self.enterContext(patch.object(desktop, "single_instance"))
        self.run = self.enterContext(patch.object(desktop, "run_desktop", return_value=0))

    def test_desktop_blocks_terminal_before_any_model_or_background_work(self):
        def while_desktop_open(app, server):
            self.assertEqual(chat.main(), 1)
            self.assertIn("已有程序", self.say.call_args.args[0])
            self.client.assert_not_called()
            self.chat.assert_not_called()
            return 0

        self.run.side_effect = while_desktop_open
        self.assertEqual(desktop.main(), 0)
        self.run.assert_called_once()
        self.assertEqual(chat.main(), 0)
        self.chat.assert_called_once()

    def test_terminal_blocks_desktop_before_worker_and_can_release_it(self):
        server = Mock()
        self.instance.return_value = server

        def while_terminal_open(*args, **kwargs):
            self.assertEqual(desktop.main(), 1)
            self.assertIn("已有程序", self.dialog.warning.call_args.args[-1])
            self.run.assert_not_called()
            server.close.assert_called_once()

        self.chat.side_effect = while_terminal_open
        self.assertEqual(chat.main(), 0)
        self.chat.assert_called_once()
        self.assertEqual(desktop.main(), 0)
        self.run.assert_called_once()

    def test_second_shortcut_wakes_existing_desktop_before_lock_check(self):
        self.instance.return_value = None
        with storage.data_session(desktop.SETTINGS.parent):
            self.assertEqual(desktop.main(), 0)
        self.instance.assert_called_once()
        self.run.assert_not_called()
        self.dialog.warning.assert_not_called()


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / storage.CONFIG

    def test_first_launch_migrates_once_and_reset_only_affects_settings(self):
        legacy = {storage.PET_SETTINGS: dict(proactive=True, look="doro_four", x=101),
                  storage.PERSONALITY: dict(style="独立直率"),
                  storage.HISTORY: ["hello"], storage.MEMORIES: {"note": "test"},
                  storage.GREETING_STATS: {"count": 2}, storage.TIME_STATS: {"version": 1}}
        for name, data in legacy.items():
            storage.save_json(self.root / name, data)
        initial, warning = config.initialize(self.root)
        self.assertFalse(warning)
        self.assertNotIn("personality", initial)
        self.assertTrue(initial["initiative"]["enabled"])
        self.assertTrue(self.path.is_file())
        config.reset_config(self.root)
        self.assertEqual(config.initialize(self.root)[0], config.DEFAULTS)
        for name, data in legacy.items():
            self.assertEqual(json.loads((self.root / name).read_text("utf8")), data)

    def test_partial_settings_are_independent_and_do_not_store_secrets(self):
        value = {"model": {"timeout": 27, "api_key": "do not store"}, "extra": "ignored"}
        saved = config.save_config(value, self.root)
        self.assertEqual(saved["model"]["context_turns"], 10)
        self.assertNotIn("do not store", self.path.read_text("utf8"))
        saved["model"]["timeout"] = 55
        self.assertEqual(config.load_config(self.root)["model"]["timeout"], 27)
        self.assertEqual(config.DEFAULTS["model"]["timeout"], 15)

    def test_invalid_entries_fall_back_without_activating_paid_calls(self):
        for bad in (True, -1, 101, 0, "1", [], None):
            values = config.validate_config({"model": {"context_turns": bad, "timeout": 12}})
            self.assertEqual(values["model"]["context_turns"], 10)
            self.assertEqual(values["model"]["timeout"], 12)
        for bad in ({"daily_budget": float("nan")}, {"daily_budget": -0.1},
                    {"daily_limit": 0}, {"quiet_start": 8}, {"enabled": "yes"}):
            raw = {"initiative": {"enabled": True, **bad}}
            self.assertFalse(config.validate_config(raw)["initiative"]["enabled"])
        self.assertEqual(config.validate_config({"model": {"name": "unpriced"}})["model"]["name"],
                         pricing.MODEL)

    def test_malformed_file_is_not_overwritten_or_reenabled_from_legacy(self):
        storage.save_json(self.root / storage.PET_SETTINGS, {"proactive": True})
        self.path.write_text("{bad", encoding="utf8")
        values, warning = config.initialize(self.root)
        self.assertTrue(warning)
        self.assertFalse(values["initiative"]["enabled"])
        with self.assertRaises(ValueError):
            config.update_option(self.root, "model", "timeout", 7)
        self.assertEqual(self.path.read_text("utf8"), "{bad")

    def test_write_failure_leaves_saved_values_in_place(self):
        config.reset_config(self.root)
        with patch.object(Path, "replace", side_effect=OSError("full")), self.assertRaises(OSError):
            config.update_option(self.root, "model", "context_turns", 3)
        self.assertEqual(config.load_config(self.root), config.DEFAULTS)
        self.assertEqual(list(self.root.iterdir()), [self.path])
