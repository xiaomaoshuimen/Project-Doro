"""话题的时效和边界。每轮只附带类别、起点及明确的状态，原对话保持不变。"""
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from character.personality import is_playful_guess
from core.turns import confirmed_text
from memory import topics
from memory.long_term import PRIVATE, profile_key
from time_system.session import parse_time


def is_greeting(text):
    line = re.sub(r"[\s，,。！？!?.~～、：:]", "", text.casefold()).replace("doro", "")
    return bool(re.fullmatch(r"(?:你[好早]|您好|嗨嗨?|哈[啰喽罗]|嘿嘿?|hello|hi|hey|早[安上好]*|"
                             r"下午好|晚上好|中午好|午安|在吗|在不在|我[又]?来啦|我回来了|好久不见)[呀啊啦哇哦呢嘛]*", line))


# 不同事情能自然延续的时长。主动重提、明确在意可以延长，玩笑有硬上限。
LIFETIMES = {
    "玩笑": timedelta(minutes=10), "闲聊": timedelta(hours=1),
    "倾诉": timedelta(hours=12), "待办": timedelta(days=3), "目标": timedelta(days=30),
}

# 一件事告一段落时，分享成果和明确说不想聊，需要不同的回应。
RESULT = re.compile(
    r"猜对了(?![吗么？?])|猜中了(?![吗么？?])|"
    r"(?<!没)(?:解决了|搞定了|搞好了|弄好了|问题已解决|已经解决)(?![了吗么？?])"
)
END = re.compile(
    r"不猜了|(?:别|不用|不要|不想)再?猜|不玩了|(?:只是?|就是|刚才是|那是|这是|刚刚是|纯属)"
    r"(?:一个|个|在|为了)?(?:测试(?:词|用例)?(?!报告|失败|结果|环境|数据|代码|功能|人员)|测一下|试试|开玩笑|玩笑)|开个玩笑|测试(?:而已|结束)|"
    r"(?<!没)已经结束(?![了吗么？?])|到此为止|翻篇|换个话题|"
    r"先不聊|先聊到这|就到这|结束(?:这个)?话题|(?:^|[，。！,\n])(?:算了|没事了|不聊了|不说了)(?:吧|啊)?[呀。！!，,\s]*$"
)
PAUSE = re.compile(r"回头再(?:说|聊)|一会儿?再(?:说|聊)|晚点再(?:说|聊)|待会儿?再(?:聊|说)|先放一放|先暂停|之后再聊")
REOPEN = re.compile(r"继续(?:聊|说|谈|讲|上次|刚才|之前)|接着(?:聊|讲|谈)|回到|重新(?:聊|说|谈)|"
                    r"可以再?(?:聊|提|谈)|想再?(?:聊|谈)|还记得|之前说到|上次说到")
GAME = re.compile(r"猜(?:个|一个|一下|一猜)?(?:谜|谜语|灯谜)|来(?:讲|个|一个)笑话|讲个笑话|脑筋急转弯|"
                  r"^(?:你来|你)?猜猜(?:看)?[呀嘛啊。！!？?]*$")
TRY_AGAIN = re.compile(r"^(?:那|你|那你)?(?:再猜|继续猜|接着猜|再来一猜)|(?:上次|刚才|之前).{0,8}猜")
PLAY_ON = re.compile(r"^(?:不对|错了|猜错|没猜|没中|差一点|再猜|继续猜|你再猜|接着猜|给你[个一]?提示|"
                     r"提示|答案|是[个在]|不是|对了|对啦|我去了|其实是|我刚去|你猜|猜对|猜中|猜到了|猜不到)")
VENT = re.compile(r"好累|很累|太累|不开心|难过|委屈|失落|焦虑|烦死|烦躁|好烦|压力好大|害怕|心情|想哭|崩溃|伤心|孤独|担心")
GOAL = re.compile(r"长期|梦想|目标|坚持|今年打算|以后想|计划用|接下来(?:几个月|一年)|每天都要")
EVENT = re.compile(r"考试|答辩|考研|毕业|面试|开题|还有问题|没解决|还没做完|还没弄好|还没完成|截止|卡住|遇到.{0,6}问题|怎么解决")
IMPORTANT = re.compile(r"很重要|最重要|特别重要|很重视|很在意|很在乎|特别在意|一定要|对我重要")
NAG = re.compile(r"(?:猜|到底|上次|之前|那天|那次).{0,14}(?:去哪|去了哪|去的哪|去哪儿|到底是哪|猜出来|揭晓|公布答案)|"
                 r"还没(?:告诉|说).{0,12}(?:答案|去哪|去了哪)|(?:上次|之前|那天|刚才).{0,12}(?:谜底|答案呢|猜谜)")


