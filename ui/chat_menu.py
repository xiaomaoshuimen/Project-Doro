"""聊天窗的两级操作卡片。两个区域共用一个弹窗，收起时一起消失。"""
from PySide6.QtCore import QEvent, QPoint, QPropertyAnimation, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import (QApplication, QFrame, QLabel, QPushButton, QScrollArea,
                               QVBoxLayout, QWidget)

from ui.chat_widgets import icon

# 显示名称、图标、已有的本地指令。空指令代表分组标题。
GROUPS = {
    "对话": (
        ("新建对话", "new", "新建对话"),
        ("对话列表", "list", "对话列表"),
        ("对话帮助", "help", "对话帮助"),
    ),
    "查看": (
        ("关于 Doro", "", ""),
        ("人格档案", "profile", "查看人格档案"),
        ("当前情绪", "mood", "情绪详情"),
        ("当前需求", "need", "查看需求"),
        ("当前决策", "decision", "查看决策"),
        ("当前意愿", "wish", "查看意愿"),
        ("兴趣爱好", "interest", "查看兴趣"),
        ("相处日历", "history", "查看相处日历"),
        ("数据与记忆", "", ""),
        ("长期记忆", "memory", "查看记忆"),
        ("用量统计", "stats", "查看统计"),
        ("模型价格", "price", "查看价格"),
    ),
}
MAIN = (("对话", "chat", "对话"), ("查看", "view", "查看"),
        ("随便逛逛", "wish", "随便逛逛"), ("本地翻唱", "music", "本地翻唱"),
        ("同步时间", "sync", "同步时间"), ("设置", "settings", "设置"))
MARGIN, GAP = 10, 8
STYLE = """
QScrollArea, QWidget#rows {background:transparent; border:0;}
QPushButton {text-align:left; background:transparent; border:none; padding:0 9px;
             color:#244167; border-radius:9px; font-size:14px;}
QPushButton:hover, QPushButton:focus {background:#eef5ff; color:#175ac3;}
QPushButton:pressed, QPushButton[expanded=true] {background:#dcecff; color:#175ac3;}
QLabel {color:#587598; font-size:12px; padding-left:10px; background:transparent;}
QLabel#arrow {padding:0;}
QScrollBar:vertical {background:transparent; width:5px;}
QScrollBar::handle:vertical {background:#cedef4; min-height:18px; border-radius:2px;}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {height:0;}
"""


