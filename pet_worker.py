"""一个桌宠对应一个聊天循环。用队列收输入，用 Qt 信号把输出交回界面线程。"""
from queue import Queue
from threading import Event, Thread

from PySide6.QtCore import QObject, Signal


class ChatWorker(QObject):
    ready = Signal(str, bool)  # 开场提示、是否已配置 API
    answered = Signal(str)
    confirm = Signal(str)
    stopped = Signal(str)

    def __init__(self):
        super().__init__()
        self.inbox = Queue()
        self.closing = Event()
        self.lines = []
        self.thread = None
        self.started = False
        self.connected = False
        self.last = ""

    def start(self):
        self.thread = Thread(target=self.run, daemon=True, name="xiyue-chat")
        self.thread.start()

    def stop(self):
        self.closing.set()
        self.inbox.put(None)
        if self.thread:
            self.thread.join(timeout=1)

    def take_output(self):
        text = "\n".join(self.lines).strip()
        self.lines.clear()
        return text.removeprefix("汐月：").lstrip()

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

    def run(self):
        from interaction import channel
        channel.write = self.lines.append
        channel.read = self.read
        stop_updates = None
        client = None
        problem = ""
        try:
            import main
            client = main.create_client()
            self.connected = client is not None
            stop_updates = main.start_auto_update()
            main.chat(client, show_help=False)
            if self.last != "再见":
                problem = self.take_output()
        except Exception as error:
            # 异常详情可能包含请求内容或账号信息。
            problem = f"聊天暂时中断（{type(error).__name__}），请退出汐月后重新打开。"
        finally:
            if stop_updates is not None:
                stop_updates.set()
            if client is not None:
                client.close()
            if not self.closing.is_set():
                self.stopped.emit(problem)
