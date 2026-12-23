"""把完整的一条消息解析成曲目、片段和操作。分享链接只在本机校验。"""
from dataclasses import dataclass, replace
import re
import unicodedata
from urllib.parse import parse_qs

from services import cover, douyin
from services.song_clips import Clip


@dataclass(frozen=True)
class Order:
    title: str
    artist: str = ""
    clip: Clip | None = None
    search_only: bool = False
    shared: bool = False
    provider: str = ""
    lyrics: bool = False
    track_id: int = 0
    natural: bool = False  # 口语推断的曲名，需要用户确认后才可执行。
    edition: str = ""  # 本地版本限定，独立于本次要唱的范围。


_ADDRESS = re.compile(r"^doro[,，、\s]*", re.I)
_LX = re.compile(r"^(?:请你?|麻烦你)?\s*(?:帮我|给我)?\s*(?:用|让)?(?:洛雪|落雪)(?:音乐)?\s*"
                 r"(?:帮我|给我)?(?:下载|点歌|翻唱|唱)(?:一下)?(?=\s|[:：《]|[^《》\s]{1,30}的《|$)")
_PLEASE = r"(?:(?:请|能不能|能否|可不可以|可以|帮我|麻烦你|给我|为我|你|来|再)\s*){0,4}"
_WANT = r"(?:我(?:今天|现在)?|(?:今天|现在)我?)?[好只]?想听听?"
_SING = re.compile(rf"^(?:{_PLEASE}(?:翻唱|唱|点歌|点一?首|来一?首|/cover\b)|"
                   rf"(?:{_WANT}|我要听)你?(?:翻唱|唱)|{_WANT}(?=\s*(?:一?小?段|前?\d+秒)?《))")
_SEARCH = re.compile(rf"^{_PLEASE}(搜(?:索)?歌(?:曲)?|找歌(?:曲)?|搜一首歌|找一首歌|"
                     r"搜一搜|找一找|搜(?:索)?(?:一下)?|找(?:一下)?)")
_QUERY = re.compile(rf"^{_PLEASE}(?P<service>(?:在|去|用)?网易云(?:音乐)?\s*)?"
                    r"(?:搜索|搜一搜|搜|查询|查一查|查|找)(?:一下)?\s*")
_TITLE = re.compile(r"《([^《》\n]{1,80})》")
_NUMBER = r"(?:\d{1,4}(?:\.\d{1,3})?|[一二两三四五六七八九十]{1,3})"
_TIME = rf"(?:\d{{1,3}}:\d{{1,2}}(?:\.\d{{1,3}})?|第?{_NUMBER}秒?)"
_ORDINAL = r"(?:第[一二两三四五1-5]段|最后一?段)"
_REFRAIN = rf"(?:{_ORDINAL})?(?:副歌(?:部分|片段)?|高潮(?:部分)?)"
_PART = rf"(?:{_REFRAIN}|一?小?段|片段)"
_LENGTH = rf"(?:前)?{_NUMBER}秒(?:钟)?"
_LYRIC = r'(?:「([^「」]+)」|“([^“”]+)”|"([^"]+)")'
_RANGE_ERROR = "片段要在前 10 分钟内，时长至少 0.7 秒。可以说「唱《歌名》00:45-01:15」。"


def _seconds(value):
    value = value.removeprefix("第").removesuffix("秒").replace("两", "二")
    if ":" in value:
        minutes, seconds = value.split(":")
        if float(seconds) >= 60:
            raise ValueError(_RANGE_ERROR)
        return int(minutes) * 60 + float(seconds)
    digits = "零一二三四五六七八九"
    if re.fullmatch("[一二三四五六七八九]?十[一二三四五六七八九]?", value):
        before, after = value.split("十")
        return digits.index(before or "一") * 10 + digits.index(after or "零")
    if value in digits and len(value) == 1:
        return digits.index(value)
    try:
        return float(value)
    except ValueError:
        raise ValueError(_RANGE_ERROR) from None


