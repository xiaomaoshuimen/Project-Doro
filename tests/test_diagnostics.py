"""日志和离线恢复测试。只使用临时目录、模拟客户端和模拟网络。"""
import io
import sys
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from openai import APIConnectionError, APIStatusError

from core import chat, model
from services import config, diagnostics


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.logs = self.root / "logs"
        self.enterContext(patch.object(chat, "HISTORY_FILE", self.root / "history.json"))
        self.out = self.enterContext(redirect_stdout(io.StringIO()))

    def test_client_initialization_failure_still_accepts_local_commands(self):
        with diagnostics.session(self.root), \
             patch.object(model, "dotenv_values", return_value=object()), \
             patch.object(chat, "start_auto_update", side_effect=RuntimeError("redacted")), \
             patch("builtins.input", side_effect=["查看时间", "运行诊断", "再见"]):
            with chat.chat_client() as client:
                self.assertIsNone(client)
                chat.chat(client)
        self.assertIn("北京时间", self.out.getvalue())
        self.assertIn("create_client()", self.out.getvalue())
        self.assertIn("core/model.py:", self.out.getvalue())
        self.assertIn("AttributeError", self.out.getvalue())
        self.assertNotIn("redacted", diagnostics.summary(self.root))
        self.assertFalse(chat.HISTORY_FILE.exists())

    def test_private_data_and_untrusted_lines_never_in_report(self):
        secret = "sk-test-SECRET-abc"
        config.update_option(self.root, "diagnostics", "level", "DEBUG")
        response = SimpleNamespace(status_code=401, request=Mock(headers={"x-test": secret}),
                                   history=[], headers={}, next_request=None)
        with diagnostics.session(self.root):
            error = APIStatusError(secret, response=response, body={"messages": [secret]})
            diagnostics.record("request", error)
            diagnostics.record("reply")
            diagnostics.record(secret)
        path = self.logs / "doro.log"
        data = path.read_text(encoding="utf8")
        self.assertNotIn(secret, data)
        self.assertNotIn(str(self.root), data)
        self.assertIn("HTTP 401", data)
        self.assertIn("[DEBUG]", data)
        with path.open("a", encoding="utf8") as stream:
            stream.write(f"2026-01-01 12:00:00 [ERROR] {secret}\n")
        self.assertNotIn(secret, str(diagnostics.inspect_logs(self.root)))
        self.assertNotIn(secret, diagnostics.summary(self.root))
        self.assertIn("HTTP 401", diagnostics.summary(self.root))

    def test_log_switch_levels_rotation_and_safe_clear(self):
        with patch.object(diagnostics, "LIMIT", 400), diagnostics.session(self.root):
            config.update_option(self.root, "diagnostics", "level", "ERROR")
            diagnostics.record("recovered")
            diagnostics.record("request")
            lines, _, _, _ = diagnostics.inspect_logs(self.root)
            self.assertFalse(any("已恢复连接" in line for line in lines))
            config.update_option(self.root, "diagnostics", "logging_enabled", False)
            diagnostics.record("startup")
            self.assertEqual(diagnostics.inspect_logs(self.root)[0], lines)
            config.update_option(self.root, "diagnostics", "logging_enabled", True)
            for _ in range(50):
                diagnostics.record("request")
            self.assertEqual({p.name for p in self.logs.iterdir()}, set(diagnostics.NAMES))
            self.assertTrue(all(p.stat().st_size <= 400 for p in self.logs.iterdir()))
            unrelated = self.logs / "other.log"
            unrelated.write_text("keep")
            diagnostics.clear(self.root)
            self.assertEqual(list(self.logs.iterdir()), [unrelated])
            diagnostics.record("request")
            self.assertIn("模型请求失败", diagnostics.summary(self.root))

    def test_disabled_at_start_does_not_create_logs(self):
        config.update_option(self.root, "diagnostics", "logging_enabled", False)
        with diagnostics.session(self.root):
            diagnostics.record("startup")
        self.assertFalse(self.logs.exists())

    def test_unwritable_log_folder_does_not_stop_local_commands(self):
        self.logs.write_text("unchanged")
        with diagnostics.session(self.root), patch("builtins.input", side_effect=["查看时间", "再见"]):
            chat.chat(None)
            self.assertIn("读写异常", diagnostics.summary(self.root))
        self.assertIn("北京时间", self.out.getvalue())
        self.assertEqual(self.logs.read_text(), "unchanged")

    def test_hook_cleanup_and_severity(self):
        previous = (sys.excepthook, threading.excepthook)
        notify = Mock()
        with self.assertRaises(RuntimeError), diagnostics.session(self.root, on_ui_error=notify):
            sys.excepthook(ValueError, ValueError("private"), None)
            threading.excepthook(SimpleNamespace(exc_type=ValueError, exc_value=ValueError(), exc_traceback=None))
            raise RuntimeError("private")
        notify.assert_called_once_with()
        self.assertEqual((sys.excepthook, threading.excepthook), previous)
        logs, last, _, _ = diagnostics.inspect_logs(self.root)
        self.assertTrue(any("界面" in line for line in logs))
        self.assertTrue(any("后台任务" in line for line in logs))
        self.assertIn("CRITICAL", last)
        self.assertNotIn("private", str(logs))

    def test_unknown_turn_failure_isolated_and_redacted(self):
        with diagnostics.session(self.root), \
             patch.object(chat, "generate_reply", side_effect=RuntimeError("sensitive content")), \
             patch("builtins.input", side_effect=["私密测试消息", "查看时间", "运行诊断", "再见"]):
            chat.chat(Mock())
        self.assertIn("北京时间", self.out.getvalue())
        self.assertIn("RuntimeError", self.out.getvalue())
        self.assertFalse(chat.HISTORY_FILE.exists())
        output = str(diagnostics.inspect_logs(self.root)) + self.out.getvalue()
        for secret in ("私密测试消息", "sensitive content"):
            self.assertNotIn(secret, output)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.client = Mock()
        self.notify = Mock()
        self.link = model.Connection(self.client, self.root, self.notify)
        self.addCleanup(self.link.close)

    def test_network_recovery_never_sends_or_replays_a_chat(self):
        with patch.object(model, "Thread") as thread:
            self.link.failed(APIConnectionError(request=Mock(headers={})), self.client)
            self.assertFalse(self.link.online)
            self.assertFalse(self.link.explain())
            thread.assert_called_once()
        waiter = self.link.probe
        with patch.object(waiter, "wait", return_value=False) as wait, \
             patch.object(model, "reachable", side_effect=[OSError(), False, True]):
            self.link._recover(waiter, False)
        self.assertEqual([entry.args[0] for entry in wait.call_args_list], [15, 30, 60])
        self.assertTrue(self.link.online)
        self.notify.assert_called_with(self.link, "网络回来啦，可以接着聊了！")
        self.client.chat.completions.create.assert_not_called()

    def test_account_failures_pause_until_explicit_reload(self):
        for code in (401, 402):
            with self.subTest(code=code), patch.object(model, "Thread") as thread:
                error = APIStatusError("private", response=SimpleNamespace(
                    status_code=code, request=Mock(headers={}), history=[], headers={}, next_request=None), body=None)
                self.link.failed(error, self.link.client)
                self.assertFalse(self.link.explain())
                thread.assert_not_called()
                replacement = Mock()
                with patch.object(model, "create_client", return_value=replacement):
                    self.link.reconnect()
                self.assertTrue(self.link.online)
                self.assertIs(self.link.client, replacement)
                replacement.chat.completions.create.assert_not_called()
        self.assertNotIn("private", self.out.getvalue())

    def test_close_cancels_pending_probe_and_silent_recovery_has_no_bubble(self):
        with patch.object(model, "Thread"):
            self.link.failed(APIConnectionError(request=Mock(headers={})), self.client, silent=True)
        self.assertEqual(self.out.getvalue(), "")
        probe = self.link.probe
        self.link.close()
        with patch.object(model, "reachable") as check:
            self.link._recover(probe, True)
            check.assert_not_called()
        self.assertFalse(self.link.online)

    def test_probe_performs_only_a_tls_handshake(self):
        with patch.object(model.socket, "create_connection") as connect, \
             patch.object(model.ssl, "create_default_context") as tls:
            self.assertTrue(model.reachable())
            connect.assert_called_once_with(("api.deepseek.com", 443), timeout=4)
            raw = connect.return_value.__enter__.return_value
            tls.return_value.wrap_socket.assert_called_once_with(raw, server_hostname="api.deepseek.com")
            raw.sendall.assert_not_called()
            tls.return_value.wrap_socket.return_value.__enter__.return_value.sendall.assert_not_called()
