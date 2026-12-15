try:
    with open("不存在的文件.txt", "r", encoding="utf-8") as f:
        content = f.read()

except FileNotFoundError:
    print("没有找到这个文件！")

print("程序继续运行")