def _clip(kind, seconds=25, *, start=0, lyric="", occurrence=0, fixed=False):
    if not 0.7 <= seconds <= 600 or start < 0 or start + seconds > 600:
        raise ValueError(_RANGE_ERROR)
    if kind == "lyric" and (sum(c.isalnum() for c in lyric) < 2 or len(lyric) > 160):
        raise ValueError("请在引号里写两字以上的歌词，或直接告诉我起止时间。")
    return Clip(kind, seconds=seconds, start=start, lyric=lyric, occurrence=occurrence, fixed=fixed)


def _segment(text, default=None):
    """只接受完整的片段描述，无法识别时不能擅自改唱整首。"""
    explicit = default is not None
    default = 25 if default is None else default
    text = text.strip(" ，,").removeprefix("的").replace("：", ":")
    if m := re.fullmatch(rf'(?:从|歌词[: ]?)\s*(?:歌词)?{_LYRIC}\s*(?:这句)?(?:开始)?[，, ]*唱?\s*({_NUMBER}秒)?', text):
        lyric = next(s for s in m.groups()[:3] if s).strip()
        return _clip("lyric", _seconds(m[4]) if m[4] else default, lyric=lyric)
    text = re.sub(r"[\s,，]+", "", text)
    if m := re.fullmatch(rf"从?({_TIME})(?:唱?到|至|[-~～—–])({_TIME})", text):
        start, end = map(_seconds, m.groups())
        return _clip("range", round(end - start, 3), start=start)
    if m := re.fullmatch(rf"从?({_TIME})开始唱?({_NUMBER}秒)?", text):
        return _clip("range", _seconds(m[2]) if m[2] else default, start=_seconds(m[1]))
    if m := re.fullmatch(rf"({_PART})?(?:唱)?(前)?({_NUMBER}秒)?(?:钟)?", text):
        if m[1] or m[3]:
            seconds = _seconds(m[3]) if m[3] else default
            if re.fullmatch(_REFRAIN, m[1] or ""):
                occurrence = 0
                if m[1].startswith("最后"):
                    occurrence = -1
                elif m[1].startswith("第"):
                    occurrence = int(_seconds(m[1][1]))
                return _clip("chorus", seconds, occurrence=occurrence,
                             fixed=seconds == 25 and (bool(m[3]) or explicit))
            return _clip("range" if m[2] and not m[1] else "excerpt", seconds)
    if re.fullmatch(rf"(?:{_PART})?(?:从|前|第)?[-+]?\d[\d.:秒钟开始唱到至第~～—–+-]*", text):
        raise ValueError(_RANGE_ERROR)
    return None


def import_choice(text: str) -> str | Clip | None:
    """只在等待导入选择时使用。必须明确选择演唱范围，单纯肯定不能触发翻唱。"""
    text = text.strip()
    if len(text) > 320 or len(text.splitlines()) != 1 or "://" in text or "《" in text:
        return None
    control = cover.song_control(text)
    if control in ("cancel", "status"):
        return control
    plain = _ADDRESS.sub("", text.rstrip("。？！!?～~ "))
    plain = re.sub(r"(?:就好|就行|即可|给我听听?)?[吧呀啦嘛呗啊]?$", "", plain).strip()
    if re.fullmatch(r"(?:查看|查一下|看看)?(?:导入|入库)?进度|(?:导入|存|入库)好了吗", plain):
        return "status"
    if re.fullmatch(r"(?:先)?(?:只|仅)?(?:保存|存|导入|入库|加入)(?:入|到)?(?:本地)?(?:曲库)?", plain):
        return "store"
    if re.fullmatch(r"(?:先)?(?:取消(?:导入|点歌|翻唱)?|算了|(?:不用|别|不要|不)唱了?)", plain):
        return "cancel"

    if text.rstrip("～~ ").endswith(("?", "？")):
        return None
    body = re.sub(rf"^(?:{_WANT}你?|{_PLEASE})我?(?:就|只|先)?(?:选|要)?\s*"
                  r"(?:(?:翻唱|唱完?|来|听)(?:一下)?\s*)?", "", plain)
    if body in ("整首", "整首歌", "整曲", "完整版", "全曲", "整首都唱", "整首唱完"):
        return "whole"
    # 不把单独的数字、比分、钟点或日期当作时间范围。
    if not re.search(r"副歌|高潮|段|秒|^从|[:：].*(?:到|至|[-~～—–])", body):
        return None
    return _segment(body)


