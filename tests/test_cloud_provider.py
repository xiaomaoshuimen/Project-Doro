"""用受控时钟和假优云接口检查计费、实例归属和关机。"""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from services.cloud_cover import provider


class CloudProviderTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        folder = self.home / "cloud"
        folder.mkdir()
        self.pending = folder / "pending.json"
        # 故意把备用卡写在前面，选择顺序应取决于策略。
        items = {card: {"id": "uhost-test-" + card, "name": f"Doro-Cover-{card}-test001"}
                 for card in ("4090", "3090")}
        (folder / "instances.json").write_text(json.dumps(items), encoding="utf-8")
        self.now = 1_800_000_000
        clock = self.enterContext(patch.object(provider, "time"))
        clock.time.side_effect = clock.monotonic.side_effect = lambda: self.now
        clock.sleep.side_effect = self.advance
        self.rows = {
            card: dict(**provider.ZONE, Name=item["name"], UHostId=item["id"], State="Stopped",
                       GpuType=card, GPU=1, CPU=16, Memory=65536, ChargeType="Postpay",
                       StartTime=self.now - 600, InstancePrice=provider.RATES[card],
                       CompShareImageName=provider.IMAGE, CompShareImageId="image-test",
                       DiskSet=[dict(IsBoot=True, DiskType="CLOUD_SSD", Size=100)])
            for card, item in items.items()
        }
        self.row = self.rows["3090"]
        self.stock = dict.fromkeys(items, True)
        self.fees = {card: dict(ChargeType="Postpay", Instance=provider.RATES[card]) for card in items}
        self.check, self.progress = Mock(), Mock()
        self.operations = []
        self.stale, self.stop_failures = 0, 0
        self.lose_response = self.reject_timer = self.ignore_timer = self.ignore_stop = False
        self.enterContext(patch("services.compshare._credentials", side_effect=AssertionError("禁止读凭据")))
        self.api = self.enterContext(patch.object(provider, "request", side_effect=self.request))

    def advance(self, seconds):
        self.now += seconds

    def request(self, action, **data):
        if action == "GetProjectList":
            return {"ProjectSet": [{"IsDefault": True, "ProjectId": "test-project"}]}
        if action == "CheckCompShareResourceCapacity":
            return {"Specs": [dict(Gpu=1, Cpu=16, Mem=64, ResourceEnough=self.stock[data["GpuType"]])]}
        if action == "GetCompShareInstancePrice":
            return {"PriceDetails": [self.fees[data["GpuType"]]]}
        uid = data.get("UHostIds.0") or data.get("UHostId")
        row = next(r for r in self.rows.values() if r["UHostId"] == uid)
        if action == "DescribeCompShareInstance":
            if self.stale and row["State"] == "Running":
                self.stale -= 1
                return {"UHostSet": [self.before_boot.copy()]}
            return {"UHostSet": [row.copy()]}
        self.operations.append((action, uid))
        if action == "StartCompShareInstance":
            self.before_boot = row.copy()
            self.saved_before_boot = json.loads(self.pending.read_text(encoding="utf-8"))
            row.update(State="Running", StartTime=int(self.now))
            if self.lose_response:
                raise TimeoutError
        elif action == "UpdateCompShareStopScheduler":
            if self.reject_timer:
                raise TimeoutError
            row["SchedulerStopTime"] = data["SchedulerStopTime"] + int(self.ignore_timer)
        elif action == "StopCompShareInstance":
            if self.stop_failures:
                self.stop_failures -= 1
                raise TimeoutError
            if not self.ignore_stop:
                row["State"] = "Stopped"
        else:
            self.fail("测试期间不可调用其他云端操作")
        return {}

    def choose(self):
        return provider.choose(self.home, self.check, self.progress)

    def test_prefers_3090_and_only_uses_4090_when_unavailable(self):
        self.assertEqual(self.choose().card, "3090")
        self.stock["3090"] = False
        self.assertEqual(self.choose().card, "4090")
        self.stock["4090"] = False
        with self.assertRaises(provider.Problem):
            self.choose()
        self.assertEqual(self.operations, [])

    def test_ambiguous_inventory_or_price_does_not_trigger_fallback(self):
        self.stock["3090"] = "false"
        with self.assertRaises(provider.Problem):
            self.choose()
        self.stock["3090"] = True
        for change in (dict(Instance=1.20), dict(Instance=True), dict(Instance=0),
                       dict(Disks=.01), dict(SystemDisks=.01), dict(Volumes=.01),
                       dict(CompShareImage=.01), dict(ChargeType="Month")):
            with self.subTest(change=change), patch.dict(self.fees["3090"], change):
                with self.assertRaises(provider.Problem):
                    self.choose()
        self.stock["3090"] = False
        self.fees["4090"]["Instance"] = 2.38
        with self.assertRaises(provider.Problem):
            self.choose()
        self.assertEqual(self.operations, [])

    def test_wrong_identity_or_machine_in_use_never_taken_over(self):
        for change in (dict(Name="other"), dict(GpuType="4090"), dict(Zone="other"),
                       dict(State="Running"), dict(State="Starting"), dict(GPU=2),
                       dict(IsSpot=True), dict(CPU=32), dict(DiskSet=[])):
            with self.subTest(change=change), patch.dict(self.row, change):
                with self.assertRaises(provider.Problem):
                    self.choose()
        self.assertEqual(self.operations, [])

    def test_rechecks_state_and_cancel_before_boot(self):
        machine = self.choose()
        for change in (dict(State="Running"), dict(CompShareImageId="new")):
            with patch.dict(self.row, change), self.assertRaises(provider.Problem):
                machine.start(self.check)
        with self.assertRaises(InterruptedError):
            machine.start(Mock(side_effect=InterruptedError))
        machine.stop()
        self.assertFalse(self.pending.exists())
        self.assertEqual(self.operations, [])

    def test_lease_precedes_start_timer_confirmed_and_stop_retried(self):
        machine = self.choose()
        begin = self.now
        machine.start(self.check)
        self.assertEqual(self.saved_before_boot["prior"], self.before_boot["StartTime"])
        self.assertEqual(machine.row["SchedulerStopTime"], begin + provider.SECONDS)
        self.assertEqual(json.loads(self.pending.read_text("utf-8"))["start"], self.row["StartTime"])
        self.stop_failures = 1
        machine.stop()
        machine.stop()
        self.assertEqual(self.row["State"], "Stopped")
        self.assertEqual(self.operations.count(("StopCompShareInstance", machine.id)), 2)
        self.assertFalse(self.pending.exists())
        self.assertFalse(machine.row)

    def test_cancel_during_boot_stops_even_after_stale_stopped_response(self):
        machine = self.choose()
        self.stale = 3

        def cancel_after_start():
            if self.row["State"] == "Running":
                raise InterruptedError

        with self.assertRaises(InterruptedError):
            machine.start(cancel_after_start)
        machine.stop()
        self.assertEqual(self.row["State"], "Stopped")
        self.assertFalse(self.pending.exists())

    def test_lost_boot_response_recovered_from_disk(self):
        machine = self.choose()
        self.lose_response = True
        with self.assertRaises((TimeoutError, provider.Problem)):
            machine.start(self.check)
        self.assertTrue(self.pending.exists())
        provider.recover(self.home)
        self.assertEqual(self.row["State"], "Stopped")
        self.assertFalse(self.pending.exists())

    def test_timer_must_be_both_accepted_and_confirmed(self):
        for reject in (True, False):
            with self.subTest(reject=reject):
                self.reject_timer, self.ignore_timer = reject, not reject
                machine = self.choose()
                with self.assertRaises(provider.Problem):
                    machine.start(self.check)
                self.assertFalse(machine.row)
                machine.stop()
                self.assertEqual(self.row["State"], "Stopped")

    def test_higher_price_after_start_does_not_authorize_render(self):
        machine = self.choose()
        self.row["InstancePrice"] = 1.20
        with self.assertRaises(provider.Problem):
            machine.start(self.check)
        self.assertFalse(machine.row)
        machine.stop()
        self.assertEqual(self.row["State"], "Stopped")

    def test_unconfirmed_shutdown_keeps_lease_for_next_run(self):
        machine = self.choose()
        machine.start(self.check)
        # 即使关机请求返回成功，也要等云端真正显示 Stopped。
        self.ignore_stop = True
        with self.assertRaisesRegex(provider.Problem, "关机"):
            machine.stop()
        self.assertTrue(self.pending.exists())
        self.ignore_stop = False
        provider.recover(self.home)
        self.assertEqual(self.row["State"], "Stopped")
        self.assertFalse(self.pending.exists())

    def test_recovery_rejects_rebinding_and_a_later_manual_session(self):
        machine = self.choose()
        machine.start(self.check)
        self.operations.clear()
        old = self.pending.read_text("utf-8")
        self.pending.write_text(json.dumps(json.loads(old) | {"id": "uhost-different"}), "utf-8")
        self.api.reset_mock()
        with self.assertRaises(provider.Problem):
            provider.recover(self.home)
        self.api.assert_not_called()
        self.pending.write_text(old, "utf-8")
        self.row["StartTime"] += 3600
        with self.assertRaises(provider.Problem):
            provider.recover(self.home)
        self.assertTrue(self.pending.exists())
        self.assertEqual(self.operations, [])
        self.assertEqual(self.row["State"], "Running")
