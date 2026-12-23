"""Doro 的聊天主流程。桌宠和命令行都从 chat() 进入。"""
import time
from copy import deepcopy
from dataclasses import dataclass
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

from openai import APIConnectionError, APIStatusError

from services.billing import record_usage
from memory import impressions, lifecycle, topics
from memory.conversations import (append_turn, commit, current, flatten, load_book, messages,
                                  new_session, recent_turns)
from character import emotions, expression, growth, interests, intuition, music_taste, needs, personality, thoughts
from character.identity import NAME
from core.initiative import latest_turn
from core import decisions, explore
from core.interaction import ask, say, channel, deliver, reply_parts
from core.turns import BubbleReply, confirmed_text, control, is_local, is_query
from core.commands import handle_local_command, set_usage_display, show_welcome
from memory.prompt import Reaction
from memory.recall import filter_turns
from memory.long_term import PRIVATE, load_memory, save_suggestions
from core.model import Connection, close_client, create_client, generate_reply, open_client
from time_system.network_clock import beijing_now
from services.price_update import start_auto_update
from services.pricing import get_current_price
from services import config, diagnostics, onboarding, storage
from services.history_store import active_path
from time_system.time_chat import last_chat_time
from time_system.session import TimeSession

# 保留默认位置作为应用数据根目录。只有聊天记录本身跟随保存位置变化。
HISTORY_FILE = storage.DATA_DIR / storage.HISTORY


def chat(client, *, show_help=True, online_time=False, greeting=None, on_connection=None,
         contact=None, on_sync_result=None, on_history=None):
    root = HISTORY_FILE.parent
    try:
        path = active_path(root)
        book = load_book(path)
    except (OSError, ValueError, RecursionError) as error:
        diagnostics.record("history", error)
        say(f"{NAME}：无法读取 history.json，原文件已保留。已暂停聊天和记录操作，仍可查看时间、设置和运行诊断。")
        book = None
    settings, warning = config.initialize(root)
    diagnostics.record("settings")
    if warning:
        diagnostics.record("config")
        say(warning)
    def life_tick(now, *, offline=False):
        state = needs.tick(root, now, offline=offline)
        decisions.tick(root, now, state, offline=offline, contact=bool(contact and contact()))

    with TimeSession(root / storage.TIME_STATS, online=online_time, on_tick=life_tick,
                     sync_settings=settings["time"], on_sync_result=on_sync_result) as session:
        if session.warning:
            say(session.warning)
        # 桌宠真正启动时只执行一次。收起聊天窗、重新连接和命令行不触发。
        if on_history and book is not None and not settings["history"]["resume_on_start"]:
            active = current(book)
            if active["turns"] or active.get("song_cards"):
                updated = deepcopy(book)
                new_session(updated)
                if commit(path, book, updated):
                    session.reset_streak()
                    thoughts.clear(root)
                else:
                    # 选择了新对话时，不能在保存失败后悄悄展示或续写旧对话。
                    say("未能新建对话，已保留原记录。请检查保存位置后重启。")
                    book = None
        link = Connection(client, root, on_connection, automatic=online_time)
        if book is None:
            link.reason = "history"
        if on_connection:
            on_connection(link, "")
        try:
            if on_history and book is not None:
                on_history(root, book)
            chat_loop(link, book, session, show_help, greeting)
        finally:
            link.close()