def _valid(value):
    return (0 < len(value) <= 80 and value.isprintable() and not value.lower().endswith(cover.MEDIA)
            and not re.search(r'[/\\:@<>|《》]|(?:www\.|https?:|sk-)\S+|\d{11,}', value, re.I))


_PRIVATE = re.compile(
    r"密[钥码]|秘钥|验证码|私钥|口令|令牌|身份证|银行卡|住址|门牌号|学号|账户|账号|"
    r"(?:手机|电话|微信|邮箱|QQ|用户ID)(?:号|是|为|[a-z0-9])|"
    r"我的名字(?:叫|是)|^我叫.+|(?:我的|本人)(?:微信|手机号|电话|邮箱|QQ)|"
    r"api[_-]?key|access[_-]?key|password|bearer|(?:token|cookie)(?=[a-z\d=:_-])",
    re.I,
)


def safe_title(title: str) -> bool:
    """查询前检查歌名和歌手，也用于用户只补发《歌名》的情况。"""
    if not isinstance(title, str) or not title.strip() or not _valid(title):
        return False
    value = unicodedata.normalize("NFKC", title).strip()
    if not _valid(value):
        return False
    if re.fullmatch(r"ccmixter\s+#?[1-9][0-9]{0,9}", value, re.I):
        return True
    plain = value.replace(" ", "")
    return (not _PRIVATE.search(plain) and not re.search(r"[a-z0-9_-]{20,}", value, re.I)
            and sum(c.isdigit() for c in plain) < 7)


def lx_order(text):
    # 桌面下载会操作其他应用。只认完整指令，不从聊天、分享文案或问句里截取歌名。
    text = text.strip()
    if len(text) > 320 or len(text.splitlines()) != 1 or "://" in text:
        return None
    plain = _ADDRESS.sub("", text.rstrip("。！!～~ "))
    command = _LX.match(plain)
    if not command or re.search(r"[?？#@]|(?:分享|复制|打开抖音|只搜歌|不要下载|别下载)", plain):
        return None
    body = plain[command.end():].lstrip(" ：:")
    body = re.sub(r"》[吧呀啦]$", "》", body)
    clip = None
    if part := re.search(rf"(?:的|[，, ]+|(?<=》))({_REFRAIN}(?:唱)?(?:{_NUMBER}秒(?:钟)?)?)[吧呀啦]?$", body):
        clip = _segment(part[1])
        body = body[:part.start()].strip()
    artist = ""
    if " - " in body and not body.startswith("《"):
        artist, _, body = body.partition(" - ")
    elif named := re.fullmatch(r"([^《》]+?)的\s*(《[^《》]+》)", body):
        artist, body = named.groups()
    artist, body = artist.strip(), body.strip()
    quoted = _TITLE.fullmatch(body)
    title = quoted[1].strip() if quoted else body
    if not safe_title(title) or (artist and not safe_title(artist)) or title.startswith("-") or artist.startswith("-"):
        return None
    outside = artist if quoted else artist + " " + title
    if re.search(r"[,，。！!、;；]|[吗呢么嘛]$|怎么|为什么|如何|是否|能否|可不可以|能不能|"
                 r"不[要用行能想]|取消|失败|不了|好不好|行不行|只搜|别唱", outside):
        return None
    return Order(title, artist, clip=clip, provider="lx")


