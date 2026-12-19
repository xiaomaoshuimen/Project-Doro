"""聊天窗口内的信息页面。对话切换和删除交给聊天线程处理。"""
from decimal import Decimal

from PySide6.QtCore import Qt, QSize, QSignalBlocker, Signal
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu, QProgressBar,
                               QPushButton, QVBoxLayout, QWidget)

from core.turns import MEMORY_HELP
from ui.chat_widgets import Bubble, button, icon, message_scroll


def caption(text, color="#526e95", size=12, bold=False):
    label = QLabel()
    label.setTextFormat(Qt.PlainText)
    label.setText(text)
    label.setStyleSheet(f"color:{color}; font-size:{size}px; background:transparent;"
                        + ("font-weight:bold;" if bold else ""))
    return label


def more_button(text, action):
    item = QPushButton(text)
    item.setCursor(Qt.PointingHandCursor)
    item.setStyleSheet("QPushButton {color:#315f99; background:#f8fbff; border-radius:11px;"
                       "padding:5px 14px; font-size:12px;} QPushButton:hover {background:#e1eeff;}")
    item.clicked.connect(action)
    return item


class InfoPage(QWidget):
    PAGE = 40

    def __init__(self, panel, title, symbol):
        super().__init__()
        self.panel = panel
        self.setAccessibleName(title)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 17, 20, 19)
        layout.setSpacing(10)
        header = QHBoxLayout()
        self.back = button("back", "返回聊天 (Esc)")
        self.back.clicked.connect(self.go_back)
        header.addWidget(self.back)
        self.heading = caption(title, "#193967", 16, True)
        self.heading.setFixedHeight(44)
        self.heading.setAlignment(Qt.AlignCenter)
        header.addWidget(self.heading, 1)
        collapse = button("close", "收起聊天")
        collapse.clicked.connect(panel.hide)
        header.addWidget(collapse)
        layout.addLayout(header)

        self.placeholder = QWidget()
        blank = QVBoxLayout(self.placeholder)
        blank.setSpacing(10)
        mark = QLabel()
        mark.setPixmap(icon(symbol, "#83a3ce").pixmap(QSize(32, 32)))
        blank.addWidget(mark, 0, Qt.AlignCenter)
        self.empty = caption("", "#48658e", 14)
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setFixedWidth(280)
        blank.addWidget(self.empty, 0, Qt.AlignCenter)
        layout.addWidget(self.placeholder, 1, Qt.AlignCenter)
        self.scroll = message_scroll()
        self.rows = QVBoxLayout(self.scroll.widget())
        self.rows.setContentsMargins(1, 6, 5, 5)
        self.rows.setSpacing(10)
        self.rows.setAlignment(Qt.AlignTop)
        layout.addWidget(self.scroll, 1)

    def go_back(self):
        self.panel.close_page()

    def show_empty(self, text=""):
        self.empty.setText(text)
        self.placeholder.setVisible(bool(text))
        self.scroll.setVisible(not text)

    def clear(self, keep=None):
        for index in reversed(range(self.rows.count())):
            if self.rows.itemAt(index).widget() is keep:
                continue
            item = self.rows.takeAt(index).widget()
            item.hide()
            item.deleteLater()
        self.scroll.verticalScrollBar().setValue(0)


