"""桌宠聊天和各个查看页共用的小控件。"""
from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QIcon, QPainter, QPixmap, QTextOption
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QFrame, QPushButton, QScrollArea, QTextEdit, QWidget


SHAPES = {
    "list": '<path d="M4 6h.1M4 12h.1M4 18h.1M9 6h11M9 12h11M9 18h11"/>',
    "back": '<path d="M15 5 8 12l7 7"/>',
    "more": '<path d="M5 12h.2 M12 12h.2 M19 12h.2" stroke-width="3.5"/>',
    "close": '<path d="M6 6l12 12M6 18L18 6"/>',
    "send": '<path d="M21 3 14 21l-3-8-8-3zM11 13 21 3"/>',
    "history": '<path d="M3 11v-6m0 6h6M3 11a9 9 0 1 1 2 7M12 7v5l4 2"/>',
    "memory": '<path d="M12 5Q2 -2 2 10 Q2 14 12 21 Q22 14 22 10 Q22 -2 12 5z"/>',
    "stats": '<path d="M4 20V11M12 20V4M20 20V8"/>',
}


def icon(name, color="#48658e"):
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
           f'fill="none" stroke="{color}" stroke-width="1.9" stroke-linecap="round" '
           f'stroke-linejoin="round">{SHAPES[name]}</svg>')
    pix = QPixmap(64, 64)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    QSvgRenderer(svg.encode()).render(painter)
    painter.end()
    return QIcon(pix)


def button(name, tip, color="#47658d"):
    item = QPushButton()
    item.setIcon(icon(name, color))
    item.setIconSize(QSize(18, 18))
    item.setFixedSize(32, 32)
    item.setCursor(Qt.PointingHandCursor)
    item.setToolTip(tip)
    item.setAccessibleName(tip)
    item.setStyleSheet("QPushButton {background:transparent; border:0; border-radius:16px;}"
                       "QPushButton:hover {background:#eff7ff;}")
    return item


class Bubble(QTextEdit):
    """只显示纯文本，允许选中复制。长消息跟随外层聊天区滚动。"""
    def __init__(self, text, mine, limit):
        super().__init__()
        self.setReadOnly(True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        bg, fg = ("#3474ea", "#ffffff") if mine else ("#ffffff", "#243958")
        self.setStyleSheet(f"QTextEdit {{background:{bg}; color:{fg}; border-radius:14px; "
                           "font-size:14px; padding:9px 13px;}}")
        self.document().setDocumentMargin(0)
        self.setPlainText(text)
        self.ensurePolished()
        doc = self.document()
        doc.setTextWidth(limit - 28)
        width = min(limit, max(50, int(doc.idealWidth()) + 29))
        self.setFixedWidth(width)
        doc.setTextWidth(width - 27)
        self.setFixedHeight(int(doc.size().height()) + 21)

    def wheelEvent(self, event):
        event.ignore()


def message_scroll():
    scroll = QScrollArea()
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.setStyleSheet("""
        QScrollArea, QWidget#messages {background:transparent;}
        QScrollBar:vertical {background:transparent; width:5px;}
        QScrollBar::handle:vertical {background:#cadbf0; min-height:24px; border-radius:2px;}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {height:0px;}
        QScrollBar::add-page, QScrollBar::sub-page {background:transparent;}
    """)
    area = QWidget()
    area.setObjectName("messages")
    scroll.setWidget(area)
    return scroll
