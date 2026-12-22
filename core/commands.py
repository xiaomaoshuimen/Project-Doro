"""处理聊天窗口和终端共用的指令。指令不进入模型对话或聊天记录。"""
from pathlib import Path

from services import config, diagnostics, pricing, storage
from services.billing import show_stats, stats_snapshot
from memory.calendar_index import snapshot as calendar_snapshot
from memory.chat_commands import handle_chat_command, label, session_rows
from memory import lifecycle, topics
from memory.conversations import current, display_records, get_last_message, load_book, messages, recent_turns
from character import emotions, growth, interests, intuition, music_taste, needs, thoughts, reflection
from character.identity import NAME
from core.interaction import channel, say
from core import decisions
from core.turns import MEMORY_HELP, page_query
from memory.long_term import handle_command as handle_memory_command, load_memory
from character.personality import PROFILE_COMMANDS, profile_text, describe_mood
from services.price_update import refresh_prices
from time_system.network_clock import beijing_now
from time_system.time_chat import local_answer


INTUITION_HELP = "输入「查看直觉」查看本地统计。仅在开启自动记忆期间观察你是否在同一轮继续补发消息，不判断心情。"
MUSIC_TASTE_HELP = f"输入「查看音乐审美」了解 {NAME} 自己的音乐偏好。用「清空兴趣和话题」可一并清空。"
OBSERVATIONS = {"intuition": "聊天直觉", "music_taste": "音乐审美"}
CHAT_HELP = {
    "summary": "管理聊天记录时，删除前会请你再次确认。长期记忆和用量统计会保留。",
    "items": [
        {"title": "新建对话",
         "text": "输入「新建对话」即可开始。也可以输入「新建对话 读书笔记」为它取名。"},
        {"title": "回到旧对话",
         "text": "打开「对话列表」，点选要继续的对话。右键点击某段对话可单独删除。"},
        {"title": "聊天直觉", "text": INTUITION_HELP},
        {"title": "音乐审美", "text": MUSIC_TASTE_HELP},
        {"title": "删除消息",
         "text": "在「聊天记录」里把鼠标停在文字气泡上查看编号。输入「删除消息 3」可删除第 3 条。歌曲卡片不占编号。"},
        {"title": "按轮删除",
         "text": "输入「删除最近 2 轮」可移除最后两轮文字对话，保留歌曲卡片。只剩一条消息也算一轮。"},
        {"title": "清空记录",
         "text": "「清空当前对话」只清空这一段。「清空全部聊天记录」会删除所有对话并新建一个空对话。清空会移除歌曲卡片，保留录音文件。"},
    ],
}


def show_welcome(book):
    say(f"你好呀，我是 {NAME}！")
    say(f"  当前对话 {label(current(book))} · 新建对话 / 对话列表 / 查看聊天记录 / 对话帮助")
    say("  时间：查看时间 / 同步时间 / 查看相处时间")
    say("  本地指令：查看需求 / 查看决策 / 查看意愿 / 运行诊断 / 重新连接 / 查看设置 / 查看价格 / 更新价格 / 查看统计 / 我刚才说了什么 / 再见")
    say("  长期记忆：记住 … / 查看记忆 / 记忆帮助。相关记忆会随聊天发给 DeepSeek，可输入「暂停记忆」。")


def set_usage_display(message):
    """这个开关只在本次运行有效。"""
    enabled = message == "显示用量"
    if enabled:
        say(f"{NAME}：本次运行会逐条显示用量和费用，输入「隐藏用量」即可关闭。")
    else:
        say(f"{NAME}：已隐藏用量和费用，仍会在后台统计。")
    return enabled


def update_prices(model):
    say(f"{NAME}：正在核对 DeepSeek 官方价格……")
    if refresh_prices(model):
        say(f"{NAME}：价格更新成功。")
    else:
        say(f"{NAME}：更新失败，已保留原价格。")
    pricing.show_prices(model)


def show_last_message(book):
    last_message = get_last_message(messages(book))
    if last_message is None:
        say(f"{NAME}：当前对话还没有你说过的话。")
    else:
        say(f"{NAME}：你刚才说的是", last_message)


