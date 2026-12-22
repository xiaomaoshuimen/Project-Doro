"""会话管理指令都在本地完成。所有删除操作都有预览和独立的二次确认。"""
import re
from copy import deepcopy

from character.identity import NAME
from core.interaction import ask, channel, say
from memory.conversations import commit, current, display_records, entries, new_session, song_cards

HELP = f"""{NAME}：聊天记录管理
  查看聊天记录          列出当前对话中的消息编号
  删除消息 3            只删第 3 条，保留同一轮的另一条
  删除最近 2 轮         删除当前对话最后两轮，残留的单条也算一轮
  清空当前对话          清空当前对话的文字和歌曲卡片，保留录音
  新建对话 读书笔记     名称可省略，创建后自动切换
  对话列表 / 切换对话 1 / 删除对话 2
  清空全部聊天记录      删除所有会话并新建一个空对话
  每次删除都要再次输入「确认删除」。其他输入取消。长期记忆和用量统计保留。"""
SPEAKER = {"user": "你", "assistant": NAME}
SESSION_QUERIES = ("对话列表", "会话列表", "查看对话列表", "查看会话列表", "查看所有对话", "查看所有会话")


def label(session):
    return f"[{session['id']}] {session['title']}"


def session_summary(item, active, next_pos=float("inf")):
    """列表和删除预览共用同一个名称，未命名时用第一句话辨认。"""
    last = item["turns"][-1] if item["turns"] else {}
    preview = last.get("assistant") or last.get("user", "")
    cards = song_cards(item, next_pos)
    if cards and cards[-1]["pos"] > last.get("pos", -1):
        preview = f"翻唱《{cards[-1]['title']}》"
    title = item["title"]
    if title == f"对话 {item['id']}":
        first = next((turn["user"] for turn in item["turns"] if turn.get("user")), "")
        title = first or (cards[0]["title"] if cards else preview) or "新对话"
    return dict(id=item["id"], title=" ".join(title.split()), last=preview, active=item["id"] == active)


def session_rows(book):
    return [session_summary(item, book["active"], book["next_pos"]) for item in reversed(book["sessions"])]


def show_sessions(book):
    say(f"{NAME}：你的对话")
    for session in book["sessions"]:
        flag = " ← 当前" if session["id"] == book["active"] else ""
        count = len(song_cards(session, book["next_pos"]))
        songs = f" · {count} 张歌曲卡片" if count else ""
        say(f"  {label(session)} · {len(session['turns'])} 轮{songs}{flag}")


def show_history(book):
    session = current(book)
    records = display_records(book)
    if not records:
        say("还没有聊天记录")
        return
    say(f"{NAME}：{label(session)} 的聊天记录，共 {len(session['turns'])} 轮")
    number = 0
    for record in records:
        if record["role"] == "song":
            say(f"  翻唱《{record['content']}》 {record['song']['detail']}")
            continue
        number += 1
        say(f"  [{number}] {SPEAKER[record['role']]}：{record['content']}")
    say("  输入「删除消息 编号」可删除单条，输入「对话帮助」查看其他操作。")


def confirm_delete(description, *, kept="长期记忆和用量统计"):
    say(f"{NAME}：即将{description}。此操作无法撤销，{kept}将保留。")
    try:
        answer = ask("请输入「确认删除」继续，直接回车或输入其他内容取消：", confirmation=True)
    except (KeyboardInterrupt, EOFError):
        answer = ""
    if answer.strip() == "确认删除":
        return True
    say(f"{NAME}：已取消，未删除任何内容。")
    return False


def _card_count(sessions):
    return sum(len(s["song_cards"]) for s in sessions if isinstance(s.get("song_cards"), list))


def _contents(messages, cards):
    if not cards:
        return f"{messages} 条消息"
    prefix = f"{messages} 条消息和 " if messages else ""
    return f"{prefix}{cards} 张歌曲卡片（保留录音文件）"


def delete_messages(session, action, number):
    """只在副本中准备要删除的内容，返回给用户核对的说明。"""
    rows = list(entries(session))
    turns = session["turns"]
    cards = _card_count([session])
    if action == "clear" and (rows or cards):
        turns.clear()
        session.pop("song_cards", None)
        return f"清空当前对话 {label(session)} 的全部 {_contents(len(rows), cards)}，不影响其他对话"
    if not rows:
        say(f"{NAME}：当前对话没有可删除的消息。")
        return None
    if action == "single":
        if not 1 <= number <= len(rows):
            say(f"{NAME}：当前只有 {len(rows)} 条消息，请先查看聊天记录。")
            return None
        turn, role = rows[number - 1]
        value = turn.pop(role)
        turn.pop("sent_at" if role == "user" else "replied_at", None)
        turn.pop("rhythm_ms", None)
        preview = " ".join(value.split())
        if len(preview) > 60:
            preview = preview[:60] + "…"
        if not any(key in turn for key in SPEAKER):
            turns.remove(turn)
        return f"删除 {label(session)} 第 {number} 条（{SPEAKER[role]}）「{preview}」"

    if not 1 <= number <= len(turns):
        say(f"{NAME}：当前共有 {len(turns)} 轮，请输入范围内的正整数。")
        return None
    del turns[-number:]
    count = len(rows) - len(list(entries(session)))
    return f"删除 {label(session)} 最近 {number} 轮，共 {count} 条消息"


