"""在本地查找、修改和删除长期记忆。删除操作确认后立即生效。"""
from copy import deepcopy

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget)

from memory import long_term
from memory.conversations import load_book
from services import history_store, storage
from ui.info_pages import memory_stage
from ui.pet_ui import confirm_removal
from ui.settings import require_idle


class MemoryPage(QWidget):
    can_save = Signal(bool)

    def __init__(self, pet):
        super().__init__()
        self.pet = pet
        self.path = pet.settings.parent / storage.MEMORIES
        self.snapshot = long_term.load_memory(self.path)
        self.selected = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索长期记忆")
        self.search.setAccessibleName("搜索长期记忆")
        self.search.setClearButtonEnabled(True)
        row.addWidget(self.search, 1)
        self.count = QLabel()
        self.count.setObjectName("note")
        row.addWidget(self.count)
        layout.addLayout(row)
        self.list = QListWidget()
        self.list.setAccessibleName("选择要管理的记忆")
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setMinimumHeight(80)
        self.list.setMaximumHeight(164)
        layout.addWidget(self.list, 1)
        self.empty = QLabel()
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setObjectName("report")
        self.empty.setMinimumHeight(80)
        self.empty.setMaximumHeight(164)
        layout.addWidget(self.empty, 1)
        row = QHBoxLayout()
        row.addWidget(QLabel("修改记忆"))
        self.counter = QLabel()
        self.counter.setObjectName("note")
        row.addWidget(self.counter, 1)
        self.undo = QPushButton("还原")
        self.undo.setAutoDefault(False)
        self.undo.clicked.connect(self.restore)
        row.addWidget(self.undo)
        self.delete_button = self.removal_button("删除这条", clear_all=False)
        row.addWidget(self.delete_button)
        layout.addLayout(row)
        self.editor = QPlainTextEdit()
        self.editor.setFixedHeight(98)
        self.editor.setTabChangesFocus(True)
        self.editor.setAccessibleName("记忆内容")
        self.editor.setPlaceholderText("选中一条记忆后，在这里修改")
        layout.addWidget(self.editor)
        row = QHBoxLayout()
        self.tip = QLabel()
        self.tip.setWordWrap(True)
        self.tip.setObjectName("note")
        row.addWidget(self.tip, 1)
        self.clear_button = self.removal_button("清空全部记忆", clear_all=True)
        row.addWidget(self.clear_button)
        layout.addLayout(row)
        self.list.currentItemChanged.connect(self.choose)
        self.search.textChanged.connect(self.filter_items)
        self.editor.textChanged.connect(self.changed)
        self.filter_items("")

    def removal_button(self, title, *, clear_all):
        button = QPushButton(title)
        button.setObjectName("clear")
        button.setAutoDefault(False)
        button.clicked.connect(lambda: self.remove(clear_all=clear_all))
        return button

    def filter_items(self, keyword):
        # 清除旧行时 Qt 可能临时选中相邻项，新快照中这些旧索引已经失效。
        with QSignalBlocker(self.list):
            self.list.clear()
        items = self.snapshot["items"] if self.snapshot else []
        keyword = keyword.strip().casefold()
        for index, memory in enumerate(items):
            if keyword in memory["text"].casefold():
                stage = memory_stage(memory)
                prefix = f"【{stage}】" if stage else ""
                item = QListWidgetItem(prefix + " ".join(memory["text"].split()))
                item.setData(Qt.UserRole, index)
                self.list.addItem(item)
        count = self.list.count()
        self.count.setText(f"找到 {count} 条" if keyword else f"共 {count} 条")
        self.search.setEnabled(bool(items))
        self.list.setVisible(bool(count))
        self.empty.setVisible(not count)
        if count:
            self.list.setCurrentRow(0)
            return
        self.choose(None)
        if self.snapshot is None:
            self.empty.setText("无法读取长期记忆，原文件已保留。")
        elif items:
            self.empty.setText("没有匹配的记忆，试试其他关键词。")
        elif self.snapshot.get("clues"):
            self.empty.setText("还没有长期记忆。可点「清空全部记忆」移除暂存的待确认线索。")
        else:
            self.empty.setText("还没有长期记忆。和 Doro 聊天时可以说「记住 我喜欢看海」。")

    def choose(self, item):
        self.selected = self.snapshot["items"][item.data(Qt.UserRole)] if item else None
        self.editor.setEnabled(self.selected is not None)
        self.restore()

    def restore(self):
        self.editor.setPlainText(self.selected["text"] if self.selected else "")

    def changed(self):
        text = self.editor.toPlainText().strip()
        dirty = bool(self.selected and text != self.selected["text"])
        self.counter.setText(f"{len(text)} / 180" if self.selected else "")
        self.counter.setStyleSheet("color:#a83d42;" if len(text) > 180 else "")
        self.undo.setEnabled(dirty)
        # 一次只修改一条。防止搜索或切换选择时丢掉尚未保存的编辑。
        self.list.setEnabled(not dirty)
        available = bool(self.snapshot and self.snapshot["items"]) and not dirty
        self.search.setEnabled(available)
        self.delete_button.setEnabled(available and self.selected is not None)
        clues = bool(self.snapshot and self.snapshot.get("clues"))
        self.clear_button.setEnabled(available or (clues and not dirty))
        tip = ("先保存或还原这次修改，再管理其他记忆。" if dirty else
               "修改或删除后，旧聊天仍可查看，但不会再发给模型。")
        if clues and dirty:
            tip = "保存修改也会清空全部待确认线索。"
        self.tip.setText(tip)
        self.can_save.emit(dirty and 0 < len(text) <= 180)

    def cancel(self):
        pass  # 未保存的修改只存在于编辑框里。

    def prepare_update(self):
        require_idle(self.pet)
        try:
            book = load_book(history_store.active_path(self.path.parent))
        except (OSError, ValueError, RecursionError) as error:
            raise ValueError("无法核对聊天记录，记忆未修改。请检查当前保存位置。") from error
        # 对话文件保留，之后的模型请求不再携带修改或删除前的聊天。
        updated = deepcopy(self.snapshot)
        updated["start"] = max(book["next_pos"], updated["start"])
        return updated

    def persist(self, updated):
        # 二次确认窗口打开期间，其他程序有可能改过原文件。
        if long_term.load_memory(self.path) != self.snapshot:
            raise ValueError("记忆已变化或无法读取，请返回设置首页，重新打开长期记忆后再修改。")
        # 手动纠正或删除后，不能再从旧线索推导出刚才的判断。
        updated.pop("clues", None)
        updated.pop("last_check", None)
        if not long_term.save_memory(self.path, updated):
            raise ValueError("记忆没有保存，请检查磁盘空间和文件权限。")
        self.snapshot = updated
        from character import thoughts
        thoughts.clear(self.path.parent)
        self.pet.bubbles.clear(reset_habits=True)

    def save(self):
        if not self.selected:
            return False
        text = self.editor.toPlainText().strip()
        if text == self.selected["text"]:
            return False
        updated = self.prepare_update()
        changed, problem = long_term.remember(updated, text, updated["start"], number=self.selected["id"])
        if not changed:
            raise ValueError(problem or "没有可保存的修改。")
        self.persist(updated)
        return True

    def confirm_delete(self, preview, *, clear_all=False):
        return confirm_removal(self, preview, clear_all=clear_all)

    def remove(self, *, clear_all):
        if self.undo.isEnabled() or not self.snapshot:
            return
        target = self.selected
        total = len(self.snapshot["items"])
        clues = bool(self.snapshot.get("clues"))
        if clear_all:
            if not total and not clues:
                return
            hidden = total - self.list.count()
            preview = f"确定清空全部 {total} 条长期记忆吗？" if total else "确定清空全部待确认线索吗？"
            if hidden:
                preview += f"\n这也包括当前搜索结果中未显示的 {hidden} 条。"
        elif target:
            stage = memory_stage(target)
            label = f"{stage}的记忆" if stage else "长期记忆"
            preview = f"确定删除这条{label}吗？\n\n「{target['text']}」"
        else:
            return
        if clues and total:
            preview += "\n这也会清空全部待确认线索。"
        preview += "\n\n所有对话共享长期记忆。确认后立即生效，无法撤销。聊天记录会保留。"
        try:
            require_idle(self.pet)
            if not self.confirm_delete(preview, clear_all=clear_all):
                return
            updated = self.prepare_update()
            if clear_all:
                updated["items"].clear()
            else:
                updated["items"].remove(target)
            self.persist(updated)
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, "未能删除记忆", str(error))
            return

        if not updated["items"] and self.search.text():
            self.search.clear()  # 触发 filter_items，清空搜索词和编辑框。
        else:
            self.filter_items(self.search.text())
        action = "已清空全部长期记忆" if clear_all else "已删除这条记忆"
        if clues:
            action = action + "并清空全部待确认线索" if total else "已清空全部待确认线索"
        self.tip.setText(action + "。聊天记录已保留。")
