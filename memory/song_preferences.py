"""只从用户明确的原话中识别歌曲版本偏好，不根据点播次数推断。"""
import re

from memory.facts import trim_tone


_VERSIONS = {
    "完整版": "full", "长版": "full", "完整版本": "full", "全曲版": "full", "整首": "full",
    "短版": "short", "片段版": "short", "片段": "short", "短视频版": "short",
    "抖音版": "douyin", "抖音版本": "douyin", "抖音那版": "douyin",
    "洛雪版": "lx", "落雪版": "lx", "洛雪那版": "lx", "落雪那版": "lx",
}
_CLAIM = re.compile(
    r"(?:其实|不过|但是?)?我(?:现在|目前|平时|如今)?(?:已经|一直都?|也)?"
    r"(?:(?:更|最|很|特别|比较|非常|挺|超)?(?:喜欢听?|偏爱听?|爱听)|(?P<negative>不再喜欢听?|不喜欢听?|不爱听|讨厌听?))"
    r"\s*(?:(?P<artist>[\w·. ()（）-]{1,32})的\s*)?"
    r"《(?P<title>[^《》\n，,。！？?!；;<>]{1,60})》\s*(?:的?\s*(?P<version>[\w]{1,12}?))?了?"
)
_VAGUE = re.compile(
    r"我|你|他|她|谁|哪个|那个|这个|以前|之前|上次|昨天|今天|刚才|原来|这里|那里|"
    r"那首|这首|朋友|别人|某|大家|不|可能|好像|应该|或者|还是|[的吗呢吧么]$|"
    r"^(?:听|听听|原唱|翻唱|现场|歌手|男生|女生|男声|女声|唱|唱歌|这版|那版|新版|旧版)$"
)


def contextual(text, reference):
    """只有刚播放过且版本明确时，才能把单独一句「这版」补齐为可编辑的偏好。"""
    if not reference or not re.fullmatch(r"我(?:更喜欢|最喜欢|喜欢|不喜欢|不爱听|偏爱)这(?:个)?版(?:本)?[呀啦呢。！!～~ ]*", text):
        return None
    fact = text.split("这", 1)[0] + reference
    return fact if parse(fact) else None


def parse(text: str) -> tuple[str, str, bool] | None:
    """返回歌名、版本标识与是否喜欢。缺少明确歌名、版本或态度时不猜测。"""
    from memory.extraction import blocked

    if not isinstance(text, str) or "《" not in text or len(text) > 100 or blocked(text):
        return None
    match = _CLAIM.fullmatch(trim_tone(text))
    if not match:
        return None
    title = match["title"].strip()
    if not any(c.isalnum() for c in title) or title in {"这首歌", "那首歌", "某首歌", "歌名"}:
        return None
    artist = (match["artist"] or "").strip()
    if match["artist"]:
        artist = re.sub(r"(?:翻唱|演唱|唱)$", "", artist).strip()
        if match["version"] or _VAGUE.search(artist) or not any(c.isalpha() for c in artist):
            return None
        selector = _VERSIONS.get(artist) or _VERSIONS.get(artist + "版") or "artist:" + artist
    else:
        selector = _VERSIONS.get(match["version"])
        if not selector:
            return None
    return title, selector, not match["negative"]
