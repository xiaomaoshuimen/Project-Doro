"""用户的喜好、习惯和任务。只记录固定话题、明确态度及有限的日期序号。"""
import re
from datetime import date

from character.interests import EVENTS
from memory import topics


_DAYS = ("interest", "habit", "task")
_LIMIT = 14
_TEMPORARY_DAYS = 14
_DUTIES = EVENTS | {"学习"}
_CHOICES = ("", "喜欢", "不感兴趣", "不再提起")


def _empty():
    return {"choice": "", "temporary": 0, "interest": [], "habit": [], "task": []}


def validate(state):
    if not isinstance(state, dict):
        return False
    for name, row in state.items():
        if not topics.valid_name(name) or not isinstance(row, dict) or row.keys() != _empty().keys():
            return False
        if row["choice"] not in _CHOICES:
            return False
        if type(row["temporary"]) is not int or not 0 <= row["temporary"] <= date.max.toordinal():
            return False
        for key in _DAYS:
            days = row[key]
            if not isinstance(days, list) or len(days) > _LIMIT:
                return False
            if any(type(d) is not int or not 1 <= d <= date.max.toordinal() for d in days):
                return False
            if days != sorted(set(days)):
                return False
    return True


def _record(row, key, day):
    # 同一话题每天每类只计一次。当天有任务依据时，闲聊也不加兴趣分。
    if key == "interest" and (row["choice"] or day in row["task"]
                              or row["temporary"] and day - row["temporary"] < _TEMPORARY_DAYS):
        return
    if key == "task" and day in row["interest"]:
        row["interest"].remove(day)
    # 汇总时，可见的聊天记录可能比已保存的前台统计更早。
    row[key] = sorted({*row[key], day})[-_LIMIT:]


def observe(state, topic, activity, now):
    """由上层在持续使用后调用。未知用途只能说明使用过。"""
    if not topics.valid_name(topic) or activity not in ("工作", "学习", "娱乐", "未知"):
        return
    row = state.setdefault(topic, _empty())
    day = now.date().toordinal()
    if row["choice"] == "不再提起" or (row["habit"] and day < row["habit"][-1]):
        return
    _record(row, "habit", day)
    if activity in ("工作", "学习") or topic in _DUTIES:
        _record(row, "task", day)
    elif activity == "娱乐":
        _record(row, "interest", day)


_CLAUSES = re.compile(r"[\n。！!，,；;]+|(?:但是?|不过|而是|却|可是)|(?<=[？?])")
_RESUME = re.compile(r"可以再?(?:聊|提|谈)|想再?(?:聊|谈)|继续(?:聊|谈)")
_NEED = re.compile(
    r"(?:工作|项目|论文|学习|考试|上课|作业)(?:的)?(?:需要|要求|任务)|"
    r"(?:只是|仅仅是|就是|为了|因为|应付|忙着|赶|完成)(?:为了)?(?:工作|作业|考试|项目|论文)|"
    r"(?:临时|暂时)(?:要|需要|用|查)|(?:帮|替|给)(?:我)?(?:朋友|同学|同事|别人|家人|他|她)"
)
_OTHER = re.compile(r"(?<![跟和])你|他|她|别人|朋友|同学|同事|家人|爸|妈|哥哥|弟弟|姐姐|妹妹|"
                    r"有人|大家|如果|假如|以前|曾经|据说|以为|不是不|不讨厌|不反感|"
                    r"是否|是不是|[吗？?「」“”\"]")
_NEGATIVE = re.compile(r"不(?:再|太|怎么|是|那么|特别|大)?(?:喜欢|爱|感兴趣|感冒)|"
                       r"没(?:有)?(?:什么|啥|太大)?兴趣|讨厌|反感|无感|不是我?的?(?:爱好|兴趣)")
