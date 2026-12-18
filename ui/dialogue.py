"""桌面聊天节奏。只在 Qt 主线程运行，计时器不会占住输入框。"""
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QLineEdit

from character.personality import PROFILE_COMMANDS
from core import turns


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


class Dialogue(QObject):
    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.lines = []
        self.current = ""     # 唯一已经交给聊天线程、等待完成的输入
        self.playing = None
        self.override = ""
        self.held = False
        self.due = False
        self.delivered = False
        self.deferred = ""
        self.paused_input = ""
        self.online_label = ""
        self.expiry = QTimer(self)
        self.expiry.setSingleShot(True)
        self.expiry.timeout.connect(self.expire)
        self.wait = QTimer(self)
        self.wait.setSingleShot(True)
        self.wait.timeout.connect(self.flush)
        panel.entry.textChanged.connect(self.draft_changed)
        panel.entry.composing.connect(self.draft_changed)

    def expire(self):
        self.paused_input = ""
        if self.held and not self.lines:
            self.held = False
            self.refresh()

    def shortcut(self):
        if self.lines:
            self.flush()
        elif self.held:
            self.accept("接着说")
        elif self.current:
            self.accept("等等")
        self.panel.entry.setFocus()

    def refresh(self):
        buffered = bool(self.lines)
        if self.held:
            label = "等你说完"
        elif buffered and not self.due:
            label = "我在听，继续说"
        elif self.playing:
            label = "正在说…"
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
        self.panel.finish.setEnabled(label == "等等" or not self.panel.entry.drafting())

    def draft_changed(self):
        if self.playing and self.panel.entry.drafting():
            self.panel.reply_timer.start(1700)
        if self.held:
            self.refresh()
        if self.lines:
            self.wait.stop()
            self.due = False
            if not self.held and not self.panel.entry.drafting():
                self.wait.start(turns.delay_ms(self.lines[-1]))
            self.refresh()

    def dispatch(self, text):
        self.current = text
        self.delivered = False
        self.override = ""
        self.refresh()
        self.panel.submitted.emit(text)

    def flush(self):
        if not self.lines or self.panel.entry.drafting():
            return
        self.wait.stop()
        self.held = False
        self.due = True
        if not self.current:
            text = "\n".join(self.lines)
            self.lines.clear()
            self.due = False
            self.dispatch(text)
        else:
            self.refresh()

    def answered(self, label):
        self.online_label = label
        self.current = ""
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

    def command(self, text):
        if text in PROFILE_COMMANDS:
            self.panel.profile_requested.emit()
            return True
        # 有未发出的聊天时，只允许查询。不能让它跟着会话切换或删除一起走。
        query = turns.is_query(text)
        # 页面操作不作为用户发言，包括排在当前回复之后的查询。
        echo = not turns.page_query(text) and not text.startswith(("新建对话", "新建会话", "切换对话", "切换会话"))
        if self.lines and not query:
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
        if echo:
            self.panel.add_bubble(text, mine=True)
        self.dispatch(text)
        return True

    def accept(self, text):
        """按回车或点发送。每条先显示，空输入框再按一次立即交给聊天线程。"""
        if not self.online_label or self.panel.entry.preedit:
            return False
        if (self.current and turns.is_local(self.current) and not turns.is_query(self.current)
                and turns.control(self.current) != "resume"):
            return False  # 切换会话、二次确认和退出期间，保留输入框中的草稿。
        text = text.strip()
        if not text:
            self.flush()
            return False
        action = turns.control(text)
        if action in ("pause", "drop"):
            cancelled_batch = bool(self.lines)
            self.wait.stop()
            self.due = False
            self.held = action == "pause"
            if self.held:
                self.expiry.start(300_000)
            if not self.held:
                self.lines.clear()
                self.paused_input = ""
            if self.current:
                if self.held and not self.delivered and not turns.is_local(self.current):
                    self.paused_input = self.current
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
            if self.lines:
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

        if self.paused_input:
            self.lines.insert(0, self.paused_input)
            self.paused_input = ""
        if self.playing:
            decision = turns.playback(text, self.playing.energy, self.playing.importance)
            if decision == "pause":
                self.interrupt("drop")
            elif decision == "finish":
                self.panel.finish_reply()
            else:
                self.panel.reply_timer.start(1300)
        elif (self.current and not self.delivered and not turns.is_local(self.current) and not self.override
              and not self.lines and turns.corrects(text)):
            # 在第一句显示前更正，合并原问题和更正。已经送达的句子不能撤回。
            self.lines.insert(0, self.current)
            self.interrupt("drop")

        self.panel.add_bubble(text, mine=True)
        self.lines.append(text)
        self.held = self.due = False
        self.draft_changed()
        return True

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
