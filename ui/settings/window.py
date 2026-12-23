"""设置中心只负责导航、保存和取消。每一页都以桌宠为参数，独立管理自己的预览。"""
from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QLabel, QMessageBox,
                               QPushButton, QVBoxLayout, QWidget)

from character.identity import NAME
from services import diagnostics
from ui.onboarding import IntroDialog
from ui.settings.awareness import AwarenessPage
from ui.settings.background import BackgroundPage
from ui.settings.cloud import CloudPage
from ui.settings.history import HistoryPage
from ui.settings.memory import MemoryPage

# 标题、说明、图标名、页面。未来添加项目时在这里登记。
MODULES = (
    ("聊天背景", "选择聊天窗口的背景图片", "image", BackgroundPage),
    ("聊天记录", "设置启动时的对话、保存位置或清空记录", "folder", HistoryPage),
    ("长期记忆", "查找、修改或删除 Doro 记住的事情", "memory", MemoryPage),
    ("云端显卡", "配置优云智算 API，测试翻唱连接", "cloud", CloudPage),
    ("桌面感知", "判断忙闲，了解你的兴趣和临时需要", "awareness", AwarenessPage),
)

STYLE = """
QDialog {background:#f3f7ff;}
QLabel, QCheckBox {color:#213d68; font-size:14px; background:transparent;}
QLabel#title {font-size:20px; font-weight:600; color:#152f57;}
QLabel#note {color:#576d8c; font-size:13px;}
QLabel#report {background:white; padding:12px; border-radius:11px; font-size:13px;}
QLabel#value {font-size:16px; color:#245cc4; font-weight:600;}
QLabel#warning {color:#a24426; font-size:13px;}
QPlainTextEdit, QComboBox, QLineEdit {color:#193967; background:white; border:1px solid #d1dff5;
                                   border-radius:8px; padding:7px; font-size:14px;}
QListWidget {background:#f5f8ff; color:#193967; border:1px solid #dfebff; border-radius:10px;
             padding:4px; font-size:14px; outline:none;}
QListWidget::item {padding:7px 9px; border-radius:6px;}
QListWidget::item:hover {background:#e8f0ff;}
QListWidget::item:selected {background:#dbe9ff; color:#134faa;}
QListWidget::item:disabled:!selected {color:#7184a1;}
QListWidget QScrollBar:vertical, QPlainTextEdit QScrollBar:vertical {
    width:7px; background:transparent; margin:3px 0;}
QScrollBar::handle:vertical {background:#bbcfeb; border-radius:3px; min-height:18px;}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {height:0;}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {background:transparent;}
QCheckBox {spacing:8px;}
QFrame#card {background:white; border:1px solid #dce6f7; border-radius:18px;}
QPushButton {background:white; border:1px solid #cbdaf1; border-radius:11px; color:#275290;
             min-height:35px; padding:0 14px; font-size:14px;}
QPushButton:hover {background:#eaf2ff;}
QPushButton:focus {border:1px solid #3973da;}
QPushButton:disabled {color:#8594a9; background:#e8edf5;}
QPushButton#apply {background:#2864d7; color:white; border:0; font-weight:600; padding:0 25px;}
QPushButton#apply:hover {background:#1c53b9;}
QPushButton#apply:disabled {background:#91add9;}
QPushButton#clear {color:#a83d42; border-color:#f3cecf;}
QPushButton#clear:hover {background:#fff2f1;}
QPushButton#clear:disabled {background:#f5f7fb; color:#889cbb; border-color:#e1e8f3;}
QPushButton#row {min-height:82px; background:white; border:1px solid #dfe9fa; border-radius:16px; padding:0;}
QPushButton#row:hover, QPushButton#row:focus {background:#f9fbff; border-color:#85aff5;}
QPushButton#row:pressed {background:#e5effe;}
QSlider::groove:horizontal {height:6px; border-radius:3px; background:#e2ebfa;}
QSlider::sub-page:horizontal {background:#4682e9; border-radius:3px;}
QSlider::handle:horizontal {background:white; border:2px solid #3973da; border-radius:9px;
                              width:14px; height:14px; margin:-6px 0;}
"""


