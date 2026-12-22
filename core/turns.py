"""桌宠的接话规则。只看文字和传入的状态，不访问网络、聊天记录或计时器。"""
import re
from dataclasses import dataclass

from character.identity import NAME
from character.personality import PROFILE_COMMANDS
from memory.chat_commands import SESSION_QUERIES
from memory.long_term import MODES, command_match
from time_system.time_chat import time_query


@dataclass(frozen=True)
class BubbleReply:
    """只在对方接话的这一轮提供背景，绝不伪造一条用户发言。"""
    spoken: str
    idea: str = ""
    reason: str = ""
    pos: int | None = None

    def context(self):
        text = self.spoken
        if self.idea:
            text += "\n（刚才只说了上面的引子，还没说出口的想法是：" + self.idea + "）"
        if self.reason:
            text += "\n（这句话当时是因为" + self.reason + "。）"
        return text


# 查询指令和长期记忆页的帮助按钮共用同一份说明。
MEMORY_HELP = {
    "summary": "各段对话共享记忆，搜索只在本机进行。",
    "items": [
        {"title": "记住一句话",
         "text": "输入「记住 我喜欢看海」，或聊完后输入「记住这件事」。用「查看记忆」核对。"},
        {"title": "看看自己有哪些变化",
         "text": "重复提过的事会显示次数。旧偏好标有「以前」，标为「已纠正」的内容不再引用。可以问「还记得我以前怎么学编程的吗？」"},
        {"title": "搜索和修改",
         "text": "先搜索关键词，再输入「修改记忆 看海 改成 我更喜欢爬山」。匹配多条时请用完整原话。"},
        {"title": "删除和清空",
         "text": "输入「忘记 看海」删除一条。也可在「设置 → 长期记忆」中修改、删除或清空。删除需要再次确认。"},
        {"title": "切换模式",
         "text": "「开启自动记忆」可记录明确的自述。暂时的印象不会直接存成偏好。「关闭自动记忆」后改为手动。两种模式都可能将相关记忆发给模型。"
                 "「暂停记忆」会停止提取和引用。"},
        {"title": "聊天记录",
         "text": "修改、忘记或暂停记忆后，模型从新的一段对话开始。旧聊天记录仍保留在本机。"},
    ],
}

DETAIL_PAGES = {
    "查看兴趣": "interests", "查看话题": "topics", "查看价格": "prices",
    "情绪详情": "mood", "查看直觉": "intuition", "查看音乐审美": "music_taste",
    "对话帮助": "chat_help", "记忆帮助": "memory_help",
}


# 需要单独交给本地指令处理器。输入缺了参数也不能拼进上一条聊天。
COMMANDS = {
    *PROFILE_COMMANDS, *MODES, *DETAIL_PAGES, "再见", "重新连接", "显示用量", "隐藏用量",
    "运行诊断", "查看诊断", "查看设置", "更新价格", "查看统计", "查看费用",
    "查看心情", "查看情绪", "查看话题状态", "清空兴趣和话题",
    "查看表达欲", "查看想法", "清空想法", "查看自主思考", "查看需求", "查看决策", "查看意愿",
    "聊天记录帮助", "会话帮助", "查看聊天记录", "我刚才说了什么",
    "查看相处日历", "相处日历",
    *SESSION_QUERIES, "删除上一轮",
}
PREFIXES = (
    "确认删除", "删除消息", "删除第", "删除记录", "删除聊天记录", "删除最近",
    "清空聊天", "清空所有", "清空全部", "清空当前", "切换对话", "切换会话",
    "删除对话", "删除会话", "新建对话", "新建会话", "兴趣详情", "话题详情",
)


def _addressed(text):
    """允许用名字开头，例如「Doro，等等！」。"""
    return re.sub(rf"^{re.escape(NAME)}[，,：:\s]*", "", text.strip(), flags=re.I)