def chat_loop(link, book, session, show_help, greeting=None):
    """读一条消息，先处理本地指令，剩下的交给模型。"""
    show_details = False
    paused = None
    if show_help and book is not None:
        show_welcome(book)

    while True:
        try:
            message = ask("你：").strip()
        except (EOFError, KeyboardInterrupt):
            break

        if not message:
            continue
        if "\n" in message and is_local(message):
            say("请把指令单独发送，这几行没有发给模型。")
            continue
        if message == "再见":
            say(f"{NAME}：再见啦！")
            break
        if message in ("显示用量", "隐藏用量"):
            show_details = set_usage_display(message)
            continue
        # 设置窗口仅在空闲时切换目录。每次新输入都重新定位一次，整轮沿用相同路径。
        try:
            target = active_path(link.root) if book is not None else None
        except (OSError, ValueError) as error:
            diagnostics.record("history", error)
            target = None
        try:
            action = control(message)
            if action == "resume":
                waiting, paused = paused, None
                if (waiting and time.monotonic() < waiting.expires and waiting.target == target
                        and load_book(target) == book
                        and load_memory(link.root / storage.MEMORIES) == waiting.memory):
                    paused = present(waiting, link.root, book, session)
                else:
                    say("刚才的话已经说完啦。")
                continue
            if action in ("drop", "pause"):
                if action == "drop":
                    if target is not None and (paused is None or paused.shown):
                        close_latest(target, book, link.root)
                    paused = None
                continue
            # 新一轮聊天或管理操作都不继承旧草稿，尤其不能在切换或删除后续说。
            if not is_query(message):
                paused = None
            if message == "重新连接":
                link.reconnect()
                if link.online and onboarding.local_only(link.root):
                    onboarding.complete(link.root)
            elif handle_local_command(message, book if target else None, session, link.root, target):
                continue
            elif target is None:
                say(f"{NAME}：当前聊天记录不可用，请检查保存目录和 history.json。本次没有发送或写入。")
            elif is_local(message):
                say("请检查指令格式，本次没有发送给模型。")
            elif link.explain():
                paused = reply_to_message(link, book, session, message, show_details, greeting, target)
        except (EOFError, KeyboardInterrupt):
            break
        except Exception as error:
            diagnostics.record("turn", error)
            say(f"{NAME}：这次操作没能完成。可以继续使用其他功能，或输入「运行诊断」。")


