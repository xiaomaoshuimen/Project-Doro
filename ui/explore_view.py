"""随便逛逛。页面只读本地快照，网络、打开网页和清空确认由外层处理。"""

from PySide6.QtCore import Qt, QSignalBlocker, QSize, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QTextBlockFormat, QTextCharFormat, QTextCursor, QTextOption
from PySide6.QtWidgets import (QApplication, QButtonGroup, QFrame, QHBoxLayout, QLabel,
                               QMenu, QPlainTextEdit, QPushButton, QSizePolicy, QStackedWidget,
                               QTextEdit, QVBoxLayout, QWidget)

from ui.chat_widgets import button, icon
from ui.info_pages import caption


_STYLE = """
QFrame#discovery {background:white; border-radius:16px;}
QPushButton {background:#e6f0ff; color:#305e98; border:0; font-size:12px;
             border-radius:12px; padding:0 8px;}
QPushButton:hover {background:#d5e7ff;}
QPushButton[flat=true] {background:transparent;}
QPushButton[flat=true]:hover {background:#f1f7ff;}
QPushButton:checked {background:white; color:#225fcb; font-weight:bold;}
QPushButton#browse {background:white; color:#2664cb; font-weight:bold;}
QPushButton#browse:hover {background:#f4faff;}
QPushButton#discuss {background:#3474ea; color:white; font-weight:bold;}
QPushButton#discuss:hover {background:#235fcf;}
QPushButton#clear {color:#626f89;}
QPushButton:disabled, QPushButton#browse:disabled, QPushButton#clear:disabled {
    color:#869bb8; background:transparent;
}
QPushButton:focus {border:1px solid #9fc5ff;}
QTextEdit {background:transparent; border:0; color:#243958; font-size:13px;}
QPlainTextEdit {background:#f0f6ff; border:1px solid #f0f6ff; border-radius:9px;
                color:#2d4973; font-size:13px; padding:4px 6px;}
QPlainTextEdit:focus {border-color:#9dc5ff;}
QScrollBar:vertical {background:transparent; width:5px;}
QScrollBar::handle:vertical {background:#c4d9f6; min-height:18px; border-radius:2px;}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {height:0;}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {background:transparent;}
"""


def _pill(text, name="", flat=False):
    widget = QPushButton(text)
    widget.setObjectName(name)
    widget.setFlat(flat)
    widget.setFixedHeight(27)
    widget.setCursor(Qt.PointingHandCursor)
    return widget


