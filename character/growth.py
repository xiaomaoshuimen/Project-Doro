"""把本轮真实交流转成话题和兴趣变化。两份数据一起保存，不另发模型请求。"""
import json
from copy import deepcopy
from dataclasses import dataclass

from character import interests
from core.interaction import say
from core.turns import confirmed_text
from memory import lifecycle, topics
from memory.chat_commands import confirm_delete
from memory.long_term import PRIVATE
from services import awareness, diagnostics, storage
from time_system.network_clock import beijing_now

SKIP = topics.NO_TRACK


def load(root, *, create=True):
    path = root / storage.GROWTH
    try:
        if not path.exists():
            if not create:
                return None
            data = {"version": 1, "topics": {}, "interests": interests.initial()}
            storage.save_json(path, data)
            return data
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if (not isinstance(data, dict) or data.get("version") != 1
                or not interests.validate(data.get("interests"))
                or not topics.validate(data.get("topics"))):
            raise ValueError
        return data
    except (ValueError, OSError, RecursionError, OverflowError) as error:
        diagnostics.record("growth", error)
        return None


def save(root, data):
    try:
        storage.save_json(root / storage.GROWTH, data)
        return True
    except (ValueError, OSError, RecursionError) as error:
        diagnostics.record("growth", error)
        return False


def energy(mood):
    if not mood:
        return 0
    lively = (mood["开心"] + mood["期待"]) / 2 - 30
    quiet = max(mood[key] for key in ("害羞", "难过", "担心"))
    return min(1, max(-1, (lively - quiet) / 45))


@dataclass
class Focus:
    cue: str = ""
    importance: float = 50
    avoid: bool = False
    favorite: str = ""


def assess(data, text, now, history=()):
    """只给当前话题一点提示。其他话题的名称和历史不带进对话。"""
    if topics.silence_requested(text):
        return Focus("对方希望先停下这个话题，尊重边界，别追问。", avoid=True)
    if not data or PRIVATE.search(text) or SKIP.search(text):
        return Focus()
    graph, likes = data["topics"], data["interests"]
    names = topics.detect(graph, text)
    if any(topics.blocked(graph, name) for name in names):
        return Focus("只回应对方此刻明确问的内容，不追问、不主动延伸。", avoid=True)
    if not names:
        return Focus()
    # 把这轮的紧迫性纳入接话决定。模拟计算，不写回档案。
    preview = deepcopy(graph)
    previous = history[-2]["content"] if len(history) > 1 else ""
    topics.update(preview, names, now, text, previous)
    score = max(topics.importance(preview, name, now, interests.affinity(likes, name)) for name in names)
    # 关联只在当前仍可见的上下文内使用，防止删除、忘记或新建会话后带回旧话题。
    allowed = set(names)
    for line in history[:-1]:
        if line["role"] == "user":
            allowed.update(topics.detect(graph, line["content"]))
    details = [
        topics.hint(graph, names, now, allowed=allowed, liking=lambda name: interests.affinity(likes, name)),
        interests.hint(likes, names),
    ]
    cue = " ".join(item for item in details if item)
    if cue:
        cue = "只作语气参考，别报告数值或虚构经历。" + cue
    return Focus(cue, score)


def learn(root, data, history, now, reaction):
    """同一轮只算一次。兴趣只看 Doro 本轮的直接情绪，不循环累加上次心情。"""
    original = history[-1]["content"]
    text = confirmed_text(original)
    if not data or PRIVATE.search(original) or SKIP.search(original) or lifecycle.signal(text) in ("暂停", "结束"):
        return
    graph = data["topics"]
    names = topics.detect(graph, text)
    if not names and not topics.silence_requested(text):
        return
    previous = history[-2]["content"] if len(history) > 1 and history[-2]["role"] == "assistant" else ""
    if not names and topics.silence_requested(text) and not topics.detect(graph, previous) and len(history) >= 3:
        previous = history[-3]["content"]
    topics.update(graph, names, now, text, previous)
    visible = [name for name in names if not topics.blocked(graph, name)]
    if visible and not topics.silence_requested(text):
        changes = reaction.changes if reaction else {}
        def strength(*keys):
            return min(1, max(0, *(changes.get(k, 0) for k in keys)) / 25)
        positive = strength("开心", "好奇", "期待")
        negative = strength("难过", "生气", "无聊")
        # 只参考聊过多天、用户主动提过的单个话题。多件事混在一起时不猜情绪指向。
        shared = {}
        if len(names) == 1 and positive and not negative:
            name = names[0]
            if name not in interests.EVENTS and graph[name]["days"] >= 2 and graph[name]["own"]:
                shared[name] = awareness.preference(root, name, now)
        interests.update(data["interests"], visible, now, positive, negative, shared=shared)
    save(root, data)


def handle_command(root, message):
    if message not in ("查看兴趣", "查看话题", "清空兴趣和话题") and not message.startswith(("兴趣详情", "话题详情")):
        return False
    data = load(root)
    if not data:
        say("暂时无法读取兴趣和话题，已保留原文件。")
        return True
    if message == "清空兴趣和话题":
        if confirm_delete("清空所有对话共享的话题、关联、音乐审美、歌曲版本统计、待分享想法和本地感知记录，恢复最初的兴趣和表达习惯",
                          kept="聊天记录、长期记忆、心情和用量统计"):
            if load(root, create=False) != data:
                say("数据已经变化，未清空。")
            else:
                interests.reset(data["interests"])
                data["topics"].clear()
                if save(root, data):
                    from character import music_taste, thoughts
                    cleared = thoughts.clear(root, reset_growth=True)
                    reset = awareness.reset(root)
                    music_reset = music_taste.reset(root)
                    say("已经恢复最初的兴趣，话题已清空。"
                        + ("音乐审美已清空。" if music_reset else "音乐审美未能清空，请检查记录文件。")
                        + ("待分享想法和表达习惯已重置。" if cleared else "待分享想法和表达习惯未能重置。")
                        + ("本地感知记录已重置。" if reset else "本地感知记录未能重置，请检查记录文件。"))
                else:
                    say("清空失败，原文件已保留。")
        return True
    name = message[4:].lstrip(" ：:").strip()
    if message.startswith(("兴趣详情", "话题详情")) and not name:
        say("可以输入「兴趣详情 音乐」或「话题详情 编程」。")
    elif "兴趣" in message[:4]:
        say(interests.describe(data["interests"], name))
    else:
        say(topics.describe(data["topics"], beijing_now(), name,
                            liking=lambda key: interests.affinity(data["interests"], key)))
    return True
