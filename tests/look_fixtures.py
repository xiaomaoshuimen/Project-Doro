"""用透明底色块模拟旧版的三个形象，不读取用户素材。"""
import json
from base64 import b64decode

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QPainter


# 12 × 16，蓝色和红色矩形交替左右移动，每帧 80 毫秒。Qt 自带 GIF 解码器。
SWING_GIF = b64decode(
    "R0lGODlhDAAQAIEAAAAAACuf2etfY////yH/C05FVFNDQVBFMi4wAwEAAAAh+QQJ"
    "CAAAACwAAAAADAAQAAACG4SPqRjtzZ6LMlB5X56nwu5tn+FZYCWay8oCBQAh+QQJ"
    "CAAAACwAAAAADAAQAAACG4SPqSrtjd6LEp5qDRa0dvlNFxY6ZQZsy8oCBQA7"
)


def make_look_pack(root):
    pack = root / "characters" / "doro"
    pack.mkdir(parents=True)
    (pack / "swing.gif").write_bytes(SWING_GIF)
    for name, width, color in (("still.png", 42, "#ed9c2b"), ("four.png", 80, "#39b777")):
        art = QImage(width, 60, QImage.Format_ARGB32)
        art.fill(Qt.transparent)
        with QPainter(art) as painter:
            painter.fillRect(3, 3, width - 6, 54, QColor(color))
        if not art.save(str(pack / name)):
            raise OSError(f"测试图片写入失败 {name}")
    looks = [
        dict(id="doro", name="摇摆", file="swing.gif", crop=[.15, .079, .62]),
        dict(id="doro_still", name="歪头", file="still.png", crop=[.108, .098, .675]),
        dict(id="doro_four", name="四脚", file="four.png", crop=[.045, .09, .64], scale=.76),
    ]
    config = dict(version=1, name="Doro", looks=looks)
    (pack / "config.json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    return pack
