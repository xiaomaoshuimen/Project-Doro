"""桌面聊天节奏。只在 Qt 主线程运行，计时器不会占住输入框。"""
from dataclasses import dataclass

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QLineEdit

from character import emotions
from character.feedback import Feedback, Plan
from character.personality import PROFILE_COMMANDS
from core import turns
from services import song_requests
from time_system.network_clock import beijing_now


class MessageEntry(QLineEdit):
    composing = Signal()

    def __init__(self):
        super().__init__()
        self.preedit = False

    def inputMethodEvent(self, event):
        # 拼音候选尚未上屏，此时 text() 仍可能是空的。
        self.preedit = bool(event.preeditString())
        super().inputMethodEvent(event)
        self.composing.emit()

    def drafting(self):
        return self.preedit or bool(self.text().strip())


@dataclass
class PendingMessage:
    """一条已显示、尚未提交的待发消息。bubble 用于原位修改或撤回。"""
    text: str
    bubble: object = None
    editable: bool = True
    kind: str = "pending"  # correction / paused 标记随原句恢复的暂存项
    paired: object = None  # 撤回这条消息时一并移除的暂存项


class Dialogue(QObject):
    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.song_chat = None
        self.messages = []
        self.current = ""     # 唯一已经交给聊天线程、等待完成的输入
        self.current_items = []
        self.playing = None
        self.override = ""
        self.held = False
        self.due = False
        self.delivered = False
        self.deferred = ""
        self.paused_input = ""
        self.paused_items = []
        self.editing = None
        self.menu_open = False
        self.online_label = ""
        self.sync_pending = False
        self.expiry = QTimer(self)
        self.expiry.setSingleShot(True)
        self.expiry.timeout.connect(self.expire)
        self.wait = QTimer(self)
        self.wait.setSingleShot(True)
        self.wait.timeout.connect(self.flush)
        panel.entry.textChanged.connect(self.draft_changed)
        panel.entry.composing.connect(self.draft_changed)

    @property
    def lines(self):
        return [item.text for item in self.messages]

    def expire(self):
        self.paused_input = ""
        self.paused_items = []
        if self.held and not self.messages:
            self.held = False
            self.refresh()

    def shortcut(self):
        if self.editing is not None:
            self.panel.set_state("先保存或取消修改", True)
        elif self.messages:
            self.flush()
        elif self.held:
            self.accept("接着说")
        elif self.current:
            self.accept("等等")
        self.panel.entry.setFocus()

    def refresh(self):
        buffered = bool(self.messages)
        if self.held:
            label = "等你说完"
        elif buffered and not self.due:
            label = "我在听，继续说"
        elif self.playing:
            label = "正在说…"
        elif self.sync_pending and (not self.current or turns.time_query(self.current) == "同步时间"):
            label = "正在核对时间…"
        elif self.current:
            label = "正在想…"
        else:
            label = self.online_label
        self.panel.set_state(label, bool(self.current or buffered))
        can_pause = self.playing or (self.current and not self.delivered and not turns.is_local(self.current))
        if buffered:
            label, tip = "说完了", "现在回复（输入框为空时再按一次回车）"
        elif self.held:
            label, tip = "接着说", "继续刚才暂停的回复"
        else:
            label, tip = "等等", "先停一下，听我说完"
        self.panel.finish.setText(label)
        self.panel.finish.setToolTip(tip)
        self.panel.finish.setVisible(bool(not self.due and (buffered or can_pause or self.held)))
        self.panel.finish.setEnabled((label == "等等" or not self.panel.entry.drafting())
                                     and self.editing is None)

    def draft_changed(self):
        if self.playing and self.panel.entry.drafting():
            self.panel.reply_timer.start(1700)
        if self.held:
            self.refresh()
        if self.messages:
            self.wait.stop()
            self.due = False
            self.resume_submit()
            self.refresh()

    def resume_submit(self):
        """菜单或编辑结束后，按现有等待规则继续自动提交或补发。"""
        self.wait.stop()
        if (not self.messages or self.held or self.menu_open or self.editing is not None
                or self.panel.entry.drafting()):
            return
        if self.due:
            QTimer.singleShot(0, self.flush)
        else:
            self.wait.start(turns.delay_ms(self.messages[-1].text))

    def dispatch(self, text, source=None):
        if turns.time_query(text) == "同步时间":
            self.sync_pending = True
        self.current = text
        self.current_items = list(source or [])
        self.delivered = False
        self.override = ""
        self.refresh()
        self.panel.submitted.emit(text)

    def flush(self):
        if not self.messages or self.panel.entry.drafting():
            return
        if self.editing is not None or self.menu_open:
            return
        self.wait.stop()
        self.held = False
        self.due = True
        if not self.current:
            items = list(self.messages)
            text = "\n".join(item.text for item in items)
            self.messages.clear()
            self.due = False
            self.panel.trim_bubbles()
            self.dispatch(text, source=items)
        else:
            self.refresh()

    def answered(self, label):
        self.online_label = label
        self.current = ""
        self.current_items = []
        self.override = ""
        if self.deferred:
            command, self.deferred = self.deferred, ""
            self.dispatch(command)
        elif self.due:
            self.flush()
        self.refresh()

    def interrupt(self, action):
        # 模型可能仍在联网。只拦住它的展示，已消耗的用量仍归原请求。
        self.override = action
        if self.playing:
            self.end_playback(pause=action == "pause")

    def open_cover(self, text):
        return self.song_chat is not None and self.song_chat.handle(text)

    def command(self, text):
        if self.open_cover(text):
            return True
        if self.sync_pending and turns.time_query(text) == "同步时间":
            return True  # 已经在核对，复用这一次的结果。
        if text in PROFILE_COMMANDS:
            self.panel.profile_requested.emit()
            return True
        if text == "查看诊断":
            self.panel.diagnostics_requested.emit()
            return True
        # 有未发出的聊天时，只允许查询。不能让它跟着会话切换或删除一起走。
        query = turns.is_query(text)
        # 页面操作不作为用户发言，包括排在当前回复之后的查询。
        echo = (not turns.page_query(text) and turns.time_query(text) != "同步时间"
                and not text.startswith(("新建对话", "新建会话", "切换对话", "切换会话")))
        if self.messages and not query:
            self.panel.set_state("先发完或输入「算了」", True)
            return False
        if self.current:
            if self.deferred or not query:
                self.panel.set_state("这轮结束后再发指令", True)
                return False
            # 不提前写入工作线程队列，防止查询被当成二次确认的答案。
            if echo:
                self.panel.add_bubble(text, mine=True)
            self.deferred = text
            return True
        if not query:
            self.held = False
            self.paused_input = ""
            self.paused_items = []
        if echo:
            self.panel.add_bubble(text, mine=True)
        self.dispatch(text)
        return True

    def changing_session(self):
        return bool(self.current and turns.is_local(self.current) and not turns.is_query(self.current)
                    and turns.control(self.current) != "resume")

    def accept(self, text):
        """按回车或点发送。每条先显示，空输入框再按一次立即交给聊天线程。"""
        if not self.online_label or self.panel.entry.preedit:
            return False
        if self.editing is not None:
            self.panel.set_state("先保存或取消修改", True)
            return False
        if self.changing_session():
            return False  # 切换会话、二次确认和退出期间，保留输入框中的草稿。
        text = text.strip()
        if not text:
            self.flush()
            return False
        if self.open_cover(text):
            return True
        action = turns.control(text)
        if action in ("pause", "drop"):
            cancelled_batch = bool(self.messages)
            self.wait.stop()
            self.due = False
            self.held = action == "pause"
            if self.held:
                self.expiry.start(300_000)
            if not self.held:
                self.messages.clear()
                self.paused_input = ""
                self.paused_items = []
                self.panel.trim_bubbles()
            if self.current:
                if self.held and not self.delivered and not turns.is_local(self.current):
                    self.paused_input = self.current
                    self.paused_items = self._locked_items(self.current_items, self.current, "paused")
                if not self.held and self.delivered:
                    self.deferred = "算了"
                self.interrupt(action)
            elif action == "drop" and not cancelled_batch:
                # 撤掉尚未发出的气泡，不应连带结束上一轮已经聊过的事。
                self.dispatch(text)
            self.panel.add_bubble(text, mine=True)
            self.refresh()
            return True
        if action == "resume":
            self.held = False
            self.paused_input = ""
            self.paused_items = []
            if self.messages:
                self.panel.entry.clear()
                self.flush()
                return True
            if self.current:
                if self.override == "pause":
                    if self.delivered:
                        self.deferred = text
                    else:
                        self.override = ""
                    self.refresh()
                    return True
                if self.playing:
                    self.panel.finish_reply()
                    return True
        if turns.is_local(text):
            return self.command(text)

        return self.queue_chat(text)

    def queue_chat(self, text, bubble=None):
        """普通消息进入原有连发队列。异步判断过的消息复用已显示的气泡。"""
        restored_locked = []
        if self.paused_input:
            restored_locked = self._locked_items(self.paused_items, self.paused_input, "paused")
            self.messages[0:0] = restored_locked
            self.paused_input = ""
            self.paused_items = []
        if self.playing:
            decision = turns.playback(text, self.playing.energy, self.playing.importance)
            if decision == "pause":
                self.interrupt("drop")
            elif decision == "finish":
                self.panel.finish_reply()
            else:
                self.panel.reply_timer.start(1300)
        elif (self.current and not self.delivered and not turns.is_local(self.current) and not self.override
              and not self.messages and turns.corrects(text)):
            # 在第一句显示前更正，合并原问题和更正。已经送达的句子不能撤回。
            restored_locked = self._locked_items(self.current_items, self.current, "correction")
            self.messages[0:0] = restored_locked
            self.interrupt("drop")

        if bubble is None:
            bubble = self.panel.add_bubble(text, mine=True)
        item = PendingMessage(text, bubble)
        for locked in restored_locked:
            locked.paired = item
        self.messages.append(item)
        self.held = self.due = False
        self.draft_changed()
        return True

    @staticmethod
    def _locked_items(items, text, kind="pending"):
        restored = [PendingMessage(item.text, item.bubble, False, kind) for item in items]
        return restored or [PendingMessage(text, None, False, kind)]

    def pending_for(self, bubble):
        for item in self.messages:
            if item.bubble is bubble and item.editable:
                return item
        return None

    def menu_opened(self):
        self.menu_open = True
        self.wait.stop()

    def menu_closed(self):
        self.menu_open = False
        self.resume_submit()
        self.refresh()

    def begin_edit(self, bubble):
        item = self.pending_for(bubble)
        if item is None or self.editing is not None:
            return None
        self.editing = item
        self.wait.stop()
        return item.text

    def finish_edit(self, text):
        if self.editing is None:
            return False, ""
        clean = text.strip()
        if not clean:
            return False, "消息不能为空"
        try:
            song = song_requests.parse(clean)
        except ValueError as exc:
            return False, str(exc)
        if turns.is_local(clean) or song is not None:
            return False, "不能改成指令，原句已保留"
        item = self.editing
        item.text = clean
        if item.bubble is not None:
            item.bubble.update_text(clean)
        self.editing = None
        self.resume_submit()
        self.refresh()
        return True, ""

    def cancel_edit(self):
        if self.editing is None:
            return
        self.editing = None
        self.resume_submit()
        self.refresh()

    def withdraw(self, bubble):
        item = self.pending_for(bubble)
        if item is None or self.editing is not None:
            return False
        linked = [message for message in self.messages if message.paired is item]
        self.messages.remove(item)
        kinds = set()
        for message in linked:
            if message in self.messages:
                self.messages.remove(message)
                kinds.add(message.kind)
        if "correction" in kinds:
            self.restore_corrected_reply()
        if "paused" in kinds:
            self.restore_pause_state()
        if not self.messages:
            self.wait.stop()
            self.due = False
        self.resume_submit()
        self.refresh()
        return True

    def restore_corrected_reply(self):
        """撤掉更正后，原本还在路上的回复可以照常显示，不重发原句。"""
        if self.current and not self.delivered and self.override == "drop":
            self.override = ""

    def restore_pause_state(self):
        """手动暂停后追加再撤回，回到等待「接着说」的暂停状态。"""
        self.held = True
        self.due = False
        self.expiry.start(300_000)

    def play(self, job):
        if self.override:
            self.delivered = True
            job.pause = self.override == "pause"
            job.done.set()
            return
        self.delivered = True
        self.playing = job
        self.panel.show_reply(job.parts)
        if self.playing and self.panel.entry.drafting():
            self.panel.reply_timer.start(1700)
        self.refresh()

    def end_playback(self, pause=False):
        self.panel.reply_timer.stop()
        self.panel.pending_parts.clear()
        if self.playing:
            self.playing.pause = pause
            self.playing.done.set()
            self.playing = None


