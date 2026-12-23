"""聊天窗的文件拖入提示。只看拖放信息，文件检查和导入留给后台。"""
from pathlib import Path

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout

from services import cover
from ui.chat_widgets import icon


def _local_media(urls):
    if len(urls) != 1:
        return None, "一次拖进一首歌或一个视频吧～"
    url = urls[0]
    local = "请从本机文件夹拖入音频或视频哦。"
    if not url.isValid() or not url.isLocalFile() or url.authority() or url.hasQuery() or url.hasFragment():
        return None, local
    path = Path(url.toLocalFile())
    if (not cover._local(path) or ".." in path.parts or ":" in str(path)[len(path.drive):]
            or not str(path).isprintable()):
        return None, local
    if path.suffix.lower() not in cover.MEDIA:
        return None, "试试 MP3、WAV、FLAC 或 MP4 等音视频文件吧。"
    return path, ""


class MediaDrop(QFrame):
    """把文件拖放和文本拖放分开，防止 QLineEdit 把本地路径粘进草稿。"""

    def __init__(self, panel):
        super().__init__(panel.chat_view)
        self.panel = panel
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setObjectName("mediaDrop")
        self.setStyleSheet("""
            QFrame#mediaDrop {background:#f6faff; border:2px dashed #77a6f6;
                              border-radius:20px;}
            QLabel {color:#47658e; background:transparent; font-size:13px;}
            QLabel#note {background:#e1edff; border-radius:29px;}
            QLabel#headline {color:#1d478b; font-size:17px; font-weight:600;}
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        layout.addStretch()
        note = QLabel(objectName="note")
        note.setPixmap(icon("music", "#3474ea").pixmap(30, 30))
        note.setAlignment(Qt.AlignCenter)
        note.setFixedSize(58, 58)
        layout.addWidget(note, 0, Qt.AlignHCenter)
        self.headline = QLabel(objectName="headline")
        self.detail = QLabel()
        for label in (self.headline, self.detail):
            label.setAlignment(Qt.AlignCenter)
            label.setWordWrap(True)
            layout.addWidget(label)
        layout.addStretch()
        self.hide()
        panel.setAcceptDrops(True)
        panel.installEventFilter(self)
        panel.entry.installEventFilter(self)
        panel.pages.currentChanged.connect(self.hide)

    def preview(self, error):
        self.headline.setText("暂时没法导入" if error else "松开，加入本地曲库")
        self.detail.setText(error or "音频或视频 · 最长 10 分钟 · 最大 512 MiB\n选好整首或片段，我再唱给你听～")
        self.setGeometry(self.panel.chat_view.rect().adjusted(18, 80, -18, -18))
        self.raise_()
        self.show()

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind == QEvent.DragLeave and not self.isHidden():
            self.hide()
            return True
        if kind not in (QEvent.DragEnter, QEvent.DragMove, QEvent.Drop) or not event.mimeData().hasUrls():
            return False
        chat = self.panel.dialogue.song_chat
        # 只允许复制。即使系统默认动作为移动，也绝不能让文件管理器删除源文件。
        if chat is None or self.panel.reading_page() or not (event.possibleActions() & Qt.CopyAction):
            self.hide()
            event.ignore()
            return True
        if kind == QEvent.DragEnter:
            _, error = _local_media(event.mimeData().urls())
            self.preview(error)
        elif kind == QEvent.Drop:
            self.hide()
            path, error = _local_media(event.mimeData().urls())
            if error:
                event.ignore()
                chat.say(error)
                return True
            chat.drop_file(path)
        event.setDropAction(Qt.CopyAction)
        event.accept()
        return True