def _share(text):
    """分享文案不是执行指令，即使作者在文案里写了“唱”也必须等用户再选。"""
    douyin.parse(text)
    caption = re.sub(r'https://[^\s，。！？、；）]+', ' ', text, flags=re.I)
    titles = {t.strip() for t in _TITLE.findall(caption)}
    if not titles:
        titles = {t.strip() for t in re.findall(r'(?:歌名|曲名|BGM)\s*[:：]\s*([\w·-]{1,80})(?!\w)', caption, re.I)}
    lyric_line = re.search(rf'{_LYRIC}\s*#\s*([\u3400-\u9fff]{{2,20}})(?=\s|#|$)', caption)
    if not titles and lyric_line and (lyric_line[0] == caption.strip() or re.search(r"小曲|翻唱|歌词", caption)):
        # “一句歌词” # 歌名。仅接受紧随歌词的一项中文标签，不猜其他话题。
        titles.add(lyric_line[4])
    title = next(iter(titles)) if len(titles) == 1 else ""
    if not safe_title(title):
        return Order("", search_only=True, shared=True)
    # 不传分享码和原始文案，歌词只参与本地定位。
    clip = Clip("excerpt")
    if m := re.search(rf"》\s*的?(副歌(?:部分)?(?:{_NUMBER}秒)?|前{_NUMBER}秒|从?\d{{1,2}}:\d\d[-到至]\d{{1,2}}:\d\d)", caption):
        clip = _segment(m[1])
    elif m := re.search(rf'(?:从|歌词\s*[:：]?|小曲|》|^)\s*{_LYRIC}(?:这句)?(?:开始)?(?:唱)?\s*({_NUMBER}秒)?', caption):
        lyric = next(s for s in m.groups()[:3] if s).strip(" .…")
        if _valid(lyric) and sum(c.isalnum() for c in lyric) >= 2:
            clip = _clip("lyric", _seconds(m[4]) if m[4] else 25, lyric=lyric)
    return Order(title, clip=clip, search_only=True, shared=True)


def _details(body, search, manual, *, natural=False):
    """歌名前可给长度，歌名后可给具体时段或歌词定位。"""
    clip = None
    if not manual:
        body = re.sub(r"^(?:一首|首|个|一下)\s*", "", body)
        if pre := re.match(rf"(?:{_PART}|{_LENGTH})", body):
            clip = _segment(pre[0])
            body = body[pre.end():].strip()
    artist = ""
    if title := _TITLE.search(body):
        prefix = body[:title.start()].strip()
        if prefix and not (manual or search or prefix.endswith(("的", "-"))):
            return None
        artist = prefix.removesuffix("的").rstrip(" -")
        if artist and (not _valid(artist) or len(artist) > 40 or re.search(
                r"[,，。？！!?]|怎么|为什么|别唱|不要|不想|不是|歌词|好听|故事|电影|小说", artist)):
            return None
        name, tail = title[1].strip(), body[title.end():].strip(" ，,")
    else:
        name, tail = body, ""
        suffix = re.search(rf'(?:[ ,，]+|的)?(?:{_REFRAIN}|片段|从[第\d“「"]|前\d+秒|\d+:[0-9]|歌词[:：])|\s+\d+秒', name)
        if suffix:
            name, tail = name[:suffix.start()].strip(), name[suffix.start():].strip(" ，,")
        if " - " in name:
            artist, name = [s.strip() for s in name.split(" - ", 1)]
        if not manual and not search and not natural and not artist and not clip and not tail:
            return None  # 无新指令时交给原有的严格点歌规则。
        if not manual and (re.search(r"怎么样|好听|为什么|怎么|什么|的时候|多少钱|歌词|别唱|不要唱|不想听|好不好", name)
                           or not re.fullmatch(r"[\w ·&'.#-]*", name)):
            return None
        if not manual and name in ("歌", "歌曲", "首歌", "一首歌"):
            name = ""
    if tail:
        clip = _segment(tail, clip.seconds if clip and not clip.natural else None)
        if not clip:
            return None
    if (name and not _valid(name)) or (artist and not _valid(artist)):
        raise ValueError("请只填歌名和歌手，分享抖音时请使用完整的作品链接。")
    if (name and not safe_title(name)) or (artist and not safe_title(artist)):
        return None
    return Order(name, artist, clip, search_only=search, natural=natural)


