"""在用户确认后切换聊天记录目录，实际迁移由存储模块负责。"""
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                               QPushButton, QVBoxLayout, QWidget)

from services import history_store
from ui.settings import require_idle


class HistoryPage(QWidget):
    def __init__(self, pet):
        super().__init__()
        self.pet = pet
        self.root = pet.settings.parent
        self.current = self.target = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        title = QHBoxLayout()
        title.addWidget(QLabel("当前保存位置"), 1)
        size = QLabel()
        size.setObjectName("value")
        title.addWidget(size)
        layout.addLayout(title)
        self.address = QLineEdit()
        self.address.setAccessibleName("当前记录文件")
        self.address.setReadOnly(True)
        layout.addWidget(self.address)
        row = QHBoxLayout()
        choose = QPushButton("更改位置")
        choose.clicked.connect(self.choose)
        row.addWidget(choose)
        folder = QPushButton("打开文件夹")
        folder.clicked.connect(self.open_folder)
        row.addWidget(folder)
        row.addStretch()
        reset = QPushButton("恢复默认")
        reset.clicked.connect(lambda: self.select(self.root))
        row.addWidget(reset)
        layout.addLayout(row)
        self.pending = QLabel()
        self.pending.setObjectName("note")
        layout.addWidget(self.pending)
        self.destination = QLineEdit()
        self.destination.setReadOnly(True)
        self.destination.setAccessibleName("新保存位置")
        layout.addWidget(self.destination)
        tip = QLabel("更改位置会复制全部聊天记录，原文件仍会保留。长期记忆、性格和用量统计不受影响。")
        tip.setObjectName("note")
        tip.setWordWrap(True)
        layout.addWidget(tip)
        layout.addStretch()
        line = QWidget()
        line.setFixedHeight(1)
        line.setStyleSheet("background:#e4ecf8;")
        layout.addWidget(line)
        clear = QHBoxLayout()
        warning = QLabel("清空所有对话，保留长期记忆。")
        warning.setObjectName("note")
        warning.setWordWrap(True)
        clear.addWidget(warning, 1)
        self.clear_button = QPushButton("清空全部聊天记录")
        self.clear_button.setObjectName("clear")
        self.clear_button.setAutoDefault(False)
        self.clear_button.setEnabled(False)
        self.clear_button.clicked.connect(self.clear_history)
        clear.addWidget(self.clear_button)
        layout.addSpacing(5)
        layout.addLayout(clear)
        try:
            path = history_store.history_path(self.root)
            self.current = path.parent
            self.address.setText(str(path))
            self.address.setToolTip(str(path))
            self.address.setCursorPosition(0)
            active = history_store.active_path(self.root)
            self.select(self.current)
            count = active.stat().st_size if active.exists() else 0
            size.setText(f"{count:,} B" if count < 1024 else f"{count / 1024:,.1f} KB")
        except (OSError, ValueError):
            self.clear_button.setEnabled(False)
            self.pending.setText("找不到当前记录或位置配置有误，请检查原目录。")
            self.pending.setObjectName("warning")
            self.destination.hide()
            choose.setEnabled(False)
            reset.setEnabled(False)
            folder.setEnabled(self.current is not None)

    def open_folder(self):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.current))):
            QMessageBox.warning(self, "无法打开", "请检查保存目录是否可用。")

    def choose(self):
        folder = QFileDialog.getExistingDirectory(
            self, "选择聊天记录保存文件夹", str(self.target),
            options=QFileDialog.ShowDirsOnly | QFileDialog.DontUseNativeDialog)
        if folder:
            self.select(Path(folder))

    def select(self, folder):
        self.target = folder
        changed = self.target != self.current
        self.clear_button.setEnabled(not changed)
        self.clear_button.setToolTip("请先保存或取消位置变更" if changed else "只清空当前保存位置中的所有对话")
        self.pending.setText("保存后将使用" if changed else "选择本机文件夹后，点「保存」确认更改。")
        self.destination.setVisible(changed)
        self.destination.setText(str(folder / "history.json"))
        self.destination.setToolTip(self.destination.text())
        self.destination.setCursorPosition(0)

    def clear_history(self):
        try:
            require_idle(self.pet)
            if self.target != self.current or history_store.active_path(self.root).parent != self.current:
                raise ValueError("保存位置发生了变化，请核对后重新打开聊天记录设置。")
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "暂时无法清空", str(error))
            return
        # 交给现有聊天线程生成删除预览、等用户确认，再同时更新文件和内存里的记录。
        self.pet.clear_from_settings(self.window())

    def cancel(self):
        # 选择文件夹仅更新本页，用户确认后才会写入。
        pass

    def save(self):
        if self.target == self.current:
            return
        require_idle(self.pet)
        answer = QMessageBox.question(
            self, "确认更改聊天记录位置",
            f"将全部聊天记录复制到以下文件夹，并让今后的聊天保存到这里吗？\n\n{self.target}\n\n"
            "原位置会保留一份副本。切回曾用目录时，其中未改动的旧记录会另存为备份。"
            "清空聊天不会删除这些副本。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return False
        history_store.relocate(self.root, self.target)
        self.pet.bubbles.clear(reset_habits=True)