def show_mood(root, *, details):
    state = needs.current_mood(root, beijing_now())
    if state is None:
        say(f"{NAME}：暂时无法读取心情，原文件已保留。可以查看「运行诊断」。")
        return
    say(f"{NAME}：我现在{describe_mood(state)}。")
    if details:
        values = [f"{key} {state[key]:.0f}" for key in emotions.BASELINE]
        say("  ".join(values[:4]))
        say("  ".join(values[4:]))


def show_settings(root):
    values = config.load_config(root)
    model = values["model"]
    rules = values["initiative"]
    clock = values["time"]
    say(f"{NAME}：已保存的设置")
    startup = "继续上次对话" if values["history"]["resume_on_start"] else "新建对话"
    say(f"桌宠启动时　{startup}")
    say(f"聊天模型　{model['name']} · 最近 {model['context_turns']} 轮 · "
        f"超时 {model['timeout']} 秒 · 重试 {model['max_retries']} 次")
    say(f"主动聊天　{'开' if rules['enabled'] else '关'} · 间隔至少 {rules['min_interval_hours']} 小时 · "
        f"每天最多 {rules['daily_limit']} 次 · 预估预算 {rules['daily_budget']:.2f} 元")
    say(f"免打扰　{rules['quiet_start']:02d}:00 至 {rules['quiet_end']:02d}:00（北京时间）")
    say(f"桌面感知　{'开' if values['awareness']['enabled'] else '关'} · 仅在本机判断")
    thinking = values["thinking"]
    say(f"自主思考　{thinking['mode']} · 每天最多 {thinking['daily_limit']} 次 · "
        f"联网预估预算 {thinking['daily_budget']:.2f} 元，和主动聊天分别计算")
    sync = f"每 {clock['sync_interval_hours']} 小时" if clock["online_sync"] else "关"
    say(f"联网校时　{sync}（重启后生效）")


def show_thoughts(message, root, book):
    now = beijing_now()
    memory = load_memory(root / storage.MEMORIES)
    with thoughts.LOCK:
        try:
            state = thoughts.load(root, book, memory, growth.load(root, create=False), now)
        except (OSError, ValueError, RecursionError):
            say("暂时读不到想法，原文件已保留。")
            return
    if message == "查看表达欲":
        previous = state["previous"]
        say(f"上次说完后的表达欲 {previous['score']}/100" if previous else "还没有可查看的表达记录。")
        say(reflection.hint(state["reflection"]) or "表达习惯还在慢慢形成。")
    elif message == "查看想法":
        lines = [f"· {item['idea']}" for item in state["items"]]
        say("待分享的想法\n" + "\n".join(lines) if lines else "暂时没有待分享的想法。")
    else:
        rules = config.load_config(root)["thinking"]
        last = state["attempt"]
        if not last or not last["at"].startswith(now.date().isoformat()):
            last = dict(count=0, paid=0, reserved=0)
        say(f"自主思考 · {rules['mode']}　今天已尝试 {last['count']}/{rules['daily_limit']} 次，"
            f"其中联网 {last['paid']} 次，预留 {last['reserved']:.4f}/{rules['daily_budget']:.2f} 元。"
            f"\n待分享 {len(state['items'])} 条。实际用量见「查看统计」。")
        if not memory or memory["mode"] != "自动":
            say("需开启自动记忆才会积累想法。")


def growth_snapshot(root, name):
    """只查看已经形成的兴趣和可显示的话题，查看本身不建立随机兴趣档案。"""
    empty = "还没有可显示的兴趣。" if name == "interests" else "还没有可显示的话题。"
    data = growth.load(root, create=False)
    if data is None:
        return None if (root / storage.GROWTH).exists() else dict(summary=empty, items=[])
    likes, graph = data["interests"], data["topics"]
    if name == "interests":
        rows = interests.visible_rows(likes)
        summary = "输入「兴趣详情 音乐」可查看喜欢、抵触、好奇和熟悉程度。"
    else:
        rows = topics.visible_rows(graph, beijing_now(), liking=lambda key: interests.affinity(likes, key))
        summary = f"按重要度排列。输入「话题详情 {rows[0][0]}」查看近期关联。" if rows else empty
    return dict(summary=summary if rows else empty,
                items=[dict(title=title, text=text) for title, text in rows])