class HistoryView(InfoPage):
    """当前对话从最新的消息开始，向前翻时才创建更早的气泡。"""
    def __init__(self, panel):
        super().__init__(panel, "聊天记录", "history")
        self.records = []
        self.distance_from_end = 0
        self.scroll.verticalScrollBar().rangeChanged.connect(self.position_records)
        self.rows.setSpacing(12)
        self.earlier = more_button("查看更早的消息", self.load_earlier)
        self.rows.addWidget(self.earlier, 0, Qt.AlignHCenter)
        self.sessions = more_button("对话列表", lambda: panel.send("对话列表"))
        self.sessions.setIcon(icon("list", "#2259ad"))
        self.sessions.setIconSize(QSize(16, 16))
        self.sessions.setStyleSheet("QPushButton {color:#2259ad; background:#deecff; border-radius:15px;"
                                    "padding:8px 22px; font-size:13px;} QPushButton:hover {background:#c7e0ff;}")
        self.layout().addWidget(self.sessions, 0, Qt.AlignHCenter)

    def clear(self):
        self.records = []
        super().clear(keep=self.earlier)

    def display(self, records, keyword=""):
        if records is None:
            self.show_empty("暂时无法读取聊天记录")
            return
        self.records = records
        self.show_empty("" if records else "还没有聊天记录")
        self.start = len(records)
        if records:
            self.load_earlier()

    def position_records(self, minimum, maximum):
        # Qt 在气泡排版后才知道滚动范围。首次打开贴底，往前翻时保留一行上下文。
        if self.records:
            self.scroll.verticalScrollBar().setValue(max(minimum, maximum - self.distance_from_end))

    def load_earlier(self):
        bar = self.scroll.verticalScrollBar()
        self.distance_from_end = 0
        if self.start < len(self.records):
            self.distance_from_end = bar.maximum() - bar.value() + self.scroll.viewport().height() - 50
        stop = self.start
        self.start = max(0, stop - self.PAGE)
        self.earlier.setVisible(self.start > 0)
        for i in range(self.start, stop):
            record = self.records[i]
            mine = record["role"] == "user"
            bubble = Bubble(record["content"], mine, self.width() - 86)
            bubble.setToolTip(f"第 {i + 1} 条消息")
            self.rows.insertWidget(i - self.start + 1, bubble, 0, Qt.AlignRight if mine else Qt.AlignLeft)

        self.position_records(bar.minimum(), bar.maximum())


class MemoryView(InfoPage):
    def __init__(self, panel):
        super().__init__(panel, "长期记忆", "memory")
        self.items = []
        self.matches = []
        self.toolbar = QWidget()
        row = QHBoxLayout(self.toolbar)
        row.setContentsMargins(1, 7, 1, 0)
        self.search = QLineEdit()
        self.search.setAccessibleName("搜索长期记忆")
        self.search.setPlaceholderText("搜索记忆")
        self.search.setClearButtonEnabled(True)
        self.search.setStyleSheet("QLineEdit {color:#193967; background:white; font-size:13px;"
                                  "border:1px solid #cfdef5; border-radius:16px; padding:6px 12px;}"
                                  "QLineEdit:focus {border-color:#81aaf0;}")
        self.search.textChanged.connect(self.filter_items)
        row.addWidget(self.search, 1)
        self.mode = caption("")
        row.addWidget(self.mode)
        self.layout().insertWidget(1, self.toolbar)
        self.more = more_button("查看更多记忆", self.load_more)
        self.rows.addWidget(self.more, 0, Qt.AlignHCenter)
        self.help_button = button("help", "记忆帮助", "#3263a4")
        self.help_button.setIconSize(QSize(20, 20))
        self.help_button.setStyleSheet(
            "QPushButton {background:transparent; border:0; border-radius:16px;}"
            "QPushButton:hover, QPushButton:focus {background:#eff7ff;}")
        self.help_button.clicked.connect(self.show_help)
        corner = QHBoxLayout(self.heading)
        corner.setContentsMargins(0, 0, 0, 0)
        corner.addWidget(self.help_button, 0, Qt.AlignRight)
        self.help_page = message_scroll()
        self.help_page.setAccessibleName("记忆帮助")
        self.help_page.hide()
        self.layout().addWidget(self.help_page, 1)

    def show_help(self):
        """保留当前筛选结果和滚动位置，帮助页不经过聊天线程。"""
        if self.help_page.widget().layout() is None:
            rows = QVBoxLayout(self.help_page.widget())
            rows.setContentsMargins(1, 6, 5, 5)
            rows.setSpacing(10)
            rows.setAlignment(Qt.AlignTop)
            add_intro(rows, MEMORY_HELP["summary"])
            add_notes(rows, MEMORY_HELP)
        self.toolbar.hide()
        self.scroll.hide()
        self.placeholder.hide()
        self.help_button.hide()
        self.heading.setText("记忆帮助")
        self.setAccessibleName("记忆帮助")
        self.back.setAccessibleName("返回长期记忆 (Esc)")
        self.back.setToolTip(self.back.accessibleName())
        self.help_page.show()
        self.help_page.verticalScrollBar().setValue(0)
        self.back.setFocus()

    def close_help(self):
        self.help_page.hide()
        self.heading.setText("长期记忆")
        self.setAccessibleName("长期记忆")
        self.back.setAccessibleName("返回聊天 (Esc)")
        self.back.setToolTip(self.back.accessibleName())
        self.help_button.show()
        self.toolbar.setVisible(bool(self.items))
        self.show_empty(self.empty.text())

    def go_back(self):
        if self.help_page.isHidden():
            super().go_back()
        else:
            self.close_help()
            self.help_button.setFocus()

    def clear(self):
        if not self.help_page.isHidden():
            self.close_help()
        self.items = []
        self.matches = []
        with QSignalBlocker(self.search):
            self.search.clear()
        super().clear(keep=self.more)

    def display(self, data, keyword=""):
        self.toolbar.setVisible(bool(data and data["items"]))
        if not data or not data["items"]:
            self.show_empty("还没有长期记忆" if data else "暂时无法读取长期记忆")
            return
        self.items = data["items"]
        self.mode.setText({"自动": "自动记忆", "手动": "手动记忆", "暂停": "已暂停"}[data["mode"]])
        with QSignalBlocker(self.search):
            self.search.setText(keyword)
        self.filter_items(keyword)

    def filter_items(self, keyword):
        super().clear(keep=self.more)
        term = keyword.strip().casefold()
        self.matches = [m for m in reversed(self.items) if term in m["text"].casefold()]
        self.show_empty("" if self.matches else "没有匹配的记忆")
        self.load_more()

    def load_more(self):
        start = self.rows.count() - 1
        for item in self.matches[start:start + self.PAGE]:
            tile = QWidget()
            stack = QVBoxLayout(tile)
            stack.setContentsMargins(0, 0, 0, 0)
            stack.setSpacing(4)
            bubble = Bubble(item["text"], False, self.width() - 54)
            stack.addWidget(bubble, 0, Qt.AlignLeft)
            note = caption(f"  {item['kind']}  ·  {item['source']}  ·  {item['date']}", "#59769e", 11)
            stack.addWidget(note)
            self.rows.insertWidget(self.rows.count() - 1, tile, 0, Qt.AlignTop)
        self.more.setVisible(self.rows.count() - 1 < len(self.matches))


