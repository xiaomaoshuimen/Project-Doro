"""把现有聊天记录按用户发送日期整理成相处日历。只读当前记录，不保存副本。"""
from collections import defaultdict
from pathlib import Path

from memory.conversations import load_book
from time_system.network_clock import BEIJING, beijing_now
from time_system.session import parse_time

UNKNOWN_DATE = "日期未知"
PREVIEW_LIMIT = 96


def sent_time(turn):
    """一轮对话按用户发送时间归属日期；缺失或损坏时不猜测。"""
    return parse_time(turn.get("sent_at"))


def _preview(text, limit=PREVIEW_LIMIT):
    line = " ".join((text or "").split())
    if len(line) > limit:
        return line[:limit] + "…"
    return line


def session_title(session):
    title = " ".join((session.get("title") or "").split())
    if not title:
        title = f"对话 {session['id']}"
    if title == f"对话 {session['id']}":
        first = next((_preview(turn.get("user") or "", 40)
                      for turn in session.get("turns", []) if turn.get("user")), "")
        if first:
            title = first
    return title


def _entry(session, turn, when):
    user = turn.get("user")
    assistant = turn.get("assistant")
    snippet = user if user else (assistant or "")
    return {
        "session": session["id"],
        "title": session_title(session),
        "pos": turn["pos"],
        "date": when.date().isoformat() if when else None,
        "sent_at": when.isoformat(timespec="seconds") if when else turn.get("sent_at"),
        "time": when.strftime("%H:%M") if when else "",
        "user": user,
        "assistant": assistant,
        "preview": _preview(snippet),
    }


def snapshot(book, now=None, *, history_file=None):
    """从当前聊天记录生成临时快照。缺少发送时间的记录归入「日期未知」。"""
    moment = now or beijing_now()
    if moment.tzinfo is not None:
        moment = moment.astimezone(BEIJING)
    today = moment.date().isoformat()
    days = defaultdict(list)
    unknown = []
    if isinstance(book, dict):
        for session in book.get("sessions", []):
            if not isinstance(session, dict) or type(session.get("id")) is not int:
                continue
            for turn in session.get("turns", []):
                if (not isinstance(turn, dict)
                        or not any(role in turn for role in ("user", "assistant"))
                        or type(turn.get("pos")) is not int):
                    continue
                when = sent_time(turn)
                item = _entry(session, turn, when)
                if when is None:
                    unknown.append(item)
                else:
                    days[item["date"]].append((when, item))
    sorted_days = {}
    for key, rows in days.items():
        rows.sort(key=lambda pair: (pair[0], pair[1]["session"], pair[1]["pos"]))
        sorted_days[key] = [item for _, item in rows]
    unknown.sort(key=lambda item: (item["session"], item["pos"]))
    data = {"today": today, "days": sorted_days, "unknown": unknown}
    if history_file is not None:
        data["history_file"] = str(history_file)
    return data


def snapshot_from_file(path, now=None):
    """只读重新打开实际聊天文件生成快照；文件缺失、损坏或无权读取时抛出异常。"""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(str(path))
    return snapshot(load_book(path), now=now, history_file=path)


def resolve_from_file(path, session_id, pos):
    """只读重新打开实际聊天文件，按会话标识和轮次位置校验并取回原文。"""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(str(path))
    return resolve(load_book(path), session_id, pos)


def locate(data, session_id, pos):
    """在给定快照中按会话标识和轮次位置定位，已删除的轮次返回 None。"""
    if not isinstance(data, dict):
        return None
    groups = list((data.get("days") or {}).values())
    groups.append(data.get("unknown") or [])
    for rows in groups:
        if not isinstance(rows, list):
            continue
        for item in rows:
            if (isinstance(item, dict) and item.get("session") == session_id
                    and item.get("pos") == pos):
                return dict(item)
    return None


def resolve(book, session_id, pos):
    """从最新聊天记录读取仍然存在的一轮，不在原记录中的返回 None。"""
    if not isinstance(book, dict):
        return None
    for session in book.get("sessions", []):
        if not isinstance(session, dict) or session.get("id") != session_id:
            continue
        for turn in session.get("turns", []):
            if (isinstance(turn, dict) and turn.get("pos") == pos
                    and any(role in turn for role in ("user", "assistant"))):
                return _entry(session, turn, sent_time(turn))
    return None
