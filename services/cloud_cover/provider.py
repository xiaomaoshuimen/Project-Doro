"""只操作已登记的优云智算专用实例。不新购、不销毁、不给别的实例发命令。"""
import base64
import json
import re
import time
from pathlib import Path

from services.compshare import request

ZONE = {"Region": "cn-wlcb", "Zone": "cn-wlcb-01"}
RATES = {"3090": 1.19, "4090": 2.37}
IMAGE = "cuda128_torch291_py312"
SECONDS = 23 * 60
ALERT = "还没确认云端关机，请立即打开优云智算控制台核对 Doro 专用实例。"


class Problem(ValueError):
    """可展示的说明。不得包含供应商的原始响应。"""


def machines(home):
    path = home / "cloud" / "instances.json"
    try:
        items = json.loads(path.read_text("utf-8-sig"))
        if not isinstance(items, dict) or not items or items.keys() - RATES.keys():
            raise ValueError
        for card, item in items.items():
            if (not re.fullmatch(r"[a-z0-9-]{8,56}", item["id"])
                    or not re.fullmatch(rf"Doro-(?:AB15|Cover)-{card}-[a-zA-Z0-9]{{6,32}}", item["name"])):
                raise ValueError
        return items
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        raise Problem("请先检查 Doro 的云端实例绑定文件。") from None


