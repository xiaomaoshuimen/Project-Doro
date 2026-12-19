"""本地决定如何表达。只接收已经允许主动交流的想法，不发请求、不保存原文。"""

# 各类短期记忆的保留范围，单位为分钟。
MINUTES = {
    "casual": (3, 5),
    "operation": (5, 10),
    "curious": (10, 30),
    "share": (60, 180),
    "important": (360, 1440),
}
MOOD = {"开心": 4, "好奇": 5, "期待": 6, "难过": -6, "害羞": -5, "生气": -6, "担心": -3}
REACTIONS = {"clicked": 1, "asked": 3, "replied": 2, "declined": -4, "ignored": 0}


def kind(hints):
    if hints.importance >= 80:
        return "important"
    if hints.idea or hints.expects_reply:
        return "share"
    if hints.mood == "好奇" or hints.interest >= 70:
        return "curious"
    return "casual"


def _strength(hints, mood="", desire=None):
    """表达欲最能反映她此刻想不想说，重要性和兴趣提供较稳定的依据。"""
    urge = hints.desire if desire is None else desire
    return (.45 * urge + .35 * hints.importance + .20 * hints.interest
            + MOOD.get(mood or hints.mood, 0))


def lifetime(kind, hints=None):
    """从最初的状态计算一次有效期，后续重新考虑不会延长这段时间。"""
    low, high = MINUTES[kind]
    strength = 50 if hints is None else max(0, min(100, _strength(hints)))
    return round(60 * (low + (high - low) * strength / 100))


class BubblePolicy:
    kind = staticmethod(kind)
    lifetime = staticmethod(lifetime)

    def __init__(self):
        # 最多 5 类 × 4 个时段 × 忙闲两种状态。仅本次运行保留偏好分和连续错过次数。
        self._habits = {}

    def observe(self, kind, *, hour, busy, outcome):
        if kind not in MINUTES or outcome not in REACTIONS:
            return
        key = kind, hour % 24 // 6, bool(busy)
        bias, missed = self._habits.get(key, (0, 0))
        missed = min(3, missed + 1) if outcome == "ignored" else 0
        # 可能只是没看到。连续三次错过才稍微降低同类主动表达的倾向。
        bias += -2 if missed == 3 else REACTIONS[outcome]
        self._habits[key] = max(-10, min(10, bias)), missed

    def preference(self, kind, hour, busy):
        return self._habits.get((kind, hour % 24 // 6, bool(busy)), (0, 0))[0]

    def choose(self, hints, *, hour, busy, in_chat, age=0, shown=False, mood="", desire=None):
        """等待时只重算意愿。展示过的气泡不会再弹，完整内容也不会重发。"""
        category = kind(hints)
        ttl = lifetime(category, hints)
        if not 0 <= age < ttl:
            return "silent"
        if shown and (not hints.idea or not hints.preview or hints.preview == hints.text):
            return "silent"

        bias = self.preference(category, hour, busy)
        score = _strength(hints, mood, desire) + bias - 30 * age / ttl
        important = category == "important"
        if busy:
            # 不在工作时争取注意。反复错过的小事也不用攒到空闲时再说。
            if not important and (score < 25 or bias <= -6):
                return "silent"
            return "wait"

        if shown:
            # 给对方留出回应时间。兴致消退就作罢，仍在意才考虑一次静默留言。
            if score < 40 or age >= ttl / 2:
                return "silent"
            return "chat" if age >= 300 and score >= 70 else "wait"

        if important or hints.expects_reply:
            return "chat"
        if score < 20:
            return "silent"
        # 头顶只能使用经过审核的短句；没有预览时不能截取聊天正文代替。
        if in_chat or not hints.preview.strip() or len(hints.preview) > 24:
            return "chat"
        if hints.idea and score >= 78:
            return "chat"
        return "bubble"
