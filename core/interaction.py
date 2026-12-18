"""终端默认使用 print 和 input。桌宠只在自己的聊天线程中替换输入输出。"""
from threading import local

channel = local()


def say(*parts):
    if hasattr(channel, "write"):
        channel.write(" ".join(str(part) for part in parts))
    else:
        print(*parts)


def ask(prompt, *, confirmation=False):
    if hasattr(channel, "read"):
        return channel.read(confirmation)
    return input(prompt)