def reply_to_message(link, book, session, message, show_details, greeting, target):
    """完成一轮普通聊天。即使回复没保存，已消耗的用量仍要统计。"""
    client = link.client

    # 同一轮从准备消息到计费，始终使用同一份设置。
    settings = config.load_config(link.root)
    model = settings["model"]
    memory_file = link.root / storage.MEMORIES
    memory = load_memory(memory_file)

    # 用发送时的价格，避免等待期间跨越计价时段。
    now = beijing_now()
    mood = needs.current_mood(link.root, now)
    profile = growth.load(link.root) if memory and memory["mode"] != "暂停" else None
    rows = recent_turns(book, memory, model["context_turns"])
    history, previous = prepare_context(book, memory, rows, message, greeting, now, profile)
    text = confirmed_text(message)
    focus = growth.assess(profile, text, now, history)
    prompt_memory = lifecycle.relevant_memory(memory, message, profile)
    if session.first_meeting is None and not rows and lifecycle.is_greeting(text):
        cue = ("今天第一次打招呼。知道对方喜欢的称呼就自然地叫一声，没有就别猜。"
               "简短地认识一下，不编造共同经历，也不用介绍功能。")
    else:
        cue = lifecycle.cue(text) or focus.cue
    cue += decisions.interrupt(link.root, now, text, focus.importance)
    # 问候可能不携带历史。只在本地看近三轮是否说过相似的话，不把过滤掉的对话重新发送。
    closing = lifecycle.signal(text) != "活跃" and not lifecycle.sharing_result(text)
    if (not closing and not focus.avoid and memory and memory["mode"] == "自动"
            and profile and not topics.blocked(profile["topics"], "音乐")):
        cue += music_taste.hint(link.root, text, now)
    tone = personality.reply_tone(text, [row["assistant"] for row in rows[-3:]], now.hour, closing=closing)
    plan = thoughts.plan(link.root, book, memory, profile, now, rows, text, mood, focus,
                         settings["thinking"]["mode"])
    impression = None
    if memory and memory.get("clues") and lifecycle.signal(text) == "活跃" and not lifecycle.playful(text):
        impression = impressions.context(
            book, memory, message, now.date(), graph=profile["topics"] if profile else {},
            can_ask=bool(profile and not focus.avoid and thoughts.allowed(text) and plan.score >= 35
                         and not plan.candidate and not expression.BRIEF.search(text)),
        )
        if impression:
            prompt_memory = dict(prompt_memory, impression=impression)
    last_question = next((row["content"] for row in reversed(history[:-1]) if row["role"] == "user"), "")
    discovery = explore.for_chat(link.root, text, now, last_question)
    price_info = get_current_price(model=model["name"])
    sent = time.monotonic()
    try:
        reply, usage, suggestions, reaction, *hints = generate_reply(
            client, history, prompt_memory, previous=previous, first=session.first_meeting,
            session=session, settings=settings, mood=mood, focus=cue + plan.style,
            expression=expression.hint(plan.score, text) + "\n" + tone, thought=plan.propose,
            pending=plan.candidate["idea"] if plan.candidate else "",
            **({"discovery": discovery} if discovery is not None else {}),
        )
    except (APIConnectionError, APIStatusError) as error:
        diagnostics.memory_result(reason="incomplete")
        diagnostics.record("request", error)
        link.failed(error, client)
        return
    received = time.monotonic()

    if not reply:
        diagnostics.memory_result(reason="incomplete")
        diagnostics.record("incomplete")
        say(f"{NAME}：这次没有收到完整回复，未保存对话或记忆。")
        if usage is not None:
            record_usage(usage, price_info, show_details=show_details)
        return

    diagnostics.record("reply")
    # 已完成的请求即使被打断，也只记一次用量。续说不重新调用模型。
    record_usage(usage, price_info, show_details=show_details)
    cleaned = lifecycle.clean_greeting(reply, message)
    if cleaned != reply:
        reply, reaction, suggestions, hints = cleaned, None, [], []
    # 只有本地计算看得见被筛掉的上一轮，才能正确理解「别再聊这个了」里的「这个」。
    local = history
    if rows and lifecycle.signal(message) == "封存":
        local = flatten(rows[-1:]) + [history[-1]]
    before = lifecycle.reviewed(rows)[-1][1] if rows else None
    pos = max(book["next_pos"], memory["start"]) if memory else book["next_pos"]
    topic = lifecycle.classify(message, pos, now, before, hints[0] if hints else None)
    turn = PendingTurn(target, local, reply, reply_parts(reply), memory, suggestions,
                       mood, reaction, profile, focus.importance, sent, received, topic,
                       plan=plan, idea=hints[1] if len(hints) > 1 else None,
                       checked=impression["话题"] if impression and "依据" not in impression else None)
    return present(turn, link.root, book, session)


@dataclass
class PendingTurn:
    """只在内存中短暂保留。shown 之前的气泡已经显示，不会重复发送。"""
    target: Path
    history: list
    reply: str
    parts: list
    memory: dict | None
    suggestions: list | None
    mood: dict | None
    reaction: Reaction | None
    profile: dict | None
    importance: float
    sent: float
    received: float
    topic: lifecycle.Topic
    shown: int = 0
    expires: float = 0
    plan: thoughts.Plan | None = None
    idea: dict | None = None
    checked: str | None = None


