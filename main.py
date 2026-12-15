import json

try:
    with open("history.json", "r", encoding="utf-8") as f:
        content = f.read()

    history = json.loads(content)

except FileNotFoundError:
    history = []

commands = ["查看聊天记录", "我刚才说了什么", "再见"]

print("你好呀，我是汐月，很高兴认识你！")

while True:
    message = input("你：")
    if message not in commands:
        user_message = {
            "role": "user",
            "content": message
        }

        history.append(user_message)

    if message == "再见":
        print("汐月：再见啦！")
        break

    elif "今天" in message and "不开心" in message:
        reply = "怎么啦，愿意和我说说吗？"

    elif "今天" in message and "开心" in message:
        reply = "是什么事情让你这么开心呀？"


    elif message == "我刚才说了什么":

        if len(history) >= 2:
            print("汐月：你刚才说的是", history[-2]["content"])

        else:
            print("汐月：这是你和我说的第一句话呀！")

    elif message == "查看聊天记录":
        print("汐月：以下是我们的聊天记录。")

        for record in history:

            if record["role"] == "user":
                print("你：", record["content"])

            else:
                print("汐月：", record["content"])

    else:
        reply = "我在听呢，你继续说。"
    if message not in commands:
        assistant_message = {
            "role": "assistant",
            "content": reply
        }

        history.append(assistant_message)

        print("汐月：", reply)

        result = json.dumps(history, ensure_ascii=False, indent=4)

        with open("history.json", "w", encoding="utf-8") as f:
            f.write(result)