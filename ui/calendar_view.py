"""相处日历：按用户发送日期回看跨对话片段，并可定位到那一轮原文。"""
from calendar import monthrange
from datetime import date

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from character.identity import NAME
from memory.calendar_index import UNKNOWN_DATE, locate, snapshot_from_file
from time_system.network_clock import beijing_now
from ui.chat_widgets import Bubble
from ui.info_pages import InfoPage, caption, more_button

STYLE = """
QPushButton#calendarDay {background:#ffffff; border:1px solid #e1ecfa; border-radius:10px;
                         color:#274368; font-size:13px;}
QPushButton#calendarDay:hover {background:#eaf4ff; border-color:#a9c9f5; color:#175ac3;}
QPushButton#calendarDay:checked {background:#3474ea; border-color:#3474ea; color:#ffffff;
                                 font-weight:bold;}
QPushButton#calendarDay[today="true"] {border-color:#7fb0f5;}
QPushButton#calendarDay:checked[today="true"] {border-color:#3474ea;}
QPushButton#calendarEntry {background:#ffffff; border:1px solid #dbe9fb; border-radius:14px;}
QPushButton#calendarEntry:hover {background:#eef6ff; border-color:#a9c8f2;}
QPushButton#unknownDate {color:#315f99; background:#f8fbff; border:1px solid #dbe9fb;
                          border-radius:14px; padding:7px 14px; font-size:12px;}
QPushButton#unknownDate:hover {background:#e1eeff;}
"""


