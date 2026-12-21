"""仅为确定的自述建立比较键。原话仍由长期记忆保存。"""
import re


_WHEN = r"(?:以前|过去|曾经|从前|之前|小时候|当年|原来)"
_PAST = re.compile(rf"^(?:我{_WHEN}|{_WHEN}我|{_WHEN}(?=(?:很|不|最)?喜欢|在学|不会)).+")
_UNCLEAR = re.compile(
    r"假如|如果|假设|比如|例如|可能|也许|大概|应该|好像|据说|是不是|才怪|"
    r"暂时|今天|这几天|有时候|偶尔|有点|不太|没那么|还是|什么|哪个|怎么|[吗呢吧么]$"
)

# 限制为一句话里的单个对象，避免把两个爱好或整段陈述当成同一项。
_COMPOUND = re.compile(
    r"不|没|和|与|或|以及|还有|而且|但是|同时|也|又|我|你|喜欢|时候|的话|"
    r"^(?:的|再|继续|去|要|想|一直|永远|准备|打算|说|了)|[了的]$"
)
_RULES = (
    (r"(?:(?:从来都?|从|并)?(?:没有?喜欢过|不(?:再)?喜欢)|讨厌)", "喜好", "不喜欢"),
    (r"(?:很|特别|非常|最|超|挺|蛮|比较)?喜欢", "喜好", "喜欢"),
    (r"(?:还)?不会(?!学)", "学习", "不会"),
    (r"(?:正在|在|刚开始|开始)学(?!校|院|生)习?", "学习", "在学"),
    (r"(?:(?:刚)?学会了?|会(?!学))", "学习", "会"),
)


def trim_tone(text: str) -> str:
    """只在比较时去掉句尾语气词，保留时态、否定和原始记忆。"""
    return text.strip().rstrip("。！!.～~呀啊啦哦哇噢嘛哟哈 ").strip()


def _clean(text: str) -> str:
    value = trim_tone(text).casefold()
    if not re.fullmatch(r"[\u4e00-\u9fffa-z0-9 +#]{3,48}", value) or _UNCLEAR.search(value):
        return ""
    if "最近" in value and not re.match(r"^(?:我)?最近(?:正在|在|刚开始|开始)学", value):
        return ""
    return value


def past_statement(text: str) -> bool:
    """过去的自述可以回顾，但不能因此改写现在的喜好。"""
    value = _clean(text)
    return bool(_PAST.match(value) and not re.search(r"现在|如今|至今|仍然|一直|还在", value))


def fact_state(text: str) -> tuple[str, str] | None:
    """返回 (同一事实的比较键, 当前状态)。不确定时保留原有记忆，避免推断。"""
    value = _clean(text)
    if not value or _PAST.match(value):
        return None
    claim = re.sub(r"^(?:但(?:是)?|不过|其实)?我?(?:现在|目前|如今|最近|其实|平时)?(?:已经?|也|一直都?|只是|只)?", "", value)
    if "喜欢" in claim and claim.endswith("的"):
        claim = claim[:-1]
    color = re.fullmatch(r"最喜欢(?:的颜色是)? *([\u4e00-\u9fff]{1,6}色|[红橙黄绿青蓝紫粉黑白灰棕褐金银])了?", claim)
    if color and not _COMPOUND.search(color[1]):
        return "颜色", color[1].removesuffix("色") + "色"
    for prefix, category, state in _RULES:
        if category == "学习" and not value.startswith("我"):
            continue
        match = re.fullmatch(prefix + r" *([\u4e00-\u9fffa-z0-9]{1,18}?(?:\+\+|#)?)了?", claim)
        if match and not _COMPOUND.search(match[1]):
            subject = match[1]
            if category == "喜好" and subject in ("下雨天", "下雨"):
                subject = "雨天"
            return f"{category}:{subject}", state
    return None