class ExploreView(QWidget):
    back_requested = Signal()
    browse_requested = Signal(str)
    auto_changed = Signal(bool)
    open_requested = Signal(str)
    discuss_requested = Signal(str)
    clear_requested = Signal()
    video_requested = Signal(str, str)
    pause_requested = Signal()
    stop_requested = Signal()

    def __init__(self, panel):
        super().__init__(panel)
        self.setAccessibleName("随便逛逛")
        self.setStyleSheet(_STYLE)
        self._source = "all"
        self._items = []
        self._filtered = []
        self._current = None
        self._displayed = None
        self._drafts = {}
        self._busy = False
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 17, 20, 19)
        root.setSpacing(8)

        header = QHBoxLayout()
        self.back = button("back", "返回聊天 (Esc)")
        self.back.clicked.connect(self.go_back)
        title = caption("随便逛逛", "#193967", 16, True)
        title.setFixedHeight(44)
        title.setAlignment(Qt.AlignCenter)
        close = button("close", "收起聊天")
        close.clicked.connect(panel.hide)
        header.addWidget(self.back)
        header.addWidget(title, 1)
        header.addWidget(close)
        root.addLayout(header)
        root.addSpacing(9)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(4)
        self.sources = QButtonGroup(self)
        for source, name in (("all", "全部"), ("bili", "B 站"), ("article", "文章")):
            tab = _pill(name, source)
            tab.setCheckable(True)
            self.sources.addButton(tab)
            tab.setChecked(source == self._source)
            toolbar.addWidget(tab)
        self.sources.buttonClicked.connect(self._filter)
        toolbar.addStretch()
        self.video_button = _pill("看视频", "video")
        self.video_button.setToolTip("选公开短片或本地视频，画面和语音转写将交给 DeepSeek 理解")
        self.video_button.clicked.connect(self._video_menu)
        toolbar.addWidget(self.video_button)
        self.browse = _pill("", "browse")
        self.browse.setIcon(icon("sync", "#3474ea"))
        self.browse.clicked.connect(lambda: self.browse_requested.emit(self._source))
        toolbar.addWidget(self.browse)
        root.addLayout(toolbar)

        self.note = caption("", "#506c94")
        self.note.setAlignment(Qt.AlignCenter)
        self.note.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        root.addWidget(self.note)
        self.playback = QWidget()
        playback = QHBoxLayout(self.playback)
        playback.setContentsMargins(0, 0, 0, 0)
        self.progress = caption("", "#245da5", 12)
        self.progress.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        playback.addWidget(self.progress, 1)
        self.pause_button = _pill("暂停")
        self.pause_button.clicked.connect(self.pause_requested.emit)
        playback.addWidget(self.pause_button)
        self.stop_button = _pill("结束")
        self.stop_button.clicked.connect(self.stop_requested.emit)
        playback.addWidget(self.stop_button)
        self.playback.hide()
        root.addWidget(self.playback)
        self.stack = QStackedWidget()
        self.empty = QWidget()
        empty_layout = QVBoxLayout(self.empty)
        star = QLabel()
        star.setPixmap(icon("wish", "#82a9d9").pixmap(QSize(34, 34)))
        self.hint = caption("", "#345581", 14, True)
        empty_layout.addStretch()
        empty_layout.addWidget(star, 0, Qt.AlignCenter)
        empty_layout.addWidget(self.hint, 0, Qt.AlignCenter)
        empty_layout.addWidget(caption("我会写下自己的感想，评论草稿不会发布。"), 0, Qt.AlignCenter)
        empty_layout.addStretch()
        self.stack.addWidget(self.empty)
        self.card = self._make_card()
        self.stack.addWidget(self.card)
        root.addWidget(self.stack, 1)

        footer = QHBoxLayout()
        self.auto_button = _pill("", flat=True)
        self.auto_button.setCheckable(True)
        self.auto_button.clicked.connect(lambda checked: self.auto_changed.emit(checked))
        self.clear_button = _pill("清空浏览经历", "clear", flat=True)
        self.clear_button.clicked.connect(self.clear_requested.emit)
        footer.addWidget(self.auto_button)
        footer.addStretch()
        footer.addWidget(self.clear_button)
        root.addLayout(footer)
        self.render([], False)

    def _video_menu(self):
        menu = QMenu(self)
        menu.setStyleSheet("QMenu{background:white;color:#244167;border:1px solid #bfd6fa;padding:5px;}"
                           "QMenu::item{padding:7px 12px;}QMenu::item:selected{background:#e6f0ff;}")
        key = self._current or ""
        row = self._displayed or {}
        options = {menu.addAction("让 Doro 挑一部公开短片"): "clip",
                   menu.addAction("选本地视频一起看…"): "local"}
        if row.get("source") == "bili":
            options[menu.addAction("为这条 B 站简介选择本地片源…")] = "attach"
        elif row.get("source") == "clip":
            options[menu.addAction("看这条公开短片")] = "again"
        action = menu.exec(self.video_button.mapToGlobal(self.video_button.rect().bottomLeft()))
        if action in options:
            self.video_requested.emit(options[action], key)
        menu.deleteLater()

    def show_video(self, progress="", paused=False):
        self.note.setVisible(not progress)
        self.playback.setVisible(bool(progress))
        self.progress.setText(progress)
        self.pause_button.setText("继续" if paused else "暂停")
        if progress:
            self.browse.setText("一起逛")

    def _make_card(self):
        card = QFrame()
        card.setObjectName("discovery")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(13, 9, 13, 12)
        layout.setSpacing(6)
        pager = QHBoxLayout()
        pager.setSpacing(3)
        self.source_label = caption("", "#326cc3", 12, True)
        self.source_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.previous = button("back", "上一条发现")
        self.next = button("next", "下一条发现")
        for arrow in (self.previous, self.next):
            arrow.setFixedSize(25, 25)
        self.previous.clicked.connect(lambda: self._show(self._index - 1))
        self.next.clicked.connect(lambda: self._show(self._index + 1))
        self.count = caption("")
        pager.addWidget(self.source_label, 1)
        pager.addWidget(self.previous)
        pager.addWidget(self.count)
        pager.addWidget(self.next)
        layout.addLayout(pager)

        self.story = QTextEdit()
        self.story.setAccessibleName("标题、来源与摘要")
        self.story.setReadOnly(True)
        self.story.setAcceptRichText(False)
        self.story.setMinimumHeight(40)
        self.story.document().setDocumentMargin(0)
        self.story.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.story.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        layout.addWidget(self.story, 1)

        draft_header = QHBoxLayout()
        self.draft_label = caption("评论草稿", "#345581", 12, True)
        draft_header.addWidget(self.draft_label)
        draft_header.addWidget(caption("未接入账号，只复制不发布", size=11))
        draft_header.addStretch()
        self.copy_button = _pill("复制")
        self.copy_button.setFixedSize(56, 24)
        self.copy_button.clicked.connect(self._copy)
        self.copy_timer = QTimer(self, singleShot=True, interval=1500)
        self.copy_timer.timeout.connect(self._reset_copy)
        draft_header.addWidget(self.copy_button)
        layout.addLayout(draft_header)
        self.draft = QPlainTextEdit()
        self.draft.setAccessibleName("编辑本地评论草稿")
        self.draft.setPlaceholderText("写点想说的话…")
        self.draft.setFixedHeight(53)
        self.draft.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.draft.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.draft.document().setDocumentMargin(0)
        self.draft.textChanged.connect(self._edit)
        layout.addWidget(self.draft)

        actions = QHBoxLayout()
        self.open_button = _pill("")
        self.open_button.setToolTip("用默认浏览器打开原网页")
        self.open_button.clicked.connect(lambda: self.open_requested.emit(self._current))
        self.discuss = _pill("聊聊这条", "discuss")
        self.discuss.setIcon(icon("chat", "#ffffff"))
        self.discuss.clicked.connect(lambda: self.discuss_requested.emit(self._current))
        actions.addWidget(self.open_button, 1)
        actions.addWidget(self.discuss, 1)
        layout.addLayout(actions)
        return card

    def go_back(self):
        self.back_requested.emit()

    def display(self, data, keyword=""):
        self.render(**data)

    def clear(self):
        self._source = "all"
        self.sources.buttons()[0].setChecked(True)
        self.render([], False)

    def render(self, items, auto, busy=False, note=""):
        """历史按时间倒序。刷新状态时保留当前条目，新一批到达时展示最新发现。"""
        latest = self._items[0]["id"] if self._items else None
        self._items = list(items)
        ids = {item["id"] for item in self._items}
        self._drafts = {key: value for key, value in self._drafts.items() if key in ids}
        self._busy = busy
        self.video_button.setEnabled(not busy)
        self.browse.setEnabled(not busy)
        self.auto_button.setChecked(auto)
        self.auto_button.setText("自动浏览中 · 暂停" if auto else "已暂停 · 开启自动浏览")
        self.clear_button.setEnabled(bool(self._items) and not busy)
        text = "正在找有意思的内容…" if busy else note
        text = text or "选片与看视频每天共 3 次模型请求，计入用量"
        self.note.setToolTip(text)
        self.note.setText(self.note.fontMetrics().elidedText(text, Qt.ElideRight, 315))
        keep = bool(self._items) and (self._items[0]["id"] == latest or self.draft.hasFocus())
        self._refresh(keep=keep)

    def _filter(self, tab):
        self._source = tab.objectName()
        self._refresh(keep=False)

    def _refresh(self, keep):
        self._filtered = [item for item in self._items
                          if self._source == "all" or item["source"] == self._source]
        self.browse.setText("逛着呢…" if self._busy and self.playback.isHidden() else "一起逛")
        self.browse.setToolTip("随时邀请 Doro 一起逛逛。自动浏览开启时，她也会自己出发。")
        if not self._filtered:
            self._current = None
            self._displayed = None
            self.source_label.clear()
            self.story.clear()
            with QSignalBlocker(self.draft):
                self.draft.clear()
            self._reset_copy()
            if self._busy and not self.playback.isHidden():
                self.hint.setText("看懂的片段会记在这里～")
            elif self._busy:
                self.hint.setText("让我找找看～")
            elif self.auto_button.isChecked():
                self.hint.setText("我会自己去逛，碰到有趣的就带回来～")
            else:
                self.hint.setText("自动浏览已暂停，也可以点「一起逛」")
            self.stack.setCurrentWidget(self.empty)
            return
        index = next((i for i, item in enumerate(self._filtered)
                      if keep and item["id"] == self._current), 0)
        self._show(index)

    def _show(self, index):
        self._index = index
        item = self._filtered[index]
        n = len(self._filtered)
        self.stack.setCurrentWidget(self.card)
        self.previous.setEnabled(index > 0)
        self.next.setEnabled(index + 1 < n)
        self.count.setText(f"{index + 1} / {n}")
        video = item["source"] == "bili"
        source = {"bili": "B 站 · 视频简介", "article": "公开文章 · 摘要",
                  "clip": "公开短片", "local": "本地视频"}[item["source"]]
        watch = item.get("watch")
        if watch:
            source = ("已看完" if watch["complete"] else "看了一段") + (" · 本地片源" if video else " · " + source)
        if item.get("topic"):
            source += "  /  " + item["topic"]
        self.source_label.setText(self.source_label.fontMetrics().elidedText(source, Qt.ElideRight, 165))
        self.open_button.setVisible(item["source"] != "local")
        self.open_button.setText("去 B 站看" if video else "查看来源" if item["source"] == "clip" else "读原文")
        self.open_button.setEnabled(bool(item.get("url")))
        if item == self._displayed:
            return
        self._current = item["id"]
        self._displayed = dict(item)
        self._write_story(item)
        comment = self._drafts.get(self._current, item.get("comment") or "")
        if self.draft.toPlainText() != comment:
            with QSignalBlocker(self.draft):
                self.draft.setPlainText(comment)
        has_draft = bool((item.get("comment") or "").strip()) or self._current in self._drafts
        self.draft.setVisible(has_draft)
        self.draft_label.setText("评论草稿" if has_draft else "暂无评论草稿")
        self._reset_copy()

    def _write_story(self, item):
        # 标题和简介都来自网络。只插入文本，避免触发网页中的链接和图片。
        self.story.clear()
        cursor = QTextCursor(self.story.document())
        origin = "自己逛到的" if item.get("automatic") else ""
        byline = "  ·  ".join(filter(None, (origin, item.get("author"), item.get("when"))))
        opinion = item.get("opinion")
        summary = item.get("summary") or "暂时没有提供简介。"
        parts = item.get("watch", {}).get("parts", [])
        if parts:
            from core.video import stamp
            summary = "\n".join(f"{stamp(p['end'])}  {p['summary']}" for p in parts)
            byline += " · " + ("画面与转写" if any(p["speech"] for p in parts) else "仅画面")
        for line, size, color in (
            (item["title"], 15, "#193967"),
            (byline, 11, "#647fa0"),
            ("Doro  ·  " + opinion if opinion else "", 13, "#2363bd"),
            (("简介  ·  " if opinion and not parts else "") + summary, 13, "#344f72"),
        ):
            if not line:
                continue
            if not cursor.atStart():
                block = QTextBlockFormat()
                block.setTopMargin(4)
                cursor.insertBlock(block)
            style = QTextCharFormat()
            style.setForeground(QColor(color))
            style.setFontWeight(QFont.Bold if size == 15 else QFont.Normal)
            style.setProperty(QTextCharFormat.FontPixelSize, size)
            cursor.insertText(line, style)
        self.story.moveCursor(QTextCursor.Start)

    def _edit(self):
        if self._current:
            self._drafts[self._current] = self.draft.toPlainText()
        self._reset_copy()

    def _reset_copy(self):
        self.copy_timer.stop()
        self.copy_button.setText("复制")
        self.copy_button.setVisible(bool(self.draft.toPlainText().strip()))

    def _copy(self):
        QApplication.clipboard().setText(self.draft.toPlainText())
        self.copy_button.setText("已复制")
        self.copy_timer.start()
