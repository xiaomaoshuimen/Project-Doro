"""只用虚构凭据和本地响应，不联系云平台。"""
import ctypes as ct
import hashlib
import json
import os
import unittest
from unittest.mock import Mock, patch

from services import compshare


class CompShareTests(unittest.TestCase):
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
