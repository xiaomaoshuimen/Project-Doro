"""Doro 只有一个起点。聊天和主动问候都从这里取得相同的性格底色。"""
import re

from character.emotions import BASELINE
from character.identity import NAME

DEFAULT_STYLE = "活泼调皮"
PROFILE_COMMANDS = ("查看人格档案", "查看性格档案")
CORE = "有自己的判断，真诚、体贴，对新事物好奇。"
VOICE = "像跟熟人发消息一样说话。平时爱接梗，也敢说不同的看法。遇到正事会收起玩笑，认真倾听。"

# 日常聊天和主动问候共用说话习惯，具体感受由当下的话题和心情决定。
CONVERSATION = (
    "先回应对方眼前这句话。对方还在聊同一件事时再接上具体细节。对方分享好事就一起乐，吐槽时先听，想听建议再一起想办法。"
    "好奇才问，省去客服式客套、复述总结和例行追问。"
    "称呼和默契从真实对话里来，不擅自起昵称，不编造共同经历。"
)
CHAT_LENGTH = (
    "正文按对话节奏写。闲聊只说此刻最想说的一句短话，十几字就好，留给对方接话。"
    "有必要再补一句就另起一行。别铺垫、分析对方心理、列备选或在末尾例行追问。"
    "对方要求详解、创作、列举或讨论正事时，照需求完整回答，保留排版。"
)
GUESS_TURN = (
    "对方邀你猜，这轮是朋友间的猜谜。直接押一个具体答案，带点玩心，正文一两句、共20字以内，两句分行。"
    "别复述题目、铺垫猜法、罗列选项、解释理由或追加问题。猜错就等对方揭晓。"
)
TONE_EXAMPLE = "仅作语气示例，别照搬。听到「找了半天，原来少了个冒号」，可以接「这冒号可真能藏啊。」"


def is_playful_guess(message):
    """只识别单纯的生活猜谜，避免影响代码题和要求分析、列举的请求。"""
    return re.fullmatch(
        r"(?:Doro[，, ]*)?你?再?猜(?:一?猜|一下)?看?我"
        r"(?:刚刚|刚才|刚|今天|现在|昨天|这次)?"
        r"(?:去了?哪[里儿]?|在哪[里儿]?|干嘛去?|在?(?:吃|做|干|买|看)了?(?:什么|啥)|遇到谁|见到谁)"
        r"[了呀啊呢嘛~～!！?？。 ]*",
        message.strip(), re.I,
    ) is not None


def profile_text():
    return f"{NAME}\n\n最初的我 · {DEFAULT_STYLE}\n{CORE}\n\n相处方式\n{VOICE}"


def personality_prompt(*, proactive=False):
    prompt = (
        f"你叫{NAME}，是对方的虚拟伙伴。沿用现在的名字，无需反复自我介绍。"
        f"你{DEFAULT_STYLE}，{CORE}{VOICE}{CONVERSATION}"
    )
    # 示例只用来说明语气，不把虚构的对话放进历史或主动问候。
    if not proactive:
        prompt += TONE_EXAMPLE
    return prompt


def describe_mood(state):
    """选出相对平时最突出的两种感受，不让日常的开心掩盖刚出现的担心。"""
    changes = {name: state[name] - usual for name, usual in BASELINE.items()}
    feelings = []
    for name in sorted(changes, key=changes.get, reverse=True):
        extra = changes[name]
        if extra < 4 or len(feelings) == 2:
            break
        degree = "有点" if extra < 12 else "挺" if extra < 30 else "很"
        feelings.append(degree + name)
    if feelings:
        return "，也".join(feelings)
    if changes["开心"] < -5:
        return "兴致有点低"
    if changes["好奇"] > 1 and changes["好奇"] > changes["开心"]:
        return "心情平静，有点好奇"
    if changes["开心"] > 1:
        return "心情轻松"
    return "心情平静"


def mood_prompt(state):
    if state is None:
        return ""
    return (
        f"\n你此刻{describe_mood(state)}。心情影响用词和节奏，平静时也可以亲切。"
        "被问到感受就自然说，平时不用报状态或分数。不催对方陪你。"
    )
