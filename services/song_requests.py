"""把完整的一条消息解析成曲目、片段和操作。分享链接只在本机校验。"""
from dataclasses import dataclass
import re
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


_ADDRESS = re.compile(r"^doro[,，、\s]*", re.I)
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
_PART = r"(?:副歌(?:部分|片段)?|高潮(?:部分)?|一?小?段|片段)"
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


def _clip(kind, seconds=25, *, start=0, lyric=""):
    if not 0.7 <= seconds <= 600 or start < 0 or start + seconds > 600:
        raise ValueError(_RANGE_ERROR)
    if kind == "lyric" and (sum(c.isalnum() for c in lyric) < 2 or len(lyric) > 160):
        raise ValueError("请在引号里写两字以上的歌词，或直接告诉我起止时间。")
    return Clip(kind, seconds=seconds, start=start, lyric=lyric)


def _segment(text, default=25):
    """只接受完整的片段描述，无法识别时不能擅自改唱整首。"""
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
            kind = "chorus" if (m[1] or "").startswith(("副歌", "高潮")) else "excerpt"
            return _clip("range" if m[2] and not m[1] else kind, _seconds(m[3]) if m[3] else default)
    if re.fullmatch(rf"(?:{_PART})?(?:从|前|第)?[-+]?\d[\d.:秒钟开始唱到至第~～—–+-]*", text):
        raise ValueError(_RANGE_ERROR)
    return None


def _valid(value):
    return (0 < len(value) <= 80 and value.isprintable() and not value.lower().endswith(cover.MEDIA)
            and not re.search(r'[/\\:@<>|《》]|(?:www\.|https?:|sk-)\S+|\d{11,}', value, re.I))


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
    if not _valid(title):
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


def _details(body, search, manual):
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
        suffix = re.search(r'(?:[ ,，]+|的)?(?:副歌|片段|从[第\d“「"]|前\d+秒|\d+:[0-9]|歌词[:：])|\s+\d+秒', name)
        if suffix:
            name, tail = name[:suffix.start()].strip(), name[suffix.start():].strip(" ，,")
        if " - " in name:
            artist, name = [s.strip() for s in name.split(" - ", 1)]
        if not manual and not search and not artist and not clip and not tail:
            return None  # 无新指令时交给原有的严格点歌规则。
        if not manual and (re.search(r"怎么样|好听|为什么|怎么|什么|的时候|多少钱|歌词|别唱|不要唱|不想听|好不好", name)
                           or not re.fullmatch(r"[\w ·&'.#-]*", name)):
            return None
        if not manual and name in ("歌", "歌曲", "首歌", "一首歌"):
            name = ""
    if tail:
        clip = _segment(tail, clip.seconds if clip else 25)
        if not clip:
            return None
    if (name and not _valid(name)) or (artist and not _valid(artist)):
        raise ValueError("请只填歌名和歌手，分享抖音时请使用完整的作品链接。")
    return Order(name, artist, clip, search_only=search)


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
        if not _valid(title):
            raise ValueError("请只输入歌名，例如「查曲库 浪人琵琶」。")
        command = match[1].lower()
        provider = "library" if command == "查曲库" else "jamendo" if command.startswith("jamendo") else "hifive"
        if provider == "library" and not quoted and " - " in title:
            artist, _, name = title.rpartition(" - ")
            if not _valid(artist.strip()) or not _valid(name.strip()):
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
            return order
    title = cover.song_request(text)
    if title and not _valid(title):
        raise ValueError("请只输入歌名。")
    return Order(title) if title is not None else None


def parse_manual(text: str) -> Order:
    """手动面板还可直接填入歌名，支持「歌手 - 歌名」格式。"""
    text = text.strip()
    if order := parse(text):
        return order
    if len(text) <= 320 and len(text.splitlines()) == 1:
        if order := _details(text, False, True):
            return order
    raise ValueError("请输入歌名，或在歌名后写明片段，例如「《夏天的风》00:45-01:15」。")
