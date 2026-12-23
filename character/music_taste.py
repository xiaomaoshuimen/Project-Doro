"""Doro 的本机音乐审美。首段提供线索，后段单独模拟听感，点歌和重播次数不参与评分。"""
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re
from threading import Lock, Thread

from character import emotions, growth, intuition
from memory import topics
from memory.extraction import blocked
from memory.long_term import load_memory
from services import diagnostics, music_features, song_catalog, storage
from time_system.network_clock import beijing_now


LIMIT = 240
HORIZON = 180
AXES = {"brightness": ("明亮度偏低", "声音偏明亮"), "pulse": ("重音较轻", "重音较明显"),
        "dynamics": ("强弱变化较小", "强弱对比较明显")}
FEELINGS = {"yes": "挺合拍", "no": "暂时不太合拍", "unsure": "还拿不准"}
_LOCK = Lock()
_generation = 0


@dataclass(frozen=True)
class Listen:
    root: Path
    path: Path
    file_stamp: tuple
    memory_stamp: tuple | None
    title_id: str
    day: date
    energy: float
    generation: int


def _stamp(path):
    try:
        info = path.stat()
        return info.st_ino, info.st_size, info.st_mtime_ns
    except FileNotFoundError:
        return None


def _enabled(root, memory=None):
    if memory is None:
        memory = load_memory(root / storage.MEMORIES, notify=False)
    if not memory or memory["mode"] != "自动":
        return False
    if (root / storage.GROWTH).exists():
        profile = growth.load(root, create=False)
        if not profile or topics.blocked(profile["topics"], "音乐"):
            return False
    return True


def begin(root, path, title):
    """仅保留本次播放所需的临时信息。播放前的心情不会被后来聊天的情绪覆盖。"""
    now = beijing_now()
    epoch = _generation
    try:
        memory_stamp = _stamp(root / storage.MEMORIES)
        if not _enabled(root) or not music_features.ordinary(path):
            return None
        stamp = _stamp(path)
    except OSError:
        return None
    if stamp is None:
        return None
    mood = emotions.load_mood(root, now)
    if mood is None:
        return None
    key = "".join(c for c in song_catalog.base_title(title[:256]) if c.isalnum())
    title_id = sha256(key.encode()).hexdigest() if key else ""
    return Listen(root, path, stamp, memory_stamp, title_id, now.date(), growth.energy(mood), epoch)


def _feeling(sound, energy):
    """第一版的独立模拟偏好。音色稍柔、有重音和适度起伏。疲倦或兴奋只影响本次。"""
    gap = (.4 * abs(sound["brightness"] - (46 + 12 * energy))
           + .35 * abs(sound["pulse"] - (34 + 22 * energy))
           + .25 * abs(sound["dynamics"] - (38 + 14 * energy)))
    if gap <= 17:
        return "yes"
    return "no" if gap >= 24 else "unsure"


def _impression(ticket, sound):
    signature, opening, later = sound
    heard = later if later is not None else opening
    feeling = _feeling(heard, ticket.energy)
    # 用中性状态重算。心境一变判断就不同，这次只保留当下听感。
    if later is None:
        status = "brief"
    elif _feeling(heard, 0) != feeling:
        status = "mood"
    else:
        status = feeling
    day = ticket.day.toordinal()
    return dict(track=ticket.title_id, audio=signature, day=day, last=day, days=1,
                opening=opening, status=status, feeling=feeling)


def _valid(item):
    if type(item) is not dict or item.keys() != {
            "day", "last", "days", "track", "audio", "opening", "status", "feeling"}:
        return False
    values = item["opening"]
    return (all(type(item[k]) is int for k in ("day", "last", "days"))
            and 0 < item["day"] <= item["last"] <= date.max.toordinal()
            and 1 <= item["days"] <= item["last"] - item["day"] + 1
            and all(type(item[k]) is str and re.fullmatch("[a-f0-9]{64}", item[k])
                    for k in ("audio", "track") if k != "track" or item[k] != "")
            and type(values) is dict and values.keys() == AXES.keys()
            and all(type(v) is int and 0 <= v <= 100 for v in values.values())
            and item["status"] in ("yes", "no", "mood", "brief", "unsure", "mixed")
            and item["feeling"] in tuple(FEELINGS))