def price_snapshot(root):
    model = config.load_config(root)["model"]["name"]
    rates, period, last, note = pricing.get_current_price(beijing_now(), model)
    if not rates:
        return dict(summary=note or "暂时没有可用价格。", items=[])
    labels = (("输入（缓存命中）", "cache_hit"), ("输入（未命中）", "cache_miss"), ("输出", "output"))
    items = [dict(title=label, text=f"{rates[key]:g} 元") for label, key in labels]
    if last:
        items.append(dict(title="上次同步", text=f"{last:%Y-%m-%d %H:%M}"))
    if note:
        items.append(dict(title="说明", text=note))
    return dict(summary=f"{model} · {period}时段（北京时间）\n每百万 Token 的参考价格", items=items)


def calendar_data(book, history_file):
    """相处日历优先只读实际聊天文件；没有可用路径时才回退内存快照。"""
    if history_file is None:
        return calendar_snapshot(book) if book is not None else None
    path = Path(history_file)
    try:
        if not path.is_file():
            has_chat = isinstance(book, dict) and any(
                isinstance(session, dict) and session.get("turns")
                for session in book.get("sessions", []))
            if book is None or has_chat:
                return None
            return calendar_snapshot(None, history_file=path)
        return calendar_snapshot(load_book(path), history_file=path)
    except (OSError, ValueError, RecursionError):
        return None


def observation_snapshot(name, book, root):
    if name == "music_taste":
        return music_taste.snapshot(root)
    memory = load_memory(root / storage.MEMORIES, notify=False)
    return intuition.snapshot(book, memory)


def show_page(query, book, root, history_file=None):
    """读取一次本地快照。桌宠用结构化数据绘制页面，终端继续用文字指令。"""
    name, keyword = query
    if name == "memory":
        data = load_memory(root / storage.MEMORIES, notify=False)
    elif name == "stats":
        data = stats_snapshot()
    elif name == "needs":
        data = needs.snapshot(root, beijing_now())
    elif name in ("decisions", "intentions"):
        data = decisions.snapshot(root, beijing_now(), name)
    elif name in ("interests", "topics"):
        data = growth_snapshot(root, name)
    elif name in OBSERVATIONS:
        data = observation_snapshot(name, book, root)
    elif name == "prices":
        data = price_snapshot(root)
    elif name == "mood":
        state = needs.current_mood(root, beijing_now())
        data = None if state is None else dict(
            summary=f"我现在{describe_mood(state)}。",
            items=[dict(title=key, text=f"{state[key]:.0f} / 100") for key in emotions.BASELINE])
    elif name in ("chat_help", "memory_help"):
        data = CHAT_HELP if name == "chat_help" else MEMORY_HELP
    elif name == "calendar":
        data = calendar_data(book, history_file)
    elif book is None:
        data = None
    elif name == "history":
        data = display_records(book)
    else:
        data = session_rows(book)
    channel.page(name, data, keyword)


