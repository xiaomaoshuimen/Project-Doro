"""把所有会话放在一个本地文件中。每轮有自己的位置，删除单条后另一条仍属于原来那一轮。"""
import json
import ntpath
import re
from copy import deepcopy

from character.identity import NAME
from core.interaction import say
from services import diagnostics
from services.storage import save_json

ROLES = ("user", "assistant")


def new_session(book, title=""):
    number = book["next_id"]
    book["next_id"] += 1
    book["active"] = number
    book["sessions"].append({"id": number, "title": title or f"对话 {number}", "turns": []})


def current(book):
    return next(s for s in book["sessions"] if s["id"] == book["active"])


def from_old_history(records):
    """旧版用消息列表保存历史。只在下次成功写入时转换文件。"""
    book = {"version": 2, "active": 1, "next_id": 1, "next_pos": len(records), "sessions": []}
    new_session(book, "原有对话" if records else "")
    turns = current(book)["turns"]
    for pos, message in enumerate(records):
        if not isinstance(message, dict) or message.get("role") not in ROLES:
            raise ValueError("无法识别旧消息")
        role = message["role"]
        if role == "user" or not turns or "assistant" in turns[-1]:
            turns.append({"pos": pos})
        turns[-1][role] = message.get("content")
    return book


def validate(book):
    """损坏或版本未知时停止读取，不能用空会话覆盖原文件。"""
    if not isinstance(book, dict) or book.get("version") != 2:
        raise ValueError("未知聊天文件版本")
    for key in ("active", "next_id", "next_pos"):
        if type(book.get(key)) is not int or book[key] < 0:
            raise ValueError("会话索引有误")
    if not isinstance(book.get("sessions"), list):
        raise ValueError("会话列表有误")
    ids, positions = set(), set()
    for session in book["sessions"]:
        if not isinstance(session, dict) or not isinstance(session.get("title"), str):
            raise ValueError("会话格式有误")
        number = session.get("id")
        if type(number) is not int or not 0 < number < book["next_id"] or number in ids:
            raise ValueError("会话编号有误")
        ids.add(number)
        if not isinstance(session.get("turns"), list):
            raise ValueError("会话记录有误")
        previous = -1
        for turn in session["turns"]:
            if not isinstance(turn, dict) or not any(role in turn for role in ROLES):
                raise ValueError("对话轮次有误")
            pos = turn.get("pos")
            if type(pos) is not int or not previous < pos < book["next_pos"] or pos in positions:
                raise ValueError("消息顺序有误")
            previous = pos
            positions.add(pos)
            for role in ROLES:
                if role in turn and not isinstance(turn[role], str):
                    raise ValueError("消息内容有误")
    if book["active"] not in ids:
        raise ValueError("当前会话不存在")


