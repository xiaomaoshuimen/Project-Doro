"""随便逛逛。页面负责展示与确认，网络和存盘由外层处理。"""

from PySide6.QtCore import Qt, QSignalBlocker, QSize, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QTextBlockFormat, QTextCharFormat, QTextCursor, QTextOption
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QDialog, QFrame, QHBoxLayout,
                               QLabel, QLineEdit, QMenu, QPlainTextEdit, QPushButton, QSizePolicy,
                               QStackedWidget, QTextEdit, QVBoxLayout, QWidget)

from core import explore
from services import douyin, platforms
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
QPushButton#confirmClear {color:#ab3244; background:#ffe8ec; font-weight:bold;}
QPushButton#confirmClear:hover {background:#ffd7de;}
QPushButton:disabled, QPushButton#browse:disabled, QPushButton#clear:disabled {
    color:#869bb8; background:transparent;
}
QPushButton:focus {border:1px solid #9fc5ff;}
QTextEdit {background:transparent; border:0; color:#243958; font-size:13px;}
QLineEdit, QPlainTextEdit {background:#f0f6ff; border:1px solid #f0f6ff; border-radius:9px;
                color:#2d4973; font-size:13px; padding:4px 6px;}
QLineEdit:focus, QPlainTextEdit:focus {border-color:#9dc5ff;}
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


class DouyinDialog(QDialog):
    """只接收用户主动粘贴的文字，关闭前不访问网络。"""
    def __init__(self, parent, online):
        super().__init__(parent)
        self.setWindowTitle("分享抖音作品给 Doro")
        self.setFixedWidth(330)
        self.setStyleSheet(_STYLE + """
            QDialog {background:white;}
            QCheckBox {color:#28518b; font-size:13px;}
            QCheckBox:disabled {color:#7087a5;}
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)
        layout.addWidget(caption("抖音作品链接", "#193967", 15, True))
        self.link = QPlainTextEdit()
        self.link.setAccessibleName("抖音作品链接或分享文案")
        self.link.setPlaceholderText("粘贴作品链接，或含一条链接的分享文案")
        self.link.setFixedHeight(61)
        self.link.setTabChangesFocus(True)
        layout.addWidget(self.link)
        layout.addWidget(caption("只提取链接，分享文案不会保存。"))
        self.title = QLineEdit()
        self.title.setAccessibleName("作品标题")
        self.title.setPlaceholderText("标题（选填，最多 100 字）")
        layout.addWidget(self.title)
        self.summary = QPlainTextEdit()
        self.summary.setAccessibleName("作品简介")
        self.summary.setPlaceholderText("简介（选填，最多 240 字）")
        self.summary.setFixedHeight(64)
        self.summary.setTabChangesFocus(True)
        layout.addWidget(self.summary)
        self.reflect = QCheckBox("让 Doro 读读我填的文字")
        self.reflect.setEnabled(False)
        layout.addWidget(self.reflect)
        detail = caption(("勾选后会把标题和简介发给 DeepSeek，计入用量。"
                          if online else "联网思考暂不可用，仍可保存到本机。")
                         + "\n之后主动聊这条时，相关资料会随提问发送。")
        detail.setWordWrap(True)
        layout.addWidget(detail)
        self.error = caption("", "#b62d47")
        self.error.setWordWrap(True)
        self.error.hide()
        layout.addWidget(self.error)
        actions = QHBoxLayout()
        self.cancel = _pill("取消")
        self.save = _pill("仅保存到本机", "discuss")
        for btn in (self.cancel, self.save):
            btn.setAutoDefault(False)
            actions.addWidget(btn)
        layout.addLayout(actions)
        self.cancel.clicked.connect(self.reject)
        self.save.clicked.connect(self._submit)
        self.reflect.toggled.connect(lambda checked: self.save.setText("保存并读一读" if checked else "仅保存到本机"))
        self.link.textChanged.connect(self.error.hide)
        self.title.textChanged.connect(self._changed)
        self.summary.textChanged.connect(self._changed)
        self.online = online

    def _changed(self):
        self.error.hide()
        enabled = self.online and bool(self.title.text().strip() or self.summary.toPlainText().strip())
        self.reflect.setEnabled(enabled)
        if not enabled:
            self.reflect.setChecked(False)

    def _submit(self):
        try:
            self.row = douyin.parse(self.link.toPlainText(), self.title.text(), self.summary.toPlainText())
            if explore.UNSAFE.search(self.row["title"] + " " + self.row["summary"]):
                raise ValueError("标题和简介里只放作品内容，请移除敏感信息或指令。")
        except ValueError as error:
            self.error.setText(str(error))
            self.error.show()
            self.adjustSize()
            return
        self.accept()


class ExploreView(QWidget):
    back_requested = Signal()
    browse_requested = Signal(str)
    share_requested = Signal()
    auto_changed = Signal(bool)
    open_requested = Signal(str)
    copy_open_requested = Signal(str)
    draft_changed = Signal(str, str)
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
        self._unsaved = set()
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
        for source, name in (("all", "全部"), ("bili", "B 站"), ("article", "文章"), ("douyin", "抖音")):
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
        self.browse.clicked.connect(self._browse)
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
        self.empty_detail = caption("")
        empty_layout.addWidget(self.empty_detail, 0, Qt.AlignCenter)
        empty_layout.addStretch()
        self.stack.addWidget(self.empty)
        self.card = self._make_card()
        self.stack.addWidget(self.card)
        self.clear_page = self._make_clear_page()
        self.stack.addWidget(self.clear_page)
        root.addWidget(self.stack, 1)

        footer = QHBoxLayout()
        self.auto_button = _pill("", flat=True)
        self.auto_button.setCheckable(True)
        self.auto_button.clicked.connect(lambda checked: self.auto_changed.emit(checked))
        self.clear_button = _pill("清空浏览经历", "clear", flat=True)
        self.clear_button.clicked.connect(self._ask_clear)
        footer.addWidget(self.auto_button)
        footer.addStretch()
        footer.addWidget(self.clear_button)
        root.addLayout(footer)
        self.render([], False)

    def _browse(self):
        if platforms.supports(self._source, "import"):
            self.share_requested.emit()
        else:
            self.browse_requested.emit(self._source)

    def _video_menu(self):
        menu = QMenu(self)
        menu.setStyleSheet("QMenu{background:white;color:#244167;border:1px solid #bfd6fa;padding:5px;}"
                           "QMenu::item{padding:7px 12px;}QMenu::item:selected{background:#e6f0ff;}")
        key = self._current or ""
        row = self._displayed or {}
        options = {menu.addAction("让 Doro 挑一部公开短片"): "clip",
                   menu.addAction("选本地视频一起看…"): "local"}
        source = row.get("source", "")
        if platforms.supports(source, "attach"):
            options[menu.addAction(f"为这条{platforms.NAMES[source]}作品选择本地片源…")] = "attach"
        elif platforms.supports(source, "replay"):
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
        if progress and not platforms.supports(self._source, "import"):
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
        self.draft_status = caption("仅存本机，不发布", size=11)
        draft_header.addWidget(self.draft_status)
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
        self.draft.setPlaceholderText("写点想说的话…（最多 1000 字）")
        self.draft.setFixedHeight(53)
        self.draft.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.draft.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.draft.document().setDocumentMargin(0)
        self.save_timer = QTimer(self, singleShot=True, interval=350)
        self.save_timer.timeout.connect(self.flush_draft)
        self._dirty_key = None
        self.draft.textChanged.connect(self._edit)
        layout.addWidget(self.draft)

        actions = QHBoxLayout()
        self.open_button = _pill("")
        self.open_button.setToolTip("用默认浏览器打开原网页")
        self.open_button.clicked.connect(lambda: self.open_requested.emit(self._current))
        self.copy_open = _pill("复制并打开原作")
        self.copy_open.setToolTip("复制草稿并在浏览器打开原作，需自行粘贴，不会发布")
        self.copy_open.clicked.connect(self._copy_and_open)
        self.discuss = _pill("聊聊这条", "discuss")
        self.discuss.setIcon(icon("chat", "#ffffff"))
        self.discuss.clicked.connect(lambda: self.discuss_requested.emit(self._current))
        actions.addWidget(self.open_button, 1)
        actions.addWidget(self.copy_open)
        actions.addWidget(self.discuss, 1)
        layout.addLayout(actions)
        return card

    def _make_clear_page(self):
        card = QFrame()
        card.setObjectName("discovery")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(22, 16, 22, 16)
        layout.setSpacing(10)
        layout.addStretch()
        symbol = QLabel()
        symbol.setPixmap(icon("history", "#779bd4").pixmap(QSize(30, 30)))
        layout.addWidget(symbol, 0, Qt.AlignCenter)
        self.clear_title = caption("", "#193967", 16, True)
        layout.addWidget(self.clear_title, 0, Qt.AlignCenter)
        detail = caption("会一并删除感想、观看笔记和评论草稿。\n涉及所有平台，清空后无法恢复。", "#405a80", 13)
        detail.setWordWrap(True)
        detail.setAlignment(Qt.AlignCenter)
        layout.addWidget(detail)
        keep = caption("聊天记录、长期记忆和本地视频都会保留。")
        keep.setWordWrap(True)
        keep.setAlignment(Qt.AlignCenter)
        layout.addWidget(keep)
        layout.addSpacing(6)
        actions = QHBoxLayout()
        self.cancel_clear = _pill("取消")
        self.cancel_clear.clicked.connect(self.go_back)
        self.confirm_clear = _pill("确认清空", "confirmClear")
        self.confirm_clear.clicked.connect(self._confirm_clear)
        for action in (self.cancel_clear, self.confirm_clear):
            action.setAutoDefault(False)
            action.setFixedHeight(32)
            actions.addWidget(action)
        layout.addLayout(actions)
        layout.addStretch()
        return card

    def confirming_clear(self):
        return self.stack.currentWidget() is self.clear_page

    def _ask_clear(self):
        if self._busy or not self._items or self.confirming_clear():
            return
        # 在卡片内确认，不能让隐藏的模态窗口锁住桌宠和聊天窗。
        self.clear_title.setText(f"清空全部 {len(self._items)} 条浏览经历？")
        self.stack.setCurrentWidget(self.clear_page)
        self._set_actions(confirming=True)
        self.cancel_clear.setFocus()

    def _confirm_clear(self):
        if self.confirming_clear() and self.clear_page.isVisible() and not self._busy and self._items:
            self.clear_requested.emit()

    def _set_actions(self, *, confirming=False):
        available = not self._busy and not confirming
        self.video_button.setEnabled(available)
        self.browse.setEnabled(available)
        self.auto_button.setEnabled(not confirming)
        self.clear_button.setEnabled(available and bool(self._items))
        self.note.setVisible(not confirming and self.playback.isHidden())

    def go_back(self):
        if self.confirming_clear():
            self._refresh(keep=True)
            self.clear_button.setFocus()
        else:
            self.back_requested.emit()

    def hideEvent(self, event):
        if self.confirming_clear():
            self._refresh(keep=True)
        super().hideEvent(event)

    def display(self, data, keyword=""):
        self.render(**data)

    def clear(self):
        self.flush_draft()
        # 离开页面时仍保留未写入的内容，只有真正清空见闻才丢弃它们。
        pending = {key: self._drafts[key] for key in self._unsaved}
        self._source = "all"
        self.sources.buttons()[0].setChecked(True)
        self.render([], False)
        self._drafts = pending
        self._unsaved = set(pending)

    def render(self, items, auto, busy=False, note=""):
        """历史按时间倒序。刷新状态时保留当前条目，新一批到达时展示最新发现。"""
        latest = self._items[0]["id"] if self._items else None
        self._items = list(items)
        ids = {item["id"] for item in self._items}
        self._drafts = {key: value for key, value in self._drafts.items() if key in ids}
        self._unsaved.intersection_update(ids)
        if self._dirty_key not in ids:
            self.save_timer.stop()
            self._dirty_key = None
        self._busy = busy
        self.auto_button.setChecked(auto)
        self.auto_button.setText("自动浏览中 · 暂停" if auto else "已暂停 · 开启自动浏览")
        text = "正在找有意思的内容…" if busy else note
        text = text or "选片、读简介和看视频每天共 3 次模型请求，计入用量"
        self.note.setToolTip(text)
        self.note.setText(self.note.fontMetrics().elidedText(text, Qt.ElideRight, 315))
        keep = bool(self._items) and (self._items[0]["id"] == latest or self.draft.hasFocus())
        self._refresh(keep=keep)

    def _filter(self, tab):
        self._source = tab.objectName()
        self._refresh(keep=False)

    def _refresh(self, keep):
        self._set_actions()
        self._filtered = [item for item in self._items
                          if self._source == "all" or item["source"] == self._source]
        sharing = platforms.supports(self._source, "import")
        if sharing:
            self.browse.setIcon(icon("new", "#3474ea"))
            self.browse.setText("分享")
            self.browse.setToolTip("粘贴抖音链接，也可以补充标题和简介")
        else:
            self.browse.setIcon(icon("sync", "#3474ea"))
            self.browse.setText("逛着呢…" if self._busy and self.playback.isHidden() else "一起逛")
            self.browse.setToolTip("随时邀请 Doro 一起逛逛。自动浏览开启时，她也会自己出发。")
        if not self._filtered:
            self.flush_draft()
            self._current = None
            self._displayed = None
            self.source_label.clear()
            self.story.clear()
            with QSignalBlocker(self.draft):
                self.draft.clear()
            self._reset_copy()
            self.empty_detail.setText("只收下你分享的作品，不会自动刷抖音。" if sharing
                                      else "我会写下自己的感想，评论草稿不会发布。")
            if self._busy and not self.playback.isHidden():
                self.hint.setText("看懂的片段会记在这里～")
            elif sharing:
                self.hint.setText("点「分享」把抖音链接发给我吧～")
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

    def select_item(self, key):
        for index, item in enumerate(self._filtered):
            if item["id"] == key:
                self._show(index)
                break

    def _show(self, index):
        self._index = index
        item = self._filtered[index]
        n = len(self._filtered)
        self.stack.setCurrentWidget(self.card)
        self.previous.setEnabled(index > 0)
        self.next.setEnabled(index + 1 < n)
        self.count.setText(f"{index + 1} / {n}")
        platform = item["source"]
        video = platforms.supports(platform, "attach")
        source = platforms.label(item)
        watch = item.get("watch")
        if watch and watch["parts"]:
            origin = f"{platforms.NAMES[platform]} · 本地片源" if video else source
            source = f"{platforms.understanding(item)} · {origin}"
        if item.get("topic"):
            source += "  /  " + item["topic"]
        self.source_label.setText(self.source_label.fontMetrics().elidedText(source, Qt.ElideRight, 165))
        self.source_label.setToolTip(source)
        self.open_button.setVisible(platforms.supports(platform, "open"))
        self.open_button.setText({"bili": "去 B 站看", "douyin": "去抖音看", "clip": "查看来源"}.get(platform, "读原文"))
        self.open_button.setEnabled(bool(item.get("url")))
        if item == self._displayed:
            return
        if self._current != item["id"]:
            self.flush_draft()
        self._current = item["id"]
        self._displayed = dict(item)
        self._write_story(item)
        comment = self._drafts.get(self._current, item.get("edited_comment", item.get("comment") or ""))
        if self.draft.toPlainText() != comment:
            with QSignalBlocker(self.draft):
                self.draft.setPlainText(comment)
        has_draft = platforms.supports(platform, "draft")
        self.draft.setVisible(has_draft)
        self.draft_label.setText("评论草稿" if has_draft else "暂无评论草稿")
        self._draft_feedback()
        self._reset_copy()

    def _write_story(self, item):
        # 标题和简介都来自网络。只插入文本，避免触发网页中的链接和图片。
        self.story.clear()
        cursor = QTextCursor(self.story.document())
        origin = "自己逛到的" if item.get("automatic") else ""
        if item["source"] == "douyin":
            origin = "你分享的"
        byline = "  ·  ".join(filter(None, (origin, item.get("author"), item.get("when"))))
        opinion = item.get("opinion")
        summary = item.get("summary") or "暂时没有提供简介。"
        parts = item.get("watch", {}).get("parts", [])
        tip = ""
        if parts:
            from core.video import stamp
            summary = "\n".join(f"{stamp(p['end'])}  {p['summary']}" for p in parts)
            byline += " · " + ("画面与转写" if any(p["speech"] for p in parts) else "仅画面")
        elif item["source"] == "douyin":
            summary = item.get("summary")
            if douyin.link_only(item):
                tip = "还没看过这条。再分享一次可补标题和简介，点「看视频」能关联本地片源。"
            elif not opinion:
                tip = "点「聊聊这条」可以聊你填的文字。想一起看，可在「看视频」里关联本地片源。"
        for line, size, color in (
            (item["title"], 15, "#193967"),
            (byline, 11, "#647fa0"),
            ("Doro  ·  " + opinion if opinion else "", 13, "#2363bd"),
            ("简介  ·  " + summary if opinion and summary and not parts else summary, 13, "#344f72"),
            (tip, 12, "#526e95"),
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
            text = self.draft.toPlainText()
            self._drafts[self._current] = text
            self._dirty_key = self._current
            self._draft_feedback()
            self.save_timer.start()
        self._reset_copy()

    def flush_draft(self):
        self.save_timer.stop()
        key, self._dirty_key = self._dirty_key, None
        if key in self._drafts:
            self.draft_changed.emit(key, self._drafts[key])

    def draft_result(self, key, saved):
        if saved:
            self._unsaved.discard(key)
        elif key in self._drafts:
            self._unsaved.add(key)
        self._draft_feedback()

    def _draft_feedback(self):
        if len(self._drafts.get(self._current, "")) > 1000:
            status = "超过 1000 字，未保存"
        elif self._dirty_key == self._current:
            status = "正在保存，不发布"
        elif self._current in self._unsaved:
            status = "未保存，请先复制"
        else:
            status = "仅存本机，不发布"
        self.draft_status.setText(status)

    def _reset_copy(self):
        self.copy_timer.stop()
        self.copy_button.setText("复制")
        ready = bool(self.draft.toPlainText().strip())
        self.copy_button.setVisible(ready)
        self.copy_open.setVisible(ready and not self.open_button.isHidden() and self.open_button.isEnabled())

    def _copy_and_open(self):
        self._copy()
        self.copy_open_requested.emit(self._current)

    def _copy(self):
        QApplication.clipboard().setText(self.draft.toPlainText())
        self.copy_button.setText("已复制")
        self.copy_timer.start()