def handle_chat_command(path, book, message):
    if message in ("对话帮助", "聊天记录帮助", "会话帮助"):
        say(HELP)
        return True
    if message == "查看聊天记录":
        show_history(book)
        return True
    if message in SESSION_QUERIES:
        show_sessions(book)
        return True
    if message.startswith("确认删除"):
        say(f"{NAME}：当前没有等待确认的删除操作。")
        return True

    if message in ("删除最近一轮", "删除上一轮"):
        message = "删除最近 1 轮"
    create = re.fullmatch(r"新建(?:对话|会话)(?:[：:\s]+(.+))?", message)
    select = re.fullmatch(r"(切换|删除)(?:对话|会话)[：:\s]*([0-9]{1,9})", message)
    single = re.fullmatch(r"删除(?:消息|记录|聊天记录|第)[：:\s]*([0-9]{1,9})\s*(?:条(?:消息|聊天记录)?)?", message)
    recent = re.fullmatch(r"删除最近\s*([0-9]{1,9})\s*轮(?:对话|聊天记录)?", message)
    clear = message in ("清空当前对话", "清空当前聊天记录", "清空聊天记录")
    clear_all = message in ("清空全部聊天记录", "清空所有聊天记录", "清空所有对话", "清空全部对话")
    if not any((create, select, single, recent, clear, clear_all)):
        if message.startswith(("删除消息", "删除第", "删除记录", "删除聊天记录", "删除最近", "清空聊天",
                               "清空所有", "清空全部", "清空当前", "切换对话", "切换会话",
                               "删除对话", "删除会话", "新建对话", "新建会话")):
            say(f"{NAME}：指令格式不正确，未做改动。输入「对话帮助」查看示例。")
            return True
        return False

    updated = deepcopy(book)
    sessions = updated["sessions"]
    description = None
    if create:
        title = (create[1] or "").strip()
        if len(title) > 40 or (title and not title.isprintable()):
            say(f"{NAME}：请使用 40 字以内的对话名称。")
            return True
        new_session(updated, title)
    elif select:
        number = int(select[2])
        target = next((s for s in sessions if s["id"] == number), None)
        if target is None:
            say(f"{NAME}：没有这个对话，请先输入「对话列表」。")
            return True
        if select[1] == "切换":
            updated["active"] = number
        else:
            count = sum(1 for _ in entries(target))
            cards = _card_count([target])
            if hasattr(channel, "page"):
                row = session_summary(target, book["active"], book["next_pos"])
                title = row["title"]
                if len(title) > 42:
                    title = title[:42] + "…"
                which = "当前对话" if row["active"] else "对话"
                description = f"删除{which}「{title}」"
                if count or cards:
                    description += f"及其中的全部 {_contents(count, cards)}"
            else:
                description = f"删除整个对话 {label(target)}，共 {_contents(count, cards)}"
            sessions.remove(target)
            if not sessions:
                new_session(updated)
            elif number == book["active"]:
                updated["active"] = sessions[-1]["id"]
    elif clear_all:
        count = sum(1 for s in sessions for _ in entries(s))
        description = f"删除全部 {len(sessions)} 个对话及其 {_contents(count, _card_count(sessions))}，并新建空对话"
        sessions.clear()
        new_session(updated)
    else:
        if single:
            description = delete_messages(current(updated), "single", int(single[1]))
        elif recent:
            description = delete_messages(current(updated), "recent", int(recent[1]))
        else:
            description = delete_messages(current(updated), "clear", None)
        if description is None:
            return True

    if description is not None and not confirm_delete(description):
        return True
    previous = book["active"]
    if commit(path, book, updated):
        if clear and hasattr(channel, "history_cleared"):
            # 清空当前对话仍会沿用原编号，丢弃清空前尚未完成的后台点歌。
            channel.history_cleared(book["active"])
        if select and select[1] == "删除" and hasattr(channel, "page"):
            # None 表示当前聊天不变。空列表表示已切到一段空对话。
            records = display_records(book) if previous != book["active"] else None
            channel.page("session_removed", (session_rows(book), records), "")
        elif single:
            say(f"{NAME}：已删除这条消息。请用「查看聊天记录」核对新编号。")
        elif description:
            say(f"{NAME}：已删除。当前对话 {label(current(book))}。")
        elif hasattr(channel, "page"):
            # 成功写入后才切换桌面上的消息。新建时会收到空列表。
            channel.page("chat", display_records(book), "")
        else:
            say(f"{NAME}：当前对话 {label(current(book))}。")
    return True
