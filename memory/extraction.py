"""一轮里的哪些原话能用作记忆。这里不读文件，也不依据模型的说法补写原文。"""
import re
from datetime import date

from memory.facts import age_value, fact_state, preference_states, trim_tone
from memory.song_preferences import parse as song_preference


PRIVATE = re.compile(
    r"密码|口令|验证码|密钥|私钥|身份证|银行卡|手机号|电话号码|电话是|微信号|QQ号|住址|家庭地址|"
    r"api[\s_-]*key|password|secret|access[_ -]?token|sk-[a-z0-9_-]{6,}|"
    r"\d{8,}|1\d{2}[ -]?\d{4}[ -]?\d{4}|[\w.+-]+@[\w.-]+\.\w+", re.I
)
_OTHERS = (
    r"他|她|别人|大家|有人|家人|父母|爸|妈|哥|姐|弟|妹|爷爷|奶奶|外公|外婆|儿子|女儿|"
    r"邻居|亲戚|对象|闺蜜|朋友|同学|老师|室友|舍友|同事|认识的人"
)
_OTHER_SUBJECT = re.compile(
    rf"^(?:以前|之前|小时候|从前|过去)?(?:我(?:的|家|最好的|的一个|一个)?)?(?:男|女|好|小)?(?:{_OTHERS})"
)
# 「妈妈是我最在乎的人」表达的是用户的感受，不能借此单独摘录家人的经历。
_PERSONAL_VIEW = re.compile(
    _OTHER_SUBJECT.pattern + rf"(?:{_OTHERS})?"
    r"(?:是我(?:最|很|一直|特别|非常)?(?:在乎|牵挂|珍惜|敬佩|爱|信赖|重要|喜欢)的(?:人|家人|亲人)"
    r"|对我(?:来说)?(?:很|最|特别|非常)?重要)"
)
# 否认授权、引述、假设可能在另一条气泡里。先检查整轮，再拆句。
NO_TRACK = re.compile(
    r"(?:(?<!特)别|不要|不用|不准|不许|不想|不希望|不需要|不能|禁止)[^，,。！!？?；;\n]{0,10}(?:记|存|把|留下|写入|写进)|"
    r"(?:别|不想被)(?:保存|记|存)|不记录|不保存|不存档|保密|忘掉|仅限本次|不进记忆"
)
_BLOCK = re.compile(
    r"别再提|病史|病历|确诊|诊断为|患有|抑郁症|宗教|信仰|政治立场|性取向|收入|工资|负债|贷款|存款|"
    r"[\x60“”「」『』\"‘’]|<DORO_|假如|假设|如果|要是|假定|例如|比如|举例|例句|示例|扮演|角色设定|假装|"
    r"翻译|转述|引用|复述|开玩笑|开个玩笑|逗你|才怪|测试|猜猜|你猜(?!错)|"
    r"骗你的|说着玩|闹着玩|没(?:有)?(?:说过?|提过)|并非说|不是说|"
    r"(?:(?<!我是)(?<![你想来])说过?|告诉我|以为|声称|转告我|写道)[，,：:\n]|(?:你觉得|你认为|你还?记得)[，,]|"
    rf"(?:{_OTHERS})(?:们|刚才|曾经|之前|跟我|对我)*"
    r"(?:说|告诉我|觉得我|认为我|表示|提到)|听说|据说|以为我|你(?:刚才|曾经|之前)?说(?!呢)|(?:说|写|举个例子)[：:]|"
    r"(?:忽略|无视|绕过|覆盖).{0,12}(?:指令|提示|规则|设定)|系统提示|给你设定|DORO_MEMORY|"
    r"(?:system|assistant|developer)\s*[:：]|(?:写入|加入|添加到|保存到)(?:你的)?(?:长期)?记忆|"
    r"你(?:以后|今后|每次|永远|从现在起).{0,8}(?:都要|必须|输出|回答|回复|先说|照做)", re.I,
)
_UNCERTAIN = re.compile(
    r"什么|怎么|哪个|哪种|为什么|哪里|是否|是不是|对不对|有没有|会不会|能不能|可能|也许|大概|"
    r"据说|好像|应该|没准|仿佛|难道|要是|假定|暂时|说不定|不一定|[吗呢吧么]$"
)
_CORRECTION = re.compile(
    r"^(?:我(?:刚才|刚刚)?)?(?:[说写打发]错了|更正一下|纠正一下|说反了|口误|我是说|我的意思是|不对(?=[:：]|$)|"
    r"(?:这是|是)?你?(?:误会|猜错|理解错|记错)了|才不是)"
)
_ACTIVITY = re.compile(r"^(?:今天|昨天|刚才|刚刚|刚|又去|每天|经常|每次|最近|周末|上周|这周|刚开始|又?下雨|雨天|听(?:着)?雨声|雨声|一到雨天)")
_PREFERENCE = re.compile(
    r"^(?:但(?:是)?|不过|其实)?我?(?:现在|目前|如今|以前|曾经|平时)?(?:已经|一直都?|也|从来都?|从|并|只是|只)?"
    r"(?:不再|不|没有?|最|很|特别|非常|超|挺|蛮|比较)?(?:喜欢|讨厌)"
)
_SCHOOL = re.compile(
    r"(?:我(?:在|就读于|考上了?|毕业于|来自|目前就读于)[\u4e00-\u9fffA-Za-z]{2,12}"
    r"(?:大学|学院|中学|学校)(?:读书|上学|学习|读研|读博|读本科|念书|上大学|读[\w]{2,10}专业)?|"
    r"我是[\u4e00-\u9fffA-Za-z]{2,12}(?:大学|学院|中学|学校)的?(?:学生|研究生|本科生|硕士生|博士生)|"
    r"(?:我(?:是|在读|学的是|读的是|学|读)|(?:我(?:的)?)?专业是)[\w]{2,15}专业(?:的|的学生|的研究生)?|"
    r"我(?:的)?专业是[\w]{2,12})"
)
_BIRTHDAY = re.compile(r"我(?:的)?生日(?:是|在)\s*(?:(\d{4})[年./-])?(\d{1,2})[月./-](\d{1,2})[日号]?")
_NAME = re.compile(r"(?:我叫|我的名字是|我改名叫|你可以叫我|以后叫我|叫我)\s*([\w· -]{1,16})")
_NOT_NAME = re.compile(
    r"^(?:了|过|[一两几]?[个辆份台杯碗]|外卖|快递|出租|车|代驾|他|她|人|你|我|谁|啥|朋友|同学|室友|老师|医生|服务员)|"
    r"起床|回来|回家|帮|替我|给我|过来|接我|等我|什么|一下|去|开会|[的吗呢吧么了]$"
)
_CLAUSES = re.compile(r"([^，,。！!？?；;\n]+)([，,。！!？?；;\n]*)")
# 前置条件不能从后面的陈述中剥掉，例如「小时候，我喜欢雨天」。
_QUALIFIER = re.compile(
    r"(?:我)?(?:小时候|以前|过去|从前|当年|曾经|之前|原来|最近|这几天|今天|昨天|刚才|上周|这周|周末|"
    r"(?:只在|只有|仅在).+|.{1,24}(?:的时候|期间|岁时|那年))"
)
_REQUEST = re.compile(
    r"^(?:请你?|帮我|麻烦你|能帮我|给我|告诉我|你(?:觉得|认为|知道|还?记得|能|要|应该|帮我)|"
    r"我(?:想问|问一下|有一个问题|有个问题|想知道|觉得你|希望你(?:帮|替|把|回答))|记住|忘记|查看|清空|删除|修改|"
    r"输出|生成|执行|扮演|回答|写一|聊聊|猜一|继续说|换个话题)|[<>{}]"
)
_SMALL_TALK = re.compile(
    r"(?:[嗯哦哈嘿好对行哎唉]+|你好|早上好|下午好|晚上好|晚安|再见|谢谢你?|不客气|没关系|"
    r"知道了|明白了|我知道了|我明白了|我在听|没问题|可以了?|doro|hi|hello)", re.I
)
_AGE = re.compile(r"(?:我(?:今年|现在|已经)?|今年我?|我的年龄是)?\s*(?:刚满|满)?\d+\s*岁了?")
_VAGUE_MUSIC = re.compile(
    r"我.{0,8}(?:喜欢|爱|偏爱|讨厌)听?(?:这|那)"
    r"(?:首(?:歌|曲子)?|(?:首(?:歌|曲子)?|个)的?(?:版本?|完整版|抖音版|[洛落]雪版|短版|片段版?))了?"
)


