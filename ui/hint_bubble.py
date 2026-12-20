"""Doro 的头顶气泡，使用立绘上方原有的空间。"""
from PySide6.QtCore import QPointF, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget


def _font(size):
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(size)
    return font


def _wrap(text, width):
    """先尝试一行。需要两行时，优先在停顿处换行，尽量让两行一样长。"""
    for size in (14, 13):
        font = _font(size)
        if QFontMetricsF(font).horizontalAdvance(text) <= min(196, width - 36):
            return font, (text,)

    for size, padding in ((13, 34), (12, 20)):
        font = _font(size)
        metrics = QFontMetricsF(font)
        limit = width - padding
        choices = []
        for i in range(1, len(text)):
            a, b = text[:i].rstrip(), text[i:].lstrip()
            if not a or not b:
                continue
            left, right = metrics.horizontalAdvance(a), metrics.horizontalAdvance(b)
            if max(left, right) > limit:
                continue
            score = abs(left - right)
            if a.endswith(("，", "、", "。", "！", "？", "～", ",")):
                score -= size * 3
            if b[0] in "（(":
                score -= size * 5
            if b[0] in "，。、！？…～,.!?）)" or a[-1] in "（(":
                score += width
            if ("(" in a and ")" in b) or ("（" in a and "）" in b):
                score += width * 2
            choices.append((score, (a, b)))
        if choices:
            score, lines = min(choices, key=lambda pair: pair[0])
            if score < width or size == 12:
                return font, lines

    # 预留给超出操作短句长度的系统提示，避免第三行挤到立绘上。
    end = len(text) // 2
    return font, tuple(metrics.elidedText(s, Qt.ElideRight, limit) for s in (text[:end], text[end:]))


def _outline(rect):
    """圆角边线和略向左弯的小尾巴连成一笔。"""
    x, y, w, h = rect.getRect()
    r = min(h / 2, 15)
    mid = rect.center().x()
    path = QPainterPath(QPointF(x + r, y))
    path.lineTo(x + w - r, y)
    path.arcTo(x + w - 2 * r, y, 2 * r, 2 * r, 90, -90)
    path.lineTo(x + w, y + h - r)
    path.arcTo(x + w - 2 * r, y + h - 2 * r, 2 * r, 2 * r, 0, -90)
    path.lineTo(mid + 8, y + h)
    path.cubicTo(mid + 4, y + h, mid + 3, 46, mid - 4, 46)
    path.quadTo(mid - 5, 46, mid - 4, 44.5)
    path.quadTo(mid - 1, y + h, mid - 6, y + h)
    path.lineTo(x + r, y + h)
    path.arcTo(x, y + h - 2 * r, 2 * r, 2 * r, -90, -90)
    path.lineTo(x, y + r)
    path.arcTo(x, y, 2 * r, 2 * r, 180, -90)
    path.closeSubpath()
    return path


def _bow(p, x, y):
    """发饰上的小蝴蝶结。"""
    p.save()
    p.translate(x, y)
    p.rotate(-16)
    for side in (-1, 1):
        p.save()
        p.scale(side, 1)
        loop = QPainterPath(QPointF(0, 0))
        loop.cubicTo(7, -6, 9, -6, 9, 1)
        loop.cubicTo(9, 6, 5, 4, 0, 1)
        loop.closeSubpath()
        p.setPen(QPen(QColor("#fffaff"), 3))
        p.setBrush(QColor("#ffb8d1"))
        p.drawPath(loop)
        p.setPen(QPen(QColor("#b66991"), 1))
        p.drawPath(loop)
        p.drawLine(QPointF(2, 0), QPointF(5, -.6))
        p.restore()
    p.setPen(QPen(QColor("#b66991"), 1))
    p.setBrush(QColor("#ffdae5"))
    p.drawEllipse(QPointF(0, 0), 2.3, 2.5)
    p.restore()


def _sparkle(p, x, y):
    path = QPainterPath(QPointF(x, y - 5))
    for dx, dy in ((4, 0), (0, 5), (-4, 0), (0, -5)):
        path.quadTo(x, y, x + dx, y + dy)
    p.setBrush(QColor("#80abea"))
    p.setPen(QPen(QColor("#ffffff"), 1))
    p.drawPath(path)
    p.drawEllipse(QPointF(x - 5.5, y - 3.5), 1.6, 1.6)


class HintBubble(QWidget):
    """跟随桌宠，点击和拖动交给原来的桌宠窗口处理。"""
    def __init__(self, pet):
        super().__init__(pet)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.hide()
        self.text = ""
        self.action = None
        self.animation = QVariantAnimation(self)
        self.animation.setDuration(5200)
        self.animation.setKeyValues([(0, 0.), (.035, 1.), (.95, 1.), (1, 0.)])
        self.animation.valueChanged.connect(lambda _: self.update())
        self.animation.finished.connect(lambda: self.show_text(""))

    def show_text(self, text, action=None):
        self.animation.stop()
        self.text = text
        self.action = action
        if not text:
            self.hide()
            return
        self.arrange()
        self.show()
        self.animation.start()

    def hit(self, point):
        """透明留白不算点中气泡。鼠标事件仍由 Doro 窗口接收，保留拖动。"""
        if not self.isVisible() or not self.text:
            return False
        local = QPointF(point) - QPointF(self.pos())
        if self.outline.contains(local):
            return True
        return self.decorate and QRectF(self.body.left() - 3, self.body.top() - 3, 20, 14).contains(local)

    def arrange(self):
        self.setFixedSize(self.parentWidget().width(), 48)
        if not self.text:
            return
        self.ink, self.lines = _wrap(self.text, self.width())
        metrics = QFontMetricsF(self.ink)
        widest = max(metrics.horizontalAdvance(s) for s in self.lines)
        two = len(self.lines) == 2
        width = min(self.width() - 8, max(76, widest + (42 if two else 36)))
        self.decorate = width - widest >= (34 if two else 28)
        self.body = QRectF((self.width() - width) / 2, 4 if two else 8, width, 37 if two else 32)
        self.outline = _outline(self.body)
        self.update()

    def paintEvent(self, event):
        if not self.text:
            return
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        alpha = self.animation.currentValue()
        p.setOpacity(alpha)
        p.translate(0, (1 - alpha) * 1.5)
        rect = self.body
        for radius in (4, 2, 1):
            shadow = QPen(QColor(38, 53, 108, 14), radius)
            shadow.setJoinStyle(Qt.RoundJoin)
            p.setPen(shadow)
            p.drawPath(self.outline.translated(0, 1))
        wash = QLinearGradient(rect.topLeft(), rect.bottomRight())
        wash.setColorAt(0, QColor("#ffeaf3"))
        wash.setColorAt(.42, QColor("#fffbff"))
        wash.setColorAt(1, QColor("#e2f3ff"))
        p.setBrush(wash)
        p.setPen(QPen(QColor("#abbce6"), 1.2))
        p.drawPath(self.outline)
        if self.decorate:
            _bow(p, rect.left() + 7, rect.top() + 4)
            _sparkle(p, rect.right() - 5, rect.top() + 8)
        p.setPen(QColor("#293b68"))
        p.setFont(self.ink)
        for i, line in enumerate(self.lines):
            offset = (i - (len(self.lines) - 1) / 2) * 16
            p.drawText(rect.translated(0, offset), Qt.AlignCenter | Qt.TextSingleLine, line)
        p.end()