def present(turn, root, book, session):
    diagnostics.memory_result(reason="incomplete")
    count, pause = deliver(turn.parts[turn.shown:], growth.energy(turn.mood), turn.importance)
    first = turn.shown == 0
    turn.shown += count
    turn.expires = time.monotonic() + 300
    if count == 0:
        return turn if pause else None

    complete = turn.shown == len(turn.parts)
    visible = turn.reply if complete else "\n".join(turn.parts[:turn.shown])
    message = turn.history[-1]["content"]
    note = turn.topic.note()
    if not complete and note["state"] == "活跃":
        note["state"] = "暂停" if pause else "结束"
    start = max(book["next_pos"], turn.memory["start"]) if turn.memory else book["next_pos"]
    rhythm_ms = None
    try:
        if active_path(root) != turn.target:
            raise ValueError("本轮聊天期间保存位置发生变化")
        if first:
            # 只有桌宠支持合并气泡。把本次的等待规则和原记录一起提交，不回学旧版或手动期。
            if (complete and hasattr(channel, "reply") and turn.suggestions is not None
                    and turn.memory and turn.memory["mode"] == "自动"):
                rhythm_ms = intuition.wait_group(message, note)
            saved, replied_at = save_exchange(turn.target, book, message, visible, start,
                                              time.monotonic() - turn.sent, note, rhythm_ms=rhythm_ms)
        else:
            updated = deepcopy(book)
            last = current(updated)["turns"][-1]
            start = last["pos"]
            replied_at = beijing_now()
            last.update(assistant=visible, topic=note, replied_at=replied_at.isoformat(timespec="seconds"))
            saved = commit(turn.target, book, updated)
    except (ValueError, OSError) as error:
        diagnostics.record("history_save", error)
        say(f"{NAME}：保存位置不可用或已更改，本轮对话未保存。")
        return None
    if not saved:
        return None
    if first:
        session.record_chat(turn.sent, turn.received, replied_at)
        if rhythm_ms is not None:
            try:
                intuition.observe(book, turn.memory, replied_at)
            except Exception as error:
                # 节奏观察属于附加功能，异常不能影响本轮的记忆和情绪处理。
                diagnostics.record("growth", error)
    if not complete:
        return turn if pause else None

    # 完整送达后再提交附加信息，避免根据未说出口的内容改变记忆和心情。
    if turn.suggestions is None:  # 截断回复或公开见闻只保留对话，不提取个人记忆。
        return None
    # 完整显示并保存才算一次交流。只传已有的数值，不复制原话、主题或用户信息。
    affinity = 50
    if turn.profile and turn.plan and turn.plan.topic:
        affinity = interests.affinity(turn.profile["interests"], turn.plan.topic)
    if turn.mood is not None and turn.reaction is not None:
        emotions.record_event(root, replied_at, turn.reaction.changes, praised=turn.reaction.praised)
    text = confirmed_text(message)
    state = lifecycle.signal(text)
    # 一次测试不进入长期记忆。结束普通话题仍可保留用户明确分享的事实。
    if not (state == "结束" and "测试" in text) and state != "封存" and not lifecycle.playful(text):
        # 只在本轮正常送达后消解「这版」。模型输入和聊天记录仍保留用户原话。
        opinion = getattr(channel, "song_opinion", None)
        memory_text = message
        if opinion and opinion[0] == message:
            from character import music_taste
            if music_taste._enabled(root, turn.memory):
                memory_text = opinion[1]
        save_suggestions(root / storage.MEMORIES, turn.memory, memory_text, turn.suggestions, start,
                         attention=turn.importance, changes=turn.reaction.changes if turn.reaction else None,
                         today=replied_at.date().isoformat(), book=book, checked=turn.checked)
    else:
        diagnostics.memory_result(reason="filtered")
    if state not in ("结束", "暂停") and turn.topic.state not in ("结束", "暂停"):
        growth.learn(root, turn.profile, turn.history, replied_at, turn.reaction)
    created = thoughts.finish(root, book, turn.memory, turn.profile, replied_at, turn.plan,
                              turn.topic, turn.reply, turn.idea)
    satisfaction = needs.satisfaction(turn.reaction.changes if turn.reaction else {})
    needs.record(root, replied_at, "聊天", affinity=affinity, new_idea=created, satisfaction=satisfaction,
                 tendency=turn.plan.tendency if turn.plan else 0)
    if (turn.memory and turn.memory["mode"] == "自动" and turn.topic.state == "活跃"
            and not PRIVATE.search(message) and not growth.SKIP.search(message)):
        decisions.complete(root, replied_at, "聊天", satisfaction=satisfaction,
                           important=turn.importance >= 80, idea=created,
                           curious=bool(turn.reaction and turn.reaction.changes.get("好奇", 0) > 0))
    return None