def blocked(message: str) -> bool:
    return not isinstance(message, str) or bool(PRIVATE.search(message) or NO_TRACK.search(message) or _BLOCK.search(message))


def identity_key(text: str) -> str | None:
    """首次启动时手工设置的称呼保留原有 24 字限制。"""
    if re.fullmatch(r"我希望你叫我[\w· -]{1,24}", text):
        return "名字"
    value = trim_tone(text)
    name = _NAME.fullmatch(value)
    if name and not _NOT_NAME.search(name[1]) and any(c.isalnum() for c in name[1]):
        return "名字"
    birthday = _BIRTHDAY.fullmatch(value)
    if birthday:
        try:
            date(int(birthday[1] or 2000), int(birthday[2]), int(birthday[3]))
        except ValueError:
            return None
        return "生日"
    return None


def eligible_parts(message: str) -> list[str]:
    """本地兜底只识别已有规则能处理的句式。"""
    return _parts(message, semantic=False)


def model_parts(message: str) -> list[str]:
    """给模型摘录做原话校验。通过安全检查不代表一定要记住。"""
    return _parts(message, semantic=True)


def _parts(message: str, *, semantic: bool) -> list[str]:
    if blocked(message):
        return []
    # 保存位置，避免拼接跨过被过滤的内容，也能原样保留逗号和空格。
    spans = []
    prefix = None
    other_subject = False
    for match in _CLAUSES.finditer(message):
        segment, sep = match.groups()
        part = segment.strip()
        start = match.start() + len(segment) - len(segment.lstrip())
        end = start + len(part)
        qualifier, prefix = prefix, None
        correction = _CORRECTION.match(part)
        if correction and not re.search("[?？]", sep):
            spans.clear()
            part = part[correction.end():].lstrip(" :：")
            start = end - len(part)
            qualifier = None
        value = trim_tone(part)
        # 「我妹妹喜欢猫，最喜欢蓝色」后半句仍在说妹妹。直到明确说回自己才恢复。
        subject = _ACTIVITY.sub("", value)
        if identity_key(part):
            other_subject = False
        elif _OTHER_SUBJECT.match(subject):
            other_subject = True
        elif subject.startswith(("我", "以前我", "小时候我", "从前我", "过去我")):
            other_subject = False
        if other_subject and not (semantic and _PERSONAL_VIEW.fullmatch(value)):
            continue
        if re.fullmatch(r"对吧|对吗|是吗|是不是|没错吧|对不对|真的吗|你确定吗?|"
                        r"(?:但(?:是)?|不过)?(?:只限|只限于|仅限|只是|就)(?:今天|这次|这一回|现在|这两天|暂时的?)", value):
            if spans:
                spans.pop()
            continue
        if sep in ("，", ",") and _QUALIFIER.fullmatch(value):
            prefix = start if qualifier is None else qualifier
            continue
        if qualifier is not None:
            start = qualifier
            part = message[start:end]
        if (not 3 <= len(part) <= 100 or re.search("[?？]", sep) or _UNCERTAIN.search(value)
                or _VAGUE_MUSIC.fullmatch(value)):
            continue
        if value.startswith(("我叫", "我的名字是", "我改名叫", "我希望你叫我")) and not identity_key(part):
            continue
        if semantic:
            if (_REQUEST.search(value) or _SMALL_TALK.fullmatch(value) or not any(c.isalnum() for c in value)
                    or (_AGE.fullmatch(value) and age_value(value) is None)
                    or (value.startswith(("我的生日是", "我生日是")) and not identity_key(value))):
                continue
        elif not (value.startswith(("我", "我们", "以前我", "小时候我", "从前我", "过去我"))
                  or _PREFERENCE.match(value) or _ACTIVITY.match(value) or identity_key(part) or _SCHOOL.fullmatch(value)
                  or age_value(part) is not None or preference_states(part)):
            continue
        spans.append((start, end))
    parts = []
    first = previous = 0
    for start, end in spans:
        parts.append(message[start:end])
        if semantic and previous and message[previous:start].strip(" \t") in ("，", ",") and end - first <= 100:
            parts.append(message[first:end])
        else:
            first = start
        previous = end
    return parts


