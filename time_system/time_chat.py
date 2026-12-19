"""时间相关的中文表达。直接问时间由程序回答，其他聊天由模型自己决定是否提起时间。"""
import re
from datetime import timedelta

from character.identity import BIRTHDAY, NAME
from time_system.network_clock import beijing_now, clock
from time_system.session import CHAT_GAP, parse_time


def day_part(hour):
    for end, part in ((5, "凌晨"), (9, "早晨"), (11, "上午"), (14, "中午"),
                      (18, "下午"), (23, "晚上"), (24, "深夜")):
        if hour < end:
            return part


def calendar(day):
    weekday = "一二三四五六日"[day.weekday()]
    return f"{day.year}年{day.month}月{day.day}日，星期{weekday}"


def duration(seconds):
    n = max(0, int(seconds))
    days, rest = divmod(n, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    parts = [f"{n}{unit}" for n, unit in ((days, "天"), (hours, "小时"),
                                           (minutes, "分钟"), (secs, "秒")) if n]
    return "".join(parts[:2]) or "不到 1 秒"


def last_chat_time(sessions, start=0):
    """只从仍保留的完整对话中取时间，删掉的消息不再参与计算。"""
    latest = None
    for session in sessions:
        for turn in reversed(session["turns"]):
            if turn["pos"] < start:
                break
            if "user" in turn and "assistant" in turn:
                if latest is None or turn["pos"] > latest["pos"]:
                    latest = turn
                break
    return parse_time(latest.get("replied_at")) if latest else None


def meeting_text(today, first):
    if first is None:
        return "我还没有记录到我们的初遇日。"
    day = f"{first.year} 年 {first.month} 月 {first.day} 日"
    if today < first:
        return f"初遇日是 {day}，今天的日期还需要核对。"
    number = (today - first).days + 1
    return f"我们在 {day} 认识，今天是相识的第 {number} 天。"


def gap_hint(seconds):
    """给模型一个轻量的语气提示，是否提起间隔仍看本轮话题。"""
    if seconds <= CHAT_GAP:
        return "刚聊过，按对方这句直接接话。"
    if seconds < 3600:
        return "短暂停顿，是否接着聊由对方这句话决定。"
    if seconds < 3 * 3600:
        return "隔了一阵，先看对方想接着聊还是换话题。"
    if seconds < 86400:
        return "隔了几个小时，不追问旧事，不必报时。"
    if seconds < 7 * 86400:
        return "隔天再聊，若气氛合适可以轻轻问候，也可以直接聊正事。"
    return "这段对话已搁置一周以上，适合时可表达重逢的欣喜，别催问行踪。"


def streak_text(session):
    streak = session.streak()
    if streak is None:
        return "现在还没有正在计时的连续聊天。"
    turns, seconds, active = streak
    length = duration(seconds) if seconds >= 60 else "不到 1 分钟"
    if active:
        return f"这段聊了 {turns} 轮，到我上次回复为止共 {length}。"
    return f"上一段聊了 {turns} 轮，共 {length}。之后的空闲没有算进去。"


def offline_text(session):
    seconds = session.offline_duration()
    if seconds is not None:
        return f"这次启动前离线了 {duration(seconds)}。"
    if session.interrupted:
        return "上次退出时间不确定，暂时无法计算离线时长。"
    return "还没有足够的时间记录来计算离线时长。"


def interval_text(now, previous):
    if previous is None or previous > now:
        return "还没有可确认时间的上一轮聊天。"
    return f"上次聊天距今 {duration((now - previous).total_seconds())}。"


def time_context(now, previous=None, first=None, session=None):
    """只放进模型的系统提示，不改写原话或历史记录。"""
    day = now.date()
    facts = [f"北京时间{calendar(day)} {now:%H:%M}（{day_part(now.hour)}，{'周末' if day.weekday() >= 5 else '周一至周五'}）。",
             f"你的生日是{BIRTHDAY}。"]
    if first and day >= first:
        facts.append(f"与这位用户初遇于{first}，相识第{(day-first).days+1}天。")
    else:
        facts.append("与用户的初遇日尚不确定。")
    if previous and previous <= now:
        seconds = (now - previous).total_seconds()
        facts.append(f"本对话上次交流在{previous:%Y-%m-%d %H:%M}，距今约{duration(seconds)}。")
        facts.append(gap_hint(seconds))
        if session is not None:
            streak = session.streak()
            if streak and streak[2] and seconds <= CHAT_GAP:
                facts.append(streak_text(session))
            elif streak is None and session.previous_exit and previous <= session.previous_exit:
                facts.append(offline_text(session))
        facts.append("先接这句话，不催促或责怪对方。")
    facts.append("时间只在相关时提起。不要推断对方作息或去向。别编造离线经历。")
    return "".join(facts)


def together(now, session, previous):
    lines = [meeting_text(now.date(), session.first_meeting)]
    lines.append(interval_text(now, previous))
    lines.append(f"这次启动已运行 {duration(session.elapsed())}。")
    lines.append(streak_text(session))
    lines.append(offline_text(session))
    lines.append(f"累计运行 {duration(session.runtime_before + session.elapsed())}，"
                 f"估计聊了 {duration(session.chat_seconds)}。")
    if session.warning:
        lines.append(session.warning)
    return "\n".join(lines)


DATE_OFFSETS = {"昨天": -1, "今天": 0, "明天": 1, "后天": 2}


def time_query(message):
    """只识别问法，方便界面把本地问题和普通聊天分开。"""
    text = message.strip().rstrip("。！？?!~～ ")
    text = re.sub(rf"^(?:{re.escape(NAME)}|请问)[，,：:\s]*", "", text, flags=re.I)
    if text in ("同步时间", "校准时间"):
        return "同步时间"
    if text in ("查看时间", "时间来源"):
        return "查看时间"
    if re.fullmatch(r"(?:你知道)?(?:现在|当前)?(?:北京)?(?:是|时间是?)?几(?:点(?:钟)?(?:几分)?|时)(?:了|吗|呀|啊|啦|呢)*", text):
        return "几点"
    question = re.fullmatch(r"(昨天|今天|明天|后天)(?:是)?(?:星期几|礼拜几|周几|几月几[号日]|几号|几日|什么日期)(?:呀|啊|呢|了)*", text)
    if question:
        return question[1]
    if text in ("你叫什么", "你叫什么名字", "你是谁"):
        return "名字"
    if text in ("你的生日", "你的生日是哪天", "你的生日是几号", "你什么时候过生日", "你生日是什么时候",
                "你的生日是什么时候", "你什么时候出生的", "你的生日是几月几号", "你生日是哪天", "你是哪天出生的"):
        return "生日"
    if text in ("我们什么时候认识的", "我们是哪天认识的", "我们第一次见面是什么时候", "我们认识多久了",
                "我们认识几天了", "我们认识多少天了", "今天是我们认识的第几天"):
        return "初遇"
    if text in ("我们上次聊天是什么时候", "上次聊天是什么时候"):
        return "上次聊天"
    if text in ("查看相处时间", "查看相处时长"):
        return "相处时间"
    if re.fullmatch(r"(?:我们|咱们)?(?:已经|有)?多久没(?:有)?(?:聊天|聊|说话|联系)(?:了|啦|呀|呢)*", text):
        return "聊天间隔"
    if re.fullmatch(r"(?:我们|咱们)?(?:这次|这回|这段|这一段)?(?:已经|连续)?聊(?:天)?了多久(?:了|啦|呀|呢)*", text):
        return "连续聊天"
    if re.fullmatch(r"(?:你)?(?:这次|上次|刚才)?离线了多久(?:了|啦|呀|呢)*", text):
        return "离线时长"
    if re.fullmatch(r"(?:你)?(?:这次|已经)?(?:启动|在线|运行)了多久(?:了|啦|呀|呢)*", text):
        return "运行时长"
    return None


def local_answer(message, session, book):
    query = time_query(message)
    if query is None:
        return None
    if query == "同步时间":
        request_sync = getattr(session, "request_sync", None)
        if callable(request_sync) and request_sync() is True:
            return ""
        if not session.online:
            return "本次未启用联网校时。"
        session.wake.set()
        return "已在后台请求校时，稍后可以用「查看时间」核对。"
    now = beijing_now()
    if query == "查看时间":
        return f"北京时间 {now:%H:%M:%S}，{day_part(now.hour)}。\n{calendar(now)}。\n{clock.describe()}。"
    if query == "几点":
        note = "（暂用电脑时间）" if clock.anchor is None else ""
        return f"现在是北京时间 {now:%H:%M:%S}。{note}"
    if query in DATE_OFFSETS:
        when = now.date() + timedelta(days=DATE_OFFSETS[query])
        return f"{query}是{calendar(when)}。"
    if query == "名字":
        return f"我是 {NAME} 呀。" if session.first_meeting else f"嗨，我是 {NAME}！"
    if query == "生日":
        return f"我的生日是 {BIRTHDAY.year} 年 {BIRTHDAY.month} 月 {BIRTHDAY.day} 日。那天，我第一次用自己的话跟人打了招呼。"
    if query == "初遇":
        return meeting_text(now.date(), session.first_meeting)
    if query == "上次聊天":
        previous = last_chat_time(book["sessions"])
        if previous and previous <= now:
            return f"我们上次聊天是 {previous:%Y-%m-%d %H:%M}，北京时间。"
        return "还没有可确认时间的上一轮聊天。"
    if query == "相处时间":
        return together(now, session, last_chat_time(book["sessions"]))
    if query == "聊天间隔":
        return interval_text(now, last_chat_time(book["sessions"]))
    if query == "连续聊天":
        return streak_text(session)
    if query == "离线时长":
        return offline_text(session)
    if query == "运行时长":
        return f"我这次已运行 {duration(session.elapsed())}。"
    return None