def glyph(kind):
    """用矢量线条画小图标，避免依赖电脑是否安装了表情字体。"""
    colors = {"image": ("#e5efff", "#3167ca"),
              "folder": ("#e0f6f3", "#187e78"), "memory": ("#ffebef", "#c34a69"),
              "cloud": ("#eeeaff", "#7053c3"), "awareness": ("#fff2d9", "#ae6818")}
    bg, fg = colors.get(kind, ("#e8effc", "#52709e"))
    icon = QPixmap(88, 88)
    icon.fill(Qt.transparent)
    icon.setDevicePixelRatio(2)
    p = QPainter(icon)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(bg))
    p.drawRoundedRect(QRectF(0, 0, 44, 44), 13, 13)
    p.setPen(QPen(QColor(fg), 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(Qt.NoBrush)
    if kind == "image":
        p.drawRoundedRect(QRectF(12, 13, 20, 18), 3, 3)
        p.drawEllipse(QPointF(18, 18), 1.5, 1.5)
        p.drawPolyline([QPointF(13, 27), QPointF(18, 23), QPointF(21, 26),
                        QPointF(26, 20), QPointF(32, 26)])
    elif kind == "folder":
        p.drawPolyline([QPointF(11, 19), QPointF(11, 14), QPointF(19, 14),
                        QPointF(22, 17), QPointF(31, 17), QPointF(31, 20)])
        p.drawRoundedRect(QRectF(11, 19, 22, 12), 2.5, 2.5)
    elif kind == "cloud":
        path = QPainterPath(QPointF(15, 29))
        path.cubicTo(7, 29, 6, 18, 14, 17)
        path.cubicTo(16, 7, 30, 9, 30, 18)
        path.cubicTo(38, 19, 37, 29, 30, 29)
        path.closeSubpath()
        p.drawPath(path)
        p.drawPolyline([QPointF(18, 22), QPointF(22, 18), QPointF(26, 22)])
        p.drawLine(22, 18, 22, 26)
    elif kind == "awareness":
        p.drawRoundedRect(QRectF(11, 12, 22, 16), 3, 3)
        p.drawLine(18, 33, 26, 33)
        p.drawLine(22, 28, 22, 33)
        p.drawPolyline([QPointF(15, 21), QPointF(19, 21), QPointF(22, 17),
                        QPointF(25, 23), QPointF(27, 20), QPointF(30, 20)])
    elif kind == "memory":
        heart = QPainterPath(QPointF(22, 32))
        heart.cubicTo(4, 21, 15, 7, 22, 16)
        heart.cubicTo(29, 7, 40, 21, 22, 32)
        p.drawPath(heart)
    p.end()
    return icon


def module_button(title, detail, kind):
    button = QPushButton()
    button.setObjectName("row")
    button.setAccessibleName(title)
    button.setAccessibleDescription(detail)
    button.setAutoDefault(False)
    button.setCursor(Qt.PointingHandCursor)
    row = QHBoxLayout(button)
    row.setContentsMargins(18, 10, 20, 10)
    row.setSpacing(15)
    art = QLabel()
    art.setPixmap(glyph(kind))
    row.addWidget(art)
    text = QVBoxLayout()
    text.setSpacing(3)
    text.setAlignment(Qt.AlignVCenter)
    heading = QLabel(title)
    heading.setStyleSheet("color:#1a355c; font-size:16px; font-weight:600;")
    text.addWidget(heading)
    description = QLabel(detail)
    description.setObjectName("note")
    text.addWidget(description)
    row.addLayout(text, 1)
    arrow = QLabel("›")
    arrow.setStyleSheet("color:#7990b3; font-size:24px;")
    row.addWidget(arrow)
    for label in button.findChildren(QLabel):
        label.setAttribute(Qt.WA_TransparentForMouseEvents)
    return button


class SettingsDialog(QDialog):
    def __init__(self, pet):
        super().__init__(pet)
        self.pet = pet
        self.page = None
        self._chat_origin = None
        self.setWindowTitle(f"{NAME} · 设置")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.setStyleSheet(STYLE)
        self.setFixedWidth(484)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(21, 18, 21, 21)
        layout.setSpacing(15)
        head = QHBoxLayout()
        head.setSpacing(12)
        self.face = QLabel()
        self.face.setPixmap(pet.panel.face.pixmap().scaled(44, 44, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        head.addWidget(self.face)
        self.back = QPushButton("‹  返回")
        self.back.setAutoDefault(False)
        self.back.clicked.connect(self.go_home)
        head.addWidget(self.back)
        self.title = QLabel()
        self.title.setObjectName("title")
        head.addWidget(self.title, 1)
        self.connection = QPushButton("模型连接")
        self.connection.setAutoDefault(False)
        self.connection.setCursor(Qt.PointingHandCursor)
        self.connection.clicked.connect(self.open_connection)
        head.addWidget(self.connection)
        layout.addLayout(head)
        self.home = QWidget()
        rows = QVBoxLayout(self.home)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(11)
        for title, detail, kind, factory in MODULES:
            row = module_button(title, detail, kind)
            row.clicked.connect(lambda checked=False, t=title, f=factory: self.open_page(t, f))
            rows.addWidget(row)
        layout.addWidget(self.home)
        self.card = QFrame()
        self.card.setObjectName("card")
        self.content = QVBoxLayout(self.card)
        self.content.setContentsMargins(18, 16, 18, 16)
        layout.addWidget(self.card)
        self.actions = QWidget()
        buttons = QHBoxLayout(self.actions)
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.addStretch()
        self.cancel_button = QPushButton("取消")
        self.cancel_button.clicked.connect(self.reject)
        buttons.addWidget(self.cancel_button)
        self.apply = QPushButton("保存")
        self.apply.setObjectName("apply")
        self.apply.clicked.connect(self.save)
        buttons.addWidget(self.apply)
        layout.addWidget(self.actions)
        self.go_home()

    def move_chat_aside(self, position):
        # 页面切换和首次显示都可能重新计算布局，只记第一次让位前的位置。
        if self._chat_origin is None:
            self._chat_origin = self.pet.panel.pos()
        self.pet.panel.move(position)

    def hideEvent(self, event):
        if self._chat_origin is not None and not event.spontaneous():
            origin, self._chat_origin = self._chat_origin, None
            panel = self.pet.panel
            area = self.pet.screen().availableGeometry()
            if area.contains(QRect(origin, panel.frameSize())):
                panel.move(origin)
            else:
                self.pet.place_panel(area)  # 显示器拔出或工作区缩小
        super().hideEvent(event)

    def resize_page(self):
        self.layout().activate()
        self.adjustSize()

    def go_home(self):
        if self.page:
            self.page.cancel()
            self.content.removeWidget(self.page)
            self.page.hide()
            self.page.deleteLater()
            self.page = None
        self.card.hide()
        self.actions.hide()
        self.back.hide()
        self.connection.show()
        self.face.show()
        self.home.show()
        self.title.setText(f"{NAME} 设置")
        self.resize_page()

    def open_connection(self):
        dialog = IntroDialog(self.pet, "connect", settings=self)
        if dialog.exec():
            self.accept()
            # 沿用聊天线程的重连流程，不把设置操作塞进聊天记录。
            self.pet.reconnecting = True
            self.pet.panel.dialogue.dispatch("重新连接")
        dialog.deleteLater()

    def open_page(self, title, factory):
        self.page = factory(self.pet)
        self.page.setMinimumHeight(304)
        self.content.addWidget(self.page)
        self.title.setText(title)
        self.home.hide()
        self.connection.hide()
        self.face.hide()
        self.back.show()
        self.card.show()
        self.actions.show()
        self.cancel_button.setText("关闭" if isinstance(self.page, MemoryPage) else "取消")
        self.apply.setText("保存")
        self.apply.setEnabled(True)
        if isinstance(self.page, CloudPage):
            self.page.can_save.connect(self.cloud_action)
            self.page.save_requested.connect(self.save)
            self.cloud_action(False)
            if self.page.stored:
                self.page.test.setFocus()
            else:
                self.page.identity.setFocus()
        elif isinstance(self.page, MemoryPage):
            self.apply.setEnabled(False)
            self.page.can_save.connect(self.apply.setEnabled)
            self.page.search.setFocus()
        self.resize_page()

    def cloud_action(self, enabled):
        self.apply.setText("保存密钥" if self.page.verified is not None else "验证并保存")
        self.apply.setEnabled(enabled)

    def save(self):
        if self.page is None:
            return
        try:
            result = self.page.save()
            if result is False:
                return
        except (ValueError, OSError) as error:
            diagnostics.record("config_save", error)
            problem = str(error) if isinstance(error, ValueError) else "请检查文件夹是否可用、磁盘空间和读写权限。"
            QMessageBox.warning(self, "设置没有保存", problem)
            return
        self.accept()
        # 背景页在实际变化时返回事件名。弹窗关闭后再交给桌宠决定是否回应。
        if isinstance(result, str):
            self.pet.react(result)
        elif isinstance(self.page, CloudPage):
            self.pet.notify("云端显卡密钥已保存")
        elif not isinstance(self.page, BackgroundPage):
            self.pet.notify("设置已保存")

    def reject(self):
        if self.pet.clearing_history is self:
            return  # 等聊天线程完成确认或写入，再允许关闭弹窗。
        if self.page:
            self.page.cancel()
        super().reject()