def card(color="white"):
    frame = QFrame()
    frame.setObjectName("card")
    frame.setStyleSheet(f"QFrame#card {{background:{color}; border-radius:17px;}}")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(17, 13, 17, 13)
    layout.setSpacing(7)
    return frame, layout


def badge(text, ink, tint):
    tag = caption(text, ink)
    tag.setStyleSheet(tag.styleSheet() + f"background:{tint}; border-radius:9px; padding:1px 8px;")
    return tag


def meter(name, value, fill, height=8):
    bar = QProgressBar()
    bar.setAccessibleName(name)
    bar.setRange(0, 100)
    bar.setValue(value)
    bar.setTextVisible(False)
    bar.setFixedHeight(height)
    radius = height // 2
    bar.setStyleSheet(f"QProgressBar {{border:0; background:#edf3fb; border-radius:{radius}px;}}"
                      f"QProgressBar::chunk {{background:{fill}; border-radius:{radius}px;}}")
    return bar


class NeedsView(InfoPage):
    """按需展示本次查询的快照，阶段与概括由本地需求模块提供。"""
    COLORS = {
        # 进度条、阶段文字和底色
        "正常": ("#679bec", "#365f9c", "#eaf2ff"),
        "渴望": ("#34ab9b", "#146f64", "#def6f1"),
        "受挫": ("#e49c58", "#8d531f", "#fff1df"),
        "适应": ("#9b87d9", "#634799", "#f1edff"),
    }

    def __init__(self, panel):
        super().__init__(panel, "当前需求", "memory")
        self.rows.setContentsMargins(1, 10, 5, 5)

    def need_row(self, name, value, stage):
        fill, ink, tint = self.COLORS[stage]
        row = QHBoxLayout()
        row.addWidget(caption(name, "#274368", 14, True))
        row.addWidget(badge(stage, ink, tint))
        row.addStretch()
        row.addWidget(caption(str(value), "#274368", 15, True))
        group = QVBoxLayout()
        group.setSpacing(5)
        group.addLayout(row)
        group.addWidget(meter(f"{name}需求，{stage}", value, fill))
        return group

    def display(self, data, keyword=""):
        if data is None:
            self.show_empty("暂时无法读取需求")
            return
        self.show_empty()
        summary, box = card("#deedff")
        line = QHBoxLayout()
        mark = QLabel()
        mark.setPixmap(icon("memory", "#356fc6").pixmap(QSize(18, 18)))
        line.addWidget(mark)
        text = caption(data["summary"], "#214f89", 14)
        text.setWordWrap(True)
        line.addWidget(text, 1)
        box.addLayout(line)
        self.rows.addWidget(summary)

        detail, box = card()
        box.setSpacing(17)
        for item in data["items"]:
            box.addLayout(self.need_row(item["name"], item["value"], item["stage"]))
        self.rows.addWidget(detail)
        self.rows.addWidget(caption("数值从 0 到 100，越高表示此刻的需求越强。"), 0, Qt.AlignHCenter)


