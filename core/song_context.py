"""只认完整的选歌、换歌或追问。曲名解析仍由 song_requests 负责。"""
import re
from unicodedata import normalize

from core.song_intent import Intent
from services import song_requests
from services.song_clips import Clip


# 每一小句都要表达同意。不能只凭开头的「好」就执行后面的疑问、否定或附加条件。
_YES = re.compile(
    r"(?:好{1,4}|好[滴哒嘞咧]|(?:好[呀啊的哇]){2}|嗯{1,5}|恩{1,4}|行{1,3}|可以(?:可以)?|当然(?:可以|行|好)?|"
    r"没问题|没毛病|没错(?:没错)?|对{1,4}|是{1,3}|正合我意|我?同意|确认(?:翻唱)?|确定|听你的|要的|"
    r"那当然|肯定(?:可以)?|(?:嗯嗯?|我觉得|这首歌?)(?:行|好|可以)|(?:对|没错)就是这首|"
    r"我?想听|我?要听|我?愿意|(?:那就|就|正是)(?:是|选|要|唱)?(?:它|这首歌?|这一个|这个|这段)(?:了|没错)?|"
    r"(?:你|请你?|那就)?(?:唱[呀啊吧]|唱这首歌?|唱给我听|快唱|开唱|开始(?:唱|翻唱)?|来吧)|"
    r"yes|yeah|yep|ok(?:ay|ok)?|欧[克凯]|ok的|👌|👍)"
    r"(?:的)?[呀啊啦嘛哈哇哦噢喔吧呗鸭哟哒嘞咯嗷吖呐耶]{0,2}(?:👌|👍)?"
)


def affirmative(text: str) -> bool:
    """仅在已有明确的歌曲提议时使用。整句匹配，不让模型决定是否授权。"""
    if len(text) > 48 or len(text.splitlines()) != 1:
        return False
    text = song_requests._ADDRESS.sub("", normalize("NFKC", text).strip()).casefold()
    if ".." in text:
        return False
    parts = re.split(r"[,!。~\s]+", text.rstrip("!。~. ").replace("\ufe0f", ""))
    return len(parts) <= 3 and all(_YES.fullmatch(part) for part in parts)


_MOODS = {
    "happy": r"欢快|轻快|快乐|开心|活泼|热闹|元气|有活力|欢脱|提神",
    "calm": r"安静|温柔|舒缓|轻柔|放松|抒情|平静|治愈|轻松|慢|适合睡前听",
    "comfort": r"暖心|温暖|安慰我|哄哄我|哄我|能让我开心",
}
_MOOD = "(?:" + "|".join(_MOODS.values()) + ")"
_PREVIOUS = r"(?:(?:刚才|刚刚|刚|之前)(?:你?唱的|你?放的|的)?)?(?:这|那|上)一?首(?:歌)?"
_PREFIX = r"(?:(?:能不能|能|可以|可不可以|要不|帮我|给我|为我|请你?|你|再|就|只|还是|想听你|我想听你)){0,4}"
_END = r"(?:(?:好不好|可以吗|好吗|好嘛|行吗)|[啦呀吧嘛呗啊哦吗])?$"
_MOOD_PREFIX = re.compile(r"^(?:(?:我|今天|现在|今晚|有点儿?|有些|心情|很|太|真的|不太)){0,5}"
                          r"(?:累|难过|不开心|失落|委屈|烦|郁闷|疲惫|心情不好|心情不太好|不舒服)了?[，,。]?")
