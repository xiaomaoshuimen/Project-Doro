"""处理聊天窗口和终端共用的指令。指令不进入模型对话或聊天记录。"""
from services import config, diagnostics, storage
from services.billing import show_stats
from memory.chat_commands import handle_chat_command, label
from memory import lifecycle
from memory.conversations import current, get_last_message, messages, recent_turns
from character import emotions, growth
from character.identity import NAME
from core.interaction import say
from memory.long_term import handle_command as handle_memory_command, load_memory
from character.personality import PROFILE_COMMANDS, profile_text, describe_mood
from services.price_update import refresh_prices
from services.pricing import show_prices
from time_system.network_clock import beijing_now
from time_system.time_chat import local_answer


def show_welcome(book):
    say(f"你好呀，我是 {NAME}！")
    say(f"  当前对话 {label(current(book))} · 新建对话 / 对话列表 / 查看聊天记录 / 对话帮助")
    say("  时间：查看时间 / 同步时间 / 查看相处时间")
    say("  本地指令：运行诊断 / 重新连接 / 查看设置 / 查看价格 / 更新价格 / 查看统计 / 我刚才说了什么 / 再见")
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
    show_prices(model)


def show_last_message(book):
    last_message = get_last_message(messages(book))
    if last_message is None:
        say(f"{NAME}：当前对话还没有你说过的话。")
    else:
        say(f"{NAME}：你刚才说的是", last_message)


def show_mood(root, *, details):
    state = emotions.load_mood(root, beijing_now())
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
    say(f"聊天模型　{model['name']} · 最近 {model['context_turns']} 轮 · "
        f"超时 {model['timeout']} 秒 · 重试 {model['max_retries']} 次")
    say(f"主动聊天　{'开' if rules['enabled'] else '关'} · 间隔至少 {rules['min_interval_hours']} 小时 · "
        f"每天最多 {rules['daily_limit']} 次 · 预估预算 {rules['daily_budget']:.2f} 元")
    say(f"免打扰　{rules['quiet_start']:02d}:00 至 {rules['quiet_end']:02d}:00（北京时间）")
    sync = f"每 {clock['sync_interval_hours']} 小时" if clock["online_sync"] else "关"
    say(f"联网校时　{sync}（重启后生效）")


def handle_local_command(message, book, session, root, history_file):
    """已处理的指令返回 True，让主循环继续等下一条消息。"""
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
    before = current(book) if book is not None else None
    if book is not None and handle_chat_command(history_file, book, message):
        if before != current(book):
            session.reset_streak()
        return True

    if message == "查看设置":
        show_settings(root)
        return True

    if message in PROFILE_COMMANDS:
        say(profile_text())
        return True

    answer = local_answer(message, session, book)
    if answer is not None:
        say(f"{NAME}：{answer}")
        return True

    if message in ("查看价格", "更新价格"):
        model = config.load_config(root)["model"]["name"]
        if message == "查看价格":
            show_prices(model)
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