# 只允许短而完整的情绪前缀。不能从「他让我…」「我不想…」之类的长句中截取命令。
_TIME_WORD = r"(?:我(?:今天|现在|今晚|这会儿)?|(?:今天|现在|今晚|这会儿)我?)?"
_PREFACE = re.compile(rf"^{_TIME_WORD}(?:心情)?(?:有点儿?|挺|好|太|很|特别|有些)?"
                      r"(?:疲惫|累|困|烦|难过|不太好|不好|不开心|开心|无聊|失落|郁闷)了?[，,。]\s*")
_CASUAL = re.compile(
    rf"^(?:(?P<want>{_TIME_WORD}(?:有点儿?|忽然|突然|特别|真|好|只|很|又)?(?:想听听?|要听))"
    rf"(?:你?(?:给我|为我|帮我)?(?:翻唱|唱))?|{_PLEASE}(?:翻唱|唱|(?:来|整)(?=一?(?:首|小?段))))\s*"
)
_INVERTED = re.compile(r"(.+?)[，, ]*(?:给我|帮我|能不能)?(?:来|整|唱)(一小段|一段|一首|一遍|个副歌|副歌)")
_NOT_TITLE = re.compile(
    r"^(?:如果|假如|比如|例如|举个例子|要是|假设|谁让|谁叫|你会|你能|你刚|你之前|你上次|那上一首)|"
    r"(?:我|没)听你$|"
    r"(?:没|没有|不|别)(?:让|叫|说|要你|用你|需要|希望|想让|想听)|(?:请|先|你)别|"
    r"(?:让|叫|劝|请)(?:你|我|他|她)$|(?:不想|不打算|不要|不需要|别再|不用|不许|别|先不|要不要|你好)$"
)
_CONTEXTUAL = re.compile(
    r"^(?:哪一?首歌?|多久|几首歌?|(?:几|一两|两|一)句)$|"
    r"^(?:刚才|刚刚|之前|以前那|上次|前面|刚唱|随便|随意|换一|你选|你挑|你自己|你喜欢|我喜欢的|你想唱|"
    r"(?:这|那|刚|上|下|另|前|后)一?(?:首|段|个)|第[一二两三四五六七八九十\d]+首|整首|完整版|副歌|高潮|"
    r"(?:一?(?:首|段|小段)|英文|中文|粤语|日语|韩语|摇滚|流行|古典)(?:歌|歌曲|曲子|音乐|乐)?$)|"
    r"(?:一点儿?|一些|点|的)(?:歌|歌曲|音乐|曲子|旋律)?$"
)
_CHAT = re.compile(
    r"^(?:你弹|你吹|你拉|古诗|诗歌|唐诗|宋词)|近况|"
    r"^(?:随便|你(?:讲|说|聊|谈|读|念|给|来|唱)|我想听|大家|别人|[他她我]说|关于|说|聊|讲|意见|建议|"
    r"看法|翻唱|得|着|的|给|再唱|别唱|不想听|算了|不用|取消|什么|哪里|哪首|多少|怎么|点|一些)|"
    r"吗$|呢$|么$|是啥|为什么|什么|是不是|怎么|如何|的时候|会不会|好听|行不行|好不好|收费|价格|"
    r"声音|歌词|原唱|教程|功能|测试|举例|下载|链接|网易云|抖音|洛雪|落雪|翻译|说说|推荐|哄我|哄哄我|"
    r"个人信息|密钥|密码|验证码|token|cookie|bearer|api[_ -]?key|"
    r"^(?:笑话|故事|音乐|曲子|舞蹈|相声|段子|新闻|小说|评书|八卦|播客|有声书)$", re.I
)
_UNSURE = re.compile(
    r"^(?:你(?:的|想)|我这|一个|一首|一段|歌|起来|唱|听|完|过|了|别|不想|不要)|"
    r"问题|意见|想法|秘密|建议|看法|感受|感觉|故事|笑话|新闻|有声书|风声|雨声|电影|小说|"
    r"课$|的回答|的经历|的评价|的声音|是不是|想不想|说话|试试"
)


