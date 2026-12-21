"""聊天背景。只保存裁剪过的本机副本，原图移动或删除不会影响已保存的背景。"""
import base64
import json
from copy import copy
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QImageReader, QPainter
from PySide6.QtWidgets import (QFileDialog, QGridLayout, QHBoxLayout, QLabel,
                               QMessageBox, QPushButton, QSlider, QVBoxLayout, QWidget)

from services import diagnostics, storage
from ui.pet_ui import paint_backdrop

FILENAME = "chat_background.json"
SIZE = QSize(708, 896)  # 聊天窗内框 354 × 448，按两倍尺寸保存。
MAX_BYTES = 24 * 1024 * 1024


def read_picture(path, *, saved=False):
    """先检查尺寸，按相机方向解码，再把居中部分画进空白画布以剔除文件元数据。"""
    if saved:
        data = base64.b64decode(path, validate=True)
    else:
        with Path(path).open("rb") as file:
            data = file.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("请选择不超过 24 MB 的图片。")
    buffer = QBuffer()
    buffer.setData(data)
    buffer.open(QIODevice.ReadOnly)
    reader = QImageReader(buffer)
    formats = (b"png",) if saved else (b"jpeg", b"png", b"webp")
    if bytes(reader.format()) not in formats:
        raise ValueError("请选择 PNG、JPG 或 WebP 图片。")
    size = reader.size()
    if size.isEmpty() or size.width() * size.height() > 32_000_000:
        raise ValueError("无法读取图片，或图片超过 3200 万像素。")
    if saved and size != SIZE:
        raise ValueError("保存的背景尺寸不正确。")
    reader.setAutoTransform(True)
    image = reader.read()
    if image.isNull():
        raise ValueError("无法打开这张图片，请更换文件。")
    if saved:
        return image
    width, height = image.width(), image.height()
    scale = min(width / SIZE.width(), height / SIZE.height())
    w, h = SIZE.width() * scale, SIZE.height() * scale
    canvas = QImage(SIZE, QImage.Format_ARGB32_Premultiplied)
    canvas.fill(Qt.transparent)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.SmoothPixmapTransform)
    painter.drawImage(QRectF(canvas.rect()), image, QRectF((width-w)/2, (height-h)/2, w, h))
    painter.end()
    return canvas


