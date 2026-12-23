"""本地决定 Doro 是否回应操作，并为这次回应准备短期经历和备用句。"""
import random
import time
from collections import deque
from dataclasses import dataclass


COOLDOWN = 30
SETTING_CHANCE = .45
RECENT_SECONDS = 10 * 60
OPPOSITE = {"larger": "smaller", "smaller": "larger",
            "motion_on": "motion_off", "motion_off": "motion_on"}

# 每组从轻声到活泼。联网校时只反馈 Doro 自己的结果，不推测失败原因。
LINES = {
    "sync_ok": (
        "嗯，我的钟调好啦。", "我把时间对好了。", "好啦，我的时间对上了。",
        "对好时间啦，滴答滴答～", "我把小钟调好啦！",
    ),
    "sync_accurate": (
        "对过了，我的钟挺准的。", "刚核对了下，时间没差多少。", "原来我的钟就挺准呀。",
        "嘿，时间本来就挺准！", "对过啦，我的小钟还挺准的～",
    ),
    "sync_disabled": (
        "联网校时没开，我先不调啦。", "还没开联网校时呢。", "联网校时关着呢。",
        "唔，联网校时还没开呀。", "咦，联网校时是关着的呀。",
    ),
    "sync_failed": (
        "这次没能对好时间。", "嗯……这回没对上时间。", "时间没对上，先照原来的走。",
        "唔，这次时间没对上。", "哎呀，没能对好时间呢。",
    ),
    "background": (
        "换个背景，感觉也不一样了。", "这样聊聊天也挺舒服。", "聊天的小角落换新啦。",
        "嘿，聊天框换衣服啦！", "换个背景，换种心情～",
    ),
    "larger": (
        "我长高了一点点。", "这样看我更清楚些。", "我变大了一点耶。",
        "咦，我长高啦！", "放大版的我来啦～",
    ),
    "smaller": (
        "我缩小一点，给你腾个地方。", "这样就少占点地方啦。", "我变成小小一只了。",
        "嘿嘿，迷你版的我！", "小小一只，也能陪你呀～",
    ),
    "appearance": (
        "换个样子陪你。", "这个模样也挺自在。", "给你看看我的新造型。",
        "嘿嘿，还认得出我吗？", "换好啦，还是我呀！",
    ),
    "motion_on": (
        "那我轻轻晃一晃。", "我又能动啦。", "让我摇摆一下。",
        "嘿，跟我一起晃晃～", "摇呀摇，我又动起来啦！",
    ),
    "motion_off": (
        "我先安静地站一会儿。", "嗯，先不晃了。", "那我就乖乖站好啦。",
        "一二三，木头人！", "看我定住啦～",
    ),
}

# 同样按 _tone 从轻声到活泼排列。点歌不占用日常操作的回应次数。
_SONG_LINES = (
    "想挨着你，安安静静听完这首。",
    "有点点害羞，还是想唱给你听。",
    "你点歌，我来唱。这样真好呀。",
    "听到喜欢的地方，跟我一起哼呀～",
    "这首送你，再偷偷送你一个抱抱！",
)
_CLIP_LINES = (
    "想用这一小段，陪你歇一会儿。",
    "就当我在你旁边轻轻哼了几句。",
    "这几句，想凑近一点唱给你听。",
    "一小段也想认认真真唱给你呀～",
    "嘿嘿，就这几句，咱俩一起哼！",
)

# 开唱前立刻接话，唱好后再读一次情绪。两次之间用户可能聊了新的事。
_LEARNING = {
    "quiet": (
        "嗯，让我先安静听一听{scope}。", "好呀，我先听听{scope}，慢慢学。",
        "我先学学{scope}，待会儿陪你听。",
    ),
    "shy": (
        "唔，让我先偷偷学一下{scope}嘛。", "有点害羞诶，我先听听{scope}～",
        "那我先小声学学{scope}呀～",
    ),
    "curious": (
        "咦，{scope}是怎么唱的呀？我先听听～", "让我先听听{scope}，我有点好奇啦～",
        "我先学学{scope}，想试试怎么唱好听～",
    ),
    "bright": (
        "好耶！我先听听{scope}～", "嘿嘿，我先学学{scope}，等我一下下！",
        "轮到我唱啦！我先听一遍{scope}～",
    ),
    "gentle": (
        "好呀，我先听听{scope}～", "让我先学一学{scope}，等会儿唱给你听呀。",
        "嗯嗯，{scope}我先听一遍，等我一下下～",
    ),
}


@dataclass(frozen=True)
class Plan:
    event: str
    fallback: str
    recent: tuple[str, ...]


