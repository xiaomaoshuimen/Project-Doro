"""Doro 在这一轮有多想说话。只影响表达方式，不截断正文，不决定是否打扰用户。"""
import re

from character import interests, personality
from character.emotions import BASELINE
from memory import lifecycle, topics
from time_system.session import parse_time


BRIEF = re.compile(r"长话短说|简短|简洁|简单(?:点|说|讲)|一句话(?:就|说|回答|概括|解释|$)|说重点|少说点|先听我说|"
                   r"(?:别|不用|不要|不必|不需要).{0,4}(?:多说|展开|详细|长篇|太多)")
DETAIL = re.compile(r"详细|展开|细说|具体(?:说|讲|解释|分析)|完整(?:地|的)?(?:说|讲|写|代码)|多说点")
ENGAGED = re.compile(r"然后呢|后来呢|接着呢|我也喜欢|有意思|还想听|想听你|继续聊|你接着讲|再说说")
ACK = re.compile(r"(?:嗯+|哦+|好[的吧]?|行|知道了|明白了|谢谢)[呀啊啦。！!~～\s]*")
LISTEN = re.compile(r"不开心|心情不好|失落|焦虑|烦死|烦躁|好烦|压力好大|孤独|担心|听我说完")


def _recent(now, timestamp):
    """余兴和说了很多话后的停顿都会消退。十五分钟减半，旧时间或时钟倒退不沿用。"""
    stamp = parse_time(timestamp)
    if stamp is None:
        return 0
    seconds = (now - stamp).total_seconds()
    return 0.5 ** (seconds / 900) if 0 <= seconds < 7200 else 0


def assess(text, now, rows, mood, profile, focus, *, previous=None, pending=False, tendency=0):
    """先听对方的意愿。普通闲聊以 35 为起点，兴趣和心情分别相对中性值、个人基线计算。"""
    if (focus.avoid or lifecycle.signal(text) != "活跃" or BRIEF.search(text)
            or personality.BOUNDARY.search(text) or personality.DISTRESS.search(text)):
        return 10
    if lifecycle.is_greeting(text) or lifecycle.playful(text):
        return 30
    if ACK.fullmatch(text) or personality.TIRED.search(text) or LISTEN.search(text):
        return 18

    names = topics.detect(profile["topics"], text) if profile else []
    score = 35 + tendency + (focus.importance - 50) * 0.16
    if names:
        favorite = max(interests.affinity(profile["interests"], name) for name in names)
        score += (favorite - 50) * 0.45
    if mood:
        extra = {k: mood.get(k, usual) - usual for k, usual in BASELINE.items()}
        score += 0.14 * (extra["开心"] + extra["期待"] + extra["好奇"])
        score -= 0.25 * max(extra[k] for k in ("害羞", "难过", "担心", "生气", "无聊"))

    engaged = ENGAGED.search(text) or DETAIL.search(text)
    if engaged:
        score += 16
    if pending:
        score += 10
    # 余兴只延续到同一话题或紧接着的追问。Doro 刚讲了很多时，即使换话题也会收一收。
    if previous and (previous["topic"] in names or (not names and engaged)):
        score += (previous["score"] - 35) * 0.35 * _recent(now, previous["at"])
    for row in rows[-2:]:
        length = max(0, len(row["assistant"]) - 35)
        score -= min(13, length / 8) * _recent(now, row.get("replied_at"))
    return max(0, min(100, round(score)))


def released(score, reply, now, topic):
    """只按实际说出口的内容释放表达欲，不保存原话。"""
    spent = min(40, 3 + len(reply) // 5) if reply.strip() else 0
    return {"score": max(0, score - spent), "at": now.isoformat(),
            "topic": topic if topics.valid_name(topic) else ""}


def hint(score, text):
    """用自然语言替换普通闲聊的长度提示。分数不进入模型或聊天气泡。"""
    if BRIEF.search(text):
        cue = "按对方的要求简短说重点。"
    elif DETAIL.search(text) and lifecycle.signal(text) == "活跃":
        cue = "对方想听细节，按要求讲完整，别为了简短省去关键步骤。"
    elif score <= 20:
        cue = "先倾听，简短回应。对方明确问的事仍要答完整。"
    elif score <= 40:
        return personality.CHAT_LENGTH
    elif score <= 60:
        cue = "有点想分享自己的感受，挑一个具体的点说说就好，短句可以分行。"
    elif score <= 80:
        cue = "兴致挺好，可以聊聊自己的看法或一个有趣的联想，短句可以分行，给对方留点接话的空间。"
    else:
        cue = "你很有分享欲，确实有话想说时可以自然聊上一大段，按意思分段。说尽兴就停，不凑字数。"
    return cue + personality.REPLY_RULES
