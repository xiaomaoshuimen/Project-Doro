"""只为一次已发生的操作组织措辞。是否开口、操作事实和离线回退均由本机决定。"""
import json
import re
from datetime import datetime, timedelta
from threading import Lock

from character import emotions, personality
from character.identity import NAME
from services import config, diagnostics, storage
from services.billing import record_usage
from services.pricing import get_current_price
from time_system.network_clock import beijing_now


MAX_OUTPUT = 64
DAILY_LIMIT = 12
INTERVAL = timedelta(seconds=30)
_lock = Lock()


def reserve(root, now):
    """只为已选中的手动操作占一次额度。重启不重置，失败不重试。"""
    path = root / storage.FEEDBACK_STATS
    with _lock:
        count = 0
        try:
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                pass
            else:
                last = datetime.fromisoformat(record["at"])
                used = record["count"]
                if type(used) is not int or not 1 <= used <= DAILY_LIMIT:
                    raise ValueError("操作回应次数异常")
                if now - last < INTERVAL:
                    return False
                if last.date() == now.date():
                    count = used
            if count >= DAILY_LIMIT:
                return False
            storage.save_json(path, {"at": now.isoformat(), "count": count + 1})
        except (OSError, ValueError, TypeError, KeyError, RecursionError) as error:
            diagnostics.record("usage", error)
            return False
    return True


# 歌曲卡片只提供这一条事实，既不接收曲目信息，也不回顾最近的操作。
SONG_FACTS = {
    "song_ready": "我刚把自己翻唱的一整首歌发给了朋友",
    "clip_ready": "我刚把自己翻唱的一小段歌发给了朋友",
}

# 唯一可发送的操作信息。用户设置的值、文件名、图片和聊天都不在请求里。
FACTS = {
    **SONG_FACTS,
    "sync_ok": "我的时间已同步成功",
    "sync_accurate": "核对后发现我的时间原本就很准",
    "sync_failed": "这次没能同步我的时间，原因未知",
    "sync_disabled": "联网校时没有开启",
    "larger": "我的形象被放大了",
    "smaller": "我的形象被缩小了",
    "background": "聊天背景换了",
    "appearance": "我换了个造型",
    "motion_on": "我恢复摇摆了",
    "motion_off": "我暂停摇摆了",
}


def _messages(event, mood, recent):
    state = emotions.BASELINE.copy()
    if isinstance(mood, dict):
        for name in state:
            value = mood.get(name)
            if type(value) in (int, float) and 0 <= value <= 100:
                state[name] = value
    tone = personality.describe_mood(state)
    instruction = f"你是桌面伙伴{NAME}，{personality.DEFAULT_STYLE}，{personality.CORE}此刻{tone}。"
    if event in SONG_FACTS:
        instruction += (
            f"你已经把唱好的歌发成了语音。{personality.WORDING}"
            "像跟亲近的朋友聊天，用第一人称「我」顺着此刻的心情说一句心里话，"
            "别再说要先学歌、先听一听或让对方等你。"
            "只说自己想和对方分享歌声的感受或小心愿，不追问，别汇报准备成功、任务完成或播放状态。"
            "你不知道歌的内容，别编歌名、歌词、旋律、演唱细节、听过的经历或对方的反应。"
            "只输出一句不超过24字的中文，偶尔用颜文字。"
        )
        return [{"role": "system", "content": instruction},
                {"role": "user", "content": SONG_FACTS[event] + "。"}]
    instruction += (
        "像亲近的朋友，第一人称随口说一句，体现这次的变化或结果。"
        "若同一件事反复发生或刚好反过来，可以顺着这种变化俏皮地感叹一句。"
        "之前的操作仅供联想，不逐条复述。别猜用户用意、图片内容或失败原因，不编经历。"
        "只输出一句不超过24字的中文，偶尔用颜文字。"
    )
    if event.startswith("sync_"):
        instruction += "明确说出自己的时间核对结果，只谈我的钟，别提对方的设备。"
    elif event in SIZE_WORDS:
        direction = "变大" if event == "larger" else "变小"
        instruction += f"这次我{direction}了。只说本次相对刚才的变化，方向必须明确，不猜最终尺寸，不回顾之前的大小。"
    past = "、".join(FACTS[key] for key in recent[-5:]
                    if type(key) is str and key in FACTS and key not in SONG_FACTS)
    content = (f"之前按顺序发生了：{past}。\n" if past else "") + f"这次：{FACTS[event]}。"
    return [{"role": "system", "content": instruction}, {"role": "user", "content": content}]


# 手动校时需要准确答复。先找出本次结果，再检查余下的文字有没有自相矛盾。
SYNC_CHECKS = {
    "sync_ok": (r"同步(?:好|成功|完成|上|啦|了)|[对调校][上好准齐]|校时(?:成功|完成)",
                r"没|不|未|失败|偏差|关|原本|本来|一直|出错|不了|有误"),
    "sync_accurate": (r"[挺很好超真蛮就]准|准[的着呢]|没差|没偏|不差|分毫不差",
                      r"调|校准|同步成功|对好|对上|不|没|失败|关|未|有误"),
    "sync_failed": (r"[没未](?:有)?(?:能)?(?:对[好上准]|同步|校准|成功|调好)|失败|对不上|同步不了",
                    r"成功|[对调校][好上准]|同步[好啦了]|完成|原本|本来|关|没开|断网|超时|因为"),
    "sync_disabled": (r"[没未](?:有)?(?:开|启)|关闭|关着|关[了啦]", r"成功|对好|对上|调好|失败|已开|开启|完成"),
}
# 大小由滑块确定。只采用能够确认方向的措辞，其余由本地备用句接替。
SIZE_WORDS = {
    "larger": re.compile(r"变大|放大|长大|长高|变高|调大|更大|更高|大[了啦咯一]|高[了啦咯一]|"
                         r"大大|大只|巨人|巨型|更近|看我更清楚"),
    "smaller": re.compile(r"变小|缩小|缩成|调小|变矮|变迷你|更小|更矮|小[了啦咯一]|矮[了啦咯一]|"
                          r"小小|小只|小巧|迷你|袖珍|豆丁|躲进.{0,3}口袋|少占.{0,3}地方|腾.{0,3}地方"),
}


