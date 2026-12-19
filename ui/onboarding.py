"""初次见面和设置里的模型连接。用户确认之前不发聊天请求。"""
from threading import Thread

from PySide6.QtCore import QObject, QPoint, Qt, Signal, Slot
from PySide6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QVBoxLayout)

from character.identity import NAME
from services import credentials, onboarding
from ui.chat_widgets import button
from ui.settings import require_idle

HELLO = f"你好呀，{NAME}！"

STYLE = """
QFrame#sheet {background:qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 #ddecff,
    stop:0.46 #eff6ff,stop:1 #f7faff); border:2px solid white; border-radius:23px;}
QLabel {background:transparent; color:#23436e; font-size:14px;}
QLabel#name {font-size:18px; font-weight:600; color:#193967;}
QLabel#step {font-size:12px; color:#47719e;}
QLabel#message {background:white; border-radius:15px; padding:13px 14px; font-size:15px;}
QLabel#caption {font-weight:600; color:#193967;}
QLabel#note {font-size:13px; color:#496481;}
QLabel#error {font-size:13px; color:#a33d39;}
QFrame#input {background:white; border:1px solid #bcd6fa; border-radius:13px;}
QLineEdit {background:transparent; color:#173763; border:none; font-size:14px;
    selection-background-color:#3474ea; padding:4px;}
QPushButton {border:0; border-radius:15px; padding:0 14px; min-height:39px;
    color:#305a97; background:#e4efff; font-size:14px;}
QPushButton:hover {background:#d7e7ff;}
QPushButton:focus {border:1px solid #3474ea;}
QPushButton#go {background:#306fe5; color:white; font-weight:600;}
QPushButton#go:hover {background:#235dd0;}
QPushButton#go:disabled {background:#9bb6e2;}
"""


class KeyCheck(QObject):
    """工作线程只查询账户，保存和切换连接都留给仍打开的窗口。"""
    finished = Signal(str)

    def run(self, key):
        try:
            message = credentials.validate_key(key)
        except Exception:
            message = credentials.UNAVAILABLE
        self.finished.emit(message)


def label(text, kind):
    item = QLabel(text)
    item.setWordWrap(True)
    item.setTextFormat(Qt.PlainText)
    item.setObjectName(kind)
    return item