def handle_local_command(message, book, session, root, history_file):
    """已处理的指令返回 True，让主循环继续等下一条消息。"""
    query = page_query(message)
    if query and hasattr(channel, "page"):
        show_page(query, book, root, history_file)
        return True
    if query and query[0] in OBSERVATIONS:
        name = query[0]
        data = observation_snapshot(name, book, root)
        if data is None:
            say(f"暂时无法读取{OBSERVATIONS[name]}，原文件已保留。")
        else:
            say(data["summary"])
            for item in data["items"]:
                say(f'{item["title"]}　{item["text"]}')
        return True
    if query and query[0] == "calendar":
        data = calendar_data(book, history_file)
        if data is None:
            say(f"{NAME}：暂时无法读取聊天记录。")
        else:
            total = sum(len(rows) for rows in data["days"].values()) + len(data["unknown"])
            say(f"{NAME}：相处日历共 {len(data['days'])} 天有聊天记录"
                + (f"，另有 {len(data['unknown'])} 轮日期未知" if data["unknown"] else "")
                + f"，共 {total} 轮。请在桌宠聊天窗的「··· → 查看 → 相处日历」中查看。")
        return True
    if query and query[0] in ("decisions", "intentions"):
        data = decisions.snapshot(root, beijing_now(), query[0])
        if data is None:
            say("暂时读不到决策记录，原文件已保留。")
        elif query[0] == "intentions":
            say(data["summary"])
            for item in data["items"]:
                say(f'{item["kind"]}　{item["title"]}　{item["status"]}　{item["strength"]}/100')
        else:
            say(f'{data["activity"]}　{data["summary"]}')
            say(f'{data["trigger"]}　{data["reason"]}　下次评估{data["next"]}')
            if data["paused"]:
                say("暂时搁下了" + data["paused"])
            if data["reflection"]:
                say(data["reflection"])
            if data["candidates"]:
                say("　".join(f'{c["name"]} {c["score"]}' for c in data["candidates"]))
        return True
    if message == "查看需求":
        data = needs.snapshot(root, beijing_now())
        if data is None:
            say("暂时读不到需求记录，原文件已保留。")
        else:
            say(data["summary"] + "　数值越高，需求越强。")
            for item in data["items"]:
                say(f"{item['name']}　{item['value']}/100　{item['stage']}")
        return True
    if message in ("运行诊断", "查看诊断"):
        say(diagnostics.summary(root))
        return True
    if growth.handle_command(root, message):
        return True
    if message in ("查看心情", "查看情绪", "情绪详情"):
        show_mood(root, details=message == "情绪详情")
        return True
    if book is None and message not in (
            "查看设置", "查看时间", "时间来源", "同步时间", "校准时间", "查看价格", "更新价格",
            "查看统计", "查看费用", *PROFILE_COMMANDS):
        return False
    if message == "查看话题状态":
        memory = load_memory(root / storage.MEMORIES)
        rows = recent_turns(book, memory)
        if not rows:
            say("暂时没有可查看的话题。")
        else:
            profile = growth.load(root, create=False) if memory["mode"] != "暂停" else None
            recent = lifecycle.reviewed(rows)[-1][1]
            say(f"最近一轮 · {recent.kind} · {recent.status(beijing_now(), profile)}")
        return True
    if message in ("查看表达欲", "查看想法", "查看自主思考") and book is not None:
        show_thoughts(message, root, book)
        return True
    if message == "清空想法":
        from memory.chat_commands import confirm_delete
        if confirm_delete("清空待分享想法和上次表达记录", kept="长期记忆、心情、表达习惯和用量"):
            say("已清空想法。" if thoughts.clear(root) else "清空失败，原文件已保留。")
        return True
    before = current(book) if book is not None else None
    if book is not None and handle_chat_command(history_file, book, message):
        if message in ("对话帮助", "聊天记录帮助", "会话帮助"):
            say(INTUITION_HELP)
            say(MUSIC_TASTE_HELP)
        if before != current(book):
            session.reset_streak()
            thoughts.clear(root)
        return True

    if message == "查看设置":
        show_settings(root)
        return True

    if message in PROFILE_COMMANDS:
        say(profile_text())
        return True

    answer = local_answer(message, session, book)
    if answer is not None:
        if answer:
            say(f"{NAME}：{answer}")
        return True

    if message in ("查看价格", "更新价格"):
        model = config.load_config(root)["model"]["name"]
        if message == "查看价格":
            pricing.show_prices(model)
        else:
            update_prices(model)
    elif message in ("查看统计", "查看费用"):
        show_stats()
    elif message == "我刚才说了什么":
        show_last_message(book)
    else:
        memory_file = root / storage.MEMORIES
        return handle_memory_command(memory_file, message, messages(book), book["next_pos"])
    return True