def close_latest(target, book, root):
    """单独的「算了」是本地控制。只更新已有轮次标记，不补写对话、刷新时间或产生用量。"""
    memory = load_memory(root / storage.MEMORIES)
    rows = recent_turns(book, memory)
    if not rows or rows[-1] is not current(book)["turns"][-1]:
        return
    topic = lifecycle.reviewed(rows)[-1][1]
    if topic.state not in ("封存", "结束"):
        updated = deepcopy(book)
        current(updated)["turns"][-1]["topic"] = dict(topic.note(), state="结束")
        current(updated)["turns"][-1].pop("rhythm_ms", None)
        if commit(target, book, updated):
            thoughts.clear(root, closed=topic)


def prepare_context(book, memory, rows, message, greeting, now, profile):
    """筛掉过期或已翻篇的内容。时间提示始终使用真实的上次聊天时间。"""
    selected = filter_turns(lifecycle.select(rows, message, now, profile), memory, confirmed_text(message))
    history = flatten(selected)
    notice = greeting() if greeting else None
    if isinstance(notice, BubbleReply):
        turn = latest_turn(book, memory)
        if (memory and memory["mode"] != "暂停" and lifecycle.signal(message) == "活跃"
                and not lifecycle.is_greeting(message) and (notice.pos is None or
                    (turn and turn["pos"] == notice.pos and lifecycle.can_follow(turn, now, profile)))):
            add_message(history, "assistant", notice.context())
    elif notice and not lifecycle.is_greeting(message) and lifecycle.signal(message) == "活跃":
        turn = latest_turn(book, memory)
        if (turn and turn["pos"] == notice[0] and not lifecycle.NAG.search(notice[1])
                and (turn in selected or lifecycle.can_follow(turn, now, profile))):
            add_message(history, "assistant", notice[1])
    add_message(history, "user", message)

    previous = None
    if memory and memory["mode"] != "暂停":
        previous = last_chat_time([current(book)], memory["start"])
    return history, previous


def save_exchange(target, book, message, reply, start, elapsed, note, *, rhythm_ms=None):
    """用本轮耗时还原发送时刻，把问题和回复一起保存。"""
    replied_at = beijing_now()
    sent_at = replied_at - timedelta(seconds=elapsed)
    saved = append_turn(target, book, message, reply, start,
                        sent_at=sent_at, replied_at=replied_at, topic=note, rhythm_ms=rhythm_ms)
    return saved, replied_at


def load_history():
    """取当前对话的所有可见消息，供本地查询与测试。"""
    return messages(load_book(active_path(HISTORY_FILE.parent)))


def add_message(history, role, content):
    record = {
        "role": role,
        "content": content
    }

    history.append(record)


@contextmanager
def chat_client():
    """桌宠和命令行共用同一套启动与退出流程。"""
    client = None if onboarding.local_only(HISTORY_FILE.parent) else open_client(create_client)
    stop_updates = None
    try:
        try:
            stop_updates = start_auto_update(HISTORY_FILE.parent)
        except Exception as error:
            diagnostics.record("prices", error)
        yield client
    finally:
        if stop_updates is not None:
            stop_updates.set()
        close_client(client)


def main():
    try:
        root = HISTORY_FILE.parent
        with storage.data_session(root), diagnostics.session(root), chat_client() as client:
            chat(client, online_time=True)
    except storage.DataSessionError as error:
        say(f"{NAME}：{error}")
        return 1
    except Exception:
        say("聊天启动失败，请检查数据目录或运行诊断。")
        return 1
    return 0
