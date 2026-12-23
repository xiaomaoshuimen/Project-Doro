"""一个桌宠对应一个聊天循环。用队列收输入，用 Qt 信号把输出交回界面线程。"""
from dataclasses import dataclass, field
from queue import Empty, Queue
from threading import Event, Thread
from time import monotonic

from character.identity import NAME
from services import diagnostics
from PySide6.QtCore import QObject, Signal


@dataclass(frozen=True)
class SongSave:
    anchor: tuple
    card: dict


@dataclass
class Delivery:
    """聊天线程等待界面确认实际展示的部分，主线程始终能接收新输入。"""
    parts: list
    energy: float
    importance: float
    shown: int = 0
    pause: bool = False
    done: Event = field(default_factory=Event)


class ChatWorker(QObject):
    ready = Signal(str, bool)  # 开场提示、是否已配置 API
    playing = Signal(object)
    answered = Signal(str)  # 本轮落盘后通知界面，附上本地提示
    confirm = Signal(str)
    stopped = Signal(str)
    greeting_ready = Signal(object)
    page_ready = Signal(str, object, str)
    operation_result = Signal(str)
    feedback_ready = Signal(object, str)
    connection_changed = Signal(bool, str)

    def __init__(self):
        super().__init__()
        self.inbox = Queue()
        self.song_anchor = None
        self.song_opinion = None
        self._book = None
        self._cleared = {}
        self._deferred_songs = []
        self.closing = Event()
        self.lines = []
        self.thread = None
        self.started = False
        self.connected = False
        self.last = ""
        self.client = None
        self.link = None
        self.greeting = None
        self.check_job = None
        self.feedback_thread = None
        self.feedback_cancel = Event()
        self.contact = False  # 界面只传是否方便聊天，不向后台传递窗口内容。
        self.busy_until = 0

    def start(self):
        self.thread = Thread(target=self.run, daemon=True, name="doro-chat")
        self.thread.start()

    def stop(self):
        self.closing.set()
        self.cancel_greeting()
        self.feedback_cancel.set()
        self.inbox.put(None)
        if self.thread:
            self.thread.join(timeout=1)
        if self.feedback_thread:
            self.feedback_thread.join(timeout=.3)

    def update_connection(self, link, notice):
        self.link = link
        self.connected = link.online
        self.client = link.client if self.connected else None
        if not self.connected:
            self.cancel_greeting()
        if self.started and not self.closing.is_set():
            self.connection_changed.emit(self.connected, notice)

    def request_greeting(self, root, *, thinking=False):
        # UI 线程只负责调度。网络判断期间仍能正常发消息。
        if (not thinking and self.client is None) or self.check_job or self.closing.is_set():
            return
        self.check_job = Event()
        Thread(target=self.check_greeting, args=(self.client, root, self.check_job, thinking),
               daemon=True, name="doro-thinking" if thinking else "doro-greeting").start()

    def cancel_greeting(self):
        if self.check_job:
            self.check_job.set()

    def request_feedback(self, root, plan, mood):
        """只有界面选中的操作才可能请求模型，聊天线程不必等它。"""
        if (not self.connected or self.client is None or self.closing.is_set()
                or self.check_job or (self.feedback_thread and self.feedback_thread.is_alive())):
            return False
        self.feedback_cancel = Event()
        self.feedback_thread = Thread(target=self._compose_feedback,
                                      args=(self.client, root, plan, mood, self.feedback_cancel),
                                      daemon=True, name="doro-feedback")
        self.feedback_thread.start()
        return True

    def _compose_feedback(self, client, root, plan, mood, cancel):
        from core import feedback
        from core.interaction import channel
        channel.write = lambda line: None

        def cancelled():
            return cancel.is_set() or self.closing.is_set() or self.client is not client

        text = ""
        try:
            if not cancelled():
                text = feedback.generate(client, root, plan.event, mood, plan.recent, cancelled=cancelled)
        except Exception as error:
            diagnostics.record("request", error)
        finally:
            if not self.closing.is_set():
                self.feedback_ready.emit(plan, "" if cancelled() else text)

    def check_greeting(self, client, root, job, thinking=False):
        from core import decisions, initiative, thinking as idle
        from time_system.network_clock import beijing_now
        from core.interaction import channel
        from openai import APIConnectionError, APIStatusError
        channel.write = lambda line: None
        draft = None
        action = "自主思考" if thinking else "主动交流"

        def cancelled():
            # 发出请求前和收到结果后都重新看意向，开始聊天或改变主意就丢弃旧任务。
            return job.is_set() or not decisions.permits(root, beijing_now(), action)

        try:
            if thinking:
                idle.check(client, root, cancelled)
            else:
                draft = initiative.check(client, root, cancelled)
        except Exception as error:
            diagnostics.record("thoughts" if thinking else "greeting", error)
            link = self.link
            if link and not job.is_set() and isinstance(error, (APIConnectionError, APIStatusError)):
                link.failed(error, client, silent=True)
        finally:
            if not self.closing.is_set():
                self.greeting_ready.emit(draft)

    def take_output(self):
        text = "\n".join(self.lines).strip()
        self.lines.clear()
        return text.removeprefix(f"{NAME}：").lstrip()

    def bind_history(self, root, book):
        from memory.conversations import display_records
        self._history_root, self._book = root, book
        self._anchor()
        records = display_records(book)
        if records:
            self.page_ready.emit("history_startup", records[-80:], "")

    def _anchor(self):
        if self._book is not None:
            session = self._book["active"]
            self.song_anchor = session, self._book["next_pos"], self._cleared.get(session, 0)

    def history_cleared(self, session):
        self._cleared[session] = self._cleared.get(session, 0) + 1

    def save_song(self, anchor, card):
        # 主线程只投递。和正常聊天共用同一个 book、同一条写入队列。
        if anchor is not None and not self.closing.is_set():
            self.inbox.put(SongSave(anchor, dict(card, pos=anchor[1])))

    def _save_song(self, job):
        from services import history_store
        session, _, generation = job.anchor
        if (self._book is None or generation != self._cleared.get(session, 0)
                or not any(s["id"] == session for s in self._book["sessions"])):
            return
        before = len(self.lines)
        try:
            saved = history_store.save_song(self._history_root, self._book, session, job.card)
        except (OSError, ValueError, RecursionError) as error:
            diagnostics.record("history_save", error)
            saved = False
        # commit 的提示属于这次后台操作，不能混入下一句聊天。
        del self.lines[before:]
        if not saved and not self.closing.is_set():
            self.page_ready.emit("song_save_error", None, "")

    def _flush_songs(self):
        for job in self._deferred_songs:
            self._save_song(job)
        self._deferred_songs.clear()

    def read(self, confirmation):
        if self.closing.is_set():
            raise EOFError
        if not confirmation:
            self._flush_songs()
            self._anchor()
        output = self.take_output()
        if confirmation:
            self.confirm.emit(output)
        elif not self.started:
            self.started = True
            self.ready.emit(output, self.connected)
        else:
            self.answered.emit(output)
        while isinstance(value := self.inbox.get(), SongSave):
            # 二次确认期间尚有未提交的删除预览，等操作完成再保存。
            if confirmation:
                self._deferred_songs.append(value)
            else:
                self._save_song(value)
        if value is None or self.closing.is_set():
            raise EOFError
        if not confirmation:
            self.last = value
            from core.interaction import channel
            opinion, self.song_opinion = self.song_opinion, None
            channel.song_opinion = None
            if (opinion and self.song_anchor and opinion[0] == self.song_anchor
                    and opinion[1] == value and monotonic() < opinion[3]):
                channel.song_opinion = (value, opinion[2])
        return value

    def deliver(self, parts, energy, importance):
        job = Delivery(parts, energy, importance)
        if not self.closing.is_set():
            self.playing.emit(job)
            while not job.done.wait(0.1):
                if self.closing.is_set():
                    break
        return job.shown, job.pause

    def take_greeting(self):
        notice, self.greeting = self.greeting, None
        return notice

    def run(self):
        from core.interaction import channel
        channel.write = self.lines.append
        channel.reply = self.deliver
        channel.page = self.page_ready.emit
        channel.read = self.read
        channel.history_cleared = self.history_cleared
        problem = ""
        try:
            from core.chat import chat, chat_client
            with chat_client() as client:
                self.client = client
                self.connected = client is not None
                try:
                    chat(client, show_help=False, online_time=True, greeting=self.take_greeting,
                         contact=lambda: self.contact and self.connected and monotonic() >= self.busy_until,
                         on_connection=self.update_connection, on_sync_result=self.operation_result.emit,
                         on_history=self.bind_history)
                finally:
                    self.cancel_greeting()
                    self.client = None
                    self.link = None
            if self.last != "再见":
                problem = self.take_output()
        except Exception as error:
            diagnostics.record("worker", error)
            problem = f"聊天暂时中断（{type(error).__name__}），请退出 {NAME} 后重新打开。"
        finally:
            # 正在收尾的回复和立即退出可能让聊天循环来不及再次读取队列。
            self._flush_songs()
            while True:
                try:
                    item = self.inbox.get_nowait()
                except Empty:
                    break
                if isinstance(item, SongSave):
                    self._save_song(item)
            if not self.closing.is_set():
                self.stopped.emit(problem)