_PICK = re.compile(
    rf"(?P<verb>唱|哼|来|整|挑|选|推荐|换|听|想听|我想听)(?:给我)?"
    rf"(?P<size>一?小?段|一?首|个|一?点儿?)?(?P<mood>{_MOOD})"
    r"(?:一?点儿?|些)?的?(?:歌(?:曲)?|曲子|音乐)?(?:给我听听?)?"
)
_FREE = re.compile(
    r"(?:(?:随便|随意|自己|你来|帮我|给我)?(?:唱|哼|挑|选|推荐|来)(?:一?首|一?小?段)?"
    r"(?:你(?:自己)?(?:喜欢|爱听|喜欢听|想唱|爱唱|最喜欢|想听)的|适合我的|你拿手的)(?:歌|曲子)?"
    r"|(?:随便|随意|自己|你来)(?:选|挑|唱|哼|来)(?:一?首|一?小?段)(?:歌|曲子)?"
    r"|(?:挑|选|推荐)(?:一?首)(?:歌|曲子)(?:唱给我听听?|给我听听?)?"
    r"|(?:唱|哼|来)(?:个|一?首|一?小?段)?(?:歌|曲子)(?:哄哄?我(?:睡觉|入睡)?|安慰我|陪陪我|让我开心点)"
    r"|(?:唱|哼)(?:一?首|一?小?段)?(?:歌|曲子)[，,](?:你来选|你来挑|你选|你挑|随便你))"
)
_AGAIN = re.compile(
    rf"(?:{_PREVIOUS}[，,]?(?:再|重新)?(?:放|播放|播|唱|听)(?:一遍|一次|一下|一回)?"
    rf"|(?:再|重新|重)(?:放|播放|播|唱|听|来)(?:一遍|一次|一下|一回)?{_PREVIOUS}"
    rf"|(?:我?还?想|我?要)再听(?:一遍|一次)?{_PREVIOUS}"
    rf"|(?:唱|放|听|播放|重听|我想听|想听){_PREVIOUS})"
)


def local(text, *, previous=False, choosing=False):
    """previous 代表当前会话的可用录音，choosing 代表正在等用户选歌。"""
    if not text or len(text) > 96 or len(text.splitlines()) != 1 or "://" in text:
        return None
    line = song_requests._ADDRESS.sub("", text.strip().rstrip("。！!？?~～ ")).replace(" ", "")
    line = re.sub(_END, "", line)
    if not line or "《" in line or "》" in line:
        return None
    context = previous or choosing
    if previous and re.fullmatch(rf"{_PREFIX}(?:{_AGAIN.pattern})", line):
        return Intent("replay")
    if context:
        part = re.sub(rf"^{_PREFIX}(?:把?{_PREVIOUS}[，,]?)?(?:换成|换到|改成|改唱|来个|来|只唱|只听|听听|先听个?|重唱|再唱)?", "", line)
        part = re.sub(r"(?:就好|就行|即可)$", "", part)
        if part and re.fullmatch(r"(?:我想听|想听|唱|听)?(?:的)?(?:整首歌?|完整版|一小段|一段|片段|"
                                 rf"{song_requests._REFRAIN}(?:唱)?(?:{song_requests._NUMBER}秒(?:钟)?)?)", part):
            clip = song_requests.import_choice(part.removeprefix("的"))
            if clip == "whole" or isinstance(clip, Clip):
                return Intent("repeat", clip=clip if isinstance(clip, Clip) else None)
        if re.fullmatch(rf"{_PREFIX}(?:换|换成|换个|换另外)(?:一?首|个)(?:歌|曲子)?", line):
            return Intent("change")
        if re.fullmatch(r"(?:(?:你来|你|随便你|你自己)(?:挑|选|定|决定)(?:一?首|一?个)?|交给你|随便你)", line):
            return Intent("pick")

    # 情绪前缀只影响选歌，不能单独构成请求。
    sad = _MOOD_PREFIX.match(line)
    body = line[sad.end():] if sad else line
    body = re.sub(rf"^{_PREFIX}", "", body)
    if match := _PICK.fullmatch(body):
        if not match["size"] and not re.search(r"歌|曲子|音乐", body) and not context:
            return None
        if not context and not re.search(r"唱|哼|首|歌|曲子|音乐|想听", body):
            return None
        mood = next(k for k, words in _MOODS.items() if re.fullmatch(words, match["mood"]))
        clip = Clip("excerpt") if "段" in (match["size"] or "") else None
        return Intent("change" if match["verb"] == "换" else "pick", mood=mood, clip=clip)
    if (_FREE.fullmatch(body) or (sad and re.fullmatch(r"唱(?:个|一?首|一?小?段)歌", body))
            or re.fullmatch(r"(?:你来|你|随便你)(?:选|挑)(?:一?首)(?:歌|曲子)?", line)
            or re.fullmatch(r"换(?:一?首|个)(?:歌|曲子)", body)):
        comforting = sad or re.search(r"哄|安慰|开心点", body)
        clip = Clip("excerpt") if "段" in body else None
        return Intent("change" if body.startswith("换") else "pick",
                      mood="comfort" if comforting else "any", clip=clip)
    return None