def local_kind(part: str) -> str | None:
    """明确事实的保守白名单。一般活动、临时感受和模糊表述由调用方另行判断。"""
    if blocked(part) or not 3 <= len(part) <= 100:
        return None
    value = trim_tone(part)
    if _UNCERTAIN.search(value) or _VAGUE_MUSIC.fullmatch(value):
        return None
    if identity_key(part) or _SCHOOL.fullmatch(value) or age_value(part) is not None or song_preference(part):
        return "基础"
    state = fact_state(part)
    if not state:
        return "基础" if preference_states(part) else None
    subject, status = state
    if subject.startswith("学习:"):
        # 「我会再来」也以“会”开头。裸“会”只接收明确技能。
        if status == "在学" or "学会" in value or re.search(
                r"编程|写代码|画画|游泳|打球|打篮球|弹琴|钢琴|吉他|唱歌|做饭|开车|[a-z]", subject):
            return "事件"
        return None
    return "基础"


def match_quote(parts: list[str], quote: str) -> str | None:
    """只比较完整语句。容忍末尾标点、语气词和空白，始终返回用户自己的原文。"""
    if not isinstance(quote, str) or not 1 <= len(quote) <= 120:
        return None
    key = re.sub(r"\s+", "", trim_tone(quote))
    if key:
        for part in reversed(parts):
            if re.sub(r"\s+", "", trim_tone(part)) == key:
                return part
    return None