def control(text: str) -> str:
    """完整短句才控制播放。保留「等等，我还想问……」里的后半句话。"""
    line = _addressed(text).rstrip("。！？?!.~～… ")
    if line in ("等等", "等一下", "等下", "先等等", "稍等", "稍等一下", "停一下",
                "先别说", "先别说了", "先听我说", "听我说完", "我还没说完"):
        return "pause"
    if line in ("别说了", "不用说了", "别继续了", "算了", "不说了"):
        return "drop"
    if line in ("继续说", "接着说", "你继续说", "你接着说", "继续刚才的话",
                "刚才你说到哪了", "你刚才说到哪了"):
        return "resume"
    return ""


def is_local(text: str) -> bool:
    """一条气泡中只要有本地指令，就不和其他内容合并发给模型。"""
    for line in text.splitlines():
        line = line.strip()
        if (line in COMMANDS or line.startswith(PREFIXES) or command_match(line)
                or time_query(line) or control(line)):
            return True
    return False


def corrects(text: str) -> bool:
    """只把开头明确的纠正当成对上一条的修改，普通追问可留到下一轮。"""
    line = _addressed(text)
    return re.match(
        r"(?:(?:等一下|等下|等等)[，,：:\s]*)?"
        r"(?:(?:我)?(?:刚才|刚刚)?(?:说|写|打|发)错了(?!吗|么|吧|[？?])"
        r"|更正一下|口误[，,：:\s]|我的意思是|我是说|不对[，,：:\s]*(?:应该)?是\S)",
        line,
    ) is not None


def confirmed_text(text: str) -> str:
    """保留原对话供理解，更正前的内容不再作为提取长期记忆的依据。"""
    lines = text.splitlines()
    for index in range(len(lines) - 1, 0, -1):
        if corrects(lines[index]):
            return "\n".join(lines[index:])
    return text


def delay_ms(text: str) -> int:
    """只看最后一条气泡。话没说完时多等一会，直接提问时尽快接话。"""
    line = text.strip().rsplit("\n", 1)[-1].strip()
    short = line.rstrip("。！？?!.~～ ")
    if (line.endswith(("，", ",", "：", ":", "…", "..."))
            or short.endswith(("我跟你说", "我和你说", "我想跟你说", "我想问你", "我想说",
                               "我想问你个问题", "你知道吗", "事情是这样的", "我的意思是",
                               "说错了", "然后", "还有", "但是", "不过", "因为", "所以", "其实"))):
        return 5600
    if line.endswith(("？", "?")) or short.endswith(("吗", "呢", "你怎么看", "你觉得怎么样")):
        return 1400
    return 2600


def playback(text: str, energy: float = 0, importance: float = 50) -> str:
    """用户插话时，明确的意愿优先。其余情况参考当下情绪和原话题的重要性。"""
    intent = control(text)
    if intent == "resume":
        return "finish"
    if intent in ("pause", "drop") or corrects(text):
        return "pause"
    if re.match(r"(?:等等|等一下|等下)[，,：:\s]|先听我说|我还没说完|我?有急事|别说了|换个话题",
                _addressed(text)):
        return "pause"
    if energy <= -0.5:
        return "pause"
    if energy >= 0.6 or importance >= 80:
        return "finish"
    return "slow"


def page_query(text: str):
    """返回只读页面名和检索词。界面和聊天线程共用一处判断。"""
    if text in DETAIL_PAGES:
        return DETAIL_PAGES[text], ""
    if text == "查看聊天记录":
        return "history", ""
    if text == "查看需求":
        return "needs", ""
    if text in ("查看决策", "查看意愿"):
        return ("decisions" if text == "查看决策" else "intentions"), ""
    if text in SESSION_QUERIES:
        return "sessions", ""
    if text in ("查看统计", "查看费用"):
        return "stats", ""
    if text in ("查看相处日历", "相处日历"):
        return "calendar", ""
    match = command_match(text)
    if match and match[1] == "查看记忆":
        return "memory", match[2]
    return None


def is_query(text: str) -> bool:
    """这些只读指令既不切换会话，也不修改记录，可以插在两次发送之间。"""
    return ("\n" not in text and is_local(text)
            and (page_query(text) is not None or text.startswith(("查看", "兴趣详情", "话题详情", "情绪详情"))
                 or text in ("我刚才说了什么", "运行诊断")
                 or bool(time_query(text))))