class Picture:
    def __init__(self, image, transparency=20, blur=0):
        self.image = image
        self.transparency = transparency
        self.set_blur(blur)

    def set_blur(self, blur):
        # 缩小后平滑放大来柔化细节。只在修改模糊程度时计算一次。
        self.blur = blur
        if blur:
            small = self.image.scaledToWidth(SIZE.width() // (1 + 2 * blur), Qt.SmoothTransformation)
            self.frame = small.scaled(SIZE, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        else:
            self.frame = self.image

    def to_dict(self):
        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        if not self.image.save(buffer, "PNG"):
            raise OSError("无法保存背景图片。")
        return {"png": bytes(buffer.data().toBase64()).decode("ascii"),
                "transparency": self.transparency, "blur": self.blur}


def load_background(panel, root):
    """损坏的背景只影响外观。保留原文件，允许重新选择或恢复默认。"""
    panel.background = None
    try:
        with (root / FILENAME).open("rb") as file:
            raw = file.read(4_000_001)
        if len(raw) > 4_000_000:
            raise ValueError
        values = json.loads(raw)
        if values != {}:
            transparency, blur = values["transparency"], values["blur"]
            if (type(transparency) is not int or not 0 <= transparency <= 100
                    or type(blur) is not int or not 0 <= blur <= 10):
                raise ValueError
            panel.background = Picture(read_picture(values["png"], saved=True), transparency, blur)
    except FileNotFoundError:
        pass
    except (OSError, KeyError, TypeError, ValueError, RecursionError) as error:
        diagnostics.record("config", error)
    panel.update()


class Preview(QWidget):
    """预览中仅绘制示意气泡，不读取聊天记录。"""
    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.setFixedSize(126, 160)
        self.setAccessibleName("聊天背景预览")

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        p.scale(self.width() / 354, self.height() / 448)
        paint_backdrop(p, QRectF(0, 0, 354, 448), self.panel.background)
        p.setPen(Qt.NoPen)
        p.drawPixmap(16, 12, 44, 44, self.panel.face.pixmap())
        p.setBrush(QColor("#476793"))
        p.drawRoundedRect(69, 21, 61, 10, 5, 5)
        p.setBrush(QColor("#87a1c5"))
        p.drawRoundedRect(69, 39, 41, 6, 3, 3)
        p.setBrush(QColor("#ffffff"))
        p.drawRoundedRect(16, 84, 152, 42, 14, 14)
        p.drawRoundedRect(16, 388, 322, 45, 22, 22)
        p.setBrush(QColor("#3474ea"))
        p.drawRoundedRect(225, 141, 113, 42, 14, 14)
        p.drawEllipse(298, 394, 34, 34)
        p.end()


class BackgroundPage(QWidget):
    def __init__(self, pet):
        super().__init__()
        self.panel = pet.panel
        self.path = pet.settings.parent / FILENAME
        self.saved = self.panel.background
        self.dirty = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        top = QHBoxLayout()
        top.setSpacing(22)
        self.preview = Preview(self.panel)
        top.addWidget(self.preview)
        actions = QVBoxLayout()
        actions.setSpacing(8)
        title = QLabel("聊天窗口预览")
        title.setStyleSheet("font-size:15px; font-weight:600; color:#193967;")
        actions.addWidget(title)
        tip = QLabel("PNG、JPG 或 WebP，最大 24 MB。\n图片会自动居中裁剪。")
        tip.setWordWrap(True)
        tip.setStyleSheet("font-size:12px; color:#506785;")
        actions.addWidget(tip)
        actions.addStretch()
        choose = QPushButton("选择图片…")
        choose.setAutoDefault(False)
        choose.setCursor(Qt.PointingHandCursor)
        choose.clicked.connect(self.choose)
        actions.addWidget(choose)
        restore = QPushButton("恢复默认背景")
        restore.setAutoDefault(False)
        restore.setCursor(Qt.PointingHandCursor)
        restore.clicked.connect(self.restore)
        actions.addWidget(restore)
        top.addLayout(actions, 1)
        layout.addLayout(top)
        controls = QGridLayout()
        controls.setVerticalSpacing(14)
        controls.setHorizontalSpacing(12)
        self.transparency = self.slider(controls, 0, "图片透明度", 100, "%")
        self.blur = self.slider(controls, 1, "模糊程度", 10, "")
        layout.addLayout(controls)
        layout.addStretch()
        note = QLabel("保存后会在本机保留一份背景副本。移动原图不影响显示。")
        note.setObjectName("note")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.set_picture(self.saved)

    def slider(self, grid, row, text, maximum, unit):
        slider = QSlider(Qt.Horizontal)
        slider.setRange(0, maximum)
        slider.setAccessibleName(text)
        slider.setStyleSheet("""
            QSlider {height:24px;}
            QSlider::handle:horizontal:disabled {border-color:#b5c7de;}
            QSlider::sub-page:horizontal:disabled {background:#c2d1e6;}
        """)
        output = QLabel()
        output.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        output.setFixedWidth(47)
        slider.valueChanged.connect(lambda value: output.setText(f"{value}{unit}"))
        output.setText(f"0{unit}")
        slider.valueChanged.connect(self.adjust)
        grid.addWidget(QLabel(text), row, 0)
        grid.addWidget(slider, row, 1)
        grid.addWidget(output, row, 2)
        return slider

    def choose(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择聊天背景", "", "图片 (*.png *.jpg *.jpeg *.webp)",
            options=QFileDialog.DontUseNativeDialog)
        if not path:
            return
        try:
            picture = Picture(read_picture(path))
        except (OSError, ValueError):
            QMessageBox.warning(self, "无法读取背景", "请选择可读取的 PNG、JPG 或 WebP 图片，最大 24 MB、3200 万像素。")
            return
        self.set_picture(picture)
        self.dirty = True

    def restore(self):
        self.set_picture(None)
        self.dirty = True

    def set_picture(self, picture):
        self.draft = None
        for slider, value in ((self.transparency, picture.transparency if picture else 0),
                              (self.blur, picture.blur if picture else 0)):
            slider.setEnabled(picture is not None)
            slider.setValue(value)
        self.draft = copy(picture)
        self.show_preview()

    def adjust(self):
        if self.draft is None:
            return
        self.draft.transparency = self.transparency.value()
        if self.draft.blur != self.blur.value():
            self.draft.set_blur(self.blur.value())
        self.dirty = True
        self.show_preview()

    def show_preview(self):
        self.panel.background = self.draft
        self.panel.update()
        self.preview.update()

    def save(self):
        if self.dirty:
            # 重新选同一张图、滑条调回原值也会触发预览，保存时比较最终效果。
            def appearance(picture):
                return (picture.transparency, picture.blur, picture.image) if picture else None

            changed = appearance(self.saved) != appearance(self.draft)
            storage.save_json(self.path, self.draft.to_dict() if self.draft else {})
            self.saved = copy(self.draft)
            self.dirty = False
            if changed:
                return "background"

    def cancel(self):
        self.set_picture(self.saved)
        self.dirty = False
