"""聊天中的一条点歌消息。准备、播放和重听共用同一个控件。"""
from PySide6.QtCore import Qt, QRectF, QPointF, QTimer
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from character.identity import NAME
from ui.chat_widgets import icon


def _record():
    disc = QPixmap(96, 96)
    disc.fill(Qt.transparent)
    painter = QPainter(disc)
    painter.setRenderHint(QPainter.Antialiasing)
    gradient = QLinearGradient(14, 6, 78, 94)
    gradient.setColorAt(0, QColor("#82dafa"))
    gradient.setColorAt(.52, QColor("#6387f5"))
    gradient.setColorAt(1, QColor("#9581ed"))
    painter.setBrush(gradient)
    painter.setPen(Qt.NoPen)
    painter.drawEllipse(1, 1, 94, 94)
    painter.setBrush(Qt.NoBrush)
    painter.setPen(QPen(QColor(255, 255, 255, 90), 1.5))
    for inset in (8, 14):
        painter.drawEllipse(inset, inset, 96 - inset * 2, 96 - inset * 2)
    painter.drawPixmap(26, 26, icon("music", "#ffffff").pixmap(44, 44))
    painter.end()
    disc.setDevicePixelRatio(2)
    return disc


class _SongAction(QPushButton):
    """选歌时是普通按钮，唱好后整条语音都能按，键盘和鼠标共用 clicked。"""
    # 装饰声纹。只有扬声器随播放状态变化，不用额外读取或解码录音。
    _BARS = (5, 8, 12, 7, 15, 10, 6, 8, 5, 4, 9, 14, 18, 11, 6, 13, 8, 4,
             7, 10, 6, 4, 8, 15, 10, 6, 12, 9, 5, 7, 4, 6, 4)

    def __init__(self):
        super().__init__()
        self.voice = False
        self.clock = ""
        self.caption = ""
        self.unavailable = ""
        self.phase = 0
        self.pulse = QTimer(self, interval=290)
        self.pulse.timeout.connect(self._advance)

    def _advance(self):
        self.phase = (self.phase + 1) % 3
        self.update()

    def sync(self):
        self.phase = 0
        if self.voice and self.isVisible() and self.text() == "暂停":
            self.pulse.start()
        else:
            self.pulse.stop()
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self.sync()

    def hideEvent(self, event):
        self.pulse.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        if not self.voice:
            return super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        playing = self.text() == "暂停"
        hover = self.underMouse() and self.isEnabled()
        accent = QColor("#2869db" if self.isEnabled() else "#758aa9")
        p.setBrush(QColor("#e6f0ff" if self.isDown() else "#f5faff" if hover else "#ffffff"))
        p.setPen(QPen(accent if self.hasFocus() else QColor("#c8dcff" if playing else "#dae8fc"), 1))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(.6, .6, -.6, -.6), 15, 15)
        font = self.font()
        font.setPixelSize(14)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QColor("#193967"))
        title = p.fontMetrics().elidedText(self.caption, Qt.ElideRight, 161)
        p.drawText(QRectF(14, 5, 162, 21), Qt.AlignVCenter | Qt.AlignLeft, title)
        font.setPixelSize(12)
        font.setBold(False)
        p.setFont(font)
        p.setPen(QColor("#547099"))
        right = Qt.AlignVCenter | Qt.AlignRight
        p.drawText(QRectF(177, 5, 45, 21), right, self.clock)
        if not self.isEnabled():
            p.drawText(QRectF(14, 28, 208, 22), Qt.AlignVCenter | Qt.AlignLeft, self.unavailable)
            p.end()
            return
        p.setPen(accent)
        p.drawText(QRectF(178, 28, 44, 22), right, self.text())
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(accent, 2.2, Qt.SolidLine, Qt.RoundCap))
        p.drawPoint(QPointF(15, 39))
        for i, radius in enumerate((4, 8, 12)):
            if not playing or i <= self.phase:
                p.drawArc(QRectF(15 - radius, 39 - radius, radius * 2, radius * 2), -44 * 16, 88 * 16)
        ink = QColor("#4886f4" if playing else "#91b8f4")
        p.setPen(QPen(ink, 2.5, Qt.SolidLine, Qt.RoundCap))
        for i, height in enumerate(self._BARS):
            x = 38 + i * 4.6
            p.drawLine(QPointF(x, 39 - height / 2), QPointF(x, 39 + height / 2))
        p.end()


