try:
    with open("history.txt", "r", encoding="utf-8") as f:
        content = f.read()

    history = content.splitlines()

except FileNotFoundError:
    history = []

commands = ["查看聊天记录", "我刚才说了什么", "再见"]

print("你好呀，我是汐月，很高兴认识你！")

while True:
    message = input("你：")
    if message not in commands:
        history.append(message)

        with open("history.txt", "a", encoding="utf-8") as f:
            f.write(message + "\n")

    if message == "再见":
        print("汐月：再见啦！")
        break

    elif "今天" in message and "不开心" in message:
        print("汐月：怎么啦，愿意和我说说吗？")

    elif "今天" in message and "开心" in message:
        print("汐月：是什么事情让你这么开心呀？")

    elif message == "我刚才说了什么":
        if len(history) >= 1:
            print("汐月：你刚才说的是", history[-1])
        else:
            print("汐月：这是你和我说的第一句话呀！")

    elif message == "查看聊天记录":
        print("汐月：以下是我们的聊天记录。")
        for record in history:
            print(record)

    else:
        print("汐月：我在听呢，你继续说。")