"""独立的本机工具。人格档案只读，运行诊断和主动聊天授权不属于外观设置。"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QFormLayout,
                               QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit, QPushButton,
                               QVBoxLayout)

from character.identity import NAME
from character.personality import profile_text
from services import config, diagnostics
from ui.settings.window import STYLE


def show_profile(parent, avatar):
    box = QMessageBox(parent)
    box.setWindowTitle(f"{NAME} · 人格档案")
    box.setTextFormat(Qt.PlainText)
    box.setText(profile_text())
    box.setIconPixmap(avatar.scaled(48, 48, Qt.KeepAspectRatio, Qt.SmoothTransformation))
    box.addButton("收起", QMessageBox.AcceptRole)
    box.exec()
    box.deleteLater()


def confirm_proactive(parent, rules):
    box = QMessageBox(parent)
    box.setWindowTitle("主动聊天")
    box.setText(f"允许 {NAME} 在后台决定要不要主动找你吗？")
    box.setInformativeText(
        f"距上次聊天至少 {rules['min_interval_hours']} 小时，才会把上一轮对话的简短片段和 Doro 的心情描述发送给 DeepSeek。"
        f"选择沉默也可能产生费用。每天最多判断 {rules['daily_limit']} 次，"
        f"每日预估预算为 {rules['daily_budget']:.2f} 元。\n\n"
        f"北京时间 {rules['quiet_start']:02d}:00 至 {rules['quiet_end']:02d}:00、"
        "隐藏桌宠或暂停记忆时不发起判断。她可能冒个小气泡，或静默留一条消息。"
        "点开气泡不会额外请求模型。随时可在这里关闭。")
    allow = box.addButton("开启", QMessageBox.AcceptRole)
    cancel = box.addButton("取消", QMessageBox.RejectRole)
    box.setDefaultButton(cancel)
    box.exec()
    accepted = box.clickedButton() == allow
    box.deleteLater()
    return accepted


def note(text):
    label = QLabel(text)
    label.setObjectName("note")
    label.setWordWrap(True)
    return label


class DiagnosticsDialog(QDialog):
    def __init__(self, pet):
        super().__init__(pet)
        self.root = pet.settings.parent
        self.setWindowTitle(f"{NAME} · 运行诊断")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.setStyleSheet(STYLE)
        self.setFixedWidth(460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(15)
        title = QLabel("运行诊断")
        title.setObjectName("title")
        layout.addWidget(title)
        options = config.load_config(self.root)["diagnostics"]
        self.enabled = QCheckBox("保存本机运行日志")
        self.enabled.setChecked(options["logging_enabled"])
        layout.addWidget(self.enabled)
        form = QFormLayout()
        self.level = QComboBox()
        self.level.addItems(diagnostics.LEVELS)
        self.level.setCurrentText(options["level"])
        self.level.setEnabled(self.enabled.isChecked())
        self.enabled.toggled.connect(self.level.setEnabled)
        form.addRow("记录级别", self.level)
        layout.addLayout(form)
        self.report = note("")
        self.report.setObjectName("report")
        self.report.setTextFormat(Qt.PlainText)
        layout.addWidget(self.report)
        self.refresh_report()
        row = QHBoxLayout()
        row.setSpacing(8)
        for label, slot in (("查看日志", self.view_logs), ("复制诊断信息", self.copy_report),
                            ("清空日志", self.clear_logs)):
            button = QPushButton(label)
            button.setAutoDefault(False)
            if label == "清空日志":
                button.setObjectName("clear")
            button.clicked.connect(slot)
            row.addWidget(button)
        layout.addLayout(row)
        self.status = note("最多保留 3 个日志文件，每个约 1 MB。只记录程序事件和出错位置，不记录对话或密钥。")
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        save = QPushButton("保存")
        save.setObjectName("apply")
        save.clicked.connect(self.save)
        buttons.addWidget(save)
        layout.addLayout(buttons)

    def save(self):
        issues = []
        values = config.load_config(self.root, issues=issues)
        if issues:
            self.status.setText("配置读取异常，原文件已保留。请检查 data/config.json。")
            return
        values["diagnostics"] = {"logging_enabled": self.enabled.isChecked(), "level": self.level.currentText()}
        try:
            config.save_config(values, self.root)
        except (OSError, ValueError):
            self.status.setText("保存失败，请检查 data 文件夹的写入权限。")
            return
        self.accept()

    def refresh_report(self):
        self.report.setText(diagnostics.summary(self.root))

    def view_logs(self):
        lines, _, _, problem = diagnostics.inspect_logs(self.root)
        viewer = QDialog(self)
        viewer.setWindowTitle(f"{NAME} · 本地运行日志")
        viewer.resize(690, 430)
        layout = QVBoxLayout(viewer)
        layout.addWidget(note("日志读写异常，请检查 data/logs 目录。" if problem else
                              "按电脑本地时间显示最近 200 条事件。最新记录在下方。"))
        log = QPlainTextEdit()
        log.setReadOnly(True)
        log.setPlainText("\n".join(lines) or "暂无日志")
        layout.addWidget(log)
        ok = QPushButton("关闭")
        ok.clicked.connect(viewer.accept)
        layout.addWidget(ok, 0, Qt.AlignRight)
        viewer.show()
        log.verticalScrollBar().setValue(log.verticalScrollBar().maximum())
        viewer.exec()
        viewer.deleteLater()
        self.refresh_report()

    def copy_report(self):
        self.refresh_report()
        QApplication.clipboard().setText(self.report.text())
        self.status.setText("已复制诊断摘要，未复制完整日志。")

    def clear_logs(self):
        if QMessageBox.question(self, "清空运行日志",
                "确定立即清空本机运行日志和备份吗？无法撤销。聊天记录和长期记忆会保留。",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            diagnostics.clear(self.root)
            self.status.setText("运行日志已清空。")
        except OSError:
            self.status.setText("部分日志未能清空，请检查文件权限。")
        self.refresh_report()