def paragraph(text, color="#274368", size=13, bold=False):
    label = caption(text, color, size, bold)
    label.setWordWrap(True)
    return label


def add_intro(rows, text):
    summary, box = card("#deedff")
    box.addWidget(paragraph(text, "#214f89", 14))
    rows.addWidget(summary)


def add_notes(rows, data):
    for item in data["items"]:
        frame, box = card()
        box.setContentsMargins(17, 10, 17, 10)
        box.setSpacing(5)
        box.addWidget(paragraph(item["title"], "#215cb5", 14, True))
        box.addWidget(paragraph(item["text"]))
        rows.addWidget(frame)


class DetailsView(InfoPage):
    """一次展示一份只读快照，长说明自动换行。"""
    TITLES = {
        "interests": ("兴趣爱好", "interest"),
        "topics": ("关注话题", "topic"),
        "prices": ("模型价格", "price"),
        "mood": ("当前情绪", "mood"),
        "chat_help": ("对话帮助", "help"),
        "memory_help": ("记忆帮助", "help"),
    }

    def __init__(self, panel, name):
        super().__init__(panel, *self.TITLES[name])
        self.name = name
        self.scroll.setAccessibleName(self.heading.text())

    def display(self, data, keyword=""):
        self.clear()
        if self.name == "memory_help" and data is None:
            data = MEMORY_HELP
        if data is None:
            self.show_empty("暂时无法读取" + self.heading.text())
            return
        if not data["items"]:
            self.show_empty(data["summary"] or "暂无可显示的内容")
            return
        self.show_empty()
        if data["summary"]:
            add_intro(self.rows, data["summary"])
        if (self.name in ("chat_help", "memory_help")
                or any("\n" in item["text"] for item in data["items"])):
            add_notes(self.rows, data)
            return

        detail, box = card()
        box.setSpacing(8 if len(data["items"]) >= 10 else 12)
        for item in data["items"]:
            title, text = item["title"], item["text"]
            row = QHBoxLayout()
            row.setSpacing(12)
            label = caption(title, "#274368", 14, True)
            row.addWidget(label)
            if self.name == "mood":
                value = text.partition("/")[0].strip()
                if value.isdecimal() and len(value) <= 3 and int(value) <= 100:
                    row.addWidget(meter(f"{title}强度", int(value), "#6598ee"), 1)
                number = caption(text, "#25569d", 13)
                number.setMinimumWidth(66)
                number.setAlignment(Qt.AlignRight)
                row.addWidget(number)
            else:
                priced = self.name == "prices" and ("元" in text or "¥" in text)
                note = paragraph(text, "#215cb5" if priced else "#48658e", 13, priced)
                if len(text) > 18:
                    box.addLayout(row)
                    box.addWidget(note)
                    continue
                note.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                row.addWidget(note, 1)
            box.addLayout(row)
        self.rows.addWidget(detail)


