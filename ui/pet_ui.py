"""桌宠的侧边聊天窗。这里只负责显示，聊天与存储仍由原来的程序处理。"""
from character.identity import NAME
from ui.dialogue import Dialogue, MessageEntry
from PySide6.QtCore import Qt, QRectF, QSize, QTimer, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton,
                               QStackedLayout, QVBoxLayout, QWidget)

from ui.chat_widgets import Bubble, button, icon, message_scroll
from ui.chat_menu import ChatMenu
from ui.info_pages import (DecisionView, DetailsView, HistoryView, IntentionsView, MemoryView, NeedsView,
                           SessionsView, StatsView)


FLAGS = Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
MENU_STYLE = """
QMenu {background:white; color:#20385c; border:1px solid #d5e2f3; padding:6px; font-size:14px;}
QMenu::item {padding:7px 24px 7px 14px; border-radius:6px;}
QMenu::item:selected {background:#eaf3ff; color:#1b5cbb;}
QMenu::separator {height:1px; margin:5px 7px; background:#e7edf6;}
"""


def avatar(sprite, crop):
    pix = QPixmap(132, 132)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
    path = QPainterPath()
    path.addEllipse(QRectF(1, 1, 130, 130))
    p.setClipPath(path)
    p.fillRect(pix.rect(), QColor("#f6fcff"))
    w, h = sprite.width(), sprite.height()
    left, top, side = crop
    p.drawPixmap(QRectF(pix.rect()), sprite, QRectF(w*left, h*top, w*side, w*side))
    p.setPen(QPen(QColor("white"), 6))
    p.drawPath(path)
    p.end()
    pix.setDevicePixelRatio(3)
    return pix


def paint_backdrop(p, rect, background):
    """聊天窗和设置缩略图共用同一种绘制方式。头像与消息气泡始终在上层。"""
    sky = QLinearGradient(0, 0, 80, rect.height() + 10)
    sky.setColorAt(0, QColor("#d7eaff"))
    sky.setColorAt(.43, QColor("#edf5ff"))
    sky.setColorAt(1, QColor("#f6faff"))
    outline = QPainterPath()
    outline.addRoundedRect(rect, 23, 23)
    p.fillPath(outline, sky)
    if background is not None:
        p.save()
        p.setClipPath(outline)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.setOpacity(1 - background.transparency / 100)
        p.drawImage(rect, background.frame)
        # 深色照片上也能看清名字、连接状态和菜单。
        p.setOpacity(1)
        header = QLinearGradient(0, 0, 0, 98)
        header.setColorAt(0, QColor(236, 245, 255, 250))
        header.setColorAt(.62, QColor(236, 245, 255, 242))
        header.setColorAt(1, QColor(236, 245, 255, 0))
        p.fillRect(rect, header)
        p.restore()
    p.setPen(QPen(QColor("#ffffff"), 1.5))
    p.setBrush(Qt.NoBrush)
    p.drawPath(outline)


