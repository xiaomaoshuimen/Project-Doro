"""只操作临时目录，账户状态来自模拟的 HTTPS 响应。"""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from dotenv import dotenv_values

from services import credentials


class CredentialsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.env = self.root / ".env"
        # 只检查存储和恢复流程，单元测试可在没有 Windows 用户配置的沙箱里运行。
        self.dpapi = self.enterContext(patch.object(
            credentials, "_dpapi", side_effect=lambda data, *, decrypt: data[::-1]))
        self.https = self.enterContext(patch.object(credentials, "HTTPSConnection"))
        self.connection = self.https.return_value
        self.response = self.connection.getresponse.return_value.__enter__.return_value

    @patch.object(credentials, "WINDOWS", True)
    def test_first_save_is_compatible_with_chat(self):
        self.assertEqual(credentials.read_key(self.root), "")
        self.assertFalse(self.env.exists())
        credentials.save_key(self.root, "sk-test_A")
        self.assertEqual(credentials.read_key(self.root), "sk-test_A")
        raw = dotenv_values(self.env)["DEEPSEEK_API_KEY"]
        self.assertTrue(raw.startswith("dpapi:"))
        self.assertNotIn("sk-test_A", raw)
        self.assertEqual(credentials.decode_key(raw), "sk-test_A")
        self.dpapi.assert_any_call(b"sk-test_A", decrypt=False)
        self.dpapi.assert_any_call(b"A_tset-ks", decrypt=True)
        self.assertEqual(list(self.root.iterdir()), [self.env])
        self.https.assert_not_called()

    @patch.object(credentials, "WINDOWS", True)
    def test_plaintext_is_read_without_rewriting_and_encryption_failure_is_safe(self):
        original = b"DEEPSEEK_API_KEY=sk-legacy\n"
        self.env.write_bytes(original)
        self.assertEqual(credentials.read_key(self.root), "sk-legacy")
        self.assertEqual(credentials.decode_key(None), "")
        self.dpapi.assert_not_called()
        self.dpapi.side_effect = OSError("provider unavailable")
        with self.assertRaises(OSError):
            credentials.save_key(self.root, "sk-next")
        self.assertEqual(self.env.read_bytes(), original)
        self.assertEqual(list(self.root.iterdir()), [self.env])

    @patch.object(credentials, "WINDOWS", True)
    def test_protected_value_never_becomes_a_key_on_error(self):
        credentials.save_key(self.root, "sk-next")
        raw = dotenv_values(self.env)["DEEPSEEK_API_KEY"]
        self.dpapi.side_effect = OSError("wrong user")
        self.assertEqual(credentials.read_key(self.root), "")
        self.assertEqual(credentials.decode_key(raw), "")
        self.assertEqual(credentials.decode_key("dpapi:bad data"), "")
        with patch.object(credentials, "WINDOWS", False):
            self.assertEqual(credentials.decode_key(raw), "")
        self.https.assert_not_called()

    @patch.object(credentials, "WINDOWS", False)
    def test_replace_preserves_unrelated_content_and_removes_old_keys(self):
        other = '# 备注\r\nNOTE="abc\r\nDEEPSEEK_API_KEY=example"\r\n\r\n'
        source = other + "export DEEPSEEK_API_KEY='old'\r\n  DEEPSEEK_API_KEY=duplicate\r\nOTHER=1"
        self.env.write_bytes(source.encode())
        credentials.save_key(self.root, "sk-next")
        self.assertEqual(self.env.read_bytes(), (other + "DEEPSEEK_API_KEY=sk-next\r\nOTHER=1").encode())
        self.env.write_bytes(b"OTHER=1")
        credentials.save_key(self.root, "sk-next")
        self.assertEqual(dotenv_values(self.env)["OTHER"], "1")

    def test_invalid_values_not_sent_or_written(self):
        self.env.write_bytes(b"DEEPSEEK_API_KEY=${OTHER}")
        self.assertEqual(credentials.read_key(self.root), "")
        for key in ("", "a b", "a\nX=bad", "'quoted'", "${OTHER}", "bad\0", "bad\r", "a" * 513):
            with self.subTest(key=key):
                self.assertTrue(credentials.validate_key(key))
                with self.assertRaises(ValueError):
                    credentials.save_key(self.root, key)
        self.https.assert_not_called()
        self.assertEqual(self.env.read_bytes(), b"DEEPSEEK_API_KEY=${OTHER}")

    @patch.object(credentials, "WINDOWS", True)
    def test_old_windows_text_file_does_not_keep_a_plaintext_duplicate(self):
        self.env.write_text("DEEPSEEK_API_KEY=previous\n", encoding="utf-8-sig")
        self.assertEqual(credentials.read_key(self.root), "previous")
        credentials.save_key(self.root, "replacement")
        self.assertNotIn(b"previous", self.env.read_bytes())
        self.assertEqual(credentials.decode_key(dotenv_values(self.env)[credentials.NAME]), "replacement")

    def test_file_error_leaves_old_file_and_no_temporary_key(self):
        self.env.write_bytes(b"OTHER=1")
        with patch.object(Path, "replace", side_effect=PermissionError), self.assertRaises(OSError):
            credentials.save_key(self.root, "sk-next")
        self.assertEqual(self.env.read_bytes(), b"OTHER=1")
        self.assertEqual(list(self.root.iterdir()), [self.env])
        self.env.write_bytes(b"WRONG='unterminated")
        with self.assertRaises(ValueError):
            credentials.save_key(self.root, "sk-next")
        self.assertEqual(self.env.read_bytes(), b"WRONG='unterminated")

    def test_only_one_balance_request(self):
        self.response.status = 200
        self.response.read.return_value = b'{"is_available":true}'
        self.assertEqual(credentials.validate_key("sk-test"), "")
        self.https.assert_called_once_with("api.deepseek.com", timeout=8)
        self.connection.request.assert_called_once_with(
            "GET", "/user/balance", headers={"Authorization": "Bearer sk-test"})
        self.connection.close.assert_called_once()
        self.assertFalse(self.env.exists())

    def test_unavailable_account_invalid_response_and_network_errors(self):
        self.response.status = 200
        for payload, message in [(b'{"is_available":false}', "余额"),
                                 (b'{"is_available":"false"}', "账户状态"),
                                 (b'not-json', "账户状态")]:
            self.response.read.return_value = payload
            self.assertIn(message, credentials.validate_key("sk-test"))
        for status, message in [(401, "无效"), (402, "余额"), (429, "频繁"),
                                (503, "服务"), (302, "账户状态")]:
            self.response.status = status
            self.assertIn(message, credentials.validate_key("sk-test"))
        self.connection.request.side_effect = TimeoutError("sk-secret")
        result = credentials.validate_key("sk-secret")
        self.assertIn("网络", result)
        self.assertNotIn("sk-secret", result)


if __name__ == "__main__":
    unittest.main()
