"""Doro 的聊天主流程。桌宠和命令行都从 chat() 进入。"""
import time
from contextlib import contextmanager
from datetime import timedelta

from openai import APIConnectionError, APIStatusError

from services.billing import record_usage
from memory.conversations import append_turn, context, current, load_book, messages
from character.identity import NAME
from core.initiative import latest_turn
from core.interaction import ask, say
from core.commands import handle_local_command, set_usage_display, show_welcome
from memory.long_term import load_memory, save_suggestions
from core.model import Connection, close_client, create_client, generate_reply, open_client
from time_system.network_clock import beijing_now
from services.price_update import start_auto_update
from services.pricing import get_current_price
from services import config, diagnostics, storage
from services.history_store import active_path
from time_system.time_chat import last_chat_time
from time_system.session import TimeSession

# 保留默认位置作为应用数据根目录。只有聊天记录本身跟随保存位置变化。
HISTORY_FILE = storage.DATA_DIR / storage.HISTORY


def chat(client, *, show_help=True, online_time=False, greeting=None, on_connection=None):
    root = HISTORY_FILE.parent
    try:
        book = load_book(active_path(root))
    except (OSError, ValueError, RecursionError) as error:
        diagnostics.record("history", error)
        say(f"{NAME}：无法读取 history.json，原文件已保留。已暂停聊天和记录操作，仍可查看时间、设置和运行诊断。")
        book = None
    settings, warning = config.initialize(root)
    diagnostics.record("settings")
    if warning:
        diagnostics.record("config")
        say(warning)
    with TimeSession(root / storage.TIME_STATS, online=online_time,
                     sync_settings=settings["time"]) as session:
        if session.warning:
            say(session.warning)
        link = Connection(client, root, on_connection, automatic=online_time)
        if book is None:
            link.reason = "history"
        if on_connection:
            on_connection(link, "")
        try:
            chat_loop(link, book, session, show_help, greeting)
        finally:
            link.close()


def chat_loop(link, book, session, show_help, greeting=None):
    """读一条消息，先处理本地指令，剩下的交给模型。"""
    show_details = False
    if show_help and book is not None:
        show_welcome(book)

    while True:
        try:
            message = ask("你：").strip()
        except (EOFError, KeyboardInterrupt):
            break

        if not message:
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
            if message == "重新连接":
                link.reconnect()
            elif handle_local_command(message, book if target else None, session, link.root, target):
                continue
            elif target is None:
                say(f"{NAME}：当前聊天记录不可用，请检查保存目录和 history.json。本次没有发送或写入。")
            elif link.explain():
                reply_to_message(link, book, session, message, show_details, greeting, target)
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
    history, previous = prepare_context(book, memory, message, greeting, model["context_turns"])

    # 用发送时的价格，避免等待期间跨越计价时段。
    price_info = get_current_price(model=model["name"])
    sent = time.monotonic()
    try:
        reply, usage, suggestions = generate_reply(
            client, history, memory, previous=previous, first=session.first_meeting,
            session=session, settings=settings
        )
    except (APIConnectionError, APIStatusError) as error:
        diagnostics.record("request", error)
        link.failed(error, client)
        return
    received = time.monotonic()

    if not reply:
        diagnostics.record("incomplete")
        say(f"{NAME}：这次没有收到完整回复，未保存对话或记忆。")
        if usage is not None:
            record_usage(usage, price_info, show_details=show_details)
        return

    diagnostics.record("reply")
    say(f"{NAME}：", reply)
    start = max(book["next_pos"], memory["start"]) if memory else book["next_pos"]
    try:
        if active_path(link.root) != target:
            raise ValueError("本轮聊天期间保存位置发生变化")
        saved, replied_at = save_exchange(target, book, message, reply, start, received - sent)
    except (ValueError, OSError) as error:
        diagnostics.record("history_save", error)
        say(f"{NAME}：保存位置不可用或已更改，本轮对话未保存。")
        saved = False
    record_usage(usage, price_info, show_details=show_details)
    if saved:
        session.record_chat(sent, received, replied_at)
        save_suggestions(memory_file, memory, message, suggestions, start)


def prepare_context(book, memory, message, greeting=None, turns=None):
    """准备临时消息和上一轮时间，不改本地聊天记录。"""
    history = context(book, memory, turns)
    # 用户可能在回答刚才的主动问候。只接回当前一轮已送达的那一句。
    notice = greeting() if greeting else None
    if notice:
        turn = latest_turn(book, memory)
        if turn and turn["pos"] == notice[0]:
            add_message(history, "assistant", notice[1])
    add_message(history, "user", message)

    previous = None
    if memory and memory["mode"] != "暂停":
        previous = last_chat_time([current(book)], memory["start"])
    return history, previous


def save_exchange(target, book, message, reply, start, elapsed):
    """用本轮耗时还原发送时刻，把问题和回复一起保存。"""
    replied_at = beijing_now()
    sent_at = replied_at - timedelta(seconds=elapsed)
    saved = append_turn(target, book, message, reply, start,
                        sent_at=sent_at, replied_at=replied_at)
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
    client = open_client(create_client)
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
