"""桌面上的一句话与下一轮聊天。只在当前进程、当前对话中保留短期上下文。"""
import re
import time
from collections import deque
from dataclasses import dataclass

from PySide6.QtCore import QTimer

from character import emotions, needs
from character.bubble_policy import BubblePolicy
from core import decisions, initiative, turns
from core.feedback import FACTS
from memory import lifecycle
from time_system.network_clock import beijing_now


ASK = re.compile(
    r"(?:^|[，,。！？?!\s])(?:你|Doro)?(?:刚才|刚刚|方才|刚|之前)(?:你)?(?:说|讲|想|发现|看见|提|那个|那个小)?"
    r".{0,5}(?:什么|啥|没看清|怎么|为什么|没听清|再说|点子|气泡)"
    r"|(?:气泡|头顶).{0,8}(?:什么|啥|怎么|没看清)"
    r"|(?:^|你)(?:想说|想讲|想到|发现|想起|想明白)了?(?:什么|啥)", re.I
)
ACCEPT = re.compile(
    r"(?:好[呀啊哇哒的]|嗯嗯|想听|我想听|说来听听|说说看|你说吧|你说|展开说说|"
    r"什么事[情儿]?|什么发现|什么点子|什么想法|什么|啥|然后呢|快说|讲讲|说说)[呀啊嘛呢吧哦]*"
)
DECLINE = re.compile(r"(?:别|不要|不想|先不|不用)(?:再)?(?:说|听|提|讲|打扰|问)|没兴趣|不感兴趣")


@dataclass
class Moment:
    kind: str
    born: float
    ttl: int
    hour: int
    busy: bool
    line: str = ""
    event: str = ""
    draft: initiative.Draft | None = None
    opened: bool = False
    noticed: bool = False
    shown_at: float = 0

    def active_at(self, now):
        # 与定时器使用同一截止点，避免浮点减法让恰好到期的气泡多留一轮。
        return self.born <= now < self.born + self.ttl

    @property
    def unfinished(self):
        return bool(self.draft and self.draft.hints.idea and not self.opened
                    and self.line and self.line != self.draft.hints.text)


