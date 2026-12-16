from dotenv import dotenv_values
from openai import OpenAI, APIConnectionError, APITimeoutError, APIStatusError

from interaction import ask, say
from chat_commands import handle_chat_command, label
from conversations import append_turn, context, current, get_last_message, load_book, messages
from memory import handle_command, load_memory, save_suggestions
from memory_prompt import build_request, unpack_reply
from billing import record_usage, show_stats
from price_update import refresh_prices, start_auto_update
from pricing import MODEL, ROOT, get_current_price, save_json, show_prices

HISTORY_FILE = ROOT / "history.json"


def create_client():
    config = dotenv_values(ROOT / ".env")
    api_key = config.get("DEEPSEEK_API_KEY")
    if not api_key:
        say("没有读取到 API 密钥，仍可使用本地指令。")
        return None

    return OpenAI(
        api_key=api_key,
        base_url="https://api.deepseek.com",
        timeout=15.0,
        max_retries=1
    )


def generate_reply(client, history, memory):
    messages, extract = build_request(history, memory)
    response = client.chat.completions.create(
        model=MODEL,
        messages=messages,
        extra_body={"thinking": {"type": "disabled"}},
    )

    raw = response.choices[0].message.content if response.choices else None
    reply, suggestions = unpack_reply(raw, extract)
    return reply, response.usage, suggestions


def load_history():
    """取当前对话的所有可见消息，供本地查询与测试。"""
    return messages(load_book(HISTORY_FILE))


def add_message(history, role, content):
    record = {
        "role": role,
        "content": content
    }

    history.append(record)


def chat(client, *, show_help=True):
    try:
        book = load_book(HISTORY_FILE)
    except (OSError, ValueError):
        say("汐月：无法读取 history.json，原文件已保留。请检查文件格式和权限后再运行。")
        return
    show_details = False
    memory_file = HISTORY_FILE.with_name("memories.json")

    if show_help:
        say("你好呀，我是汐月，很高兴认识你！")
        say(f"  当前对话 {label(current(book))} · 新建对话 / 对话列表 / 查看聊天记录 / 对话帮助")
        say("  本地指令：查看价格 / 更新价格 / 查看统计 / 我刚才说了什么 / 再见")

        say("  长期记忆：记住 … / 查看记忆 / 记忆帮助。相关记忆会随聊天发给 DeepSeek，可输入「暂停记忆」。")

    while True:
        try:
            message = ask("你：").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not message or handle_chat_command(HISTORY_FILE, book, message):
            continue
        history = messages(book)
        if handle_command(memory_file, message, history, book["next_pos"]):
            continue

        if message == "再见":
            say("汐月：再见啦！")
            break

        elif message == "查看价格":
            show_prices()

        elif message == "更新价格":
            say("汐月：正在核对 DeepSeek 官方价格……")
            if refresh_prices():
                say("汐月：价格更新成功。")
            else:
                say("汐月：更新失败，已保留原价格。")
            show_prices()

        elif message in ("查看统计", "查看费用"):
            show_stats()

        elif message in ("显示用量", "隐藏用量"):
            show_details = message == "显示用量"
            if show_details:
                say("汐月：本次运行会逐条显示用量和费用，输入「隐藏用量」即可关闭。")
            else:
                say("汐月：已隐藏用量和费用，仍会在后台统计。")

        elif message == "我刚才说了什么":
            last_message = get_last_message(history)

            if last_message is None:
                say("汐月：当前对话还没有你说过的话。")

            else:
                say("汐月：你刚才说的是", last_message)

        else:
            if client is None:
                say("汐月：需要先在 .env 配置密钥并重启，才能联网聊天。")
                continue
            memory = load_memory(memory_file)
            temp_history = context(book, memory)
            add_message(temp_history, "user", message)

            try:
                # 使用发送请求时的价格，避免等待回复时跨越计价时段。
                price_info = get_current_price()
                reply, usage, suggestions = generate_reply(client, temp_history, memory)
                if not reply:
                    say("汐月：这次没有收到完整回复，未保存对话或记忆。")
                    if usage is not None:
                        record_usage(usage, price_info, show_details=show_details)
                    continue
                say("汐月：", reply)
                start = max(book["next_pos"], memory["start"]) if memory else book["next_pos"]
                saved = append_turn(HISTORY_FILE, book, message, reply, start)
                record_usage(usage, price_info, show_details=show_details)
                if saved:
                    save_suggestions(memory_file, memory, message, suggestions, start)

            except APITimeoutError:
                say("汐月：等得有点久了，我们再试一次吧。")

            except APIConnectionError:
                say("汐月：网络好像出了点问题，请稍后再试。")

            except APIStatusError as error:

                if error.status_code == 401:
                    say("汐月：API密钥好像有问题，请检查一下。")

                elif error.status_code == 402:
                    say("汐月：账户余额不足啦，请及时充值。")

                elif error.status_code == 429:
                    say("汐月：消息发送得太快啦，稍等一下吧。")

                elif 500 <= error.status_code < 600:
                    say("汐月：服务器好像出了点问题，稍后再试吧。")

                else:
                    say("汐月：发生了未知错误，错误码为", error.status_code)


def main():
    client = create_client()
    stop = start_auto_update()
    try:
        chat(client)
    finally:
        stop.set()
        if client is not None:
            client.close()


if __name__ == "__main__":
    main()