_EDITION = re.compile(
    r"(?P<prior>(?:之前|上次|刚才|刚刚|以前)(?:[你我]?[唱听放]过?)?的?那一?(?:个|首)(?!版))|"
    r"(?:(?P<full>完整|长)|(?P<short>短|片段|剪辑)|(?P<douyin>抖音(?:上)?)|"
    r"(?P<lx>(?:洛雪|落雪)(?:音乐)?)|"
    r"(?P<previous>(?:之前|以前|上一?次|刚才|刚刚)(?:你?[唱听放]过?)?)|"
    r"(?P<favorite>我?(?:最|更)?喜欢|偏爱)|(?P<frequent>我?常听))的?(?:[那这]一?个?|一)?版(?:本)?"
)
_QUOTED = re.compile(rf"{_TITLE.pattern}|{_LYRIC}")


def _edition_order(plain, matches):
    """仅接受明确点出的歌名。版本不能作为歌名去搜索，也不能直接授权翻唱。"""
    if len(matches) != 1:
        return None
    search = _SEARCH.match(plain)
    command = search or _SING.match(plain) or _CASUAL.match(plain)
    if not command or (search and "歌" not in search[1] and "《" not in plain):
        return None
    edition = matches[0]
    left = plain[command.end():edition.start()].strip(" ：:").removesuffix("的").rstrip()
    right = plain[edition.end():].strip().removeprefix("的").strip()
    if plain.endswith("吗") and re.fullmatch(_WANT, command[0]):
        return None
    right = re.sub(r"(?:给我听听?)?(?:好不好|可以吗|好吗|吧|嘛|呀|吗|呗|啦|了)?$", "", right).strip()
    # 「整首」指定演唱范围，不能覆盖「抖音版」等来源限定。
    left = re.sub(r"^(?:一?整首|全曲)\s*", "", left)
    right = re.sub(r"的?(?:一?整首|全曲)$", "", right).strip()
    # 限定放在曲名前，或放在曲名与片段之间。拒绝把两段闲聊拼成歌名。
    if left and right and not re.fullmatch(rf"(?:一首|首|个|一下|{_PART}|{_LENGTH})", left):
        if not _segment(right):
            return None
    body = (left + " " + right).strip()
    if not body or re.search(r"不要|不想|别唱|取消|算了|不需要|不是", _QUOTED.sub("", body)):
        return None
    order = _details(body, bool(search), False, natural=True)
    if not order or not order.title or (order.artist and _CHAT.search(order.artist)):
        return None
    if "《" not in body and (_CONTEXTUAL.search(order.title) or _CHAT.search(order.title)
                            or _UNSURE.search(order.title) or _NOT_TITLE.search(order.title)):
        return None
    return replace(order, edition="previous" if edition.lastgroup == "prior" else edition.lastgroup)


def _casual_order(plain):
    """只推断歌名和片段，不推断平台、下载、播放、付费或其他操作。"""
    if len(plain) > 120 or not plain.isprintable():
        return None
    body = _ADDRESS.sub("", _PREFACE.sub("", plain))
    body = re.sub(rf"^({_PLEASE})哼(?:两|几|一两)句", r"\1唱一段", body)
    body = re.sub(r"(?:给我听听?)?(?:好不好|可以吗|好吗|吧|呀|嘛|呗|啦)?$", "", body).strip()
    if body.startswith(("你唱", "唱")):
        body = body.removesuffix("吗")
    if m := _INVERTED.fullmatch(body):
        # 「浪人琵琶来一段」和「来一段浪人琵琶」共用片段解析。
        name, unit = m.groups()
        if _NOT_TITLE.search(_TITLE.sub("", name).replace(" ", "")):
            return None
        if not _TITLE.search(name) and not re.fullmatch(r"[\w ·'-]+", name):
            return None
        body = ("" if unit in ("一首", "一遍") else unit.removeprefix("个")) + name
    elif m := _CASUAL.match(body):
        body = body[m.end():]
        if m["want"]:
            body = body.removesuffix("了")
    else:
        return None
    if not body or re.search(r'[/\\@#<>|“”「」"]|(?:www\.|https?:|sk-)\S+|\d{11,}', body, re.I):
        return None
    body = re.sub(r"(?<=》)这首歌?$", "", body)
    try:
        if _segment(body):
            return None  # 光说范围没有点名新曲，交给上文处理。
        order = _details(body, False, False, natural=True)
    except ValueError:
        return None
    if not order or not order.title or len(order.title) > 40:
        return None
    if order.artist and _CHAT.search(order.artist):
        return None
    if "《" not in body:
        name = order.title
        if (len(name) < 2 or _CONTEXTUAL.search(name) or _CHAT.search(name) or _UNSURE.search(name)
                or not re.fullmatch(r"[\w ·'-]+", name) or not any(c.isalpha() for c in name)):
            return None
    return order


