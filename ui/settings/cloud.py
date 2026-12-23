"""优云智算 API。验证只在后台查询，保存必须由仍在本页的用户触发。"""
from threading import Event, Thread

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

from services import cloud_cover, compshare


class ConnectionTest(QObject):
    finished = Signal(object, object, str)

    def run(self, ticket, keys):
        try:
            items = cloud_cover.check_api(keys, ticket)
        except InterruptedError:
            return
        except (cloud_cover.Problem, compshare.ConnectionCheckError) as exc:
            self.finished.emit(ticket, None, str(exc))
        except Exception:
            self.finished.emit(ticket, None, "连接检查未完成，请稍后重试。")
        else:
            self.finished.emit(ticket, items, "")


def _label(text, kind="note"):
    label = QLabel(text)
    label.setObjectName(kind)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    return label


def _keys_field(name, placeholder):
    field = QLineEdit()
    field.setAccessibleName(name)
    field.setPlaceholderText(placeholder)
    field.setEchoMode(QLineEdit.Password)
    field.setInputMethodHints(Qt.ImhHiddenText | Qt.ImhSensitiveData | Qt.ImhNoPredictiveText)
    return field


def _cards(items):
    return "、".join(f"RTX {card}" for card in sorted(items))


class CloudPage(QWidget):
    can_save = Signal(bool)
    save_requested = Signal()

    def __init__(self, pet):
        super().__init__()
        self.pet = pet
        self.ticket = self.verified = None
        self.checker = ConnectionTest()
        self.checker.finished.connect(self._finished, Qt.QueuedConnection)
        self.saving = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(9)
        header = QHBoxLayout()
        title = _label("优云智算", "value")
        title.setStyleSheet("font-size:17px; font-weight:600;")
        header.addWidget(title)
        header.addStretch()
        self.badge = _label("")
        self.badge.setStyleSheet("background:#eaf2ff; color:#285fb4; padding:4px 10px; border-radius:9px;")
        header.addWidget(self.badge)
        layout.addLayout(header)
        self.bound = _label("")
        layout.addWidget(self.bound)
        try:
            self.stored = compshare.configured()
            self.badge.setText("已存密钥" if self.stored else "未配置")
        except compshare.ConnectionCheckError:
            self.stored = False
            self.badge.setText("无法读取凭据")
        try:
            items = cloud_cover.bindings()
            self.bound.setText("本机已登记  " + _cards(items) if items else
                               "尚未绑定专用实例，保存密钥后仍需绑定才能翻唱。")
        except (OSError, cloud_cover.Problem):
            self.bound.setText("专用实例配置异常，请检查本机绑定文件。")
        layout.addSpacing(4)
        row = QHBoxLayout()
        row.addWidget(_label("AccessKey ID", "field"))
        row.addStretch()
        link = QLabel('<a style="color:#2766cb;text-decoration:none" '
                      'href="https://console.compshare.cn/uaccount/api_manage">获取密钥 ↗</a>')
        link.setOpenExternalLinks(True)
        link.setToolTip("在浏览器中打开优云智算的 API 密钥管理页")
        row.addWidget(link)
        layout.addLayout(row)
        self.identity = _keys_field("AccessKey ID", "更换时填写新的 ID" if self.stored else "输入 AccessKey ID")
        layout.addWidget(self.identity)
        layout.addWidget(_label("AccessKey Secret", "field"))
        self.secret = _keys_field("AccessKey Secret", "输入配套的 Secret")
        layout.addWidget(self.secret)
        layout.addWidget(_label("密钥仅存于 Windows 凭据管理器。验证只查询可用区和已登记的实例，不开机。实际云端翻唱按量计费。"))
        layout.addSpacing(3)
        testrow = QHBoxLayout()
        testrow.setSpacing(12)
        self.test = QPushButton("测试连接")
        self.test.setCursor(Qt.PointingHandCursor)
        self.test.setAutoDefault(False)
        self.test.clicked.connect(self._test)
        testrow.addWidget(self.test)
        self.result = _label("")
        self.result.setMinimumHeight(64)
        testrow.addWidget(self.result, 1)
        layout.addLayout(testrow)
        for field in (self.identity, self.secret):
            field.textChanged.connect(self._edited)
        self._edited()

    def _message(self, text, color="#50668a"):
        self.result.setStyleSheet(f"color:{color}; font-size:13px;")
        self.result.setText(text)

    def _controls(self):
        idle = self.ticket is None
        for field in (self.identity, self.secret):
            field.setEnabled(idle)
        both = bool(self.identity.text().strip() and self.secret.text().strip())
        blank = not self.identity.text().strip() and not self.secret.text().strip()
        self.test.setEnabled(idle and (both or (blank and self.stored)))
        self.can_save.emit(idle and both)

    def _edited(self):
        if self.ticket is not None:
            self.ticket.set()
            self.ticket = None
        self.verified = None
        if self.stored and not self.identity.text().strip() and not self.secret.text().strip():
            self._message("两栏留空，直接测试已保存的密钥。")
        else:
            self._message("填好两项即可验证。测试不会替换密钥。")
        self._controls()

    def _busy(self):
        dialog = getattr(self.pet, "cover_dialog", None)
        return dialog is not None and dialog.cloud_job is not None

    @Slot()
    def _test(self):
        self._start(False)

    def _start(self, saving):
        if self.ticket is not None or not self.isVisible():
            return
        try:
            keys = None
            if saving or self.identity.text().strip() or self.secret.text().strip():
                keys = compshare.check_keys(self.identity.text(), self.secret.text())
            self.ticket = Event()
            self.verified = None
            self.saving = saving
            self._controls()
            self._message("正在核对 API 和专用实例…")
            Thread(target=self.checker.run, args=(self.ticket, keys), daemon=True,
                   name="DoroCloudCheck").start()
        except compshare.ConnectionCheckError as exc:
            self._message(str(exc), "#aa4038")
        except RuntimeError:
            self.ticket = None
            self._controls()
            self._message("暂时无法开始验证，请稍后重试。", "#aa4038")

    @Slot(object, object, str)
    def _finished(self, ticket, items, error):
        if ticket is not self.ticket or not self.isVisible():
            return
        self.ticket = None
        if not error and self.identity.text().strip():
            self.verified = items
        self._controls()
        if error:
            self._message(error, "#aa4038")
            return
        detail = "已核对 " + _cards(items) + "。" if items else "尚未绑定专用实例。"
        self._message("连接成功，" + detail + ("新密钥尚未保存。" if self.verified is not None else ""), "#087765")
        if self.saving:
            self.save_requested.emit()

    def save(self):
        if self.ticket is not None or not self.isVisible():
            return False
        if self._busy():
            self._message("云端任务还没结束，请等确认关机后再更换。", "#aa4038")
            return False
        if self.verified is None:
            self._start(True)
            return False
        try:
            keys = compshare.check_keys(self.identity.text(), self.secret.text())
            cloud_cover.save_api(keys, self.verified)
        except (cloud_cover.Problem, compshare.ConnectionCheckError) as exc:
            self.verified = None
            self._controls()
            self._message(str(exc), "#aa4038")
            return False
        except OSError:
            self._message("无法保存，请检查云端任务目录和 Windows 凭据管理器。", "#aa4038")
            return False
        self.cancel()
        return True

    def cancel(self):
        if self.ticket is not None:
            self.ticket.set()
            self.ticket = None
        self.verified = None
        self.identity.setText("")
        self.secret.setText("")