def _load(root):
    try:
        saved = json.loads((root / storage.MUSIC_TASTE).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return []
    if (type(saved) is not dict or saved.keys() != {"version", "songs"} or saved["version"] != 1
            or type(saved["songs"]) is not list or len(saved["songs"]) > LIMIT
            or not all(_valid(item) for item in saved["songs"])):
        raise ValueError("音乐审美记录损坏")
    for field in ("track", "audio"):
        ids = [row[field] for row in saved["songs"] if row[field]]
        if len(ids) != len(set(ids)):
            raise ValueError("音乐审美记录重复")
    return saved["songs"]


def _merge(rows, item):
    """同名版本或相同开头都只给一票。重听只增加熟悉天数，反例能撤销旧判断。"""
    same = [r for r in rows if r["audio"] == item["audio"] or
            (item["track"] and r["track"] == item["track"])]
    if len(same) > 1:
        return False  # 两个标识指向不同歌曲，无法核实归属。
    if same:
        old, = same
        if item["day"] < old["last"]:
            return False
        if ((old["status"] == "brief" and item["status"] != "brief") or
                (old["status"] in ("mood", "unsure") and item["status"] in ("yes", "no")
                 and item["day"] > old["last"])):
            rows.remove(old)  # 首次获得清晰的前后段后才开始验证。
        elif old["last"] == item["day"]:
            return False
        else:
            old["last"] = item["day"]
            old["days"] += 1
            old["feeling"] = item["feeling"]
            if {old["status"], item["status"]} == {"yes", "no"}:
                old["status"] = "mixed"
            rows.remove(old)
            rows.append(old)
            return True
    rows.append(item)
    del rows[:-LIMIT]
    return True


def _current(ticket):
    return (ticket.generation == _generation and ticket.file_stamp == _stamp(ticket.path)
            and ticket.memory_stamp == _stamp(ticket.root / storage.MEMORIES)
            and _enabled(ticket.root))


def _collect(ticket, seconds):
    try:
        if not _current(ticket):
            return
        sound = music_features.listen(ticket.path, seconds)
        if sound is None:
            return
        item = _impression(ticket, sound)
        with _LOCK:
            if not _current(ticket):
                return
            rows = _load(ticket.root)
            if _merge(rows, item):
                storage.save_json(ticket.root / storage.MUSIC_TASTE, dict(version=1, songs=rows))
    except Exception as error:
        # 数据损坏、音频损坏或目录失效均不影响播放器，也不能以空档案覆盖。
        diagnostics.record("growth", error)


def submit(ticket, seconds):
    """每次播放最多提交一次，工作线程没有 Qt 窗口引用。"""
    Thread(target=_collect, args=(ticket, seconds), name="DoroMusicTaste", daemon=True).start()


def reset(root):
    global _generation
    with _LOCK:
        _generation += 1
        path = root / storage.MUSIC_TASTE
        try:
            from services import song_versions
            song_versions.reset(root)
            if path.exists():
                storage.save_json(path, dict(version=1, songs=[]))
            return True
        except OSError as error:
            diagnostics.record("growth", error)
            return False


def _study(rows, today):
    """每首歌一次，用早期歌的首段定分界，另用后面日期的新歌检验。"""
    eligible = [r for r in rows if r["status"] in ("yes", "no")
                and 0 <= today - r["day"] < HORIZON and r["last"] <= today]
    eligible.sort(key=lambda r: r["day"])

    def features(train):
        cuts = {}
        for key in AXES:
            values = sorted(eligible[i]["opening"][key] for i in train)
            # 合成曲和安静段可能只差一点，极小的差别不值得拟合。
            if values[-1] - values[0] >= 10:
                cuts[key] = values[(len(values) - 1) // 2]
                if cuts[key] == values[-1]:
                    cuts[key] = max(value for value in values if value < values[-1])
        for r in eligible:
            yield [(key, AXES[key][r["opening"][key] > cut]) for key, cut in cuts.items()]

    outcomes = [intuition.Outcome(date.fromordinal(r["day"]), r["status"] == "yes") for r in eligible]
    return eligible, intuition.patterns(outcomes, features)


def _neighbors(rows, latest):
    candidates = []
    for row in rows:
        if row["last"] >= latest["day"] or row["audio"] == latest["audio"]:
            continue
        for_a, for_b = row["opening"], latest["opening"]
        differences = [abs(for_a[k] - for_b[k]) for k in AXES]
        if max(differences) <= 35 and sum(differences) <= 48:
            candidates.append((row["day"], 100 - sum(differences) / 3, row["status"] == "yes"))
    return intuition.daily_vote(candidates)


def _details(row, eligible):
    notes = {"brief": "片段不够分成两段，只记当次听感。",
             "mood": "换成平常心情，判断就变了。先不算长期偏好。",
             "mixed": "不同日子的听感有分歧，先不下结论。",
             "unsure": "这次感受不明显，不给偏好投票。"}
    labels = []
    for key, low, high, middle in (("brightness", 35, 65, "明亮度适中"),
                                   ("pulse", 15, 45, "重音适中"),
                                   ("dynamics", 20, 50, "强弱变化适中")):
        value = row["opening"][key]
        labels.append(middle if low <= value <= high else AXES[key][value > high])
    note = notes.get(row["status"], "听感与平常心情下的判断一致。")
    vote = _neighbors(eligible, row)
    if vote.prediction is None:
        tip = "相似的歌还少。" if vote.count < 4 else "以前的听感有分歧。"
    else:
        guess = "可能合拍" if vote.prediction else "可能不合拍"
        tip = f"相似开头中 {vote.continued}/{vote.count} 次合拍，预感{guess}。"
    return {"title": "最近记录 · " + FEELINGS[row["feeling"]],
            "text": f"开头{'、'.join(labels)}。\n{note}{tip}"}


def _observation(finding):
    label = "、".join(finding.labels)
    direction = "更常合拍" if finding.after.difference > 0 else "较少合拍"
    return f"开头{label}，后段{direction}"


def _card(finding):
    def outcome(group):
        return f"符合时 {group.hits}/{group.count} 首合拍，其他 {group.other_hits}/{group.other} 首。"

    return {"title": "组合观察" if len(finding.labels) == 2 else "单项观察",
            "text": f"{_observation(finding)}。\n早期　{outcome(finding.before)}\n后来　{outcome(finding.after)}"}


def snapshot(root):
    try:
        memory = load_memory(root / storage.MEMORIES, notify=False)
        if memory is None:
            return None
        if memory["mode"] != "自动":
            return {"summary": "自动记忆已关闭，音乐审美观察已暂停。", "items": []}
        if not _enabled(root, memory):
            return {"summary": "音乐话题已暂停或暂时无法读取兴趣记录。", "items": []}
        rows = _load(root)
        today = beijing_now().date().toordinal()
        rows = [r for r in rows if r["last"] <= today]
        if not rows:
            return {"summary": "还没有听感记录。用 Doro 播放一段翻唱或重听录音，就可以开始啦。", "items": []}
        eligible, findings = _study(rows, today)
        items = [_details(rows[-1], eligible)]
        items.extend(_card(f) for f in findings)
        if not findings:
            items.append(dict(title="还在摸索",
                              text="至少要有 4 天、16 首可对照的歌。\n开头提供线索，后段核对听感，重播不多投票。"))
        return dict(summary=f"接触过 {len(rows)} 首，近半年有 {len(eligible)} 首可对照。"
                            "听感由声音特点和当时心情在本机模拟。", items=items)
    except (OSError, ValueError, RecursionError) as error:
        diagnostics.record("growth", error)
        return None


_ASK = re.compile(r"(?:你|Doro)[^你我他她，。！？\n]{0,10}(?:喜欢|偏爱|爱听|口味|偏好|想听).{0,12}(?:歌|音乐|曲子|旋律)"
                  r"|(?:你|Doro)[^我他她，。！？\n]{0,8}音乐(?:品味|审美|喜好|偏好)"
                  r"|(?:音乐|歌|旋律).{0,10}你[^我他她，。！？\n]{0,4}(?:喜欢|爱听|偏爱)", re.I)


def hint(root, text, now):
    """只在明确问音乐偏好时复用原聊天请求，不发送听歌档案、标题或分数。"""
    if not _ASK.search(text) or blocked(text):
        return ""
    try:
        _, findings = _study(_load(root), now.date().toordinal())
    except (OSError, ValueError, RecursionError) as error:
        diagnostics.record("growth", error)
        return ""
    if not findings:
        return " 音乐口味还在摸索，不编造固定喜好、听歌次数或具体曲目。"
    finding = max(findings, key=lambda f: f.gain)
    return f" 你对自己的初步音乐印象是{_observation(finding)}。用第一人称自然表达，保留不确定性，别猜对方喜好或编造听过的曲目。"
