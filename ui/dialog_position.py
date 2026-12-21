"""优先在 Doro 身边寻找弹窗位置。所有矩形都使用屏幕逻辑坐标。"""
import sys

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox


GAP = 10


def _positions(start, span, length, intervals):
    # 沿一条轴移动时，重叠长度只在边缘相遇时改变斜率。
    # 同时考虑贴边和留白，窄缝里也能找到刚好放得下的位置。
    end = start + max(0, span - length)
    values = {start, end}
    for left, right in intervals:
        for value in (left - length - GAP, left - length, left, right - length, right, right + GAP):
            if start <= value <= end:
                values.add(value)
    return sorted(values)


def _separation(a, b):
    # QRect 的右边和下边包含最后一个像素。
    return (max(0, a.left() - b.right() - 1, b.left() - a.right() - 1),
            max(0, a.top() - b.bottom() - 1, b.top() - a.bottom() - 1))


def dialog_position(size: QSize, area: QRect, obstacles, anchor: QRect) -> QPoint:
    """优先保护桌宠、聊天窗，再保护上级弹窗。超出工作区的方向固定在起始边。"""
    blocks = [rect for rect in obstacles if rect is not None and rect.isValid()]
    if anchor.isValid() and anchor not in blocks:
        blocks.append(anchor)
    xs = _positions(area.x(), area.width(), size.width(), ((r.left(), r.right() + 1) for r in blocks))
    ys = _positions(area.y(), area.height(), size.height(), ((r.top(), r.bottom() + 1) for r in blocks))

    def score(box):
        overlaps = []
        margin = GAP
        for rect in blocks:
            hit = box.intersected(rect)
            overlaps.append(hit.width() * hit.height())
            margin = min(margin, max(_separation(box, rect)))
        dx, dy = _separation(box, anchor)
        # 同样近时优先左右。斜上方只碰到一角的窗口不算并排。
        side = (box.left() > anchor.right() or box.right() < anchor.left()) and (
            box.top() <= anchor.bottom() and box.bottom() >= anchor.top())
        alignment = abs(box.y() - anchor.y()) if side else abs(box.x() - anchor.x())
        # 近处能放下就不绕远。同在 10 像素内时才优先留足间隙。
        return overlaps, max(GAP, dx + dy), -margin, not side, alignment

    candidates = (QRect(QPoint(x, y), size) for x in xs for y in ys)
    return min(candidates, key=score).topLeft()


def settings_positions(size, area, pet, panel, others=()):
    """先保留聊天窗的位置。设置被挤远时，再试着把聊天窗挪到设置旁边。"""
    fixed = [pet, *others]
    normal = QRect(dialog_position(size, area, [pet, panel, *others], pet), size)
    distance = sum(_separation(normal, pet))
    blocked = normal.intersects(panel)
    if distance <= GAP and not blocked:
        return normal.topLeft(), panel.topLeft()

    near = QRect(dialog_position(size, area, fixed, pet), size)
    if sum(_separation(near, pet)) >= distance and not blocked:
        return normal.topLeft(), panel.topLeft()
    moved = QRect(dialog_position(panel.size(), area, [*fixed, near], near), panel.size())
    # 小屏幕上如果两窗放不下，沿用原来的避让规则。
    if (area.contains(near) and area.contains(moved) and not near.intersects(moved)
            and not any(rect.intersects(near) or rect.intersects(moved) for rect in fixed)):
        return near.topLeft(), moved.topLeft()
    return normal.topLeft(), panel.topLeft()


def place_dialog(dialog, pet):
    """同一层或嵌套的弹窗都靠近桌宠。桌宠收起时才跟随发起窗口。"""
    parent = dialog.parentWidget()
    owner = parent.window() if parent is not None else pet
    anchor = pet if pet.isVisible() and not pet.isMinimized() else owner
    area = anchor.screen().availableGeometry()
    windows = [pet, pet.panel, owner, *pet.findChildren(QDialog), *pet.panel.findChildren(QDialog)]
    obstacles = {w: w.frameGeometry() for w in dict.fromkeys(windows)
                 if w is not dialog and w.isVisible() and not w.isMinimized()
                 and w.frameGeometry().intersects(area)}
    frame = dialog.frameGeometry()
    if hasattr(dialog, "move_chat_aside") and pet in obstacles and pet.panel in obstacles:
        body = obstacles.pop(pet)
        chat = obstacles.pop(pet.panel)
        target, chat_target = settings_positions(frame.size(), area, body, chat, obstacles.values())
        if chat_target != chat.topLeft():
            dialog.move_chat_aside(chat_target)
    else:
        target = dialog_position(frame.size(), area, obstacles.values(), anchor.frameGeometry())
    if target != frame.topLeft():
        dialog.move(target)


def _ensure_visible(dialog):
    # Windows 隐藏启动时，首个普通对话框可能只有 Qt 认为已经显示。
    # 只恢复本次正在打开的窗口，绝不重新弹出已关闭或最小化的窗口。
    if sys.platform == "win32" and QApplication.platformName() == "windows":
        import ctypes
        hwnd = ctypes.c_void_p(int(dialog.winId()))
        user32 = ctypes.windll.user32
        if not user32.IsWindowVisible(hwnd):
            user32.ShowWindow(hwnd, 1)  # SW_SHOWNORMAL
    dialog.raise_()


class DialogPlacement(QObject):
    """统一处理 Doro 的对话框，不接管菜单、气泡或用户拖动。"""
    def __init__(self, pet):
        super().__init__(pet)
        self.pet = pet
        QApplication.instance().installEventFilter(self)

    def stop(self):
        QApplication.instance().removeEventFilter(self)

    def _belongs(self, dialog):
        parent = dialog.parentWidget()
        if parent is None:
            return isinstance(dialog, QMessageBox) and dialog.windowTitle().startswith(self.pet.windowTitle() + " · ")
        while parent is not None:
            if parent is self.pet or parent is self.pet.panel:
                return True
            parent = parent.parentWidget()
        return False

    def eventFilter(self, widget, event):
        if not isinstance(widget, QDialog):
            return False
        kind = event.type()
        if kind not in (QEvent.Polish, QEvent.Show, QEvent.Resize) or not self._belongs(widget):
            return False
        if kind == QEvent.Polish:
            if not widget.isVisible():
                widget.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        elif kind == QEvent.Show:
            place_dialog(widget, self.pet)
            # 此时原生窗口尚未完成首次显示，下一轮再核对实际边框和可见性。
            QTimer.singleShot(0, widget, lambda: self._shown(widget))
        elif widget.isVisible():
            place_dialog(widget, self.pet)
        return False

    def _shown(self, dialog):
        if not dialog.isVisible() or dialog.isMinimized():
            return
        place_dialog(dialog, self.pet)
        if QApplication.activeModalWidget() in (None, dialog):
            _ensure_visible(dialog)
