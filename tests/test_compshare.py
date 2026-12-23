"""只用虚构凭据和本地响应，不联系云平台。"""
import ctypes as ct
import hashlib
import json
import os
import unittest
from unittest.mock import Mock, patch

from services import compshare


class CompShareTests(unittest.TestCase):
    def test_key_check_is_local_and_never_quotes_values(self):
        with patch.object(compshare, "_vault") as vault, patch.object(compshare, "HTTPSConnection") as connect:
            self.assertEqual(compshare.check_keys("  sample-id\t", " sample+/=\n"), ("sample-id", "sample+/="))
            for invalid in (None, 123, "", " \t", "private key", "private\nkey", "private\0", "私人", "x" * 1025):
                for keys in ((invalid, "sample-secret"), ("sample-id", invalid)):
                    with self.assertRaises(compshare.ConnectionCheckError) as exc:
                        compshare.save_credentials(*keys)
                    self.assertNotIn("sample", str(exc.exception))
                    self.assertNotIn("private", str(exc.exception))
            vault.assert_not_called()
            connect.assert_not_called()

    def test_temporary_keys_are_not_saved_or_forwarded(self):
        keys = (" trial-id ", "trial-secret")
        with patch.object(compshare, "_vault") as vault, patch.object(compshare, "HTTPSConnection") as connect:
            conn = connect.return_value
            response = conn.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = json.dumps({
                "Action": "DescribeCompShareSupportZoneResponse", "RetCode": 0,
                "ZoneInfo": [{"Zone": "cn-sh2-02"}],
            }).encode()
            self.assertEqual(compshare.support_zones(credentials=keys), ["cn-sh2-02"])
            fields = json.loads(conn.request.call_args.kwargs["body"])
            self.assertEqual(fields, {
                "Action": "DescribeCompShareSupportZone", "PublicKey": "trial-id",
                "Signature": hashlib.sha1(
                    b"ActionDescribeCompShareSupportZonePublicKeytrial-idtrial-secret").hexdigest(),
            })
            for invalid in ((), "ab", ("", "trial-secret"), ("trial-id",), ("trial-id", "wrong key")):
                with self.assertRaises(compshare.ConnectionCheckError):
                    compshare.support_zones(credentials=invalid)
            with self.assertRaises(compshare.ConnectionCheckError):
                compshare.request("Unsupported", credentials=keys)
            with self.assertRaises(compshare.ConnectionCheckError):
                compshare.request("GetProjectList", credentials=keys, PublicKey="other")
            connect.assert_called_once()
            vault.assert_not_called()

    def test_only_signed_zone_query(self):
        with patch.object(compshare, "_credentials", return_value=("test-id", "test-secret")), \
                patch.object(compshare, "HTTPSConnection") as connect:
            conn = connect.return_value
            response = conn.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = json.dumps({
                "Action": "DescribeCompShareSupportZoneResponse", "RetCode": 0,
                "ZoneInfo": [{"Zone": "cn-sh2-02"}],
            }).encode()
            self.assertEqual(compshare.support_zones(), ["cn-sh2-02"])
            connect.assert_called_once_with("api.compshare.cn", timeout=12)
            conn.request.assert_called_once()
            self.assertEqual(conn.request.call_args.args, ("POST", "/"))
            body = json.loads(conn.request.call_args.kwargs["body"])
            self.assertEqual(body, {
                "Action": "DescribeCompShareSupportZone", "PublicKey": "test-id",
                "Signature": hashlib.sha1(
                    b"ActionDescribeCompShareSupportZonePublicKeytest-idtest-secret").hexdigest(),
            })
            conn.close.assert_called_once()

    def test_fail_closed_without_credentials(self):
        with patch.object(compshare, "_credentials", side_effect=compshare.ConnectionCheckError), \
                patch.object(compshare, "HTTPSConnection") as connect:
            with self.assertRaises(compshare.ConnectionCheckError):
                compshare.support_zones()
            connect.assert_not_called()

    def test_bad_or_redirected_response_does_not_echo_or_retry(self):
        for status, body in ((302, b""), (401, b'{"RetCode":171,"Message":"private"}'),
                             (200, b'{"RetCode":0,"ZoneInfo":[]}'), (200, b"private"),
                             (200, b'{"RetCode":false}'), (200, b"a" * 65537)):
            with self.subTest(status=status), \
                    patch.object(compshare, "_credentials", return_value=("fake", "private")), \
                    patch.object(compshare, "HTTPSConnection") as connect:
                conn = connect.return_value
                response = conn.getresponse.return_value.__enter__.return_value
                response.status = status
                response.read.return_value = body
                with self.assertRaises(compshare.ConnectionCheckError) as error:
                    compshare.support_zones()
                self.assertNotIn("private", str(error.exception))
                conn.request.assert_called_once()

    @unittest.skipUnless(os.name == "nt", "使用 Windows 凭据结构")
    def test_pasted_tab_fallback_and_access_denied(self):
        api = Mock()
        with patch.object(ct, "WinDLL", return_value=api), patch.object(ct, "get_last_error") as get_error:
            api.CredReadW.return_value = False
            for code, targets in [(1168, ["Doro.CompShare", "\tDoro.CompShare"]),
                                  (5, ["Doro.CompShare"])]:
                get_error.return_value = code
                api.CredReadW.reset_mock()
                with self.assertRaises(compshare.ConnectionCheckError):
                    compshare._credentials()
                self.assertEqual([c.args[0] for c in api.CredReadW.call_args_list], targets)
                self.assertTrue(all(c.args[1] == 1 for c in api.CredReadW.call_args_list))

    @unittest.skipUnless(os.name == "nt", "使用 Windows 凭据结构")
    def test_configured_checks_existence_including_legacy_without_decoding(self):
        api = Mock()
        blob = ct.create_string_buffer(b"x")  # 故意提供无法按 UTF-16 解码的单字节数据
        stored = compshare._Credential(CredentialBlob=ct.addressof(blob), CredentialBlobSize=1)

        def read(target, kind, flags, output):
            if target == "Doro.CompShare":
                return False
            ct.cast(output, ct.POINTER(ct.POINTER(compshare._Credential)))[0] = ct.pointer(stored)
            return True

        with patch.object(ct, "WinDLL", return_value=api), patch.object(ct, "get_last_error") as code:
            api.CredReadW.return_value = False
            code.return_value = 5
            with self.assertRaises(compshare.ConnectionCheckError):
                compshare.configured()
            code.return_value = 1168
            self.assertFalse(compshare.configured())
            api.CredFree.assert_not_called()
            api.CredReadW.side_effect = read
            self.assertTrue(compshare.configured())
            self.assertEqual(blob.raw, b"\0\0")
            api.CredFree.assert_called_once()
            api.CredWriteW.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "使用 Windows 凭据结构")
    def test_windows_read_scrubs_secret_on_success_and_failure(self):
        api = Mock()

        def read(target, kind, flags, output):
            self.assertEqual((target, kind, flags), ("Doro.CompShare", 1, 0))
            ct.cast(output, ct.POINTER(ct.POINTER(compshare._Credential)))[0] = ct.pointer(stored)
            return True

        api.CredReadW.side_effect = read
        with patch.object(ct, "WinDLL", return_value=api):
            for raw in ("fake-secret\0".encode("utf-16-le"), b"x"):
                blob = ct.create_string_buffer(raw)
                stored = compshare._Credential(CredentialBlob=ct.addressof(blob), CredentialBlobSize=len(raw),
                                               UserName="fake-id")
                if len(raw) == 1:
                    with self.assertRaises(compshare.ConnectionCheckError):
                        compshare._credentials()
                else:
                    self.assertEqual(compshare._credentials(), ("fake-id", "fake-secret"))
                self.assertEqual(blob.raw, bytes(len(blob)))
            self.assertEqual(api.CredFree.call_count, 2)

    @unittest.skipUnless(os.name == "nt", "使用 Windows 凭据结构")
    def test_windows_write_with_scrubbed_buffers(self):
        api = Mock()
        buffers = []
        allocate = ct.create_unicode_buffer

        def capture(value):
            buffers.append(allocate(value))
            return buffers[-1]

        def write(pointer, flags):
            entry = pointer._obj
            self.assertEqual((entry.TargetName, entry.Type, entry.Persist, flags), ("Doro.CompShare", 1, 2, 0))
            self.assertEqual(entry.UserName, "fake-id")
            self.assertEqual(ct.string_at(entry.CredentialBlob, entry.CredentialBlobSize),
                             "fake-secret".encode("utf-16-le"))
            return success

        api.CredWriteW.side_effect = write
        with patch.object(ct, "WinDLL", return_value=api), patch.object(ct, "get_last_error", return_value=5), \
                patch.object(ct, "create_unicode_buffer", side_effect=capture):
            for success in (True, False):
                buffers.clear()
                if success:
                    compshare.save_credentials("  fake-id  ", "fake-secret\n")
                else:
                    with self.assertRaises(compshare.ConnectionCheckError) as exc:
                        compshare.save_credentials("fake-id", "fake-secret")
                    self.assertNotIn("fake", str(exc.exception))
                self.assertEqual(len(buffers), 2)
                self.assertTrue(all(b[:] == "\0" * len(b) for b in buffers))
            api.CredReadW.assert_not_called()
            api.CredDeleteW.assert_not_called()
            self.assertEqual(api.CredWriteW.call_count, 2)
