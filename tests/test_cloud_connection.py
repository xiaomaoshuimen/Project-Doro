"""在临时目录内检查优云智算设置。凭据库和 HTTPS 均使用替身。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from services import cloud_cover, compshare, cover
from services.cloud_cover import provider


KEYS = ("trial-id", "trial-secret")
ZONES = "DescribeCompShareSupportZone"
DESCRIBE = "DescribeCompShareInstance"


def zones(zone=provider.ZONE["Zone"]):
    return json.dumps(dict(Action=ZONES + "Response", RetCode=0, ZoneInfo=[dict(Zone=zone)])).encode()


def instance(card, item):
    row = dict(**provider.ZONE, UHostId=item["id"], Name=item["name"], GpuType=card,
               GPU=1, ChargeType="Postpay", State="Stopped")
    return json.dumps(dict(Action=DESCRIBE + "Response", RetCode=0, UHostSet=[row])).encode()


class CloudConnectionTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(cover, "HOME", home))
        self.folder = home / "cloud"
        self.cancel = Event()
        self.read = self.enterContext(patch.object(compshare, "_credentials", return_value=("old-id", "old-secret")))
        self.write = self.enterContext(patch.object(compshare, "save_credentials"))
        conn = self.enterContext(patch.object(compshare, "HTTPSConnection")).return_value
        self.send = conn.request
        self.response = conn.getresponse.return_value.__enter__.return_value
        self.response.status = 200

    def bind(self, *cards):
        items = {card: dict(id=f"uhost-{card}", name=f"Doro-Cover-{card}-sample") for card in cards}
        self.folder.mkdir(exist_ok=True)
        (self.folder / "instances.json").write_text(json.dumps(items), encoding="utf-8")
        return items

    def requests(self):
        return [json.loads(c.kwargs["body"]) for c in self.send.call_args_list]

    def test_no_binding_can_save_but_does_not_enable_cloud(self):
        self.response.read.return_value = zones()
        verified = cloud_cover.check_api(KEYS, self.cancel)
        self.assertEqual(verified, {})
        self.write.assert_not_called()
        self.read.assert_not_called()
        self.write.side_effect = lambda *pair: setattr(self.read, "return_value", pair)
        cloud_cover.save_api(KEYS, verified)
        self.write.assert_called_once_with(*KEYS)
        self.assertFalse(self.folder.exists())
        self.assertFalse(cloud_cover.enabled())
        cloud_cover.check_api(None, self.cancel)
        self.read.assert_called_once_with()
        self.assertEqual([r["PublicKey"] for r in self.requests()], [KEYS[0]] * 2)

    def test_checks_only_registered_cards_with_trial_keys(self):
        for cards in [("4090",), ("3090", "4090")]:
            with self.subTest(cards=cards):
                self.send.reset_mock()
                items = self.bind(*cards)
                self.response.read.side_effect = [zones(), *(instance(c, items[c]) for c in cards)]
                self.assertEqual(cloud_cover.check_api(KEYS, self.cancel), items)
                sent = self.requests()
                self.assertEqual([r["Action"] for r in sent], [ZONES] + [DESCRIBE] * len(cards))
                self.assertEqual([r["UHostIds.0"] for r in sent[1:]], [items[c]["id"] for c in cards])
                self.assertTrue(all(r["PublicKey"] == KEYS[0] for r in sent))
                self.read.assert_not_called()
                self.write.assert_not_called()

    def test_invalid_binding_or_wrong_account_does_not_replace_keys(self):
        self.bind()
        with self.assertRaises(provider.Problem):
            cloud_cover.check_api(KEYS, self.cancel)
        self.send.assert_not_called()
        self.bind("3090")
        self.response.read.side_effect = [zones("other-zone"), zones(), b'{"RetCode":0,"UHostSet":[]}']
        for _ in range(2):
            with self.assertRaises(provider.Problem):
                cloud_cover.check_api(KEYS, self.cancel)
        self.assertEqual([r["Action"] for r in self.requests()], [ZONES, ZONES, DESCRIBE])
        self.write.assert_not_called()

    def test_cancel_before_or_during_zone_check(self):
        self.bind("3090")
        self.cancel.set()
        with self.assertRaises(InterruptedError):
            cloud_cover.check_api(KEYS, self.cancel)
        self.send.assert_not_called()
        self.cancel.clear()
        self.send.side_effect = lambda *args, **kwargs: self.cancel.set()
        self.response.read.return_value = zones()
        with self.assertRaises(InterruptedError):
            cloud_cover.check_api(KEYS, self.cancel)
        self.assertEqual([r["Action"] for r in self.requests()], [ZONES])
        self.write.assert_not_called()

    def test_save_rechecks_registration_lock_and_shutdown_receipt(self):
        old = self.bind("3090")
        current = self.bind("4090")
        with self.assertRaisesRegex(provider.Problem, "绑定"):
            cloud_cover.save_api(KEYS, old)
        with cloud_cover._exclusive(cover.HOME), self.assertRaises(provider.Problem):
            cloud_cover.save_api(KEYS, current)
        pending = self.folder / "pending.json"
        pending.write_bytes(b"pending")
        with self.assertRaisesRegex(provider.Problem, "关机"):
            cloud_cover.save_api(KEYS, current)
        self.assertEqual(pending.read_bytes(), b"pending")
        self.write.assert_not_called()
        pending.unlink()
        cloud_cover.save_api(KEYS, current)
        self.write.assert_called_once_with(*KEYS)
        self.send.assert_not_called()
