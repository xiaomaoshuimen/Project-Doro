"""一个桌宠对应一个聊天循环。用队列收输入，用 Qt 信号把输出交回界面线程。"""
from dataclasses import dataclass, field
from queue import Queue
from threading import Event, Thread

from character.identity import NAME
from services import diagnostics
from PySide6.QtCore import QObject, Signal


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
    connection_changed = Signal(bool, str)

    def __init__(self):
        super().__init__()
        self.inbox = Queue()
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

    def start(self):
        self.thread = Thread(target=self.run, daemon=True, name="doro-chat")
        self.thread.start()

    def stop(self):
        self.closing.set()
        self.cancel_greeting()
        self.inbox.put(None)
        if self.thread:
            self.thread.join(timeout=1)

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

    def check_greeting(self, client, root, job, thinking=False):
        from core import initiative, thinking as idle
        from core.interaction import channel
        from openai import APIConnectionError, APIStatusError
        channel.write = lambda line: None
        draft = None
        try:
            if thinking:
                idle.check(client, root, job.is_set)
            else:
                draft = initiative.check(client, root, job.is_set)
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

    def read(self, confirmation):
        if self.closing.is_set():
            raise EOFError
        output = self.take_output()
        if confirmation:
            self.confirm.emit(output)
        elif not self.started:
            self.started = True
            self.ready.emit(output, self.connected)
        else:
            self.answered.emit(output)
        value = self.inbox.get()
        if value is None or self.closing.is_set():
            raise EOFError
        if not confirmation:
            self.last = value
        return value

    def deliver(self, parts, energy, importance):
        job = Delivery(parts, energy, importance)
        if not self.closing.is_set():
            self.playing.emit(job)
            while not job.done.wait(0.1):
                if self.closing.is_set():
                    break
        return job.shown, job.pause

    def run(self):
        from core.interaction import channel
        channel.write = self.lines.append
        channel.reply = self.deliver
        channel.page = self.page_ready.emit
        channel.read = self.read
        problem = ""
        try:
            from core.chat import chat, chat_client
            with chat_client() as client:
                self.client = client
                self.connected = client is not None
                try:
                    chat(client, show_help=False, online_time=True, greeting=lambda: self.greeting,
                         on_connection=self.update_connection)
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
            if not self.closing.is_set():
                self.stopped.emit(problem)
