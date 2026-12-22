"""聊天中的一条点歌消息。准备、播放和重听共用同一个控件。"""
from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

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


class SongCard(QFrame):
    def __init__(self, title, scope):
        super().__init__()
        self.setObjectName("songCard")
        self.setFixedSize(270, 78)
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
        row = QHBoxLayout(self)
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
        self.action = QPushButton()
        self.action.setFixedSize(52, 30)
        self.action.setCursor(Qt.PointingHandCursor)
        self.action.setFocusPolicy(Qt.TabFocus)
        row.addWidget(self.action)
        self.song = self.output = None
        self.recording = self.record_id = None
        self.describe(title, scope)
        self.state("准备中")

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
        self.action.setVisible(bool(action) or status == "准备中")
        self.action.setAccessibleName((action or status) + f"《{self.name}》")
        self.setAccessibleName(self.toPlainText())

    def toPlainText(self):
        if self.status.text() == "准备中":
            return f"正在准备《{self.name}》"
        return f"《{self.name}》 {self.detail} · {self.status.text()}"