def placement(area, panel, pet, anchor, first, second):
    """用最长的下级菜单预留位置，切换分组时主卡片保持原位。坐标均为屏幕坐标。"""
    screen = area.adjusted(MARGIN, MARGIN, -MARGIN, -MARGIN)
    main, child = first.boundedTo(screen.size()), second.boundedTo(screen.size())
    width = main.width() + GAP + child.width()
    # 极窄屏幕用同一个位置逐级切换，子卡片自带返回键。
    single = width > screen.width()
    if single:
        width = max(main.width(), child.width())

    def fit(value, start, end):
        return max(start, min(value, end))

    def covered(box, obstacle):
        hit = box.intersected(obstacle)
        return hit.width() * hit.height()

    choices = []
    for right in (True, False):
        offset = 0 if right or single else child.width() + GAP
        for x in (panel.right() + GAP, panel.left() - width - GAP,
                  anchor.x() - offset - main.width() // 2):
            x = fit(x, screen.x(), screen.x() + screen.width() - width)
            for y in (panel.top(), anchor.y(), panel.top() - max(main.height(), child.height()) - GAP,
                      panel.bottom() + GAP):
                def card(left, size):
                    top = fit(y, screen.y(), screen.y() + screen.height() - size.height())
                    return QRect(QPoint(left, top), size)

                a = card(x + offset, main)
                b = card(x + (main.width() + GAP if right and not single else 0), child)
                score = (covered(a, pet) + covered(b, pet),
                         covered(a, panel) + covered(b, panel),
                         abs(a.center().x() - anchor.x()) + 2 * abs(a.y() - panel.top())
                         + abs(a.y() - b.y()))
                choices.append((score, a, b))
    _, a, b = min(choices, key=lambda value: value[0])
    return a, b, single


class Card(QScrollArea):
    def __init__(self, menu, rows, group=""):
        super().__init__(menu)
        self.setFrameShape(QFrame.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.NoFocus)
        self.viewport().setAutoFillBackground(False)
        content = QWidget()
        content.setObjectName("rows")
        self.setWidget(content)
        content.setAutoFillBackground(False)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        self.buttons = []
        self.arrows = []
        self.back = None
        if group:
            self.back = QPushButton(icon("back"), "  " + group)
            self.back.setFixedHeight(32)
            self.back.setCursor(Qt.PointingHandCursor)
            self.back.setAccessibleName("返回主菜单")
            self.back.clicked.connect(menu.collapse)
            layout.addWidget(self.back)
            self.back.hide()
        for title, glyph, command in rows:
            if not command:
                section = QLabel(title)
                section.setFixedHeight(25)
                layout.addWidget(section)
                continue
            if command == "同步时间":
                rule = QFrame()
                rule.setFixedHeight(1)
                rule.setStyleSheet("background:#e3edf9; margin:0 7px;")
                layout.addWidget(rule)
            item = QPushButton(icon(glyph, "#4277bd"), "  " + title)
            item.setFixedHeight(32 if group else 36)
            item.setIconSize(QSize(17, 17))
            item.setCursor(Qt.PointingHandCursor)
            item.setAccessibleName(title)
            item.clicked.connect(lambda checked=False, key=command: menu.choose(key))
            item.installEventFilter(menu)
            if command in GROUPS:
                arrow = QLabel(item)
                arrow.setObjectName("arrow")
                arrow.setAttribute(Qt.WA_TransparentForMouseEvents)
                arrow.setFixedSize(15, 15)
                self.arrows.append(arrow)
            menu.items[command] = item
            self.buttons.append(item)
            layout.addWidget(item)
        self.natural = QSize(164 if group else 152, layout.sizeHint().height() + 16)
        self.hide()

    def place(self, box, single, left):
        if self.back is not None:
            self.back.setVisible(single)
        self.setGeometry(box.adjusted(8, 8, -8, -8))
        for arrow in self.arrows:
            arrow.setPixmap(icon("back" if left else "next", "#6892c5").pixmap(15, 15))
            arrow.move(self.width() - 24, 10)
        self.verticalScrollBar().setValue(0)
        self.show()


class ChatMenu(QWidget):
    def __init__(self, panel):
        super().__init__(panel, Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint
                         | Qt.WindowStaysOnTopHint)
        self.panel = panel
        self.pet_bounds = QRect
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet(STYLE)
        self.items = {}
        self.group = ""
        self.main = Card(self, MAIN)
        self.groups = {name: Card(self, rows, name) for name, rows in GROUPS.items()}
        self.fade = QPropertyAnimation(self, b"windowOpacity", self)
        self.fade.setDuration(105)
        self.fade.setStartValue(.4)
        self.fade.setEndValue(1.)

    def popup(self):
        button = self.panel.more
        anchor = button.mapToGlobal(QPoint(button.width() // 2, button.height()))
        screen = QGuiApplication.screenAt(anchor) or button.screen()
        self.first, self.second, self.single = placement(
            screen.availableGeometry(), self.panel.frameGeometry(), self.pet_bounds(), anchor,
            self.main.natural, self.groups["查看"].natural)
        self.setAttribute(Qt.WA_NoMouseReplay, False)
        self.arrange("")
        self.show()
        self.main.buttons[0].setFocus(Qt.PopupFocusReason)
        if QApplication.platformName() == "windows":
            self.fade.start()

    def arrange(self, group):
        self.group = group
        self.boxes = [] if group and self.single else [self.first]
        for name, card in self.groups.items():
            card.hide()
            item = self.items[name]
            item.setProperty("expanded", group == name)
            item.style().unpolish(item)
            item.style().polish(item)
        if group:
            child = self.groups[group]
            box = QRect(self.second)
            box.setHeight(min(box.height(), child.natural.height() + (34 if self.single else 0)))
            if box.height() < self.second.height():
                box.moveTop(min(self.first.top(), self.second.bottom() - box.height() + 1))
            self.boxes.append(box)
        outer = self.boxes[0].united(self.boxes[-1]).adjusted(-MARGIN, -MARGIN, MARGIN, MARGIN)
        self.setGeometry(outer)
        self.boxes = [box.translated(-outer.topLeft()) for box in self.boxes]
        if group and self.single:
            self.main.hide()
        else:
            self.main.place(self.boxes[0], False, self.second.x() < self.first.x())
        if group:
            child.place(self.boxes[-1], self.single, False)
            child.buttons[0].setFocus(Qt.PopupFocusReason)
        self.update()

    def collapse(self):
        if not self.group:
            self.hide()
            return
        item = self.items[self.group]
        self.arrange("")
        item.setFocus(Qt.PopupFocusReason)

    def choose(self, command):
        if command in GROUPS:
            if self.group == command:
                self.collapse()
            else:
                self.arrange(command)
            return
        self.hide()
        if command == "设置":
            self.panel.settings_requested.emit()
        elif command == "随便逛逛":
            self.panel.explore_requested.emit()
        elif command == "本地翻唱":
            self.panel.cover_requested.emit("")
        else:
            self.panel.send(command)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.KeyPress:
            key = event.key()
            if key in (Qt.Key_Return, Qt.Key_Enter):
                watched.click()
                return True
            if key in (Qt.Key_Up, Qt.Key_Down):
                buttons = (self.main.buttons if watched in self.main.buttons
                           else self.groups[self.group].buttons)
                step = 1 if key == Qt.Key_Down else -1
                buttons[(buttons.index(watched) + step) % len(buttons)].setFocus(Qt.TabFocusReason)
                return True
            if key == Qt.Key_Right and watched in self.main.buttons[:2]:
                self.arrange(watched.accessibleName())
                return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Escape, Qt.Key_Left):
            self.collapse()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event):
        if not any(box.contains(event.position().toPoint()) for box in self.boxes):
            self.setAttribute(Qt.WA_NoMouseReplay)
            self.hide()
        else:
            super().mousePressEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        for box in self.boxes:
            rect = QRectF(box)
            for width in range(2, 16, 2):
                p.setPen(QPen(QColor(25, 61, 110, 5), width))
                p.drawRoundedRect(rect.translated(0, 2), 15, 15)
            p.setPen(QPen(QColor("#d4e4f7"), 1))
            p.setBrush(QColor("#fcfdff"))
            p.drawRoundedRect(rect, 15, 15)
            p.setBrush(Qt.NoBrush)
        p.end()