class DecisionView(InfoPage):
    """展示最近一次选择，不因打开页面而重新评分。"""
    def __init__(self, panel):
        super().__init__(panel, "当前决策", "list")
        self.rows.setSpacing(8)

    def section(self, color="white"):
        frame, box = card(color)
        box.setContentsMargins(17, 9, 17, 9)
        box.setSpacing(5)
        self.rows.addWidget(frame)
        return box

    def display(self, data, keyword=""):
        if data is None:
            self.show_empty("暂时无法读取决策")
            return
        if not data.get("activity"):
            self.show_empty(data.get("summary") or "还没有做出选择")
            return
        self.show_empty()
        box = self.section("#deedff")
        line = QHBoxLayout()
        line.addWidget(caption(data["activity"], "#215cb5", 16, True))
        line.addStretch()
        if data["next"]:
            next_check = data["next"]
            if "评估" not in next_check:
                next_check = "下次评估  ·  " + next_check
            line.addWidget(caption(next_check, "#436796"))
        box.addLayout(line)
        box.addWidget(paragraph(data["summary"], "#214f89"))

        box = self.section()
        for name, key in (("契机", "trigger"), ("原因", "reason"), ("暂停", "paused")):
            if data[key]:
                line = QHBoxLayout()
                line.setSpacing(12)
                line.addWidget(caption(name, "#56769f", 13), 0, Qt.AlignTop)
                line.addWidget(paragraph(data[key]), 1)
                box.addLayout(line)
        if data["candidates"]:
            box = self.section()
            box.addWidget(caption("候选行为评分", "#274368", 13, True))
            for candidate in data["candidates"]:
                name, score = candidate["name"], candidate["score"]
                selected = name == data["activity"]
                ink = "#215cb5" if selected else "#45658f"
                fill = "#4884ea" if selected else "#a8c6f1"
                row = QHBoxLayout()
                label = caption(name, ink, 13, selected)
                label.setMinimumWidth(64)
                row.addWidget(label)
                row.addWidget(meter(f"{name}评分", score, fill, 6), 1)
                number = caption(str(score), ink, 13, selected)
                number.setMinimumWidth(28)
                number.setAlignment(Qt.AlignRight)
                row.addWidget(number)
                box.addLayout(row)
        if data["reflection"]:
            box = self.section("#e0f5f1")
            box.addWidget(caption("最近的感悟", "#146f64", 13, True))
            box.addWidget(paragraph(data["reflection"], "#245e5b"))


class IntentionsView(InfoPage):
    COLORS = {
        "临时念头": ("#146f64", "#def6f1"),
        "短期计划": ("#275da2", "#eaf2ff"),
        "长期目标": ("#634799", "#f1edff"),
    }

    def __init__(self, panel):
        super().__init__(panel, "当前意愿", "memory")

    def display(self, data, keyword=""):
        if data is None:
            self.show_empty("暂时无法读取意愿")
            return
        if not data["items"]:
            self.show_empty(data["summary"] or "暂时没有特别想做的事")
            return
        self.show_empty()
        summary, box = card("#deedff")
        box.addWidget(paragraph(data["summary"], "#214f89", 14))
        self.rows.addWidget(summary)
        for item in data["items"]:
            tile, box = card()
            line = QHBoxLayout()
            ink, tint = self.COLORS[item["kind"]]
            line.addWidget(badge(item["kind"], ink, tint))
            line.addWidget(caption(item["status"]))
            line.addStretch()
            line.addWidget(caption(f"意愿强度  {item['strength']}", ink))
            box.addLayout(line)
            box.addWidget(paragraph(item["title"], "#274368", 14, True))
            self.rows.addWidget(tile)


