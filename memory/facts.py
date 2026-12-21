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
    r"不|没|和|与|或|以及|还有|而且|但|却|同时|也|又|我|你|喜欢|讨厌|反感|嫌|害怕|时候|的话|"
    r"^(?:的|再|继续|去|要|想|一直|永远|准备|打算|说|了)|[了的]$"
)
# 只把「爱 + 明确动作」当喜好，避免将对人的感情或「爱人」误解为兴趣。
_ACTION = r"[吃喝听看玩读写画拍唱打踢跳弹学做]"
_LIKE = rf"(?:喜欢|爱(?={_ACTION}(?!了?$).))"
_PREFERENCES = (
    (rf"(?:(?:从来都?|从|并)?(?:没有?喜欢过|不(?:再)?{_LIKE})|讨厌)", "喜好", "不喜欢"),
    (rf"(?:很|特别|非常|最|超|挺|蛮|比较)?{_LIKE}", "喜好", "喜欢"),
)
_RULES = _PREFERENCES + (
    (r"(?:还)?不会(?!学)", "学习", "不会"),
    (r"(?:正在|在|刚开始|开始)学(?!校|院|生)习?", "学习", "在学"),
    (r"(?:(?:刚)?学会了?|会(?!学))", "学习", "会"),
)


def trim_tone(text: str) -> str:
    """只在比较时去掉句尾语气词，保留时态、否定和原始记忆。"""
    return text.strip().rstrip("。！!.～~呀啊啦哦哇噢嘛哟哈 ").strip()


def age_value(text: str) -> int | None:
    """仅比较明确自述的当前成年年龄。不根据年份、生日或第三人的资料推算。"""
    match = re.fullmatch(
        r"(?:我(?:今年|现在|已经)?|今年我?|我的年龄是) *(?:刚满|满)?([1-9][0-9]{1,2}) *岁了?",
        trim_tone(text),
    )
    if match and 18 <= int(match[1]) <= 120:
        return int(match[1])
    return None


def _clean(text: str) -> str:
    value = trim_tone(text).casefold()
    if not re.fullmatch(r"[\u4e00-\u9fffa-z0-9 +#]{3,48}", value) or _UNCLEAR.search(value):
        return ""
    if "最近" in value and not re.match(r"^(?:我)?最近(?:正在|在|刚开始|开始)学", value):
        return ""
    return value


def past_statement(text: str) -> bool:
    """过去的自述可以回顾，但不能因此改写现在的喜好。"""
    value = _clean(re.sub(rf"^(我?{_WHEN})[，,]\s*", r"\1", text.strip()))
    return bool(_PAST.match(value) and not re.search(r"现在|如今|至今|仍然|一直|还在", value))


def _claim(value: str) -> str:
    claim = re.sub(r"^(?:但(?:是)?|不过|其实)?我?(?:现在|目前|如今|最近|其实|平时|后来)?(?:已经?|也|一直都?|只是|只)?", "", value)
    return claim.removesuffix("的") if "喜欢" in claim or "爱" in claim else claim


def _preference_key(subject: str) -> str:
    if subject in ("下雨天", "下雨"):
        subject = "雨天"
    return f"喜好:{subject}"


def fact_state(text: str) -> tuple[str, str] | None:
    """返回 (同一事实的比较键, 当前状态)。不确定时保留原有记忆，避免推断。"""
    value = _clean(text)
    if not value or _PAST.match(value):
        return None
    claim = _claim(value)
    color = re.fullmatch(r"最喜欢(?:的颜色是)? *([\u4e00-\u9fff]{1,6}色|[红橙黄绿青蓝紫粉黑白灰棕褐金银])了?", claim)
    if color and not _COMPOUND.search(color[1]):
        return "颜色", color[1].removesuffix("色") + "色"
    for prefix, category, state in _RULES:
        if category == "学习" and not value.startswith("我"):
            continue
        match = re.fullmatch(prefix + r" *([\u4e00-\u9fffa-z0-9]{1,18}?(?:\+\+|#)?)了?", claim)
        if match and not _COMPOUND.search(match[1]):
            key = _preference_key(match[1]) if category == "喜好" else f"{category}:{match[1]}"
            return key, state
    return None


_JOIN = re.compile(r"和|与|以及|还有")
_MIXED = re.compile(
    r"的|而|更|爱|想|要|正在|一起|搭配|聊天|让|说|"
    r"^[他她]|别人|家人|朋友|父母|爸|妈|哥|姐|弟|妹|同学|室友|老师|同事|"
    rf".{_ACTION}."  # 「弹吉他」是动作，「小明弹吉他」还有另一个主语。
)


def preference_states(text: str) -> tuple[tuple[str, str], ...]:
    """只产生用来比对的键，存档仍使用一条完整原话。并列对象必须共用同一个态度。"""
    state = fact_state(text)
    if state:
        return (state,) if state[0] == "颜色" or state[0].startswith("喜好:") else ()
    value = _clean(text.replace("、", "和"))
    if not value or _PAST.match(value):
        return ()
    claim = _claim(value)
    for prefix, _, attitude in _PREFERENCES:
        match = re.fullmatch(prefix + r" *(.+?)了?", claim)
        if not match:
            continue
        subject = match[1].removeprefix("的颜色是") if claim.startswith("最喜欢") else match[1]
        parts = [part.strip() for part in _JOIN.split(subject)]
        if not 2 <= len(parts) <= 6:
            return ()
        # 「猫和狗」可以比较；「和你聊天」「猫和朋友家的狗」「猫和讨厌狗」不拆。
        if any(not re.fullmatch(r"[\u4e00-\u9fffa-z0-9]{1,8}(?:\+\+|#)?", p)
               or _COMPOUND.search(p) or _MIXED.search(p) for p in parts):
            return ()
        return tuple(dict.fromkeys((_preference_key(p), attitude) for p in parts))
    return ()


def fact_states(text: str) -> dict[str, str]:
    """汇总一条原话可用来纠正旧记忆、筛选召回结果的比较键。"""
    age = age_value(text)
    if age is not None:
        return {"年龄": str(age)}
    state = fact_state(text)
    if state:
        return {state[0]: state[1]}
    return dict(preference_states(text))
