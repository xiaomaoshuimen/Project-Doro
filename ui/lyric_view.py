"""网易云曲目和歌词查询。独立于播放、翻唱和聊天模型。"""
import re
from threading import Event, Thread
from time import monotonic

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QPlainTextEdit, QPushButton, QVBoxLayout)

from services import cover, song_requests, song_sources
from services.song_catalog import key
from ui.settings.window import STYLE


def _summary(song):
    return " · ".join(filter(None, (song.artist, song.album, song.duration)))


def _fetch(signal, ticket, query):
    try:
        if isinstance(query, song_sources.Song):
            answer = song_sources.query_lyrics(query, ticket)
        else:
            answer = song_sources.search(query, ticket)
        error = ""
    except InterruptedError:
        return
    except ValueError as exc:
        answer, error = None, str(exc)
    except Exception:
        answer, error = None, "网易云暂时没有响应，稍后再查吧。"
    if not ticket.is_set():
        try:
            signal.emit(ticket, answer, error)
        except RuntimeError:
            pass  # 桌宠已经退出


class LyricView(QDialog):
    resolved = Signal(object, object, str)

    def __init__(self, pet):
        super().__init__(pet, Qt.Dialog | Qt.WindowCloseButtonHint)
        self.setWindowTitle("Doro · 网易云音乐")
        self.setStyleSheet(STYLE)
        area = pet.screen().availableGeometry()
        self.resize(min(424, area.width() - 14), min(535, area.height() - 30))
        body = QVBoxLayout(self)
        body.setContentsMargins(20, 18, 20, 18)
        body.setSpacing(10)
        title = QLabel("网易云音乐")
        title.setObjectName("title")
        body.addWidget(title)
        row = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setAccessibleName("网易云歌曲查询")
        self.query.setPlaceholderText("歌名、歌手 - 歌名或歌曲链接")
        self.query.setMaxLength(320)
        self.query.returnPressed.connect(self.submit)
        self.find = QPushButton("搜索")
        self.find.setObjectName("apply")
        self.find.clicked.connect(self.submit)
        row.addWidget(self.query, 1)
        row.addWidget(self.find)
        body.addLayout(row)
        self.tracks = QListWidget()
        self.tracks.setAccessibleName("网易云曲目版本")
        self.tracks.currentRowChanged.connect(self._select)
        self.tracks.itemDoubleClicked.connect(lambda _: self.read())
        body.addWidget(self.tracks, 2)
        actions = QHBoxLayout()
        self.read_button = QPushButton("查看歌词")
        self.read_button.clicked.connect(self.read)
        self.page = QPushButton("歌曲页")
        self.page.clicked.connect(self._open_page)
        self.stop_button = QPushButton("取消查询")
        self.stop_button.clicked.connect(self.cancel)
        actions.addWidget(self.read_button)
        actions.addWidget(self.page)
        actions.addStretch()
        actions.addWidget(self.stop_button)
        body.addLayout(actions)
        self.status = QLabel("查歌和看歌词不会启动翻唱。选中一首歌，双击就能看歌词。")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.status.setObjectName("note")
        body.addWidget(self.status)
        self.lines = QPlainTextEdit()
        self.lines.setReadOnly(True)
        self.lines.setAccessibleName("歌词和时间轴")
        self.lines.setPlaceholderText("歌词会显示在这里")
        body.addWidget(self.lines, 3)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
            button.setCursor(Qt.PointingHandCursor)
        self.pending = self.chat = self.order = self.timeline = None
        self.songs = []
        self.until = 0
        self.resolved.connect(self._resolved, Qt.QueuedConnection)
        self._controls()

    def present(self, text=""):
        if text and not self.songs and not self.query.text():
            self.query.setText(text)
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _controls(self):
        idle = self.pending is None
        selected = self.tracks.currentRow() >= 0 and idle
        self.stop_button.setVisible(not idle)
        self.tracks.setEnabled(idle)
        self.page.setEnabled(selected)
        self.read_button.setEnabled(selected)

    def _select(self):
        self.lines.clear()
        if self.tracks.currentRow() >= 0:
            self.status.setText("选好了，点「查看歌词」就能查这一版。")
        self._controls()

    def _open_page(self):
        index = self.tracks.currentRow()
        if index >= 0:
            QDesktopServices.openUrl(QUrl(self.songs[index].page))

    def submit(self):
        text = self.query.text().strip()
        if not text:
            self.query.setFocus()
            return
        prefix = "网易云查歌词 " if text.startswith(("https://", "ID ", "id ")) else "网易云搜歌 "
        try:
            order = song_requests.parse(prefix + text)
            if not order or order.provider != "netease":
                raise ValueError("请填写歌名或网易云歌曲链接。")
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.search(order)

    def search(self, order, chat=None):
        self.cancel()
        self.order, self.chat = order, chat
        self.query.setText(f"{order.artist} - {order.title}" if order.artist else
                           f"ID {order.track_id}" if order.track_id else order.title)
        self.tracks.clear()
        self.lines.clear()
        self.songs = []
        self._begin(order, "正在网易云找歌…")

    def read(self):
        i = self.tracks.currentRow()
        if i >= 0 and not self.pending:
            self.until = 0
            self.timeline = None
            self.lines.clear()
            self._begin(self.songs[i], "正在查这一版的歌词…")

    def _begin(self, query, label):
        self.status.setText(label)
        self.pending = Event()
        self._controls()
        try:
            Thread(target=_fetch, args=(self.resolved, self.pending, query), daemon=True).start()
        except RuntimeError:
            self._resolved(self.pending, None, "没能启动查询，稍后再试吧。")

    def cancel(self):
        if self.pending:
            self.pending.set()
            self.pending = None
            self.status.setText("已取消查询。")
        self.chat = None
        self.until = 0
        self._controls()

    def _resolved(self, ticket, result, error):
        if ticket is not self.pending:
            return
        self.pending = None
        self._controls()
        if error or not result:
            message = error or "网易云没查到匹配的版本，可以试试「查歌词 ID 歌曲编号」。"
            self.status.setText(message)
            if self.chat:
                self.chat.report(message)
            return
        if isinstance(result, song_sources.Lyrics):
            self.timeline = result
            self.lines.setPlainText(result.text)
            note = "歌词已找到"
            if result.chorus is not None:
                minutes, seconds = divmod(round(result.chorus, 2), 60)
                note += f"，副歌估计从 {int(minutes):02}:{seconds:05.2f} 开始"
            self.status.setText(note + "。本次运行可用于匹配同版的本地歌曲。")
            if self.chat:
                self.chat.report(f"《{result.song.title}》 · {_summary(result.song)}\n{note}。"
                                 "回复「查看完整歌词」就能看时间轴啦。", hint="歌词查到了～")
                self.until = monotonic() + 120
            return
        self.songs = result
        for song in result:
            self.tracks.addItem(f"{song.title}  ·  {_summary(song)}")
            self.tracks.item(self.tracks.count() - 1).setToolTip(f"{_summary(song)}  ·  ID {song.track_id}")
        self.tracks.setCurrentRow(0)
        exact = [i for i, song in enumerate(result)
                 if not song.fuzzy and key(song.title) == key(self.order.title)
                 and (not self.order.artist or key(song.artist) == key(self.order.artist))]
        if self.order.lyrics and (self.order.track_id or len(exact) == 1):
            self.tracks.setCurrentRow(0 if self.order.track_id else exact[0])
            self.read()
            return
        self.status.setText("找到这些版本，选一首查歌词吧。这里只查资料，不会启动翻唱。")
        if self.chat:
            self.until = monotonic() + 120
            rows = [f"{i}. {s.title[:18]} · {_summary(s)[:40]}" for i, s in enumerate(result[:5], 1)]
            self.chat.report("网易云里找到了这些版本～\n" + "\n".join(rows) +
                             "\n回「第一首歌词」查歌词，或说「查看搜歌结果」。", hint="选一版查歌词吧～")

    def follow_up(self, chat, text):
        if chat is not self.chat:
            return False
        if text in ("取消查询", "取消查歌词") and (self.pending or self.until):
            self.cancel()
            chat.say("好，先不查啦。")
            return True
        if self.pending or monotonic() >= self.until:
            return False
        if text in ("查看完整歌词", "看完整歌词", "查看搜歌结果"):
            self.present()
            return True
        choice = re.fullmatch(r"(?:查|看)?(第?[一二三四五1-5](?:首|个|版))的?歌词[吧呀？?！!]*", text)
        if choice:
            i = cover.song_choice(choice[1].replace("版", "首"))
            chat.panel.add_bubble(text, mine=True)
            if not i or i > len(self.songs):
                chat.say("选前面列出的版本就好啦。")
            else:
                self.tracks.setCurrentRow(i - 1)
                self.read()
            return True
        return False