def _write(path: Path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _valid_price(number, card):
    return type(number) in (int, float) and 0 < number <= RATES[card]


class Machine:
    def __init__(self, home, card, item):
        self.pending = home / "cloud" / "pending.json"
        self.card = card
        self.id, self.name = item["id"], item["name"]
        self.row = {}
        self.lease = {}
        self.cleanup_pending = False

    def describe(self, *, credentials=None):
        response = request("DescribeCompShareInstance", credentials=credentials,
                           **ZONE, **{"UHostIds.0": self.id})
        rows = [r for r in response.get("UHostSet", []) if r.get("UHostId") == self.id]
        if len(rows) != 1:
            raise Problem("找不到已绑定的云端实例，请检查账号和实例是否仍可用。")
        row = rows[0]
        if (row.get("Name") != self.name or row.get("GpuType") != self.card or row.get("GPU") != 1
                or row.get("ChargeType") != "Postpay" or row.get("IsSpot")
                or any(row.get(k) != v for k, v in ZONE.items())):
            raise Problem("云端实例和已登记的配置不一致，已停止操作。")
        return row

    def available(self):
        row = self.describe()
        if row.get("State") != "Stopped":
            raise Problem("专用实例已经在使用中，Doro 不会接管或关闭它。")
        disks = row.get("DiskSet", [])
        if (row.get("CPU") != 16 or row.get("Memory") != 65536 or row.get("TotalVolumeSpace")
                or row.get("CompShareImageName") != IMAGE or not row.get("CompShareImageId")
                or len(disks) != 1 or disks[0].get("DiskType") != "CLOUD_SSD"
                or disks[0].get("Size") != 100 or str(disks[0].get("IsBoot")).lower() != "true"):
            raise Problem("专用实例的镜像、规格或磁盘已变化，请先核对。")
        opts = dict(**ZONE, GpuType=self.card, ChargeType="Postpay",
                    CompShareImageId=row["CompShareImageId"])
        opts.update({"Disks.0.IsBoot": "true", "Disks.0.Size": 100, "Disks.0.Type": "CLOUD_SSD"})
        specs = request("CheckCompShareResourceCapacity", **opts, MachineType="G",
                        MinimalCpuPlatform="Auto").get("Specs")
        if not isinstance(specs, list) or not specs:
            raise Problem("没有查到可靠的显卡库存，未开机。")
        matched = [s.get("ResourceEnough") for s in specs
                   if (s.get("Gpu"), s.get("Cpu"), s.get("Mem")) == (1, 16, 64)]
        if not matched or any(type(x) is not bool for x in matched):
            raise Problem("无法确认专用实例的显卡库存，未开机。")
        if not any(matched):
            return False
        prices = request("GetCompShareInstancePrice", **opts, CPU=16, GPU=1, Memory=65536,
                         Quantity=1).get("PriceDetails", [])
        fee = next((p for p in prices if p.get("ChargeType") == "Postpay"), {})
        if not _valid_price(fee.get("Instance"), self.card) or any(
                fee.get(k) for k in ("Disks", "SystemDisks", "CompShareImage", "Volumes")):
            raise Problem("云端报价超出设定或出现额外费用，未开机。")
        self.image = row["CompShareImageId"]
        return True

    def start(self, check):
        projects = request("GetProjectList")["ProjectSet"]
        project = next(p["ProjectId"] for p in projects if p.get("IsDefault") is True)
        old = self.describe()
        if old.get("State") != "Stopped" or old.get("CompShareImageId") != self.image:
            raise Problem("云端实例状态已变化，未开机。")
        check()
        now = int(time.time())
        deadline = now + SECONDS
        # 先写本机凭条。即使开机请求发出后响应丢失，也能找回这一次任务。
        lease = {"card": self.card, "id": self.id, "prior": old.get("StartTime", 0),
                 "begin": now, "deadline": deadline}
        _write(self.pending, lease)
        self.lease = lease
        request("StartCompShareInstance", **ZONE, UHostId=self.id)
        timer_set = False
        for attempt in range(42):
            if not timer_set:
                try:
                    request("UpdateCompShareStopScheduler", **ZONE, UHostId=self.id,
                            ProjectId=project, SchedulerStopTime=deadline)
                    timer_set = True
                except Exception:
                    if attempt >= 5:
                        raise Problem("优云智算没有接受定时关机，已停止翻唱。") from None
            check()
            time.sleep(2)
            row = self.describe()
            if row["State"] == "Running" and self.owned(row):
                if not lease.get("start"):
                    lease["start"] = row["StartTime"]
                    _write(self.pending, lease)
                if (row.get("CompShareImageId") != self.image
                        or not _valid_price(row.get("InstancePrice"), self.card)
                        or row.get("DiskPrice") or row.get("CompShareImagePrice")):
                    raise Problem("开机后的实际计费或镜像与预期不符，已停止翻唱。")
                if timer_set and int(row.get("SchedulerStopTime") or 0) == deadline:
                    self.row = row
                    return
        raise Problem("未能确认开机与定时关机状态，已停止翻唱。")

    def owned(self, row):
        started = row.get("StartTime")
        if self.lease.get("start"):
            return started == self.lease["start"]
        return (type(started) is int and started != self.lease["prior"]
                and self.lease["begin"] - 45 <= started <= self.lease["begin"] + 300)

    def stop(self):
        """无论取消、失联还是模型报错，都等待平台明确返回 Stopped。"""
        if not self.lease:
            return
        until = time.monotonic() + 100
        for attempt in range(36):
            if attempt and time.monotonic() >= until:
                break
            try:
                row = self.describe()
                if row["State"] == "Stopped":
                    # 请求刚发出时平台仍可能显示上一轮的关机状态。
                    if self.lease.get("start") or self.owned(row) or time.time() >= self.lease["begin"] + 65:
                        self.pending.unlink(missing_ok=True)
                        self.lease = {}
                        self.row = {}
                        return
                elif row["State"] == "Running" and self.owned(row):
                    request("StopCompShareInstance", **ZONE, UHostId=self.id)
            except Exception:
                pass
            time.sleep(3)
        raise Problem(ALERT)

    def _send(self, script, mode):
        encoded = base64.urlsafe_b64encode(script.encode("utf8")).rstrip(b"=").decode("ascii")
        return request("RunCompShareInstanceCommand", InstanceId=self.id, Type=mode, CommandBase64=encoded)

    def command(self, script):
        return self._send(script, "sync")["Output"]

    def submit(self, script):
        return self._send(script, "async")["TaskId"]

    def poll(self, task_id):
        return request("GetCompShareInstanceCommandResult", TaskId=task_id)


def recover(home):
    pending = home / "cloud" / "pending.json"
    if not pending.exists():
        return
    try:
        lease = json.loads(pending.read_text("utf-8"))
        card = lease["card"]
        item = machines(home)[card]
        if (lease["id"] != item["id"] or type(lease["begin"]) is not int
                or lease["deadline"] != lease["begin"] + SECONDS or "prior" not in lease):
            raise ValueError
        if "start" in lease and (type(lease["start"]) is not int
                or lease["start"] == lease["prior"]
                or not lease["begin"] - 45 <= lease["start"] <= lease["begin"] + 300):
            raise ValueError
        machine = Machine(home, card, item)
        machine.lease = lease
        machine.stop()
    except Exception:
        raise Problem(ALERT) from None


def choose(home, check, progress):
    items = machines(home)
    for card in RATES:
        if card not in items:
            continue
        check()
        machine = Machine(home, card, items[card])
        progress(9, f"正在核对 RTX {card} 的库存和费用")
        if machine.available():
            return machine
        if card == "3090" and "4090" in items:
            progress(10, "3090 暂时缺货，正在检查备用 4090")
    raise Problem("已绑定的云端显卡暂时都没库存，稍后再试吧。")