def playful(text):
    return any(is_playful_guess(line) or GAME.search(line) for line in text.splitlines())


def category(text):
    if playful(text) or TRY_AGAIN.search(text):
        return "玩笑"
    if GOAL.search(text):
        return "目标"
    if EVENT.search(text):
        return "待办"
    if VENT.search(text):
        return "倾诉"
    return "闲聊"


def signal(text):
    """本地表达始终优先于模型建议。临时停下与明确拒绝继续谈分开处理。"""
    if END.search(text) or RESULT.search(text):
        return "结束"
    if PAUSE.search(text):
        return "暂停"
    if topics.silence_requested(text):
        return "封存"
    return "活跃"


@dataclass(frozen=True)
class Topic:
    root: int
    kind: str
    state: str
    text: str
    when: datetime | None

    def note(self):
        # 只往本轮历史附加有限的枚举和起点。正文与时间沿用原记录。
        return {"root": self.root, "kind": self.kind, "state": self.state}

    def status(self, now, profile=None):
        if self.state in ("结束", "封存"):
            return self.state
        graph = profile["topics"] if profile else {}
        names = topics.detect(graph, self.text)
        if any(topics.blocked(graph, name) for name in names):
            return "封存"
        if not self.when:
            return "结束" if self.kind == "玩笑" else self.state
        age = now - self.when
        lifetime = LIFETIMES[self.kind]
        # 只看用户主动说过的次数与明确意愿，Doro 自己追问不能增加时长。
        repeated = any(graph.get(name, {}).get("own", 0) >= 3 for name in names)
        if self.kind != "玩笑" and (repeated or IMPORTANT.search(self.text)):
            lifetime *= 2
        if age < timedelta(0) or age >= lifetime:
            return "结束"
        if age >= lifetime / 2:
            return "淡化"
        return self.state


def _same_subject(before, text):
    if not before or is_greeting(text) or (playful(text) and not TRY_AGAIN.search(text)):
        return False
    if before.kind == "玩笑":
        return bool(PLAY_ON.search(text) and not VENT.search(text))
    old = set(topics.detect({}, before.text))
    new = set(topics.detect({}, text))
    if old and new:
        return bool(old & new)
    if new or category(text) != "闲聊":
        return False
    return bool(re.match(r"^(?:对|不对|是的|继续|然后|还有|那|这个|它|刚才|嗯|好呀|因为|所以|没错)", text))


def classify(text, pos, when, before=None, hint=None):
    """决定新输入属于哪件事。不要把刚换的话题算成对旧问题的回应。"""
    text = confirmed_text(text).strip()
    state = signal(text)
    kind = category(text)
    if is_greeting(text):
        state = "结束"
    if state == "活跃":
        if hint in ("结束", "暂停") and not is_greeting(text):
            state = hint
        elif hint == "跟进" and kind == "闲聊" and not is_greeting(text):
            kind = "待办"
    previous = before and (not when or before.status(when) not in ("封存", "结束"))
    if previous and before.kind == "玩笑" and not VENT.search(text) and _same_subject(before, text):
        kind = "玩笑"  # 不让「跟进」建议把玩笑升级为待办事项。
    root = pos
    closes_previous = state != "活跃" and not is_greeting(text)
    if previous and (closes_previous or _same_subject(before, text)):
        root = before.root
        if kind == "闲聊":
            kind = before.kind
    return Topic(root, kind, state, text, when)


def read_turn(turn, before=None):
    """兼容以前的聊天记录。缺少标签时只从用户的话推断，绝不拿回复刷新时间。"""
    text = confirmed_text(turn["user"]).strip()
    when = parse_time(turn.get("sent_at")) or parse_time(turn.get("replied_at"))
    note = turn.get("topic")
    if (isinstance(note, dict) and type(note.get("root")) is int and 0 <= note["root"] <= turn["pos"]
            and isinstance(note.get("kind"), str) and note["kind"] in LIFETIMES
            and note.get("state") in ("活跃", "暂停", "结束", "封存")):
        return Topic(note["root"], note["kind"], note["state"], text, when)
    return classify(text, turn["pos"], when, before)