class OperationReplies(QObject):
    """界面只保留当前这次操作。模型回复和超时计时器，先到的生效。"""
    def __init__(self, pet):
        super().__init__(pet)
        self.pet = pet
        self.dialogue = pet.panel.dialogue
        self.policy = Feedback()
        self.waiting = ""
        self.pending = None
        self.song_target = None
        self.last_line = {}
        self.settle = QTimer(self)
        self.settle.setSingleShot(True)
        self.settle.timeout.connect(self._settled)
        self.deadline = QTimer(self)
        self.deadline.setSingleShot(True)
        self.deadline.timeout.connect(self._timeout)
        pet.worker.feedback_ready.connect(self._finish)

    def _chatting(self):
        d = self.dialogue
        return bool(d.lines or d.playing or d.held or
                    (d.current and turns.time_query(d.current) != "同步时间"))

    def _busy(self):
        return (self._chatting() or self.pet.panel.entry.drafting()
                or not self.pet.isVisible() or self.pet.worker.check_job is not None)

    def interrupt(self):
        """新的操作或聊天优先，已经过时的外观评价不再显示。"""
        if self.waiting:
            self.policy.observe(self.waiting)
            self.waiting = ""
            self.settle.stop()
        if self.pending and not self.pending.event.startswith("sync_"):
            self.pet.worker.feedback_cancel.set()
            if self.song_target is not None:
                self._finish(self.pending, "")
                return
            self.pending = None
            self.deadline.stop()

    def size_changing(self):
        """滑块预览已经改变外观，不能让上一次的结果在松手前冒出来。"""
        if self.waiting in ("larger", "smaller") or (self.pending and self.pending.event in ("larger", "smaller")):
            self.interrupt()
        self.pet.bubbles.dismiss_size()

    def react(self, event):
        if self.pet.worker.closing.is_set():
            return
        self.interrupt()
        if event.startswith("sync_"):
            self._decide(event)
        elif self.dialogue.sync_pending or self._busy():
            self.policy.observe(event)
        else:
            # 等连续变更稳定下来，只对最后一次结果做决定。
            self.waiting = event
            self.settle.start(750)

    def _settled(self):
        event, self.waiting = self.waiting, ""
        if event:
            self._decide(event)

    def song_learning(self, *, clip):
        mood = emotions.load_mood(self.pet.settings.parent, beijing_now())
        return self.policy.learning_line(mood, clip=clip)

    def song_ready(self, card, *, clip, cached):
        """卡片先播放，短句走原有的异步操作回应，不传入歌名、文件或聊天记录。"""
        if self.pet.worker.closing.is_set():
            return
        root = self.pet.settings.parent
        mood = emotions.load_mood(root, beijing_now())
        fallback = self.policy.song_line(mood, clip=clip)
        if cached or self.pending or self.waiting or self.dialogue.sync_pending:
            self.dialogue.song_chat.say(fallback)
            return
        plan = Plan("clip_ready" if clip else "song_ready", fallback, ())
        self.pending = plan
        self.song_target = card
        if self.pet.worker.request_feedback(root, plan, mood):
            self.deadline.start(3500)
        else:
            self._finish(plan, "")

    def forget_song(self, card):
        if card is not None and self.song_target is card:
            self.pet.worker.feedback_cancel.set()
            self.deadline.stop()
            self.pending = self.song_target = None

    def _decide(self, event):
        root = self.pet.settings.parent
        mood = emotions.load_mood(root, beijing_now())
        manual = event.startswith("sync_")
        preference = 0 if manual else self.pet.bubbles.operation_preference()
        plan = self.policy.plan(event, mood, busy=self._busy(), preference=preference)
        if not plan:
            return
        self.pending = plan
        # 断网或关闭校时时立即说明事实，不为解释失败再等一次网络。
        local = (event in ("sync_failed", "sync_disabled") or self._chatting()
                 or (manual and not self.dialogue.sync_pending))
        if not local and self.pet.worker.request_feedback(root, plan, mood):
            self.deadline.start(3500)
        else:
            self._finish(plan, "")

    def _timeout(self):
        if self.pending:
            self.pet.worker.feedback_cancel.set()
            self._finish(self.pending, "")

    def _finish(self, plan, line):
        if plan is not self.pending or self.pet.worker.closing.is_set():
            return
        self.pending = None
        self.deadline.stop()
        if self.song_target is not None:
            target, self.song_target = self.song_target, None
            chat = self.dialogue.song_chat
            if chat and chat.card is target and chat.attached:
                if not line or line == self.last_line.get(plan.event):
                    line = plan.fallback
                self.last_line[plan.event] = line
                chat.say(line)
            return
        panel = self.pet.panel
        manual = plan.event.startswith("sync_")
        in_chat = manual and self.dialogue.sync_pending
        if in_chat:
            self.dialogue.sync_pending = False
            self.dialogue.refresh()
        elif not manual and self._busy():
            return
        if not line or line == self.last_line.get(plan.event):
            line = plan.fallback
        self.last_line[plan.event] = line
        if in_chat and panel.isVisible() and not panel.reading_page() and not self._chatting():
            panel.add_bubble(line)
        else:
            self.pet.bubbles.operation(plan.event, line)

    def stop(self):
        self.settle.stop()
        self.deadline.stop()
        self.pending = None
        self.song_target = None
        self.waiting = ""
