"""只缩放当前的桌宠。拖动时预览，保存时才写入设置。"""
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout, QWidget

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


class AppearancePage(QWidget):
    def __init__(self, pet):
        super().__init__()
        self.pet = pet
        self.original = pet.size_name
        self.start = pet.pos()
        self.anchor = self.start + QPoint(pet.width() // 2, pet.height())
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(13)
        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setStyleSheet("background:#edf5ff; border-radius:13px;")
        self.preview.setFixedHeight(166)
        layout.addWidget(self.preview)
        header = QHBoxLayout()
        header.addWidget(QLabel("桌宠缩放"))
        self.percent = QLabel()
        self.percent.setObjectName("value")
        header.addStretch()
        header.addWidget(self.percent)
        layout.addLayout(header)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setAccessibleName("桌宠大小百分比")
        self.slider.setRange(MINIMUM, MAXIMUM)
        self.slider.setValue(round(sprite_height(self.original) * 100 / SIZES["标准"]))
        self.render_size(self.slider.value())
        self.slider.valueChanged.connect(self.resize_pet)
        controls = QHBoxLayout()
        controls.addWidget(QLabel(f"{MINIMUM}%"))
        controls.addWidget(self.slider, 1)
        controls.addWidget(QLabel(f"{MAXIMUM}%"))
        layout.addLayout(controls)
        bottom = QHBoxLayout()
        tip = QLabel("拖动时，桌面上的 Doro 也会变化")
        tip.setObjectName("note")
        bottom.addWidget(tip, 1)
        reset = QPushButton("恢复默认")
        reset.clicked.connect(lambda: self.slider.setValue(100))
        bottom.addWidget(reset)
        layout.addLayout(bottom)

    def render_size(self, value):
        self.percent.setText(f"{value}%")
        self.preview.setPixmap(self.pet.art.scaledToHeight(value, Qt.SmoothTransformation))

    def resize_pet(self, value):
        self.render_size(value)
        self.pet.set_size(value, save=False)
        self.pet.move_with_panel(self.anchor - QPoint(self.pet.width() // 2, self.pet.height()))

    def cancel(self):
        self.pet.set_size(self.original, save=False)
        self.pet.move_with_panel(self.start)

    def save(self):
        if not self.pet.save_settings():
            raise OSError("无法保存桌宠大小。")