class ChatPanel(QWidget):
    MAX_BUBBLES = 80
    submitted = Signal(str)
    profile_requested = Signal()
    diagnostics_requested = Signal()
    settings_requested = Signal()

    def __init__(self, sprite, crop):
        super().__init__(None, FLAGS)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowTitle(f"和 {NAME} 聊天")
        self.setFixedSize(364, 458)
        self.background = None
        self.busy = True
        self.pending_parts = []
        self.reply_timer = QTimer(self)
        self.reply_timer.setSingleShot(True)
        self.reply_timer.timeout.connect(self.show_next_part)
        self.pages = QStackedLayout(self)
        self.chat_view = QWidget()
        self.pages.addWidget(self.chat_view)
        self.history_view = HistoryView(self)
        self.memory_view = MemoryView(self)
        self.needs_view = NeedsView(self)
        self.decisions_view = DecisionView(self)
        self.intentions_view = IntentionsView(self)
        self.stats_view = StatsView(self)
        self.sessions_view = SessionsView(self)
        self.info_pages = {"history": self.history_view, "memory": self.memory_view,
                           "needs": self.needs_view, "decisions": self.decisions_view,
                           "intentions": self.intentions_view, "stats": self.stats_view,
                           "sessions": self.sessions_view}
        for name in DetailsView.TITLES:
            self.info_pages[name] = DetailsView(self, name)
        for page in self.info_pages.values():
            self.pages.addWidget(page)
        layout = QVBoxLayout(self.chat_view)
        layout.setContentsMargins(20, 17, 20, 19)
        layout.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(6)
        self.face = QLabel()
        self.set_avatar(sprite, crop)
        header.addWidget(self.face)
        names = QVBoxLayout()
        names.setSpacing(0)
        title = QLabel(NAME)
        title.setStyleSheet("font-size:18px; font-weight:bold; color:#193967")
        names.addWidget(title)
        self.state = QLabel()
        names.addWidget(self.state)
        header.addSpacing(2)
        header.addLayout(names)
        header.addStretch()
        self.more = button("more", "更多操作")
        self.menu = ChatMenu(self)
        self.more.clicked.connect(self.menu.popup)
        collapse = button("close", "收起聊天 (Esc)")
        collapse.clicked.connect(self.hide)
        self.finish = QPushButton("说完了")
        self.finish.setToolTip("现在回复（输入框为空时再按一次回车）")
        self.finish.setCursor(Qt.PointingHandCursor)
        self.finish.setStyleSheet("QPushButton {background:#fff; color:#2664cb; font-size:12px;"
                                  "border-radius:11px; padding:4px 8px;}"
                                  "QPushButton:disabled {color:#889cbb;}")
        self.finish.hide()
        header.addWidget(self.finish)
        header.addWidget(self.more)
        header.addWidget(collapse)
        layout.addLayout(header)

        self.scroll = message_scroll()
        self.bubbles = QVBoxLayout(self.scroll.widget())
        self.bubbles.setContentsMargins(1, 6, 5, 5)
        self.bubbles.setSpacing(12)
        self.bubbles.setAlignment(Qt.AlignTop)
        self.scroll.verticalScrollBar().rangeChanged.connect(self.show_latest)
        layout.addWidget(self.scroll, 1)

        shortcuts = QHBoxLayout()
        shortcuts.setSpacing(7)
        self.controls = [self.more]
        for label, glyph, action in (("聊天记录", "history", "查看聊天记录"),
                                     ("长期记忆", "memory", "查看记忆"),
                                     ("用量统计", "stats", "查看统计")):
            item = QPushButton(icon(glyph), " " + label)
            item.setIconSize(QSize(14, 14))
            item.setCursor(Qt.PointingHandCursor)
            item.setStyleSheet("""
                QPushButton {border-radius:14px; background:#e4efff; height:28px;
                             color:#3e608c; font-size:12px; border:0;}
                QPushButton:hover {background:#d4e5ff;}
                QPushButton:disabled {color:#889cbb;}
            """)
            item.clicked.connect(lambda checked=False, cmd=action: self.send(cmd))
            shortcuts.addWidget(item, 1)
            self.controls.append(item)
        layout.addLayout(shortcuts)
        composer = QFrame()
        composer.setObjectName("composer")
        composer.setStyleSheet("QFrame#composer {background:white; border:1px solid #b9d4f9; border-radius:20px;}")
        row = QHBoxLayout(composer)
        row.setContentsMargins(13, 7, 7, 7)
        self.entry = MessageEntry()
        self.entry.setPlaceholderText(f"和 {NAME} 说点什么…")
        self.entry.setAccessibleName("消息")
        self.entry.setStyleSheet("border:0; background:transparent; color:#193353; "
                                 "font-size:14px; placeholder-text-color:#879bb7;")
        self.entry.returnPressed.connect(self.submit)
        row.addWidget(self.entry, 1)
        go = button("send", "发送 (Enter)", "#ffffff")
        go.setStyleSheet("""
            QPushButton {background:#3474ea; border-radius:16px; border:0;}
            QPushButton:hover {background:#205fd6;}
            QPushButton:disabled {background:#b1c9ef;}
        """)
        go.clicked.connect(self.submit)
        self.go = go
        row.addWidget(go)
        layout.addWidget(composer)
        self.dialogue = Dialogue(self)
        self.finish.clicked.connect(self.dialogue.shortcut)
        self.set_state("正在准备…", True)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(5, 4, -5, -6)
        for i in range(1, 6):
            p.setPen(QPen(QColor(25, 61, 110, 5), i * 2))
            p.drawRoundedRect(rect.translated(0, 1), 23, 23)
        paint_backdrop(p, rect, self.background)
        if self.background is not None and self.reading_page():
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(239, 247, 255, 219))
            p.drawRoundedRect(rect, 23, 23)
        p.setPen(QPen(QColor(255, 255, 255, 180), 1))
        p.drawLine(22, 71, self.width() - 22, 71)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 165))
        for x, y, size in [(203, 38, 7), (220, 28, 3), (176, 48, 3)]:
            path = QPainterPath()
            path.moveTo(x, y-size)
            for dx, dy in [(size, 0), (0, size), (-size, 0), (0, -size)]:
                path.quadTo(x, y, x+dx, y+dy)
            p.drawPath(path)
        p.end()

    def set_avatar(self, sprite, crop):
        self.face.setPixmap(avatar(sprite, crop))

    def set_state(self, label, busy):
        self.busy = busy
        for item in self.controls:
            item.setEnabled(not self.dialogue.current and bool(self.dialogue.online_label))
        if not self.more.isEnabled():
            self.menu.hide()
        self.go.setEnabled(bool(self.dialogue.online_label))
        self.go.setAccessibleName("继续发送" if busy else "发送 (Enter)")
        color = "#4b719f" if busy else "#16766f"
        self.state.setStyleSheet(f"font-size:11px; color:{color};")
        self.state.setText("●  " + label)

    def submit(self):
        if self.dialogue.accept(self.entry.text()):
            self.entry.clear()
            self.entry.setFocus()

    def send(self, text):
        """快捷按钮和菜单直接分发。输入框走 submit，支持连续发送。"""
        text = text.strip()
        if not text or not self.dialogue.online_label or self.dialogue.current:
            return False
        return self.dialogue.command(text)

    def show_reply(self, parts):
        self.pending_parts = list(parts)
        if self.isVisible():
            self.show_next_part()
        else:
            self.finish_reply()

    def show_next_part(self):
        if not self.pending_parts:
            return
        self.add_bubble(self.pending_parts.pop(0))
        if self.dialogue.playing:
            self.dialogue.playing.shown += 1
        if self.pending_parts:
            pause = min(1600, 800 + len(self.pending_parts[0]) * 30)
            self.reply_timer.start(pause)
        else:
            self.dialogue.end_playback()

    def finish_reply(self):
        while self.pending_parts:
            self.show_next_part()

    def hideEvent(self, event):
        self.menu.hide()
        self.close_page()
        self.finish_reply()
        super().hideEvent(event)

    def add(self, text, mine=False):
        if not text:
            return
        # 用户抢先接话或程序需要提示时，先补齐上一轮，避免消息交错。
        self.finish_reply()
        self.add_bubble(text, mine)

    def add_bubble(self, text, mine=False, *, scroll=True):
        bubble = Bubble(text, mine, self.width() - 86)
        self.bubbles.addWidget(bubble, 0, Qt.AlignRight if mine else Qt.AlignLeft)
        while self.bubbles.count() > self.MAX_BUBBLES:
            self.bubbles.takeAt(0).widget().deleteLater()
        if scroll:
            QTimer.singleShot(0, self.show_latest)

    def show_latest(self):
        if self.bubbles.count():
            last = self.bubbles.itemAt(self.bubbles.count() - 1).widget()
            bar = self.scroll.verticalScrollBar()
            bar.setValue(min(bar.maximum(), max(0, last.y() - 6)))

    def clear_messages(self):
        self.close_page()
        self.dialogue.end_playback()
        while self.bubbles.count():
            old = self.bubbles.takeAt(0).widget()
            old.hide()
            old.deleteLater()

    def restore_messages(self, records):
        """切回旧对话只恢复最近的气泡。完整内容仍可在聊天记录里翻阅。"""
        for record in records[-self.MAX_BUBBLES:]:
            self.add_bubble(record["content"], record["role"] == "user", scroll=False)
        QTimer.singleShot(0, self.show_latest)

    def reading_page(self):
        return self.pages.currentWidget() != self.chat_view

    def show_history(self, records):
        self.show_page("history", records)

    def show_page(self, name, data, keyword=""):
        if not self.isVisible():
            return
        if self.reading_page():
            self.pages.currentWidget().clear()
        page = self.info_pages[name]
        # 先依据聊天窗口的实际宽度排好气泡，再一次切换，避免闪出上次的数据。
        page.resize(self.chat_view.size())
        page.display(data, keyword)
        self.pages.setCurrentWidget(page)
        page.back.setFocus()
        self.update()

    def close_page(self):
        if self.reading_page():
            page = self.pages.currentWidget()
            self.pages.setCurrentWidget(self.chat_view)
            page.clear()
            self.entry.setFocus()
            self.update()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and self.reading_page():
            self.pages.currentWidget().go_back()
        elif event.key() == Qt.Key_Escape:
            self.hide()
        else:
            super().keyPressEvent(event)

    def confirm_delete(self, preview, *, parent=None):
        return confirm_removal(parent or self, preview, clear_all=parent is not None)


def confirm_removal(parent, preview, *, clear_all=False):
    """预览始终按纯文本显示。只有主动按下对应的确认按钮才删除。"""
    box = QMessageBox(parent)
    action = "确认清空" if clear_all else "确认删除"
    box.setWindowTitle(f"{NAME} · {action}")
    box.setTextFormat(Qt.PlainText)
    box.setText(preview)
    cancel = box.addButton("取消", QMessageBox.RejectRole)
    delete = box.addButton(action, QMessageBox.DestructiveRole)
    delete.setObjectName("clear")
    box.setDefaultButton(cancel)
    box.setEscapeButton(cancel)
    box.exec()
    confirmed = box.clickedButton() is delete
    box.deleteLater()
    return confirmed
