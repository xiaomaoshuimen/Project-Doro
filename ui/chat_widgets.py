"""桌宠聊天和各个查看页共用的小控件。"""
from PySide6.QtCore import Qt, QSize, QEvent, Signal
from PySide6.QtGui import QIcon, QPainter, QPixmap, QTextOption
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QScrollArea, QTextEdit, QVBoxLayout, QWidget)


SHAPES = {
    "music": '<path d="M9 18V6l11-3v12M9 10l11-3"/><ellipse cx="6" cy="18" rx="3" ry="2.5"/>'
             '<ellipse cx="17" cy="15" rx="3" ry="2.5"/>',
    "list": '<path d="M4 6h.1M4 12h.1M4 18h.1M9 6h11M9 12h11M9 18h11"/>',
    "back": '<path d="M15 5 8 12l7 7"/>',
    "more": '<path d="M5 12h.2 M12 12h.2 M19 12h.2" stroke-width="3.5"/>',
    "close": '<path d="M6 6l12 12M6 18L18 6"/>',
    "send": '<path d="M21 3 14 21l-3-8-8-3zM11 13 21 3"/>',
    "history": '<path d="M3 11v-6m0 6h6M3 11a9 9 0 1 1 2 7M12 7v5l4 2"/>',
    "memory": '<path d="M12 5Q2 -2 2 10 Q2 14 12 21 Q22 14 22 10 Q22 -2 12 5z"/>',
    "stats": '<path d="M4 20V11M12 20V4M20 20V8"/>',
    "next": '<path d="M9 5l7 7-7 7"/>',
    "chat": '<path d="M21 11a9 8 0 0 1-12 7.5L4 21l1-5A9 8 0 1 1 21 11zM8 11h8"/>',
    "view": '<path d="M2 12Q12-3 22 12Q12 27 2 12z"/><circle cx="12" cy="12" r="3.4"/>',
    "sync": '<path d="M4 10a8 8 0 0 1 14-4l2 3m0-5v5h-5M20 14a8 8 0 0 1-14 4l-2-3m0 5v-5h5"/>',
    "settings": '<path d="M3 7h4m5 0h9M3 17h9m5 0h4"/><circle cx="9.5" cy="7" r="2.5"/><circle cx="14.5" cy="17" r="2.5"/>',
    "new": '<circle cx="12" cy="12" r="9"/><path d="M12 8v8m-4-4h8"/>',
    "help": '<circle cx="12" cy="12" r="9"/><path d="M9 9a3 3 0 1 1 4 3l-1 1v.5M12 17h.1"/>',
    "profile": '<circle cx="12" cy="7.5" r="4"/><path d="M4 21a8 6 0 0 1 16 0"/>',
    "mood": '<circle cx="12" cy="12" r="9"/><path d="M8 10h.2m7.6 0h.2M8 14q4 5 8 0"/>',
    "need": '<path d="M2 12h5l3-8 4 16 3-8h5"/>',
    "decision": '<path d="M12 21v-7l7-8m-5 0h5v5M12 14 5 6m5 0H5v5"/>',
    "wish": '<path d="M12 2l2.6 7L22 12l-7.4 3L12 22l-2.6-7L2 12l7.4-3z"/>',
    "interest": '<path d="M12 2l3 6.5 7 1-5 5 1.2 7L12 18l-6.2 3.5L7 14.5l-5-5 7-1z"/>',
    "topic": '<path d="M4 8h17M3 16h17M10 3 6 21m12-18-4 18"/>',
    "price": '<path d="M3 3h10l9 9-10 10-9-9z"/><circle cx="8.5" cy="8.5" r="1.4"/>',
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
        self.limit = limit
        self.menu_provider = None
        self.update_text(text)

    def update_text(self, text):
        self.setPlainText(text)
        self.ensurePolished()
        doc = self.document()
        doc.setTextWidth(self.limit - 28)
        width = min(self.limit, max(50, int(doc.idealWidth()) + 29))
        self.setFixedWidth(width)
        doc.setTextWidth(width - 27)
        self.setFixedHeight(int(doc.size().height()) + 21)
        self.updateGeometry()

    def contextMenuEvent(self, event):
        if self.menu_provider is not None:
            menu = self.menu_provider(self, event.globalPos())
            if menu is not None:
                menu.popup(event.globalPos())
                event.accept()
                return
        super().contextMenuEvent(event)

    def wheelEvent(self, event):
        event.ignore()


class MessageEditor(QFrame):
    """在原气泡位置修改一条尚未提交的消息。"""
    save_requested = Signal(str)
    cancel_requested = Signal()

    def __init__(self, text, limit):
        super().__init__()
        self.setObjectName("messageEditor")
        self.setStyleSheet("""
            QFrame#messageEditor {background:white; border:1px solid #8fb8ef; border-radius:14px;}
            QLineEdit {border:0; background:transparent; color:#193353; font-size:14px; padding:0px;}
            QPushButton#editorSave {background:#3474ea; color:white; border:0; border-radius:10px;
                                    padding:3px 12px; font-size:12px;}
            QPushButton#editorSave:hover {background:#205fd6;}
            QPushButton#editorCancel {background:#e4efff; color:#2664cb; border:0; border-radius:10px;
                                      padding:3px 12px; font-size:12px;}
            QPushButton#editorCancel:hover {background:#d4e5ff;}
            QLabel#editorError {color:#b62d47; font-size:11px;}
        """)
        self.setFixedWidth(min(limit, 300))
        outer = QVBoxLayout(self)
        outer.setContentsMargins(13, 8, 9, 8)
        outer.setSpacing(5)
        self.input = QLineEdit(text)
        self.input.setPlaceholderText("修改待发消息")
        self.input.setAccessibleName("修改待发消息")
        self.input.returnPressed.connect(self._save)
        self.input.installEventFilter(self)
        outer.addWidget(self.input)
        self.error = QLabel()
        self.error.setObjectName("editorError")
        self.error.hide()
        outer.addWidget(self.error)
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addStretch()
        self.cancel_button = QPushButton("取消")
        self.cancel_button.setObjectName("editorCancel")
        self.cancel_button.setCursor(Qt.PointingHandCursor)
        self.cancel_button.setAccessibleName("取消修改")
        self.cancel_button.clicked.connect(lambda checked=False: self.cancel_requested.emit())
        row.addWidget(self.cancel_button)
        self.save_button = QPushButton("保存")
        self.save_button.setObjectName("editorSave")
        self.save_button.setCursor(Qt.PointingHandCursor)
        self.save_button.setAccessibleName("保存修改")
        self.save_button.clicked.connect(lambda checked=False: self._save())
        row.addWidget(self.save_button)
        outer.addLayout(row)
        self.setFocusProxy(self.input)

    def _save(self):
        self.save_requested.emit(self.input.text())

    def eventFilter(self, obj, event):
        if obj is self.input and event.type() == QEvent.KeyPress and event.key() == Qt.Key_Escape:
            self.cancel_requested.emit()
            return True
        return super().eventFilter(obj, event)

    def focus_input(self):
        self.input.setFocus()
        self.input.selectAll()

    def show_error(self, message):
        self.error.setText(message)
        self.error.show()
        self.layout().activate()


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
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {background:transparent;}
    """)
    area = QWidget()
    area.setObjectName("messages")
    scroll.setWidget(area)
    return scroll