def load_book(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        data = []
    if isinstance(data, list):
        data = from_old_history(data)
    validate(data)
    return data


def commit(path, book, updated):
    """先写入新文件，成功后再替换当前程序中的数据。"""
    try:
        validate(updated)
        if load_book(path) != book:
            diagnostics.record("conflict")
            say(f"{NAME}：聊天文件已在别处变更，本次操作未保存。请重新启动后再操作。")
            return False
        save_json(path, updated)
    except (OSError, ValueError, RecursionError) as error:
        diagnostics.record("history_save", error)
        say(f"{NAME}：本次操作未保存，原聊天记录未变。请检查文件格式、权限或磁盘空间。")
        return False
    book.update(updated)
    return True


def entries(session):
    """显示编号与删除编号使用同一份顺序。"""
    for turn in session["turns"]:
        for role in ROLES:
            if role in turn:
                yield turn, role


def messages(book):
    return [{"role": role, "content": turn[role]} for turn, role in entries(current(book))]


def _valid_song_card(card, next_pos):
    """仅检查本地展示字段。文件归属和内容摘要在播放时由 song_recordings 复核。"""
    if type(card) is not dict or card.keys() != {"id", "pos", "title", "detail", "ref"}:
        return False
    if (type(card["pos"]) is not int or not 0 <= card["pos"] <= next_pos
            or type(card["id"]) is not str or not re.fullmatch("[0-9a-f]{32}", card["id"])):
        return False
    for field in ("title", "detail"):
        value = card[field]
        if type(value) is not str or len(value) > 256 or not value.isprintable():
            return False
    ref = card["ref"]
    if not card["title"].strip() or type(ref) is not dict or ref.keys() != {"folder", "mp3", "sha256"}:
        return False
    for part in (ref["folder"], ref["mp3"]):
        if (type(part) is not str or not 1 <= len(part) <= 255 or not part.isprintable()
                or ntpath.basename(part) != part or ntpath.isreserved(part) or part in (".", "..")):
            return False
    return bool(ref["mp3"].endswith(".mp3") and type(ref["sha256"]) is str
                and re.fullmatch("[0-9a-f]{64}", ref["sha256"]))


def song_cards(session, next_pos):
    """只读投影。旧版没有此字段，损坏的单张卡片也不影响读取普通聊天。"""
    cards = session.get("song_cards")
    if not isinstance(cards, list):
        return []
    return sorted((card for card in cards if _valid_song_card(card, next_pos)), key=lambda card: card["pos"])


def save_song_card(path, book, session_id, card):
    """按点歌时的会话和位置保存成品，不增加聊天轮数，也不改变当前会话。"""
    if type(session_id) is not int or not _valid_song_card(card, book["next_pos"]):
        return False
    updated = deepcopy(book)
    target = next((s for s in updated["sessions"] if s["id"] == session_id), None)
    if target is None:
        return False
    cards = target.setdefault("song_cards", [])
    if not isinstance(cards, list):
        return False
    for saved in cards:
        if isinstance(saved, dict) and saved.get("id") == card["id"]:
            return saved == card
    cards.append(deepcopy(card))
    return commit(path, book, updated)


def display_records(book):
    """仅用于展示。卡片锚定点歌时的 next_pos，排在同一位置的文字之前。"""
    session = current(book)
    cards = song_cards(session, book["next_pos"])
    if not cards:
        return messages(book)
    rows = [(card["pos"], {"role": "song", "content": card["title"], "song": deepcopy(card)})
            for card in cards]
    rows.extend((turn["pos"], {"role": role, "content": turn[role]}) for turn, role in entries(session))
    return [record for _, record in sorted(rows, key=lambda row: row[0])]


def get_last_message(history):
    for record in reversed(history):
        if record["role"] == "user":
            return record["content"]
    return None


def recent_turns(book, memory, turns=None):
    """先按会话、遗忘边界及轮数取完整问答，话题筛选不能越过这些边界。"""
    if memory is None:
        return []
    if turns is None:
        from services.config import DEFAULTS
        turns = DEFAULTS["model"]["context_turns"]
    return [turn for turn in current(book)["turns"][-turns:]
            if turn["pos"] >= memory["start"] and all(role in turn for role in ROLES)]


def flatten(rows):
    return [{"role": role, "content": turn[role]} for turn in rows for role in ROLES]


def context(book, memory, turns=None):
    return flatten(recent_turns(book, memory, turns))


def append_turn(path, book, message, reply, pos, *, sent_at, replied_at, topic=None, rhythm_ms=None):
    # pos 是跨会话的累计位置，删消息不回退。忘记长期记忆后，旧对话也不会把它带回来。
    updated = deepcopy(book)
    updated["next_pos"] = pos + 2
    turn = {"pos": pos, "user": message, "assistant": reply,
            "sent_at": sent_at.isoformat(timespec="seconds"),
            "replied_at": replied_at.isoformat(timespec="seconds")}
    if topic is not None:
        turn["topic"] = topic
    if rhythm_ms is not None:
        turn["rhythm_ms"] = rhythm_ms
    current(updated)["turns"].append(turn)
    return commit(path, book, updated)