def _lyrics_by_id(number):
    if not re.fullmatch(r"[1-9][0-9]{0,9}", number):
        raise ValueError("请输入有效的网易云歌曲 ID，数字歌名请放在《》里。")
    return Order(number, search_only=True, provider="netease", lyrics=True, track_id=int(number))


def _netease(text, plain):
    """仅明确指定网易云或查歌词时联网。曲目编号和数字歌名分开处理。"""
    match = _QUERY.match(plain)
    if not match:
        return None
    service = match["service"]
    body = plain[match.end():]
    if body.startswith("歌词"):
        lyrics = True
        body = body[2:]
    elif re.search(r"》\s*的?歌词(?:吧|好吗|可以吗)?$", body):
        lyrics = True
        body = re.sub(r"^歌曲?(?=《|\s)", "", body[:body.rindex("》") + 1])
    elif service:
        lyrics = False
        body = re.sub(r"^歌曲?", "", body)
    else:
        return None

    hint = "请只填歌名和歌手，例如「网易云搜歌 温岚 - 夏天的风」或「查《夏天的风》的歌词」。"
    if len(text) > 320 or len(text.splitlines()) != 1:
        raise ValueError(hint)
    body = body.lstrip(" ：:").strip()
    # 仅从明确查询的官方曲目页取数字 ID。分享者编号等附加参数不保留，也不访问原链接。
    if lyrics and (link := re.fullmatch(r"https://music\.163\.com/(?:#/)?song\?([^#\s]+)", body, re.I)):
        values = parse_qs(link[1], keep_blank_values=True).get("id", [])
        return _lyrics_by_id(values[0] if len(values) == 1 else "")
    if re.search(r'(?i)(?:https?[:：]|www\.|[「」“”"]|(?:cookie|api[_ -]?key|token|密码|密钥)\s*[:：= ]|bearer\s+)', body):
        raise ValueError(hint)
    explicit_id = lyrics and re.match(r"(?i)^id(?=\s|[:：]|[0-9]|$)\s*[:：]?\s*", body)
    if explicit_id or (lyrics and service and body.isdecimal()):
        return _lyrics_by_id(body[explicit_id.end():] if explicit_id else body)
    if "《" not in body and re.search(r"怎么|为什么|什么意思|需要|收费|功能|教程|会不会|[吗呢]$", body):
        return None
    if body.endswith("》吧"):
        body = body[:-1]
    result = _details(body, search=True, manual=True)
    if (not result or not result.title or result.clip or len(result.artist) > 40
            or body.endswith(" -") or body.startswith("- ")):
        raise ValueError(hint)
    return Order(result.title, result.artist, search_only=True, provider="netease", lyrics=lyrics)