_POSITIVE = re.compile(r"喜欢|热爱|爱好|爱上|感兴趣|有兴趣|最爱|我的兴趣是|^我爱")
_OPINION = re.compile(_NEGATIVE.pattern + "|" + _POSITIVE.pattern)
_PREFIX = re.compile(r"(?:我|自己|个人|最近|现在|其实|真的|一直|确实|平时|对|也|很|最|更|还|"
                     r"挺|特别|超(?:级)?|非常|太|比较|并|完全|一点[也都]|的|和|、|好|越来越)*")


def _choice(part, names):
    # 去掉话题后检查主语，兼容「我对摄影感兴趣」「音乐我很喜欢」。陌生主语不采信。
    for name in names:
        part = topics.PATTERNS[name].sub("", part)
    if _OTHER.search(part):
        return None
    match = _NEGATIVE.search(part) or _POSITIVE.search(part)
    if not match:
        return ""
    if not _PREFIX.fullmatch(part[:match.start()]):
        return None
    return "不感兴趣" if match.re == _NEGATIVE else "喜欢"


def _parts(text):
    for part in _CLAUSES.split(text):
        part = re.sub(r"\s+", "", part)
        if not part:
            continue
        # 「我喜欢音乐不喜欢游戏」没有标点时，按第二个态度词分开。
        first = _OPINION.search(part)
        second = first and _OPINION.search(part, first.end())
        if second:
            left, right = part[:second.start()], part[second.start():]
            names = topics.detect({}, left)
            if names and _choice(left, names) and topics.detect({}, right):
                yield left
                yield right
                continue
        yield part


def learn(state, text, now, previous=""):
    """只从用户自己的话学习。无话题的明确纠正可回指刚才的单个话题。"""
    if not text or topics.PRIVATE.search(text) or topics.NO_TRACK.search(text):
        return
    day = now.date().toordinal()
    last = topics.detect({}, previous or "")
    for part in _parts(text):
        names = topics.detect({}, part)
        stop = topics.silence_requested(part)
        resume = bool(_RESUME.search(part))
        need = bool(_NEED.search(part))
        choice = _choice(part, names)
        if choice is None and not (need or stop):
            if names:
                last = []
            continue
        if need:
            subjects = [name for name in names if name not in _DUTIES]
            names = subjects or (last if len(last) == 1 else names)
        if not names and (stop or resume or choice or need) and (stop or len(last) == 1):
            names = last
        if names:
            last = names
        for name in names:
            row = state.setdefault(name, _empty())
            if stop:
                state[name] = {**_empty(), "choice": "不再提起"}
            elif row["choice"] == "不再提起" and not resume:
                continue
            elif choice:
                row["choice"] = choice
                row["interest"].clear()
            elif resume:
                if row["choice"] == "不再提起":
                    row["choice"] = ""
            elif need:
                row["temporary"] = day
                row["interest"] = [d for d in row["interest"] if d - day >= _TEMPORARY_DAYS]
                _record(row, "task", day)
            else:
                _record(row, "task" if _DUTIES.intersection(names) else "interest", day)


def scores(state, topic, now):
    """按查询日衰减，读取不会改档。至少三个不同日期才可能从行为推测兴趣或习惯。"""
    row = state.get(topic) or _empty()
    choice = row["choice"]
    if choice == "不再提起":
        return {"status": choice, "interest": 0, "habit": 0, "task": 0}
    day = now.date().toordinal()

    def weight(days, half_life):
        return sum(0.5 ** (max(0, day - d) / half_life) for d in days)

    habit = min(100, round(20 * weight(row["habit"], 14)))
    task = min(100, round(33 * weight(row["task"], 5)))
    if row["temporary"]:
        task = max(task, round(100 * weight([row["temporary"]], 5)))
    interest = min(79, round(20 * weight(row["interest"], 14)))
    if choice:
        interest = 100 if choice == "喜欢" else 0
        status = choice
    elif task >= 15:
        status = "暂时需要"
    elif interest >= 45:
        status = "可能感兴趣"
    elif habit >= 45:
        status = "习惯"
    else:
        status = "尚不确定"
    return {"status": status, "interest": interest, "habit": habit, "task": task}