def _tone(mood):
    """心情同时影响本地备用句的语气和主动回应的意愿。"""
    if max(mood.get(k, 0) for k in ("难过", "担心", "生气", "害羞")) >= 12:
        return range(3), -.18
    if mood.get("开心", 0) >= 50 or mood.get("好奇", 0) >= 45 or mood.get("期待", 0) >= 33:
        return range(2, 5), .18
    return range(5), 0


def _setting_chance(event, recent, mood_bias):
    chance = SETTING_CHANCE + mood_bias
    # 只和同一类的上次操作比较。连续缩小容易习惯，缩小后又放大更值得一提。
    opposite = OPPOSITE.get(event)
    for previous in reversed(recent):
        if previous == event:
            return chance - .1 * min(2, recent.count(event))
        if previous == opposite:
            return chance + .2
    return chance


class Feedback:
    def __init__(self, *, monotonic=time.monotonic, rng=None):
        self._clock = monotonic
        self._rng = random.Random() if rng is None else rng
        self._next_setting = 0
        self._first_setting = True
        self._last = {}
        self._face_gap = 0
        self._recent = deque(maxlen=5)
        self._last_song = {}
        self._last_learning = {}
        self._song_face_gap = 0

    def learning_line(self, mood=None, *, clip=False) -> str:
        """按当前心情选择 Doro 的开场白，不读取歌名、文件名或私聊。"""
        mood = mood or {}
        _, bias = _tone(mood)
        if bias < 0:
            quiet = max(mood.get(k, 0) for k in ("难过", "担心", "生气"))
            group = "shy" if mood.get("害羞", 0) > quiet else "quiet"
        elif bias > 0:
            group = "curious" if mood.get("好奇", 0) >= 45 and mood.get("开心", 0) < 50 else "bright"
        else:
            group = "gentle"
        choices = [s for s in _LEARNING[group] if s != self._last_learning.get(group)]
        phrase = self._rng.choice(choices)
        self._last_learning[group] = phrase
        line = phrase.format(scope="这段" if clip else "这首")
        return self._song_face(line, mood)

    def song_line(self, mood=None, *, clip=False) -> str:
        """歌曲卡片后的独立短句。整首和片段各自避开上一次的措辞。"""
        mood = mood or {}
        options, _ = _tone(mood)
        index = self._rng.choice([i for i in options if i != self._last_song.get(clip)])
        self._last_song[clip] = index
        line = (_CLIP_LINES if clip else _SONG_LINES)[index]
        return self._song_face(line, mood)

    def _song_face(self, line, mood):
        if self._song_face_gap:
            self._song_face_gap -= 1
        elif len(line) <= 14 and self._rng.random() < .15:
            face = "(〃▽〃)" if mood.get("害羞", 0) >= 12 else "(｡･ω･｡)"
            line = line.rstrip("。") + " " + face
            self._song_face_gap = 3
        return line

    def observe(self, event) -> tuple[str, ...] | None:
        """只记已完成操作的类别，返回本次之前的经历。合并连续操作时也保留先后顺序。"""
        if not isinstance(event, str) or event not in LINES:
            return None
        now = self._clock()
        while self._recent and now - self._recent[0][0] >= RECENT_SECONDS:
            self._recent.popleft()
        recent = tuple(key for _, key in self._recent)
        self._recent.append((now, event))
        return recent

    def plan(self, event, mood=None, *, busy=False, preference=0) -> Plan | None:
        """手动校时总有结果。忙碌、冷却和主动选择的沉默只影响外观回应。"""
        recent = self.observe(event)
        if recent is None:
            return None
        now = self._clock()
        manual = event.startswith("sync_")
        if not manual and (busy or now < self._next_setting):
            return None
        self._next_setting = now + COOLDOWN
        mood = mood or {}
        options, mood_bias = _tone(mood)
        if not manual:
            chance = _setting_chance(event, recent, mood_bias) + preference / 100
            if not self._first_setting and self._rng.random() >= chance:
                return None
            self._first_setting = False
        return Plan(event, self._fallback(event, mood, options), recent)

    def _fallback(self, event, mood, options):
        index = self._rng.choice([i for i in options if i != self._last.get(event)])
        self._last[event] = index
        line = LINES[event][index]
        if self._face_gap:
            self._face_gap -= 1
        elif event not in ("sync_disabled", "sync_failed") and self._rng.random() < .2:
            if mood.get("害羞", 0) >= 12:
                face = "(〃▽〃)"
            elif index >= 3:
                face = "(≧▽≦)"
            else:
                face = "(｡･ω･｡)"
            line = line.rstrip("。") + " " + face
            self._face_gap = 3
        return line