class StatsView(InfoPage):
    def __init__(self, panel):
        super().__init__(panel, "用量统计", "stats")

    def display(self, data, keyword=""):
        if not data or not data["rounds"]:
            self.show_empty("还没有用量记录" if data else "暂时无法读取用量统计")
            return
        self.show_empty()
        total = data["input"] + data["output"]
        cost = Decimal(data["cost"])
        amount = "¥" + f"{cost:,.8f}".rstrip("0").rstrip(".")
        if data["unpriced"] >= data["rounds"]:
            amount = "暂无估算"
        elif 0 < cost < Decimal("0.00000001"):
            amount = "低于 ¥0.00000001"
        summary, box = card("#3474ea")
        box.addWidget(caption("本机累计预估费用", "#ebf3ff", 13))
        box.addWidget(caption(amount, "#ffffff", 24, True))
        box.addWidget(caption(f"模型响应  {data['rounds']:,} 次", "#ebf3ff", 12))
        self.rows.addWidget(summary)

        detail, box = card()
        box.setSpacing(11)
        for name, value in (("合计 Token", total), ("输入", data["input"]), ("输出", data["output"])):
            row = QHBoxLayout()
            emphasis = name == "合计 Token"
            if not emphasis and total:
                dot = QLabel()
                dot.setFixedSize(9, 9)
                shade = "#3474ea" if name == "输入" else "#31ab9b"
                dot.setStyleSheet(f"background:{shade}; border-radius:4px;")
                row.addWidget(dot)
            row.addWidget(caption(name, "#274368", 14, emphasis))
            row.addStretch()
            number = f"{value:,}" if data["missing_usage"] < data["rounds"] else "暂无数据"
            row.addWidget(caption(number, "#245ac1" if emphasis else "#274368", 15, True))
            box.addLayout(row)
            if emphasis and total:
                meter = QHBoxLayout()
                meter.setSpacing(3)
                for key, shade in (("input", "#3474ea"), ("output", "#31ab9b")):
                    if data[key]:
                        segment = QFrame()
                        segment.setFixedHeight(6)
                        segment.setStyleSheet(f"background:{shade}; border-radius:3px;")
                        meter.addWidget(segment, max(1, round(1000 * data[key] / total)))
                box.addLayout(meter)
        self.rows.addWidget(detail)
        if data["unpriced"]:
            note = f"有 {data['unpriced']:,} 次响应未计入费用估算"
            if data["missing_usage"]:
                note += f"，其中 {data['missing_usage']:,} 次缺少用量数据"
            hint = caption(note + "。", "#885319")
            hint.setWordWrap(True)
            self.rows.addWidget(hint)
        self.rows.addWidget(caption("实际费用以平台账单为准"), 0, Qt.AlignHCenter)


class SessionsView(InfoPage):
    remove_requested = Signal(int)

    def __init__(self, panel):
        super().__init__(panel, "对话列表", "list")

    def display(self, sessions, keyword=""):
        if sessions is None:
            self.show_empty("暂时无法读取对话列表")
            return
        self.show_empty()
        for item in sessions:
            number = item["id"]
            title = item["title"]
            button = QPushButton()
            button.setProperty("session_id", number)
            button.setToolTip(f"对话编号 {number} · 右键可删除这段对话")
            button.setContextMenuPolicy(Qt.CustomContextMenu)
            button.customContextMenuRequested.connect(lambda pos, row=button: self.open_menu(row, pos))
            button.setCursor(Qt.PointingHandCursor)
            bg = "#d6e8ff" if item["active"] else "#ffffff"
            button.setStyleSheet(f"QPushButton {{background:{bg}; border-radius:15px; padding:0 14px 22px;"
                                 "color:#1d3a62; text-align:left; font-size:14px; font-weight:bold;}"
                                 "QPushButton:hover {background:#c7e0ff;}")
            button.setFixedHeight(68)
            button.setFixedWidth(self.width() - 48)
            button.ensurePolished()
            text = button.fontMetrics().elidedText(title, Qt.ElideRight, button.width() - 94)
            button.setText(text.replace("&", "&&"))
            if item["active"]:
                badge = caption("当前", "#2063c2", 12, True)
                badge.setParent(button)
                badge.move(button.width() - 44, 13)
                badge.setAttribute(Qt.WA_TransparentForMouseEvents)
            preview = caption("")
            preview.setParent(button)
            preview.ensurePolished()
            preview.setAttribute(Qt.WA_TransparentForMouseEvents)
            line = " ".join(item["last"].split()) or "还没有消息"
            preview.setText(preview.fontMetrics().elidedText(line, Qt.ElideRight, button.width() - 28))
            preview.move(14, 38)
            button.clicked.connect(lambda checked=False, n=number: self.choose(n))
            self.rows.addWidget(button)

    def choose(self, number):
        self.panel.close_page()
        self.panel.send(f"切换对话 {number}")

    def open_menu(self, button, pos):
        if not button.isVisible() or not button.isEnabled():
            return
        number = button.property("session_id")
        menu = QMenu(button)
        menu.setStyleSheet("""
            QMenu {background:white; border:1px solid #d5e2f3; padding:5px; color:#b62d47; font-size:14px;}
            QMenu::item {padding:8px 16px; border-radius:6px;}
            QMenu::item:selected {background:#ffedf1;}
        """)
        remove = menu.addAction("删除这段对话")
        remove.triggered.connect(lambda: self.remove_requested.emit(number))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(button.mapToGlobal(pos))