class BubbleFlow:
    """短期记忆与是否再次尝试分开。放弃主动提起后，仍能回答明确的追问。"""
    def __init__(self, pet):
        self.pet = pet
        self.root = pet.settings.parent
        self.policy = BubblePolicy()
        self.clock = time.monotonic
        self.recent = deque(maxlen=6)
        self.waiting = None
        self.visible = None
        self.expiry = QTimer(pet)
        self.expiry.setSingleShot(True)
        self.expiry.timeout.connect(self.prune)
        pet.hint_bubble.animation.finished.connect(self._hidden)

    def _hidden(self):
        self.visible = None

    def clear(self, *, reset_habits=False):
        self.expiry.stop()
        self.recent.clear()
        self.waiting = None
        self.pet.worker.greeting = None
        if self.visible:
            self.pet.notify("")
        if reset_habits:
            self.policy = BubblePolicy()

    def _observe(self, item, outcome):
        self.policy.observe(item.kind, hour=item.hour, busy=item.busy, outcome=outcome)
        item.noticed = True

    def prune(self):
        now = self.clock()
        for item in tuple(self.recent):
            if not item.active_at(now):
                if not item.noticed:
                    self._observe(item, "ignored")
                self.recent.remove(item)
        if self.waiting and not self.waiting.active_at(now):
            self.waiting = None
        if self.recent:
            self._schedule_expiry()

    def _schedule_expiry(self):
        deadline = min(item.born + item.ttl for item in self.recent)
        self.expiry.start(max(100, round((deadline - self.clock()) * 1000)))

    def _remember(self, item):
        if len(self.recent) == self.recent.maxlen and self.recent[0] is self.waiting:
            self.waiting = None
        self.recent.append(item)
        self._schedule_expiry()

    def _show(self, item):
        item.shown_at = self.clock()
        self._remember(item)
        self.pet.notify(item.line)
        self.visible = item

    def _working(self):
        awareness = self.pet.awareness
        if awareness.enabled:
            return awareness.activity.status(time.monotonic())[0] != "休息"
        return self.pet.worker.busy_until > time.monotonic()

    def operation_preference(self):
        return self.policy.preference("operation", beijing_now().hour, self._working())

    def operation(self, event, text):
        """操作反馈已经通过原来的冷却和概率判断，不额外生成一次。"""
        self.prune()
        self._show(Moment("operation", self.clock(), self.policy.lifetime("operation"),
                          beijing_now().hour, self._working(), text, event))

    def dismiss_size(self):
        """只收起过时的大小评价，其他想法和系统提示继续显示。"""
        if self.visible and self.visible.event in ("larger", "smaller"):
            self.pet.notify("")
        for item in tuple(self.recent):
            if item.event in ("larger", "smaller"):
                self.recent.remove(item)

    def offer(self, draft, *, busy):
        """先决定送达方式。未显示的草稿不标为已分享。"""
        self.prune()
        hints = draft.hints
        kind = self.policy.kind(hints)
        item = Moment(kind, self.clock(), self.policy.lifetime(kind, hints),
                      beijing_now().hour, busy, draft=draft)
        self._choose(item, busy=busy)

    def reconsider(self):
        """复用每分钟的主动交流检查，不轮询模型，也不重发同一个气泡。"""
        self.prune()
        item = self.waiting
        if not item:
            return False
        if not self.pet.can_greet() or self.pet.hint or self.pet.worker.check_job:
            return True
        now = beijing_now()
        if item.line and self.clock() - item.shown_at < 300:
            return True
        if not initiative.current_hint(self.root, item.draft):
            self.waiting = None
            return True
        if needs.wants_quiet(self.root, now):
            self.waiting = None
            return True
        mood = needs.current_mood(self.root, now) or {}
        delta = {k: v - emotions.BASELINE[k] for k, v in mood.items() if k in emotions.BASELINE}
        feeling = max(delta, key=delta.get) if max(delta.values(), default=0) >= 4 else "平静"
        desire = item.draft.hints.desire + needs.expression_bias(self.root, now)
        self._choose(item, busy=False, mood=feeling, desire=desire)
        return True

    def _choose(self, item, *, busy, mood="", desire=None):
        now = beijing_now()
        draft = item.draft
        shown = bool(item.line)
        action = self.policy.choose(draft.hints, hour=now.hour, busy=busy,
                                    in_chat=self.pet.panel.isVisible(), shown=shown,
                                    age=self.clock() - item.born, mood=mood, desire=desire)
        self.waiting = None
        if action == "silent":
            return
        if action == "wait" or busy:
            self.waiting = item
            return
        if shown:
            # 引子已消耗过问候机会。仅在她再次有意交流时留一次静默消息。
            if not decisions.permits(self.root, now, "主动交流"):
                self.waiting = item
                return
            if initiative.acknowledge_follow_up(self.root, draft):
                self._message(item)
            return
        if not initiative.acknowledge(self.root, draft, desktop=True):
            return
        item.hour, item.busy = now.hour, busy
        if action == "bubble":
            item.line = draft.hints.preview
            self._show(item)
            # 推荐和第二次问候都不追问，即使没点开也不例外。
            if item.unfinished and draft[1] == 1 and draft[0].get("recommended_at") != draft[0]["checked"]:
                self.waiting = item
        else:
            self._remember(item)
            self._message(item)

    def _message(self, item):
        if item.opened:
            return
        item.opened = True
        self.pet.panel.add(item.draft.hints.text)
        if not self.pet.panel.isVisible():
            self.pet.unread = True
            self.pet.update()

    def click(self, item):
        self.prune()
        if not item or item not in self.recent:
            return
        self._observe(item, "clicked")
        if not item.unfinished:
            return
        if self.waiting is item:
            self.waiting = None
        panel = self.pet.panel
        if (self.pet.proactive and not panel.busy and not panel.dialogue.held and not panel.reading_page()
                and initiative.current_hint(self.root, item.draft)):
            self._message(item)

    def _candidates(self, text):
        # 后来调整了一次大小，也仍可以追问先前那个点子。
        if re.search(r"想法|点子|发现|想明白|想说|想分享|灵感", text):
            return sorted(reversed(self.recent), key=lambda item: not item.unfinished)
        return reversed(self.recent)

    def submitted(self, message):
        """只在当前一轮明确接话时把相关内容交给聊天线程。查询不消耗记忆。"""
        self.prune()
        if isinstance(self.pet.worker.greeting, turns.BubbleReply):
            self.pet.worker.greeting = None
        if turns.is_local(message):
            if not turns.is_query(message) and (turns.control(message) == "drop" or
                    message.startswith(("清空", "删除", "忘记", "修改记忆", "暂停记忆", "关闭自动记忆",
                                        "开启自动记忆", "新建", "切换"))):
                self.clear(reset_habits=message.startswith(("清空", "忘记", "删除")))
            return
        if not self.recent and not self.waiting:
            return
        text = turns.confirmed_text(message).strip().rstrip("。！？?!.~～ ")
        explicit = ASK.search(text)
        accept = ACCEPT.fullmatch(text)
        state = lifecycle.signal(text)
        active = state == "活跃" and not lifecycle.is_greeting(text)
        declined = DECLINE.search(text) or state in ("封存", "结束")
        reference = None
        for item in self._candidates(text):
            if declined:
                self._observe(item, "declined")
                break
            if not active:
                break
            if not (explicit or item.opened or (accept and item.unfinished)):
                continue
            if item.draft and (not self.pet.proactive or not initiative.current_hint(self.root, item.draft)):
                continue
            self._observe(item, "asked" if explicit or accept else "replied")
            visible = item.draft.hints.text if item.opened else item.line
            idea = item.draft.hints.text if item.unfinished else ""
            pos = item.draft[0]["pos"] if item.draft else None
            reference = turns.BubbleReply(visible, idea, FACTS.get(item.event, ""), pos)
            break
        self.clear()
        self.pet.worker.greeting = reference
