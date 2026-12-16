import json
from dotenv import dotenv_values
from openai import OpenAI
config = dotenv_values(".env")

api_key = config.get("DEEPSEEK_API_KEY")

if not api_key:
    print("没有读取到API密钥，请检查.env文件。")
    raise SystemExit

client = OpenAI(
    api_key=api_key,
    base_url="https://api.deepseek.com"
)

def generate_reply(history):

    personality = [
        {
            "role": "system",
            "content": "你叫汐月，是一个活泼、可爱、善解人意的虚拟伙伴。"
        }
    ]

    recent_history = history[-20:]

    messages = personality + recent_history

    response = client.chat.completions.create(
        model="deepseek-flash",
        messages=messages,
        extra_body={"thinking": {"type": "disabled"}}
    )

    reply = response.choices[0].message.content

    return reply

def save_history(history):
    result = json.dumps(history, ensure_ascii=False, indent=4)

    with open("history.json", "w", encoding="utf-8") as f:
        f.write(result)

def load_history():
    try:
        with open("history.json", "r", encoding="utf-8") as f:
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

def main():
    history = load_history()

    commands = ["查看聊天记录", "我刚才说了什么", "再见"]

    print("你好呀，我是汐月，很高兴认识你！")

    while True:
        message = input("你：")
        if message not in commands:
            add_message(history, "user", message)

        if message == "再见":
            print("汐月：再见啦！")
            break

        elif message == "我刚才说了什么":
            last_message = get_last_message(history)

            if last_message is None:
                print("汐月：这是你和我说的第一句话呀！")

            else:
                print("汐月：你刚才说的是", last_message)

        elif message == "查看聊天记录":
            show_history(history)



        else:
            reply = generate_reply(history)
            add_message(history, "assistant", reply)
            print("汐月：", reply)
            save_history(history)

main()