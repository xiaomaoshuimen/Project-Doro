import json
from dotenv import dotenv_values
from openai import OpenAI, APIConnectionError, APITimeoutError, APIStatusError

from billing import record_usage, show_stats
from price_update import refresh_prices, start_auto_update
from pricing import MODEL, ROOT, get_current_price, save_json, show_prices

HISTORY_FILE = ROOT / "history.json"


def create_client():
    config = dotenv_values(ROOT / ".env")
    api_key = config.get("DEEPSEEK_API_KEY")
    if not api_key:
        print("没有读取到API密钥，请检查.env文件。")
        raise SystemExit

    return OpenAI(
        api_key=api_key,
        base_url="https://api.deepseek.com",
        timeout=15.0,
        max_retries=1
    )


def generate_reply(client, history):
    personality = [
        {
            "role": "system",
            "content": "你叫汐月，是一个活泼、可爱、善解人意的虚拟伙伴。"
        }
    ]

    recent_history = history[-20:]

    messages = personality + recent_history

    response = client.chat.completions.create(
        model=MODEL,
        messages=messages,
        extra_body={"thinking": {"type": "disabled"}}
    )

    reply = response.choices[0].message.content
    usage = response.usage

    return reply, usage


def save_history(history):
    save_json(HISTORY_FILE, history)


def load_history():
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            content = f.read()

        return json.loads(content)

    except FileNotFoundError:
        return []


def show_history(history):
    print("汐月：以下是我们的聊天记录。")

    for record in history:
        if record["role"] == "user":
            print("你：", record["content"])
        else:
            print("汐月：", record["content"])


def get_last_message(history):
    if len(history) >= 2:
        return history[-2]["content"]
    else:
        return None


def add_message(history, role, content):
    record = {
        "role": role,
        "content": content
    }

    history.append(record)


def chat(client):
    history = load_history()

    print("你好呀，我是汐月，很高兴认识你！")
    print("  本地指令：查看价格 / 更新价格 / 查看统计 / 查看聊天记录 / 我刚才说了什么 / 再见")

    while True:
        message = input("你：")

        if message == "再见":
            print("汐月：再见啦！")
            break

        elif message == "查看价格":
            show_prices()

        elif message == "更新价格":
            print("汐月：正在核对 DeepSeek 官方价格……")
            if refresh_prices():
                print("汐月：价格更新成功。")
            else:
                print("汐月：更新失败，已保留原价格。")
            show_prices()

        elif message in ("查看统计", "查看费用"):
            show_stats()

        elif message == "我刚才说了什么":
            last_message = get_last_message(history)

            if last_message is None:
                print("汐月：这是你和我说的第一句话呀！")

            else:
                print("汐月：你刚才说的是", last_message)

        elif message == "查看聊天记录":
            show_history(history)

        else:
            temp_history = history.copy()
            add_message(temp_history, "user", message)

            try:
                # 使用发送请求时的价格，避免等待回复时跨越计价时段。
                price_info = get_current_price()
                reply, usage = generate_reply(client, temp_history)
                add_message(history, "user", message)
                add_message(history, "assistant", reply)
                print("汐月：", reply)

                try:
                    save_history(history)
                except OSError:
                    print("  聊天记录暂未写入磁盘，请检查文件权限或磁盘空间。")
                record_usage(usage, price_info)

            except APITimeoutError:
                print("汐月：等得有点久了，我们再试一次吧。")

            except APIConnectionError:
                print("汐月：网络好像出了点问题，请稍后再试。")

            except APIStatusError as error:

                if error.status_code == 401:
                    print("汐月：API密钥好像有问题，请检查一下。")

                elif error.status_code == 402:
                    print("汐月：账户余额不足啦，请及时充值。")

                elif error.status_code == 429:
                    print("汐月：消息发送得太快啦，稍等一下吧。")

                elif 500 <= error.status_code < 600:
                    print("汐月：服务器好像出了点问题，稍后再试吧。")

                else:
                    print("汐月：发生了未知错误，错误码为", error.status_code)


def main():
    client = create_client()
    stop = start_auto_update()
    try:
        chat(client)
    finally:
        stop.set()
        client.close()


if __name__ == "__main__":
    main()