class SongCard(QFrame):
    def __init__(self, title, scope):
        super().__init__()
        self.setObjectName("songCard")
        self.setFixedSize(270, 78)
        self.learning = False
        self.setStyleSheet("""
            QFrame#songCard {background:white; border:1px solid #dbe8ff; border-radius:16px;}
            QLabel {color:#254369; font-size:12px; background:transparent;}
            QLabel#trackTitle {font-size:15px; font-weight:600; color:#193967;}
            QLabel#trackStatus {color:#4e6c94;}
            QPushButton {color:white; background:#3474ea; font-size:12px; border:0; border-radius:15px;}
            QPushButton:hover {background:#205fd6;}
            QPushButton:focus {border:1px solid #123d96;}
            QPushButton:disabled {background:#edf4ff; color:#5474a0;}
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.summary = QWidget()
        row = QHBoxLayout(self.summary)
        layout.addWidget(self.summary)
        row.setContentsMargins(11, 8, 11, 8)
        row.setSpacing(10)
        artwork = QLabel()
        artwork.setPixmap(_record())
        row.addWidget(artwork)
        info = QVBoxLayout()
        info.setSpacing(1)
        info.setAlignment(Qt.AlignVCenter)
        self.title = QLabel()
        self.title.setObjectName("trackTitle")
        self.subtitle = QLabel()
        self.status = QLabel()
        self.status.setObjectName("trackStatus")
        for field in (self.title, self.subtitle, self.status):
            field.setTextFormat(Qt.PlainText)
            field.setMinimumWidth(0)
            info.addWidget(field)
        row.addLayout(info, 1)
        self.action = _SongAction()
        self.action.setFixedSize(52, 30)
        self.action.setCursor(Qt.PointingHandCursor)
        self.action.setFocusPolicy(Qt.TabFocus)
        row.addWidget(self.action)
        self.song = self.output = None
        self.recording = self.record_id = None
        self.describe(title, scope)
        self.state("准备中")

    def wait_for_search(self):
        """快速命中时不闪一下准备卡。慢查询仍能看到歌曲和等待状态。"""
        self.hide()
        QTimer.singleShot(650, self, self._show_waiting)

    def _show_waiting(self):
        if not self.learning and self.status.text() == "准备中":
            self.show()

    def voice(self, seconds=None):
        """沿用选歌时的对象和信号，保留选段说明供悬停与读屏使用。"""
        if not self.action.voice:
            self.summary.hide()
            self.summary.layout().removeWidget(self.action)
            self.layout().insertWidget(0, self.action)
            self.action.voice = True
            self.setStyleSheet("QFrame#songCard {background:transparent; border:none;}")
            self.setFixedSize(236, 58)
            self.action.setFixedSize(self.size())
        self.action.caption = self.name
        if seconds is not None:
            mins, secs = divmod(round(seconds), 60)
            self.action.clock = f"{mins}:{secs:02d}" if mins else f"{secs}″"
        self.action.setToolTip(f"《{self.name}》\n{self.detail}")
        self.action.setAccessibleDescription(f"{self.detail} {self.action.clock}")

    def describe(self, title, scope):
        self.name = " ".join(title.split())
        self.title.ensurePolished()
        self.title.setText(self.title.fontMetrics().elidedText(self.name, Qt.ElideRight, 124))
        self.set_subtitle(f"{NAME} · {scope}")
        self.title.setAccessibleName(self.name)

    def set_subtitle(self, text):
        self.detail = text
        self.subtitle.ensurePolished()
        self.subtitle.setText(self.subtitle.fontMetrics().elidedText(text, Qt.ElideRight, 124))
        self.subtitle.setAccessibleName(text)

    def state(self, status, action=""):
        self.status.setText(status)
        self.action.setText(action or "···")
        self.action.setEnabled(bool(action))
        self.action.setVisible(self.action.voice or bool(action) or status == "准备中")
        if self.action.voice:
            self.action.unavailable = status
            self.action.sync()
        if self.isHidden() and not self.learning and status != "准备中" and self.parentWidget():
            self.show()
        self.action.setAccessibleName((action or status) + f"《{self.name}》")
        self.setAccessibleName(self.toPlainText())

    def toPlainText(self):
        if self.status.text() == "准备中":
            return f"正在准备《{self.name}》"
        return f"《{self.name}》 {self.detail} · {self.status.text()}"
