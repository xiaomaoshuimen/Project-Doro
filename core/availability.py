"""忙闲判断只在本机短暂保留。手动说明到期后，重新以当前活动为准。"""
import re
from collections import deque


POLL_SECONDS = 15
AWAY_SECONDS = 5 * 60
_BUSY = re.compile(
    r"(?:(?:我|我现在|现在|我这会儿|我先|我要)?(?:正在?(?:忙|工作|开会|上课|学习)|"
    r"在忙|有点忙|很忙|在工作|在上课|在学习|在开会|忙一会儿?|工作一会儿?)|"
    r"(?:先|暂时)?(?:别|不要)打扰我)(?:[，, ]+(?:晚点聊|晚点说|等会儿聊|先别打扰我))?"
)
_FREE = re.compile(r"(?:我|我现在|现在|我已经|我刚|我先)?"
                   r"(?:正?在休息|忙完了|下班了|有空了|不忙了|休息一下|休息一会儿?|可以聊了|可以聊天了)")


class Availability:
    def __init__(self):
        self.override = ""
        self.until = 0
        self.reset()

    def reset(self):
        self.recent = deque(maxlen=9)
        self.state = "尚不确定"
        self.detail = "先安静陪伴"
        self.last = None
        self.since = None
        self.streak = None
        self.counted = False

    def tell(self, text, tick):
        """只认一人称短句。引用、假设、问句和第三人称不触发。"""
        for line in text.splitlines():
            line = re.sub(r"^doro[，,：:\s]*", "", line.strip(), flags=re.I)
            line = line.rstrip("。！!～~呀啊啦呢哦哈 ")
            if _BUSY.fullmatch(line):
                self.override, self.until = "忙碌", tick + 7200
            elif _FREE.fullmatch(line):
                self.override, self.until = "休息", tick + 1800

    def status(self, tick):
        if self.last is None or not 0 <= tick - self.last <= 2 * POLL_SECONDS:
            return "尚不确定", "等待新的活动线索"
        if self.state in ("已离开", "全屏中", "暂不可用"):
            return self.state, self.detail
        if tick < self.until:
            return self.override, "按你刚才说的来"
        return self.state, self.detail

    def feed(self, sample, tick):
        """返回一次稳定的主题观察。额外的送达检查不累计时长或频率。"""
        if self.last is None or not 0 <= tick - self.last <= 2 * POLL_SECONDS:
            self.reset()
        if sample is None or sample.idle_seconds >= AWAY_SECONDS:
            self.reset()
            self.last = tick
            self.state = "暂不可用" if sample is None else "已离开"
            self.detail = "暂不主动开口"
            return None
        if self.last is None or tick - self.last >= POLL_SECONDS * .75:
            self.recent.append(sample)
            self.last = tick

        self.state, self.detail = self._estimate(sample)
        # 全屏不打扰。长时间没有操作的窗口也不累计为兴趣。
        if sample.fullscreen:
            self.state, self.detail = "全屏中", "暂不主动开口"
        if (not sample.topic or sample.confidence < .65 or sample.idle_seconds >= 90
                or sample.activity == "未知"):
            self.streak = None
            return None
        key = sample.topic, sample.activity
        if key != self.streak:
            self.streak, self.since, self.counted = key, tick, False
        elif not self.counted and tick - self.since >= 90:
            self.counted = True
            return key
        return None

    def _estimate(self, sample):
        if sample.activity in ("工作", "学习") and sample.confidence >= .6:
            return sample.activity, "看起来正在专心，先不打扰"
        recent = list(self.recent)[-6:]
        # 轮询只看有无近期操作，快速切换软件时不把短暂停留看作休息。
        switches = sum(a.app != b.app for a, b in zip(recent, recent[1:]))
        active = sum(item.idle_seconds < POLL_SECONDS for item in recent)
        if switches >= 3 and active >= 3:
            return "忙碌", "正在频繁切换应用"
        if (sample.app == "浏览器" and sample.activity == "未知"
                and any(item.activity in ("工作", "学习") and item.confidence >= .65
                        for item in recent[-3:])):
            return "可能在查资料", "刚从工作或学习切换过来"
        if (sample.activity == "娱乐" and sample.confidence >= .65
                and len(recent) >= 3 and all(
                    item.activity == "娱乐" and item.confidence >= .65 for item in recent[-3:])):
            return "休息", "最近一段时间都在放松"
        return "尚不确定", "先安静陪伴"