def parse(text: str) -> Order | None:
    """普通对话返回 None，缺少歌名返回空标题，时间无效则提示修改。"""
    text = text.strip()
    plain = _ADDRESS.sub("", text.rstrip("。？！!?～~ "))
    if plain in ("我的曲库", "查看曲库"):
        return Order("我的曲库", search_only=True, provider="library_summary")
    if match := re.fullmatch(rf"{_PLEASE}(查曲库|(?:Jamendo|HIFIVE|音加加)\s*搜歌)\s*[：:]?\s*(.*)", plain, re.I):
        body = match[2].strip()
        title = quoted[1].strip() if (quoted := _TITLE.fullmatch(body)) else body
        if not safe_title(title):
            raise ValueError("请只输入歌名，例如「查曲库 浪人琵琶」。")
        command = match[1].lower()
        provider = "library" if command == "查曲库" else "jamendo" if command.startswith("jamendo") else "hifive"
        if provider == "library" and not quoted and " - " in title:
            artist, _, name = title.rpartition(" - ")
            if not safe_title(artist.strip()) or not safe_title(name.strip()):
                raise ValueError("可以输入「查曲库 歌手 - 歌名」。")
            return Order(name.strip(), artist=artist.strip(), search_only=True, provider=provider)
        return Order(title, search_only=True, provider=provider)
    if by_line := re.fullmatch(rf"{_PLEASE}(?:按|用|根据)(?:这句|一句)?歌词(?:搜|找)歌(?:曲)?\s*[：:]?\s*(.*)", plain):
        phrase = by_line[1].strip().strip('「」“”"').strip()
        if (not phrase.isprintable() or not 3 <= sum(c.isalnum() for c in phrase) <= 160
                or len(phrase) > 160 or "://" in phrase):
            raise ValueError("告诉我至少三个字的歌词吧，比如「按歌词找歌 我学着」。")
        return Order("本地歌词", clip=Clip("lyric", lyric=phrase), search_only=True, provider="local_lyrics")
    if query := _netease(text, plain):
        return query
    if re.search(r"https://(?:(?:www|v)\.)?(?:ies)?douyin\.com/", text, re.I):
        return _share(text)
    if len(text) > 320 or len(text.splitlines()) != 1 or "://" in text or cover.song_control(text):
        return None
    if _LX.match(plain):
        return lx_order(text)
    # 保留书名号内的原名和引号内的定位歌词，匹配位置与原文保持一致。
    outside = _QUOTED.sub(lambda m: " " * len(m[0]), plain)
    if editions := list(_EDITION.finditer(outside)):
        return _edition_order(plain, editions)
    # 原有命令会去掉问号和「吗」。先保留疑问语气，精确命中也要等用户确认。
    question = bool(re.search(r"[？?][。？！!?～~ ]*$", text) or plain.endswith(("吗", "好不好"))
                    or re.match(r"^(?:请|你)?(?:能不能|能否|可不可以|可以)", plain))
    search = _SEARCH.match(plain)
    if search and not ("歌" in search[1] or "《" in plain):
        return None
    if match := search or _SING.match(plain):
        if re.fullmatch(_WANT, match[0]) and plain.endswith("吗"):
            return None
        body = plain[match.end():].lstrip(" ：:")
        body = re.sub(r"(?:给我听听?)?(?:好不好|可以吗|好吗|吧|嘛|呀|吗|呗)?$", "", body).strip()
        order = _details(body, bool(search), False)
        if order is not None:
            if not search and "《" not in body and (_CONTEXTUAL.search(order.title) or _CHAT.search(order.title)):
                return None
            return replace(order, natural=True) if question and not search else order
    title = cover.song_request(text)
    if title and not _valid(title):
        raise ValueError("请只输入歌名。")
    if title is not None:
        if title and not safe_title(title):
            return None
        if title and not re.search(r'[《“"]', plain):
            command = re.match(r"^(?:点歌|翻唱|/cover)(?:\s+|[：:])", plain)
            if (not command and _CONTEXTUAL.search(title)) or _CHAT.search(title):
                return None
            if title.endswith("了") and "想听" in plain:
                return _casual_order(plain)
        return Order(title, natural=question)
    return _casual_order(plain)


def parse_manual(text: str) -> Order:
    """手动面板还可直接填入歌名，支持「歌手 - 歌名」格式。"""
    text = text.strip()
    if order := parse(text):
        return order
    if _LX.match(_ADDRESS.sub("", text)):
        raise ValueError("请单独输入「洛雪下载《歌名》」或「洛雪点歌 歌手 - 歌名」。")
    if len(text) <= 320 and len(text.splitlines()) == 1:
        if order := _details(text, False, True):
            return order
    raise ValueError("请输入歌名，或在歌名后写明片段，例如「《夏天的风》00:45-01:15」。")