class CalendarView(InfoPage):
    PAGE = 40

    def __init__(self, panel):
        super().__init__(panel, "相处日历", "history")
        self.setStyleSheet(STYLE)
        self.scroll.setAccessibleName("相处日历")
        self.data = None
        self.history_file = None
        self.today = beijing_now().date()
        self.view_month = None
        self.selected_date = None
        self.view = "calendar"
        self.current_turn = None
        self._notice = ""
        self._entries = []
        self._shown = 0
        self.more = None
        self.toolbar = QWidget()
        row = QHBoxLayout(self.toolbar)
        row.setContentsMargins(1, 3, 1, 0)
        row.setSpacing(6)
        self.previous_button = more_button("‹", self.previous_month)
        self.previous_button.setAccessibleName("上个月")
        self.previous_button.setToolTip("上个月")
        row.addWidget(self.previous_button)
        self.month_label = caption("", "#274368", 14, True)
        self.month_label.setAlignment(Qt.AlignCenter)
        self.month_label.setAccessibleName("当前月份")
        row.addWidget(self.month_label, 1)
        self.next_button = more_button("›", self.next_month)
        self.next_button.setAccessibleName("下个月")
        self.next_button.setToolTip("下个月")
        row.addWidget(self.next_button)
        self.today_button = more_button("回到今天", self.back_to_today)
        self.today_button.setAccessibleName("回到今天")
        row.addWidget(self.today_button)
        self.layout().insertWidget(1, self.toolbar)
        self.toolbar.hide()
        self.rows.setContentsMargins(1, 4, 5, 5)
        self.rows.setSpacing(8)

    def clear(self, keep=None):
        super().clear()
        self.data = None
        self.history_file = None
        self.view = "calendar"
        self.view_month = None
        self.selected_date = None
        self.current_turn = None
        self._notice = ""
        self._entries = []
        self._shown = 0
        self.more = None
        self.toolbar.hide()
        self._set_heading("相处日历", "返回聊天 (Esc)")

    def _set_heading(self, title, back_tip):
        self.heading.setText(title)
        self.setAccessibleName(title)
        self.back.setAccessibleName(back_tip)
        self.back.setToolTip(back_tip)

    def display(self, data, keyword=""):
        self.clear()
        if data is None:
            self.show_empty("暂时无法读取相处日历")
            return
        source = data if isinstance(data, dict) else {}
        today_text = source.get("today")
        try:
            self.today = date.fromisoformat(today_text) if isinstance(today_text, str) else beijing_now().date()
        except ValueError:
            self.today = beijing_now().date()
        days = source.get("days") if isinstance(source.get("days"), dict) else {}
        unknown = source.get("unknown") if isinstance(source.get("unknown"), list) else []
        history_file = source.get("history_file")
        self.history_file = str(history_file) if history_file else None
        self.data = {"today": self.today.isoformat(), "days": days, "unknown": unknown}
        if self.history_file:
            self.data["history_file"] = self.history_file
        if self.view_month is None:
            self.view_month = self.today.replace(day=1)
        if self.selected_date is None:
            self.selected_date = self.today.isoformat()
        self.show_empty("")
        self.render()

    def render(self):
        super().clear()
        self.more = None
        if self.data is None:
            self.toolbar.hide()
            self._set_heading("相处日历", "返回聊天 (Esc)")
            self.show_empty("暂时无法读取相处日历")
            return
        self.show_empty("")
        if self.view == "day":
            self._render_day()
        elif self.view == "turn":
            self._render_turn()
        else:
            self._render_calendar()

    def _render_calendar(self):
        self.view = "calendar"
        self.toolbar.show()
        self._set_heading("相处日历", "返回聊天 (Esc)")
        year, month = self.view_month.year, self.view_month.month
        self.month_label.setText(f"{year}年{month}月")
        grid = QWidget()
        layout = QGridLayout(grid)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(4)
        layout.setAlignment(Qt.AlignTop | Qt.AlignHCenter)
        for col, name in enumerate("一二三四五六日"):
            label = caption(name, "#6b84a6", 12, True)
            label.setAlignment(Qt.AlignCenter)
            layout.addWidget(label, 0, col)
        first_weekday, total = monthrange(year, month)
        row, col = 1, first_weekday
        for day in range(1, total + 1):
            iso = date(year, month, day).isoformat()
            count = len(self.data["days"].get(iso, []))
            btn = QPushButton(str(day))
            btn.setObjectName("calendarDay")
            btn.setFixedSize(38, 36)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setCheckable(True)
            btn.setChecked(iso == self.selected_date)
            btn.setProperty("date", iso)
            btn.setProperty("chats", count)
            btn.setProperty("today", iso == self.today.isoformat())
            hint = f"{year}年{month}月{day}日"
            btn.setToolTip(hint + (f" · {count} 轮聊天" if count else " · 没有聊天"))
            btn.setAccessibleName(f"{iso}，{count} 轮聊天" if count else iso)
            btn.clicked.connect(lambda checked=False, key=iso: self.open_day(key))
            if count:
                dot = QLabel(btn)
                dot.setFixedSize(6, 6)
                color = "#ffffff" if iso == self.selected_date else "#3474ea"
                dot.setStyleSheet(f"background:{color}; border-radius:3px;")
                dot.setAttribute(Qt.WA_TransparentForMouseEvents)
                dot.move(38 - 11, 36 - 11)
            layout.addWidget(btn, row, col)
            col += 1
            if col > 6:
                col = 0
                row += 1
        self.rows.addWidget(grid)
        unknown = self.data.get("unknown", [])
        if unknown:
            btn = QPushButton(f"{UNKNOWN_DATE} · {len(unknown)} 条")
            btn.setObjectName("unknownDate")
            btn.setCursor(Qt.PointingHandCursor)
            btn.setAccessibleName(UNKNOWN_DATE)
            btn.setToolTip("没有保存发送时间的旧记录")
            btn.clicked.connect(lambda checked=False: self.open_day(UNKNOWN_DATE))
            self.rows.addWidget(btn)
        if not self.data["days"] and not unknown:
            note = caption("还没有聊天记录，聊过天后会在这里留下日期。", "#6b84a6", 12)
            note.setWordWrap(True)
            note.setAlignment(Qt.AlignCenter)
            self.rows.addWidget(note)
        else:
            hint = caption("蓝点表示这一天聊过天，点一天查看当天片段。", "#6b84a6", 11)
            hint.setAlignment(Qt.AlignCenter)
            self.rows.addWidget(hint)

    def _day_title(self):
        if self.selected_date == UNKNOWN_DATE:
            return UNKNOWN_DATE
        try:
            day = date.fromisoformat(self.selected_date)
        except (TypeError, ValueError):
            return "相处日历"
        weekdays = "一二三四五六日"
        return f"{day.year}年{day.month}月{day.day}日 周{weekdays[day.weekday()]}"

    def _render_day(self):
        self.toolbar.hide()
        self._set_heading(self._day_title(), "返回日历 (Esc)")
        if self.selected_date == UNKNOWN_DATE:
            entries = list(self.data.get("unknown", []))
            empty_text = "没有日期未知的记录"
        else:
            entries = list(self.data.get("days", {}).get(self.selected_date, []))
            empty_text = "这一天没有聊天"
        if not entries:
            self.show_empty(self._notice or empty_text)
            return
        self.show_empty("")
        if self._notice:
            notice = caption(self._notice, "#56769f", 11)
            notice.setWordWrap(True)
            notice.setAlignment(Qt.AlignCenter)
            self.rows.addWidget(notice)
        if self.selected_date == UNKNOWN_DATE:
            tip = caption("这些旧记录没有保存发送时间，按对话顺序排列。", "#6b84a6", 11)
            tip.setAlignment(Qt.AlignCenter)
            self.rows.addWidget(tip)
        self._entries = entries
        self._shown = 0
        self.more = more_button("查看更多聊天片段", self.load_more)
        self.more.setAccessibleName("查看更多聊天片段")
        self.rows.addWidget(self.more, 0, Qt.AlignHCenter)
        self.load_more()

    def load_more(self):
        if self.data is None or self.view != "day" or self.more is None:
            return
        index = self.rows.indexOf(self.more)
        if index < 0:
            index = self.rows.count()
        chunk = self._entries[self._shown:self._shown + self.PAGE]
        for entry in chunk:
            widget = self._entry_button(entry)
            self.rows.insertWidget(index, widget)
            widget.show()
            index += 1
        self._shown += len(chunk)
        self.more.setVisible(self._shown < len(self._entries))

    def _entry_button(self, entry):
        width = max(240, self.width() - 52)
        btn = QPushButton()
        btn.setObjectName("calendarEntry")
        btn.setFixedWidth(width)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setProperty("session_id", entry["session"])
        btn.setProperty("turn_pos", entry["pos"])
        when = entry.get("time") or "时间未知"
        title = entry.get("title") or ""
        meta = f"{when} · {title}" if title else when
        lines = []
        if entry.get("user") is not None:
            lines.append("你：" + " ".join(entry["user"].split()))
        if entry.get("assistant") is not None:
            lines.append(f"{NAME}：" + " ".join(entry["assistant"].split()))
        if not lines:
            lines.append("（没有可显示的内容）")
        btn.setFixedHeight(max(58, 34 + 20 * len(lines) + 6))
        btn.setAccessibleName(" ".join([meta, *lines]))
        btn.setToolTip("点击查看这一轮的原文")
        meta_label = caption(meta, "#3f6497", 11, True)
        meta_label.setParent(btn)
        meta_label.setAttribute(Qt.WA_TransparentForMouseEvents)
        meta_label.ensurePolished()
        meta_label.setText(meta_label.fontMetrics().elidedText(meta, Qt.ElideRight, width - 28))
        meta_label.move(14, 9)
        y = 28
        for text in lines:
            label = caption("", "#274368", 12)
            label.setParent(btn)
            label.setAttribute(Qt.WA_TransparentForMouseEvents)
            label.ensurePolished()
            label.setText(label.fontMetrics().elidedText(text, Qt.ElideRight, width - 28))
            label.move(14, y)
            y += 20
        btn.clicked.connect(lambda checked=False, item=entry: self.open_turn(item))
        return btn

    def _source_error(self, message):
        """聊天文件不可用时清掉旧卡片，只显示提示，不碰当前对话和草稿。"""
        self.data = None
        self.view = "calendar"
        self.current_turn = None
        self._notice = ""
        self._entries = []
        self._shown = 0
        self.more = None
        self.toolbar.hide()
        super().clear()
        self._set_heading("相处日历", "返回聊天 (Esc)")
        self.show_empty(message)

    def _reload_source(self):
        """点开日历内容前，从实际聊天文件只读重新校验。"""
        if not self.history_file:
            return True
        try:
            data = snapshot_from_file(self.history_file)
        except (OSError, ValueError, RecursionError):
            self._source_error("暂时无法读取聊天记录，请检查文件是否被删除、移动或损坏。")
            return False
        self.data = data
        try:
            self.today = date.fromisoformat(data["today"])
        except (KeyError, TypeError, ValueError):
            pass
        return True

    def open_turn(self, entry):
        if self.data is None or not isinstance(entry, dict):
            return
        if not self._reload_source():
            return
        fresh = locate(self.data, entry.get("session"), entry.get("pos"))
        if fresh is None:
            self._notice = "这条聊天记录已不存在或已被删除。"
            self.current_turn = None
            self.view = "day"
            self.render()
            return
        self._notice = ""
        self.current_turn = fresh
        self.view = "turn"
        self.render()

    def _render_turn(self):
        self.toolbar.hide()
        self._set_heading("对话原文", "返回当天记录 (Esc)")
        entry = self.current_turn
        if entry is None:
            self.view = "day"
            self._render_day()
            return
        day = entry.get("date") or UNKNOWN_DATE
        when = entry.get("time") or ""
        title = entry.get("title") or ""
        header_text = " ".join(part for part in (day, when) if part)
        if title:
            header_text += f" · {title}"
        content = QWidget()
        box = QVBoxLayout(content)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(6)
        header = caption(header_text, "#3f6497", 12, True)
        header.setWordWrap(True)
        box.addWidget(header)
        user = entry.get("user")
        if user is not None:
            box.addWidget(Bubble(user, True, self.width() - 86), 0, Qt.AlignRight)
        reply = entry.get("assistant")
        if reply is not None:
            box.addWidget(Bubble(reply, False, self.width() - 86), 0, Qt.AlignLeft)
        box.addStretch(1)
        self.rows.addWidget(content, 0, Qt.AlignTop)

    def open_day(self, key):
        if self.data is None:
            return
        if not self._reload_source():
            return
        self._notice = ""
        self.selected_date = key
        self.view = "day"
        self.current_turn = None
        self.render()

    def _shift_month(self, delta):
        first = self.view_month or self.today.replace(day=1)
        number = first.year * 12 + (first.month - 1) + delta
        self.view_month = date(number // 12, number % 12 + 1, 1)
        self.selected_date = None
        self.view = "calendar"
        self.current_turn = None
        self._notice = ""
        if self.data is not None:
            self.render()

    def previous_month(self):
        self._shift_month(-1)

    def next_month(self):
        self._shift_month(1)

    def back_to_today(self):
        self.view_month = self.today.replace(day=1)
        self.selected_date = self.today.isoformat()
        self.view = "calendar"
        self.current_turn = None
        self._notice = ""
        if self.data is not None:
            self.render()

    def go_back(self):
        if self.view == "turn":
            self.view = "day"
            self.current_turn = None
            self.render()
        elif self.view == "day":
            self.view = "calendar"
            self.current_turn = None
            self._notice = ""
            self.render()
        else:
            super().go_back()
