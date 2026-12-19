"""形象包只描述穿什么、怎么画。切换外观不会触及对话或人格。"""
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtGui import QImageReader, QPixmap


@dataclass(frozen=True)
class Look:
    key: str
    label: str
    path: Path | None
    crop: tuple
    scale: float = 1.0
    animated: bool = False
    avatar: Path | None = None
    icon: Path | None = None


def _local(path):
    # 文件、包目录及其根目录都不能通过软链接或 Windows 联接指向别处。
    return all(not p.is_symlink() and not p.is_junction()
               for p in (path, path.parent, path.parent.parent))


def _file(folder, name):
    # 只认包内的单个文件名，同时拒绝绝对路径、上级目录、URL 和数据流。
    if (isinstance(name, str) and re.fullmatch(r"[\w-][\w. -]{0,119}\.\w{3,4}", name)
            and not (os.name == "nt" and os.path.isreserved(name))):
        return folder / name


def _image(path, *, icon=False):
    """用 Qt 验证实际图片。读首帧之前限制文件、像素和动画帧数。"""
    invalid = QPixmap(), False
    if path is None:
        return invalid
    fmt = path.suffix[1:].lower()
    if fmt not in ("png", "webp", "gif") and not (icon and fmt == "ico"):
        return invalid
    try:
        if not _local(path) or not path.is_file() or path.stat().st_size > 16 * 1024 * 1024:
            return invalid
        reader = QImageReader(str(path), fmt.encode("ascii"))
        reader.setAutoDetectImageFormat(False)
        if not reader.canRead():
            return invalid
        if fmt == "ico" and 1 < reader.imageCount() <= 64:
            # 多尺寸图标用最大的清晰版本，头像和图标始终静止。
            widths = [(reader.size().width(), i) for i in range(reader.imageCount())
                      if reader.jumpToImage(i)]
            if widths:
                reader.jumpToImage(max(widths)[1])
        width, height = reader.size().toTuple()
        if not (0 < width <= 4096 and 0 < height <= 4096 and .25 <= width / height <= 4
                and width * height <= 8_000_000):
            return invalid
        frames = reader.imageCount() if reader.supportsAnimation() else 1
        if not 1 <= frames <= 300 or width * height * frames > 32_000_000:
            return invalid
        image = reader.read()
        if image.isNull() or image.size().toTuple() != (width, height):
            return invalid
        return QPixmap.fromImage(image), frames > 1
    except (OSError, ValueError, RuntimeError):
        return invalid


def _crop(values, art):
    """左、上分别按宽、高计算，正方形的边长按宽度计算。"""
    w, h = art.width(), art.height()
    if values is None:
        side = min(w, h)
        return (w - side) / (2 * w), (h - side) / (2 * h), side / w
    if not isinstance(values, (list, tuple)) or len(values) != 3:
        return None
    if not all(type(n) in (float, int) and 0 <= n <= 1 for n in values):
        return None
    left, top, side = values
    if side > 0 and left + side <= 1.000001 and top + side * w / h <= 1.000001:
        return tuple(values)


def load_art(look):
    """用户可能在启动后替换或移除了素材，切换时再次核对。"""
    art, animated = _image(look.path)
    if art.isNull() or animated != look.animated or not _crop(look.crop, art):
        return QPixmap()
    return art


def load_face(path):
    face, _ = _image(path)
    return face if face.width() == face.height() else QPixmap()


def load_icon(path):
    return _image(path, icon=True)[0]


def _title(name):
    return isinstance(name, str) and name.strip() and len(name) <= 32 and name.isprintable()


def _read_pack(folder):
    config = folder / "config.json"
    try:
        if not _local(config) or not config.is_file() or config.stat().st_size > 65536:
            return
        data = json.loads(config.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        return
    name, items = data.get("name"), data.get("looks")
    if not _title(name) or not isinstance(items, list) or len(items) > 64:
        return
    for item in items:
        if not isinstance(item, dict) or not _title(item.get("name")):
            continue
        key, scale = item.get("id"), item.get("scale", 1)
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key):
            continue
        if type(scale) not in (int, float) or not .5 <= scale <= 1.5:
            continue
        path = _file(folder, item.get("file"))
        art, animated = _image(path)
        if art.isNull():
            continue
        crop = _crop(item.get("crop"), art)
        if crop is None:
            continue
        avatar = _file(folder, item.get("avatar"))
        icon = _file(folder, item.get("icon"))
        yield Look(key, f"{name.strip()} · {item['name'].strip()}", path, crop, scale, animated,
                   avatar if not load_face(avatar).isNull() else None,
                   icon if not load_icon(icon).isNull() else None)


def discover(public_root, private_root):
    """同名 ID 优先采用内置包。已有的私人 Doro 包仍排在菜单开头。"""
    looks, preferred = {}, {}
    for root, first in ((public_root, "default"), (private_root, "doro")):
        try:
            root = Path(root)
            if root.is_symlink() or root.is_junction():
                continue
            folders = sorted(root.iterdir(), key=lambda p: (p.name != first, p.name))
        except OSError:
            continue
        for folder in folders:
            for look in _read_pack(folder):
                if look.key not in looks:
                    looks[look.key] = look
                    if first == "doro" and folder.name == "doro":
                        preferred[look.key] = look
    return preferred | looks