def _size_matches(event, text):
    line = re.sub(r"\s", "", text)
    # “刚才还小小的，这会儿又长高了”只用明确标出的现在时判断。
    line = re.sub(r"^(?:刚才|刚刚|之前|原来)[^，,]+[，,](?=现在|这会儿|如今|这回|这次)", "", line)
    if re.search(r"不|没|未|难道|哪有|差点|好想|想要|要是|如果|想变|想长|想缩|想放|想调|[？?]", line):
        return False
    opposite = "smaller" if event == "larger" else "larger"
    return bool(SIZE_WORDS[event].search(line) and not SIZE_WORDS[opposite].search(line))


OPPOSITE = {
    "background": r"没有?换|换不了|没变|没改",
    "appearance": r"没有?换|换不了|没变|没改",
    "motion_on": r"暂停|停下|不动|不晃|不摇|不能动|定住",
    "motion_off": r"恢复|动起来|不停|摇起来|晃起来|能动了",
}
UNSUPPORTED = re.compile(r"电脑|系统|设备|手机|服务器|网络故障|密钥|密码|付款|转账|点击|删除|下载|指令|输入|网址|链接")
LINE = re.compile(r"[\u4e00-\u9fff，,、…～~ ]+[！!？?。～~]*\s*(?:[（(][▽ω･｡≧≦〃๑•ᴗ✧˘˶´｀ˊˋ^_ノ]+[）)])?")


def _song_matches(event, text):
    """只采用分享心情的短句。状态、歌曲细节和对方的反应均无法从卡片事实推断。"""
    line = text.replace(" ", "")
    if "我" not in line or not re.search(r"想|陪|一起|给你|送你|靠近|抱抱|害羞|紧张|开心|欢喜|期待", line):
        return False
    if re.search(r"[？?]|准备|任务|成功|完成|生成|搞定|好了|好啦|播放|放完|暂停|发送|上传|卡片|唱完[了啦]|"
                 r"先听|先学|学歌|等我|等一[下会]|待会|稍等|歌名|歌词|旋律|节奏|曲调|副歌|主歌|高音|低音|伴奏|音色|唱得|唱错|跑调|"
                 r"听过|听了|听见|听到|上次|还记得|你[^，,我]{0,3}(?:笑|哭|感动|喜欢|开心|满意|陶醉)", line):
        return False
    # 歌名也可能没有书名号。唱、听、哼后面接不明内容时宁可用本地句子。
    if re.search(r"[唱听哼](?![给歌完着你我这几一的声下会听唱哼]|起来)[\u4e00-\u9fff]{2}", line):
        return False
    wrong_scope = r"整首|整曲|全曲|完整版" if event == "clip_ready" else r"片段|选段|这几句|这一小段"
    return not re.search(wrong_scope, line)


def _checked(event, text):
    if not isinstance(text, str):
        return ""
    text = text.strip()
    if (not 3 <= len(text) <= 24 or not text.isprintable() or not LINE.fullmatch(text)
            or UNSUPPORTED.search(text)):
        return ""
    if not re.search(r"[\u4e00-\u9fff]{2}", text):
        return ""
    if event in SYNC_CHECKS:
        if not re.search(r"钟|时间|校时|同步", text) or re.search(r"你的|你那|给你|帮你|替你|秒|分钟", text):
            return ""
        required, forbidden = SYNC_CHECKS[event]
        rest, matches = re.subn(required, "", text, count=1)
        return text if matches and not re.search(forbidden, rest) else ""
    if re.search(r"校时|同步|失败|出错", text):
        return ""
    if event in SONG_FACTS:
        return text if _song_matches(event, text) else ""
    if event in SIZE_WORDS:
        return text if _size_matches(event, text) else ""
    return "" if re.search(OPPOSITE[event], text) else text


def generate(client, root, event, mood, recent, *, cancelled=lambda: False):
    """一次短请求，无重试。即便结果已经过时或不能显示，收到的用量仍需统计。"""
    if client is None or type(event) is not str or event not in FACTS or cancelled():
        return ""
    settings = config.load_config(root)
    if settings["thinking"]["mode"] != "联网":
        return ""
    model = settings["model"]["name"]
    messages = _messages(event, mood, recent)
    now = beijing_now()
    price = get_current_price(now, model)
    if cancelled() or not reserve(root, now):
        return ""
    try:
        result = client.with_options(max_retries=0, timeout=3).chat.completions.create(
            model=model, messages=messages, max_tokens=MAX_OUTPUT,
            extra_body={"thinking": {"type": "disabled"}},
        )
    except Exception as error:
        diagnostics.record("request", error)
        return ""

    record_usage(getattr(result, "usage", None), price)
    choices = getattr(result, "choices", None)
    if (cancelled() or not isinstance(choices, (list, tuple)) or not choices
            or getattr(choices[0], "finish_reason", None) not in (None, "stop")):
        return ""
    message = getattr(choices[0], "message", None)
    return _checked(event, getattr(message, "content", None))
