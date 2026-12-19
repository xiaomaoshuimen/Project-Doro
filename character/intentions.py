"""意愿只保存活动类别和强度。反复想做同一件事才可能成为长期目标。"""
from datetime import timedelta

from time_system.session import parse_time


KINDS = ("临时念头", "短期计划", "长期目标")
LIFETIMES = (timedelta(hours=4), timedelta(days=4), timedelta(days=60))
# 这里只描述意愿。尚无执行器的活动也能产生念头，但不能标记为已经做过。
TITLES = {
    "主动交流": ("找个合适的机会聊聊天", "有空时分享一个小发现", "慢慢找到舒服的交流节奏"),
    "自主思考": ("把零散的点子理一理", "留些时间琢磨新点子", "慢慢积累自己的小发现"),
    "自主探索": ("想了解一点新东西", "找个好奇的问题仔细想想", "持续拓展感兴趣的领域"),
    "自主创作": ("想把灵感串起来", "攒几个可以创作的点子", "慢慢形成自己的创作风格"),
    "休息": ("歇一会儿，恢复精神", "给自己留一点休息时间", "养成劳逸结合的习惯"),
    "安静陪伴": ("想安安静静地待一会儿", "留一段安静的时间", "学会自在地独处"),
}


def valid(items):
    if not isinstance(items, dict) or not items.keys() <= TITLES.keys():
        return False
    for row in items.values():
        if (not isinstance(row, dict) or row.keys() != {"level", "strength", "first", "last", "days"}
                or type(row["level"]) is not int or not 0 <= row["level"] <= 2
                or type(row["strength"]) is not int or not 0 < row["strength"] <= 100
                or type(row["days"]) is not int or not 1 <= row["days"] <= 99
                or not parse_time(row["first"]) or not parse_time(row["last"])
                or parse_time(row["first"]) > parse_time(row["last"])):
            return False
    return True


def expire(items, now):
    for name, row in list(items.items()):
        if now - parse_time(row["last"]) >= LIFETIMES[row["level"]]:
            del items[name]


def support(practice, name, now):
    """只存最近三次不同日期的支持。多次重试和同日连聊不重复计数。"""
    day = now.date().toordinal()
    dates = practice.get(name, [])
    if not dates or day > dates[-1]:
        practice[name] = [*dates[-2:], day]


def consider(items, now, values, mood, affinity, practice):
    """每小时至多强化一次。离线和只读查询都不给意愿增加证据。"""
    expire(items, now)
    curiosity = mood.get("好奇", 30) - 30
    signals = {
        "休息": values["休息"], "安静陪伴": values["独处"],
        "主动交流": values["社交"] + .1 * (mood.get("期待", 18) - 18),
        "自主思考": max(values["探索"], values["创造"]) + .2 * curiosity,
        "自主探索": values["探索"] + .2 * (affinity - 50) + .3 * curiosity,
        "自主创作": values["创造"] + .1 * curiosity,
    }
    for name, value in signals.items():
        value = min(100, max(0, round(value)))
        row = items.get(name)
        dates = [d for d in practice.get(name, []) if 0 <= now.date().toordinal() - d < 30]
        if row is None:
            if value >= 52:
                # 临时念头可能在两次开机之间淡出，多日真实经历仍然有效。
                level = 2 if len(dates) >= 3 and value >= 55 else 1 if len(dates) >= 2 else 0
                items[name] = dict(level=level, strength=value, first=now.isoformat(),
                                   last=now.isoformat(), days=1)
            continue
        last = parse_time(row["last"])
        if now - last < timedelta(hours=1):
            continue
        # 失去兴趣时不刷新最后支持时间，让它自行消退。
        if value < 48:
            continue
        row["days"] = min(99, row["days"] + int(now.date() > last.date()))
        row["last"] = now.isoformat()
        row["strength"] = round(.65 * row["strength"] + .35 * value)
        # 一直开着桌宠只能形成短期计划。长期目标还要有不同日期的真实体验支持。
        if len(dates) >= 2 and row["strength"] >= 55 and (row["days"] >= 3 or len(dates) >= 3):
            row["level"] = 2
        elif now - parse_time(row["first"]) >= timedelta(hours=2) and row["level"] < 2:
            row["level"] = 1


def satisfy(items, name):
    """完成一次就放下眼前的念头，长期目标只缓解。"""
    row = items.get(name)
    if row and row["level"] == 2:
        row["strength"] = max(1, row["strength"] - 18)
    elif row:
        del items[name]


def strengths(items, now):
    result = {}
    for name, row in items.items():
        fraction = (now - parse_time(row["last"])) / LIFETIMES[row["level"]]
        result[name] = round(row["strength"] * max(0, 1 - max(0, fraction)))
    return result


def snapshot(items, now, activity, paused, available):
    rows = []
    for name, strength in strengths(items, now).items():
        if not strength:
            continue
        level = items[name]["level"]
        status = "想做" if name in available else "稍后再说"
        if name == paused:
            status = "待继续"
        elif name == activity:
            status = "等待时机" if name in ("主动交流", "自主思考") else "进行中"
        rows.append(dict(kind=KINDS[level], title=TITLES[name][level], strength=strength, status=status))
    rows.sort(key=lambda item: -item["strength"])
    summary = "有些事情想慢慢来，先记在心里。" if rows else "暂时没什么惦记的，随心就好。"
    return {"items": rows, "summary": summary}
