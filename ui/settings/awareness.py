"""桌面感知的开关、只读概览和定时器。原始窗口信息不会进入界面、聊天或日志。"""
import time

from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import (QApplication, QCheckBox, QFrame, QLabel, QListWidget,
                               QVBoxLayout, QWidget)

from core.availability import Availability, POLL_SECONDS
from core.turns import confirmed_text, is_local
from services import awareness, config, diagnostics, foreground, storage
from time_system.network_clock import beijing_now
from ui.settings import require_idle


class DesktopAwareness(QObject):
    def __init__(self, pet, enabled):
        super().__init__(pet)
        self.pet = pet
        self.root = pet.settings.parent
        self.activity = Availability()
        self.timer = QTimer(self)
        self.timer.setInterval(POLL_SECONDS * 1000)
        self.timer.timeout.connect(self.poll)
        self.enabled = enabled
        self.pet.worker.contact = not enabled
        if enabled:
            self.timer.start()

    def configure(self, enabled):
        self.pet.worker.cancel_greeting()
        self.timer.stop()
        self.enabled = False
        self.pet.worker.contact = False
        self.activity.reset()
        try:
            awareness.configure(self.root, enabled)
        except (OSError, ValueError, RecursionError) as error:
            diagnostics.record("awareness", error)
            raise ValueError("本次运行已停止感知。请检查设置和感知文件，确认更改已保存后再重启。") from error
        self.enabled = enabled
        self.pet.worker.contact = not enabled
        if enabled:
            self.timer.start()

    def tell(self, message):
        if not is_local(message):
            self.activity.tell(confirmed_text(message), time.monotonic())
            self.pet.worker.busy_until = self.activity.until if self.activity.override == "忙碌" else 0

    def poll(self):
        if not self.enabled or not self.pet.isVisible() or QApplication.activeModalWidget():
            return
        if not awareness.available(self.root):
            self.activity.reset()
            self.pet.worker.contact = False
            return
        tick = time.monotonic()
        signal = self.activity.feed(foreground.sample(), tick)
        self.pet.worker.contact = self.activity.status(tick)[0] == "休息"
        if signal:
            awareness.observe(self.root, *signal, beijing_now())

    def can_contact(self):
        # 请求前和送达前各核对一次，避免刚进入全屏或刚回到工作就被打扰。
        if not self.enabled:
            return self.activity.override != "忙碌" or time.monotonic() >= self.activity.until
        self.poll()
        return self.activity.status(time.monotonic())[0] == "休息"


class AwarenessPage(QWidget):
    def __init__(self, pet):
        super().__init__()
        self.pet = pet
        self.control = pet.awareness
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.switch = QCheckBox("允许 Doro 在本机判断我是否方便聊天")
        self.switch.setStyleSheet("""
            QCheckBox {font-size:15px; font-weight:600; padding:3px 0; spacing:10px;}
            QCheckBox::indicator {width:16px; height:16px; border:2px solid #829bc3;
                                  border-radius:5px; background:white;}
            QCheckBox::indicator:checked {border-color:#2766db; background:#e3efff;
                                         image:url(:/qt-project.org/styles/commonstyle/images/standardbutton-apply-16.png);}
            QCheckBox::indicator:hover {border-color:#296be5;}
        """)
        self.path = self.control.root / storage.AWARENESS
        self.switch.setChecked(self.control.enabled)
        layout.addWidget(self.switch)

        def note(text, style="note"):
            label = QLabel(text)
            label.setWordWrap(True)
            label.setObjectName(style)
            layout.addWidget(label)
            return label

        note("约每 15 秒查看前台应用、已知应用的窗口标题、全屏状态和空闲时长。"
             "你在忙、离开或情况不明确时，Doro 会先安静陪你。")
        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet("background:#e4ecfa;")
        layout.addWidget(line)
        note("哪些内容会留下？", "section").setStyleSheet("font-weight:600")
        note("只在本机按天统计活动主题，结合开启后的聊天区分临时需要和兴趣。"
             "不截屏，不读取按键内容，不保存或上传窗口标题。")
        self.summary = note("", "report")
        self.summary.setStyleSheet("QLabel#report {color:#204b8d; background:#eef5ff; padding:12px;}")
        self.list = QListWidget()
        self.list.setAccessibleName("可能的兴趣、习惯和临时需要")
        self.list.setFixedHeight(116)
        layout.addWidget(self.list)
        note("主动聊天需单独开启。关闭感知并保存后，会清除本模块的统计。")
        self.switch.toggled.connect(self.refresh)
        self.refresh()
        layout.addStretch()

    def refresh(self):
        self.list.clear()
        self.list.hide()
        active = self.control.enabled
        if not self.switch.isChecked():
            if active:
                self.summary.setText("保存后停止感知并清除统计。")
            elif self.path.exists():
                self.summary.setText("已暂停。仍有本地统计，可点保存确认清除。")
            else:
                self.summary.setText("当前已关闭，没有读取前台窗口。")
        elif not active:
            self.summary.setText("保存后生效。仅在桌宠可见且自动记忆开启时判断。")
        elif not awareness.available(self.control.root):
            self.summary.setText("感知已暂停。请检查自动记忆模式和本地记录。")
        else:
            state, why = self.control.activity.status(time.monotonic())
            self.summary.setText(f"最近判断　{state}  ·  {why}")
            estimates = awareness.report(self.control.root, beijing_now())
            for name, item in estimates.items():
                status = item["status"]
                if status in ("不再提起", "尚不确定"):
                    continue
                label = {"喜欢": "你说过喜欢", "暂时需要": "可能是任务",
                         "习惯": "经常接触", "不感兴趣": "你说过没兴趣"}.get(status, status)
                self.list.addItem(f"{name}　·　{label}")
            if not self.list.count():
                self.list.addItem("线索还不够，先不猜你的喜好。")
            self.list.show()
        if self.isVisible() and hasattr(self.window(), "resize_page"):
            self.window().resize_page()

    def cancel(self):
        pass  # 仅在点保存后切换。

    def save(self):
        enabled = self.switch.isChecked()
        saved = config.load_config(self.control.root)["awareness"]["enabled"]
        if enabled == self.control.enabled == saved and (enabled or not self.path.exists()):
            return True
        if enabled:
            if self.path.exists():
                raise ValueError("有未清除的感知记录。请取消勾选，保存并确认清空后再开启。")
            require_idle(self.pet)
        elif not self.pet.panel.confirm_delete(
                "关闭桌面感知并清空它的活动统计？聊天、长期记忆和 Doro 自己的兴趣都会保留。",
                parent=self.window()):
            return False
        self.control.configure(enabled)
        return True