class IntroDialog(QDialog):
    def __init__(self, pet, step, *, settings=None):
        parent = settings if settings is not None else pet
        super().__init__(parent, Qt.Dialog | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.pet = pet
        self.root = pet.settings.parent
        self.project = self.root.parent
        self.first_run = settings is None
        self.send_hello = False
        self.check = None
        self.pending_key = ""
        self.setWindowTitle(f"{NAME} · 初次见面" if self.first_run else f"{NAME} · 模型连接")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet(STYLE)
        self.setFixedWidth(min(372, pet.screen().availableGeometry().width()))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        sheet = QFrame(objectName="sheet")
        layout.addWidget(sheet)
        body = QVBoxLayout(sheet)
        body.setContentsMargins(21, 17, 21, 21)
        body.setSpacing(13)

        header = QHBoxLayout()
        face = QLabel()
        face.setPixmap(pet.panel.face.pixmap())
        header.addWidget(face)
        titles = QVBoxLayout()
        titles.setSpacing(1)
        titles.addWidget(label(NAME, "name"))
        self.subtitle = label("", "step")
        titles.addWidget(self.subtitle)
        header.addLayout(titles, 1)
        close = button("close", "收起引导" if self.first_run else "取消")
        close.clicked.connect(self.reject)
        header.addWidget(close)
        body.addLayout(header)
        self.message = label("", "message")
        body.addWidget(self.message)
        form = QVBoxLayout()
        form.setSpacing(7)
        line = QHBoxLayout()
        self.caption = label("", "caption")
        line.addWidget(self.caption, 1)
        self.help = QLabel('<a style="color:#2162bc;text-decoration:none" '
                           'href="https://platform.deepseek.com/api_keys">获取密钥 ↗</a>')
        self.help.setOpenExternalLinks(True)
        self.help.setToolTip("在浏览器中打开 DeepSeek 开放平台")
        line.addWidget(self.help)
        form.addLayout(line)
        field = QFrame(objectName="input")
        field.setFixedHeight(44)
        strip = QHBoxLayout(field)
        strip.setContentsMargins(8, 3, 6, 3)
        self.entry = QLineEdit()
        self.entry.setClearButtonEnabled(True)
        self.caption.setBuddy(self.entry)
        strip.addWidget(self.entry)
        self.eye = button("view", "按住查看刚输入的密钥")
        self.eye.pressed.connect(lambda: self.entry.setEchoMode(QLineEdit.Normal))
        self.eye.released.connect(lambda: self.entry.setEchoMode(QLineEdit.Password))
        strip.addWidget(self.eye)
        form.addWidget(field)
        body.addLayout(form)
        self.note = label("", "note")
        body.addWidget(self.note)
        self.error = label("", "error")
        self.error.hide()
        body.addWidget(self.error)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.skip = QPushButton()
        self.go = QPushButton(objectName="go")
        row.addWidget(self.skip)
        row.addWidget(self.go, 1)
        body.addLayout(row)
        for item in self.findChildren(QPushButton):
            item.setCursor(Qt.PointingHandCursor)
            item.setAutoDefault(False)
        self.skip.clicked.connect(self.skip_step)
        self.go.clicked.connect(self.proceed)
        self.entry.returnPressed.connect(self.proceed)
        self.set_step(step)

    def set_step(self, step):
        self.step = step
        self.entry.clear()
        self.error.hide()
        welcome = step == "welcome"
        self.help.setVisible(not welcome)
        self.eye.setVisible(not welcome)
        self.entry.setEchoMode(QLineEdit.Normal if welcome else QLineEdit.Password)
        self.entry.setInputMethodHints(Qt.ImhNone if welcome else Qt.ImhHiddenText | Qt.ImhSensitiveData)
        if welcome:
            self.subtitle.setText("初次见面   ·   1 / 2")
            self.message.setText(f"你好呀，我叫 {NAME}！\n以后就住在你的桌面上啦～\n我该怎么称呼你呢？")
            self.caption.setText("你的昵称")
            self.entry.setPlaceholderText("想让我怎么叫你？")
            self.note.setText("昵称最多 24 个字，会存入本地长期记忆。\n之后可以在设置中修改或删除。")
            self.skip.setText("先跳过")
            self.go.setText("下一步")
        else:
            self.subtitle.setText("开启聊天   ·   2 / 2" if self.first_run else "模型连接")
            self.message.setText("想和我聊聊天吗？\n连上 DeepSeek，我们就能说上话啦～"
                                 if self.first_run else "在这里连接 DeepSeek 或更换密钥。\n验证时只查询账户状态。")
            self.caption.setText("DeepSeek API Key")
            try:
                saved = bool(credentials.read_key(self.project))
            except (ValueError, OSError):
                saved = False
            self.entry.setPlaceholderText("已保存密钥，留空沿用" if saved else "在这里粘贴密钥")
            location = "由 Windows 加密保存在本机" if credentials.WINDOWS else "以明文保存在本机 .env"
            action = f"连接成功后会发送「{HELLO}」" if self.first_run else "保存后立即生效，不发送测试消息。"
            self.note.setText(f"{action}\n密钥{location}。\n聊天内容和相关记忆会发送给 DeepSeek。\n聊天和后台思考都可能产生费用。")
            self.skip.setText("暂时跳过" if self.first_run else "取消")
            self.go.setText("连接并打招呼" if self.first_run else "验证并保存")
        self.entry.setAccessibleName(self.caption.text())
        self.entry.setFocus()
        self.reposition()

    def reposition(self):
        self.layout().activate()
        self.adjustSize()
        area = self.pet.screen().availableGeometry()
        if self.first_run:
            pet = self.pet.frameGeometry()
            x = pet.left() - self.width() - 6
            if x < area.left():
                x = pet.right() + 6
            y = pet.bottom() - self.height()
        else:
            corner = self.parentWidget().frameGeometry().center() - self.rect().center()
            x, y = corner.x(), corner.y()
        self.move(QPoint(max(area.left(), min(x, area.right() - self.width() + 1)),
                         max(area.top(), min(y, area.bottom() - self.height() + 1))))

    def showEvent(self, event):
        super().showEvent(event)
        self.reposition()
        self.entry.setFocus()

    def problem(self, message):
        self.error.setText(message)
        self.error.show()
        self.entry.setFocus()
        self.reposition()

    def choose_name(self, nickname):
        try:
            onboarding.choose_name(self.root, nickname)
        except (ValueError, OSError) as error:
            self.problem(str(error))
            return
        self.set_step("connect")

    def skip_step(self):
        if not self.first_run:
            self.reject()
        elif self.step == "welcome":
            self.choose_name("")
        else:
            try:
                onboarding.complete(self.root, skip_connection=True)
            except OSError:
                self.problem("进度暂时保存不了，请检查数据目录后再试。")
                return
            self.accept()

    def set_busy(self, busy):
        self.entry.setEnabled(not busy)
        self.eye.setEnabled(not busy)
        self.go.setEnabled(not busy)
        self.go.setText("正在验证…" if busy else ("连接并打招呼" if self.first_run else "验证并保存"))

    @Slot()
    def proceed(self):
        if self.check is not None or not self.isVisible():
            return
        if self.step == "welcome":
            self.choose_name(self.entry.text())
            return
        if not self.first_run:
            try:
                require_idle(self.pet)
            except ValueError as error:
                self.problem(str(error))
                return
        try:
            key = self.entry.text().strip() or credentials.read_key(self.project)
        except (ValueError, OSError):
            self.problem("无法读取本机密钥，请检查 .env 文件。")
            return
        if not key:
            self.problem("请粘贴 API Key，或点击「获取密钥」前往 DeepSeek。")
            return
        self.error.hide()
        self.set_busy(True)
        self.pending_key = key
        self.check = KeyCheck()
        self.check.finished.connect(self.checked, Qt.QueuedConnection)
        Thread(target=self.check.run, args=(key,), daemon=True, name="doro-key-check").start()

    @Slot(str)
    def checked(self, problem):
        # 关闭、跳过、重新打开后，过期的验证结果不得保存密钥或发送消息。
        if self.check is None or self.sender() is not self.check or not self.isVisible():
            return
        key, self.pending_key = self.pending_key, ""
        self.check = None
        self.set_busy(False)
        if problem:
            self.problem(problem)
            return
        if not self.first_run:
            try:
                require_idle(self.pet)
            except ValueError as error:
                self.problem(str(error))
                return
        try:
            credentials.save_key(self.project, key)
        except (ValueError, OSError):
            self.problem("密钥未保存。请检查 .env 的格式、写入权限和本机账户。")
            return
        try:
            onboarding.complete(self.root)
        except OSError:
            self.problem("密钥已保存，进度写入失败。请检查数据目录后重试。")
            return
        self.send_hello = self.first_run
        self.accept()

    def done(self, result):
        self.check = None
        self.pending_key = ""
        self.entry.clear()
        self.error.hide()
        if self.step == "connect":
            self.entry.setEchoMode(QLineEdit.Password)
            self.set_busy(False)
        super().done(result)
