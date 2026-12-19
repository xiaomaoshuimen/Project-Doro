"""右键菜单中的大小滑块。移动时预览，松手后保存。"""
from PySide6.QtCore import QPoint, QSignalBlocker, Qt
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QPushButton, QSlider, QStyle, QStyleOptionSlider,
                               QVBoxLayout, QWidget, QWidgetAction)

# 保留旧档位对应的像素高度，让旧版设置可以原样打开。
SIZES = {"小巧": 152, "标准": 212, "大号": 282}
MINIMUM, MAXIMUM = 50, 150


def valid_size(value):
    if type(value) is int and MINIMUM <= value <= MAXIMUM:
        return value
    return value if isinstance(value, str) and value in SIZES else "标准"


def sprite_height(value):
    if value in SIZES:
        return SIZES[value]
    return round(SIZES["标准"] * value / 100)


class SizeSlider(QSlider):
    """点在轨道上也可以直接拖动，整次操作只在松开时提交。"""
    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return super().mousePressEvent(event)
        self.setFocus(Qt.MouseFocusReason)
        self.setSliderDown(True)
        self._seek(event)

    def mouseMoveEvent(self, event):
        if self.isSliderDown():
            self._seek(event)
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.isSliderDown():
            self._seek(event)
            self.setSliderDown(False)
        else:
            super().mouseReleaseEvent(event)

    def _seek(self, event):
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        handle = self.style().subControlRect(QStyle.CC_Slider, option, QStyle.SC_SliderHandle, self)
        pos = round(event.position().x()) - handle.width() // 2
        self.setValue(QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), pos,
                                                    self.width() - handle.width(), option.upsideDown))


class SizeControl(QWidget):
    def __init__(self, pet):
        super().__init__()
        self.pet = pet
        self.setFixedWidth(234)
        self.setAccessibleName("调整大小")
        self.setStyleSheet("""
            QLabel {font-size:12px; color:#60789b; background:transparent;}
            QLabel#title {font-size:14px; font-weight:600; color:#20385c;}
            QLabel#percent {font-size:14px; font-weight:600; color:#2061cb;
                            background:#eaf3ff; padding:3px 9px; border-radius:10px;}
            QSlider::groove:horizontal {height:6px; border-radius:3px; background:#e1ebf9;}
            QSlider::sub-page:horizontal {background:#4484ee; border-radius:3px;}
            QSlider::handle:horizontal {background:white; border:2px solid #3677e6;
                                       width:14px; margin:-6px 0; border-radius:9px;}
            QPushButton {color:#245fc2; background:#eff5ff; border:0; border-radius:9px;
                         font-size:13px; padding:6px 12px;}
            QPushButton:hover, QPushButton:focus {background:#dceaff;}
            QPushButton:disabled {color:#7d90ae; background:#f2f6fb;}
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 9)
        layout.setSpacing(5)
        header = QHBoxLayout()
        title = QLabel("调整大小")
        title.setObjectName("title")
        header.addWidget(title)
        header.addStretch()
        self.percent = QLabel()
        self.percent.setObjectName("percent")
        header.addWidget(self.percent)
        layout.addLayout(header)
        self.slider = SizeSlider(Qt.Horizontal)
        self.slider.setRange(MINIMUM, MAXIMUM)
        self.slider.setAccessibleName("桌宠大小百分比")
        self.slider.setCursor(Qt.PointingHandCursor)
        self.slider.setFixedHeight(26)
        layout.addWidget(self.slider)
        scale = QHBoxLayout()
        scale.addWidget(QLabel(f"{MINIMUM}%"))
        scale.addStretch()
        scale.addWidget(QLabel(f"{MAXIMUM}%"))
        layout.addLayout(scale)
        layout.addSpacing(4)
        self.reset = QPushButton("恢复默认")
        self.reset.setCursor(Qt.PointingHandCursor)
        self.reset.clicked.connect(lambda: self.slider.setValue(100))
        layout.addWidget(self.reset)
        self.setFocusProxy(self.slider)
        self.refresh()
        self.slider.valueChanged.connect(self.preview)
        self.slider.sliderReleased.connect(self.commit)

    def refresh(self):
        self.original = self.pet.size_name
        self.start = self.pet.pos()
        self.anchor = self.start + QPoint(self.pet.width() // 2, self.pet.height())
        self.saved = round(sprite_height(self.original) * 100 / SIZES["标准"])
        with QSignalBlocker(self.slider):
            self.slider.setSliderDown(False)
            self.slider.setValue(self.saved)
        self.show_value(self.saved)

    def show_value(self, value):
        self.percent.setText(f"{value}%")
        self.reset.setEnabled(value != 100)

    def preview(self, value):
        self.show_value(value)
        # 滑回起点时保留旧档位名称，避免百分比取整带来位置偏移。
        self.pet.set_size(self.original if value == self.saved else value, save=False)
        self.pet.move_with_panel(self.anchor - QPoint(self.pet.width() // 2, self.pet.height()))
        if not self.slider.isSliderDown():  # 键盘、滚轮和恢复默认
            self.commit()

    def commit(self):
        change = self.slider.value() - self.saved
        if not change:
            return
        if not self.pet.save_settings():
            self.rollback()
            return
        self.refresh()
        self.pet.react("larger" if change > 0 else "smaller")

    def rollback(self):
        if self.slider.value() != self.saved:
            self.pet.set_size(self.original, save=False)
            self.pet.move_with_panel(self.start)
        self.refresh()


def install_size_control(menu, pet):
    control = SizeControl(pet)
    action = QWidgetAction(menu)
    action.setDefaultWidget(control)
    menu.addAction(action)
    menu.aboutToShow.connect(control.refresh)
    menu.aboutToHide.connect(control.rollback)
