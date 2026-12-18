"""终端默认使用 print 和 input。桌宠只在自己的聊天线程中替换输入输出。"""
import re
from threading import local

from character.identity import NAME

channel = local()


def say(*parts):
    if hasattr(channel, "write"):
        channel.write(" ".join(str(part) for part in parts))
    else:
        print(*parts)


# 长文、代码、网址和列表保留排版。模型主动换行时尊重它的停顿。
FORMATTED = re.compile(
    r"(?m)^\s*(?:[-+*#>•]|\d+[、)）]|\d+\.(?!\d)|[（(]\d+[)）]|[一二三四五六七八九十]+、)"
    r"|^第[一二三四五六七八九十\d]+步|[`|{}=]|~~~|://|www\.|\w+\(.*\)|[:：]\s*\n"
)


def reply_parts(text):
    """优先按自然段显示。仅改变气泡，不改保存的原文。"""
    if FORMATTED.search(text):
        return [text]
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) > 1:
        # 大段文字只在明确空行处分开，段内换行保留。不要因某一段长就合并整轮。
        if len(text) > 100:
            paragraphs = re.split(r"\r?\n[ \t]*\r?\n(?:[ \t]*\r?\n)*", text.strip())
            if 2 <= len(paragraphs) <= 3:
                return paragraphs
            if len(text) > 60 * len(lines):
                return [text]
        if len(lines) > 6:
            return [text]
        if len(lines) <= 3:
            return lines
        # 四至六行短句相邻分组，减少连续弹出的次数。
        return ["\n".join(lines[i:i+2]) for i in range(0, len(lines), 2)]

    if not lines or len(text) > 100:
        return [text]
    # 单段只在引号外的句末切分，保留连续标点，最多三个气泡。
    line = lines[0]
    parts = []
    start = 0
    for stop in re.finditer(r"[。！？!?]\s*(?=\w)", line):
        prefix = line[:stop.start()]
        if (prefix.count("“") > prefix.count("”") or prefix.count("「") > prefix.count("」")
                or prefix.count('"') % 2):
            continue
        parts.append(line[start:stop.end()].strip())
        start = stop.end()
        if len(parts) == 2:
            break
    return parts + [line[start:]]


def deliver(parts, energy=0, importance=50):
    """返回实际送达的气泡数和是否暂存余下内容。终端一次显示全部。"""
    if hasattr(channel, "reply"):
        return channel.reply(parts, energy, importance)
    for part in parts:
        say(f"{NAME}：", part)
    return len(parts), False


def ask(prompt, *, confirmation=False):
    if hasattr(channel, "read"):
        return channel.read(confirmation)
    return input(prompt)