def can_follow(turn, now, profile=None):
    """主动问候先在本地检查。只有用户留下的、仍活跃的事情才有后续。"""
    if not turn or not turn.get("user") or not turn.get("assistant"):
        return False
    topic = read_turn(turn)
    if (not topic.when or topic.kind == "玩笑" or is_greeting(topic.text)
            or signal(topic.text) != "活跃" or PRIVATE.search(turn["user"])
            or topics.NO_TRACK.search(turn["user"])):
        return False
    if re.fullmatch(r"(?:嗯+|好|对|是的|行|知道了|哈哈+|哦+|谢谢)[呀啊啦呢吧的。！!？?]*", topic.text):
        return False
    return topic.status(now, profile) == "活跃"


def reviewed(rows):
    """把同一件事串起来。无时间的老记录不自动延续玩笑。"""
    result = []
    previous = None
    for row in rows:
        previous = read_turn(row, previous)
        result.append((row, previous))
    return result


def select(rows, text, now, profile=None):
    """筛选发给模型的完整问答，保留文件中的历史原貌。"""
    text = confirmed_text(text).strip()
    if not rows or is_greeting(text) or signal(text) != "活跃" or (playful(text) and not TRY_AGAIN.search(text)):
        return []
    timeline = reviewed(rows)
    latest = {item.root: item for _, item in timeline}
    last = timeline[-1][1]
    requested = set(topics.detect({}, text))
    explicit = bool(REOPEN.search(text))
    replay = bool(TRY_AGAIN.search(text))
    game_root = next((item.root for _, item in reversed(timeline) if item.kind == "玩笑"), None)
    selected = []
    for row, item in timeline:
        head = latest[item.root]
        status = head.status(now, profile)
        names = set(topics.detect({}, item.text))
        related = bool(names & requested)
        resume = explicit and (related or (not requested and item.root == last.root
                                           and status != "封存" and "还记得" not in text))
        if is_greeting(item.text) or signal(item.text) != "活跃":
            continue
        if item.kind == "玩笑":
            # 只接用户明确给的提示或追问。普通寒暄、换话题都不会继承谜面。
            resume = replay and item.root == game_root
            if not resume and not (head is last and status in ("活跃", "淡化") and _same_subject(last, text)):
                continue
            resume = True
        elif replay and game_root is not None:
            continue
        elif NAG.search(row["assistant"]):
            continue  # 兼容旧版曾在无关对话里追问去向的记录。
        if status in ("封存", "结束") and not resume:
            continue
        if status in ("暂停", "淡化") and not (resume or related):
            continue
        if (explicit or names) and requested and not related and not resume:
            continue
        if (item.kind in ("待办", "目标", "倾诉") and not (related or resume)
                and (head is not last or (requested and names)
                     or (head.when and now - head.when > timedelta(hours=1)))):
            continue
        selected.append(row)
    return selected


def relevant_memory(memory, text, profile):
    """只裁剪这次召回的副本。旧测试、明确封存的内容不会靠相邻词再次混入。"""
    if not memory or memory["mode"] == "暂停":
        return memory
    names = set(topics.detect({}, text)) if REOPEN.search(text) else set()
    graph = profile["topics"] if profile else {}
    keep = []
    greeting = is_greeting(text)
    for item in memory["items"]:
        fact = item["text"]
        if greeting and profile_key(fact) != "名字":
            continue
        if playful(fact) or NAG.search(fact):
            continue
        if any(topics.blocked(graph, label) and label not in names for label in topics.detect(graph, fact)):
            continue
        keep.append(item)
    return dict(memory, items=keep)


def sharing_result(text):
    return (bool(RESULT.search(text)) and not END.search(text) and not PAUSE.search(text)
            and not topics.silence_requested(text))


def cue(text):
    if is_greeting(text):
        return "像见到熟悉的人那样，带点见到对方的开心。只回眼前这句，不翻旧话或催问结果。"
    if sharing_result(text):
        return "事情有了结果。听听对方的语气，开心就一起庆祝，累了就先陪陪。到这里自然收尾，别再追问。"
    if signal(text) != "活跃":
        return "对方想把刚才的话题放下，简短接住，别追问。若有新内容就聊新内容。"
    return ""


def clean_greeting(reply, text):
    """在模型仍试图追问时去掉那句，保留它自己的问候。"""
    if not is_greeting(text) or not NAG.search(reply):
        return reply
    parts = re.split(r"(?<=[。！？!?])|\n", reply)
    kept = [part for part in parts if not NAG.search(part) and not re.search(r"到底是哪|猜|揭晓", part)]
    return "".join(kept).strip() or "嘿，来啦！"
