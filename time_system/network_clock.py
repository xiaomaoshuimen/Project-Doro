"""只读取网络时间，不修改系统时钟。所有联网操作都在后台执行。"""
import secrets
import socket
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from urllib.request import Request, urlopen

BEIJING = timezone(timedelta(hours=8))
NTP_EPOCH = 2_208_988_800  # 1900 到 1970 之间的秒数
RECHECK = 30
AGREEMENT = 2
TIMEOUT = 2


def ntp_time(host):
    """向指定时间服务器发送一次请求。随机标记用来核对返回的是本次应答。"""
    marker = secrets.token_bytes(8)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(TIMEOUT)
        sock.connect((host, 123))
        start = time.monotonic()
        sock.send(b"\x23" + bytes(39) + marker)
        packet = sock.recv(512)
        delay = time.monotonic() - start

    if (len(packet) < 48 or packet[0] >> 6 == 3 or packet[0] & 7 != 4
            or (packet[0] >> 3) & 7 not in (3, 4) or not 1 <= packet[1] <= 15
            or packet[24:32] != marker or packet[40:48] == bytes(8) or delay > TIMEOUT):
        raise ValueError("无效的网络时间应答")
    stamp = int.from_bytes(packet[40:48], "big") / 2**32 - NTP_EPOCH
    if stamp < 0:  # NTP 的 32 位秒数会在 2036 年回绕。
        stamp += 2**32
    return stamp + delay / 2


def https_time():
    """UDP 不通时，读取项目已有的公开价格站点的响应日期，不传密钥或对话。"""
    url = "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/?clock=" + secrets.token_hex(8)
    request = Request(url, method="HEAD", headers={"Cache-Control": "no-cache"})
    with urlopen(request, timeout=TIMEOUT) as response:
        if response.url != url or response.status != 200 or response.headers.get("Age", "0") != "0":
            raise ValueError("时间响应可能已缓存")
        stamp = parsedate_to_datetime(response.headers.get("Date", ""))
        if stamp.tzinfo is None:
            raise ValueError("网络时间缺少时区")
        return stamp.timestamp()


SOURCES = (
    ("阿里云", lambda: ntp_time("ntp.aliyun.com")),
    ("腾讯云", lambda: ntp_time("ntp.tencent.com")),
    ("HTTPS", https_time),
)


class Clock:
    def __init__(self):
        self.anchor = None
        self.status = "尚未联网校时"

    def now(self):
        anchor = self.anchor
        if anchor is None:
            return datetime.now(BEIJING)
        epoch, tick = anchor
        return datetime.fromtimestamp(epoch + (time.monotonic() - tick), BEIJING)

    def sync(self, sources=SOURCES):
        """与当前时钟相差超过 30 秒，必须再有一家独立来源印证。"""
        first = None
        for name, read in sources:
            try:
                stamp = read()
                if not 2020 <= datetime.fromtimestamp(stamp, BEIJING).year <= 2100:
                    continue
            except (OSError, HTTPException, ValueError, OverflowError):
                continue

            tick = time.monotonic()
            if first is None and abs(stamp - self.now().timestamp()) > RECHECK:
                first = (name, stamp - tick)
                continue
            if first is not None:
                other_name, offset = first
                if abs(stamp - tick - offset) > AGREEMENT:
                    self.status = "网络时间来源不一致，稍后重试"
                    return False
                name = f"{other_name}和{name}"
            self.anchor = (stamp, tick)
            self.status = f"已通过{name}校时"
            return True

        self.status = "时间偏差较大，等待第二个来源确认" if first else "暂时无法联网校时"
        return False

    def describe(self):
        if self.anchor is None:
            return f"{self.status}，暂用电脑时间"
        synced = datetime.fromtimestamp(self.anchor[0], BEIJING)
        return f"{self.status}。按上次校时走时（{synced:%m-%d %H:%M}）"


clock = Clock()


def beijing_now():
    return clock.now()
