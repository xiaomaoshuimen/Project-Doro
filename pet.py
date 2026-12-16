"""启动汐月桌宠。双击桌面快捷方式，或从项目目录运行 python pet.py。"""
import hashlib
import json
import math
import sys

from PySide6.QtCore import QPoint, QRectF, QTimer, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QIcon, QPainter, QPen, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon, QWidget

from pet_ui import ChatPanel, FLAGS, MENU_STYLE
from pet_worker import ChatWorker
from pricing import ROOT, save_json


ART = ROOT / "assets" / "xiyue.png"
SETTINGS = ROOT / "pet_settings.json"
SIZES = {"小巧": 152, "标准": 212, "大号": 282}


def clamp(point, size, area):
    """窗口即使在屏幕边缘也要留在工作区内，避免遮挡任务栏。"""
    x = max(area.x(), min(point.x(), area.x() + area.width() - size.width()))
    y = max(area.y(), min(point.y(), area.y() + area.height() - size.height()))
    return QPoint(x, y)


def read_settings(path):
    try:
        options = json.loads(path.read_text(encoding="utf-8"))
        return options if isinstance(options, dict) else {}
    except (OSError, ValueError):
        return {}


class Pet(QWidget):
    def __init__(self, worker, settings=SETTINGS):
        super().__init__(None, FLAGS)
        self.setWindowTitle("汐月")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setCursor(Qt.PointingHandCursor)
        self.art = QPixmap(str(ART))
        if self.art.isNull():
            raise FileNotFoundError(ART)
        self.settings = settings
        options = read_settings(settings)
        self.motion = options.get("motion", True) is not False
        self.drag_origin = None
        self.dragged = False
        self.panel = ChatPanel(self.art)
        self.tray = None
        self.phase = 0
        self.hint = ""
        self.hint_timer = QTimer(self)
        self.hint_timer.setSingleShot(True)
        self.hint_timer.timeout.connect(lambda: self.notify(""))
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self.tick)
        self.reset_after = False
        self.connected = False
        self.unread = False
        self.worker = worker
        self.worker.ready.connect(self.ready)
        self.worker.answered.connect(self.answered)
        self.worker.stopped.connect(self.stopped)
        self.worker.confirm.connect(self.confirm)
        self.panel.submitted.connect(self.worker.inbox.put)
        self.set_size(str(options.get("size")), save=False)
        xy = [options.get("x"), options.get("y")]
        if all(type(i) is int and abs(i) < 1000000 for i in xy) and QGuiApplication.screenAt(QPoint(*xy)):
            self.move_with_panel(QPoint(*xy))
        else:
            self.reset_position(save=False)

    def save_settings(self):
        try:
            save_json(self.settings, {"x": self.x(), "y": self.y(), "size": self.size_name,
                                      "motion": self.motion})
        except OSError:
            self.notify("暂时无法保存位置")

    def set_size(self, name, save=True):
        self.size_name = name if name in SIZES else "标准"
        base = self.pos() + QPoint(self.width() // 2, self.height())
        height = SIZES[self.size_name]
        width = round(height * self.art.width() / self.art.height())
        self.setFixedSize(max(166, width + 18), height + 60)
        # 预先缩放高分辨率原画，轻轻浮动时只需移动整幅图。
        self.sprite = self.art.scaledToHeight(height * 2, Qt.SmoothTransformation)
        self.sprite.setDevicePixelRatio(2)
        if save:
            self.move_with_panel(base - QPoint(self.width() // 2, self.height()))
            self.save_settings()
        self.update()

    def reset_position(self, save=True):
        area = QGuiApplication.primaryScreen().availableGeometry()
        self.move_with_panel(area.bottomRight() - QPoint(self.width()+28, self.height()+20))
        if save:
            self.save_settings()

    def move_with_panel(self, pos):
        center = pos + self.rect().center()
        screen = QGuiApplication.screenAt(center) or self.screen() or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        self.move(clamp(pos, self.size(), area))
        if self.panel.isVisible():
            self.place_panel(area)

    def place_panel(self, area):
        panel = self.panel
        panel.setFixedSize(min(364, area.width()), min(458, area.height()))
        x = self.x() - panel.width() - 3
        if x < area.left():
            x = self.x() + self.width() + 3
        y = self.y() + self.height() - panel.height() - 4
        panel.move(clamp(QPoint(x, y), panel.size(), area))

    def show_panel(self):
        self.unread = False
        self.notify("")
        self.show()
        self.place_panel(self.screen().availableGeometry())
        self.panel.show()
        self.panel.raise_()
        self.panel.activateWindow()
        self.panel.entry.setFocus()
        QTimer.singleShot(0, self.panel.show_latest)

    def toggle_panel(self):
        if self.panel.isVisible():
            self.panel.hide()
        else:
            self.show_panel()

    def notify(self, text):
        self.hint = text
        if text:
            self.hint_timer.start(5200)
        else:
            self.hint_timer.stop()
        self.update()

    def ready(self, opening, connected):
        self.connected = connected
        self.panel.add("我在呢，今天想聊点什么？")
        self.panel.add(opening)
        self.panel.set_state(self.status_text(), False)
        if not self.panel.isVisible():
            self.notify("点我聊天吧")

    def status_text(self):
        return "我在听" if self.connected else "本地模式"

    def answered(self, text):
        # 切换会话或确认删除后，不再把旧内容显示在同一个窗口里。
        if self.reset_after or text.startswith("当前对话 ["):
            self.panel.clear_messages()
        self.reset_after = False
        if text.startswith(("可以这样管理长期记忆", "聊天记录管理")):
            text = text.replace("再单独输入「确认删除」。其他输入取消。", "再在弹窗中确认删除。")
            text = text.replace("每次删除都要再次输入「确认删除」。其他输入取消。", "每次删除都要在弹窗中确认。")
        self.panel.add(text)
        self.panel.set_state(self.status_text(), False)
        if not self.panel.isVisible():
            self.unread = True
            self.notify("我回复啦")

    def confirm(self, preview):
        self.show_panel()
        confirmed = self.panel.confirm_delete(preview)
        self.reset_after = confirmed
        self.worker.inbox.put("确认删除" if confirmed else "")

    def stopped(self, problem):
        if not problem:
            QApplication.quit()
        else:
            self.panel.add(problem)
            self.panel.set_state("请重新启动", True)
            self.show_panel()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        mid = self.width() / 2
        bob = 3 * math.sin(self.phase) if self.motion else 0
        p.setPen(Qt.NoPen)
        for i in range(5):
            radius = mid * (0.39 + i * .045) - bob
            p.setBrush(QColor(20, 57, 101, 12))
            p.drawEllipse(QRectF(mid - radius, self.height() - 12 - i, radius * 2, 6 + i))
        p.drawPixmap(round(mid - self.sprite.width()/4), round(48+bob), self.sprite)
        if self.hint:
            font = QFont("Microsoft YaHei UI")
            font.setPixelSize(13)
            p.setFont(font)
            w = p.fontMetrics().horizontalAdvance(self.hint) + 30
            rect = QRectF(mid-w/2, 4, w, 32)
            p.setBrush(QColor(250, 253, 255, 248))
            p.setPen(QPen(QColor("#cde4ff"), 1))
            p.drawRoundedRect(rect, 16, 16)
            p.setPen(QColor("#244b80"))
            p.drawText(rect, Qt.AlignCenter, self.hint)
        if self.unread:
            p.setPen(QPen(QColor("white"), 2))
            p.setBrush(QColor("#3385ff"))
            p.drawEllipse(QRectF(self.width() - 34, 60, 13, 13))
        p.end()

    def tick(self):
        self.phase = (self.phase + .072) % math.tau
        self.update()

    def showEvent(self, event):
        if self.motion:
            self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        self.panel.hide()

    def toggle_motion(self):
        self.motion = not self.motion
        if self.motion and self.isVisible():
            self.timer.start()
        else:
            self.timer.stop()
        self.update()
        self.save_settings()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.drag_origin = event.globalPosition().toPoint()
            self.original_pos = self.pos()
            self.dragged = False

    def mouseMoveEvent(self, event):
        if self.drag_origin is None:
            return
        offset = event.globalPosition().toPoint() - self.drag_origin
        if self.dragged or offset.manhattanLength() >= QApplication.startDragDistance():
            self.dragged = True
            self.setCursor(Qt.ClosedHandCursor)
            self.move_with_panel(self.original_pos + offset)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.drag_origin is not None:
            self.drag_origin = None
            self.setCursor(Qt.PointingHandCursor)
            if self.dragged:
                self.save_settings()
            else:
                self.toggle_panel()

    def restore(self):
        self.show()
        self.move_with_panel(self.pos())
        self.raise_()

    def home(self):
        self.restore()
        self.reset_position()

    def make_menu(self):
        menu = QMenu(self)
        menu.setStyleSheet(MENU_STYLE)
        menu.addAction("和汐月聊天", self.show_panel)
        sizes = menu.addMenu("调整大小")
        for key in SIZES:
            action = sizes.addAction(key)
            action.setCheckable(True)
            action.setChecked(self.size_name == key)
            action.triggered.connect(lambda checked, name=key: self.set_size(name))
        menu.addAction("暂停浮动" if self.motion else "恢复浮动", self.toggle_motion)
        menu.addAction("回到右下角", self.home)
        if self.tray:
            menu.addAction("隐藏汐月" if self.isVisible() else "显示汐月", self.toggle_visible)
        menu.addSeparator()
        menu.addAction("退出汐月", QApplication.quit)
        return menu

    def toggle_visible(self):
        if self.isVisible():
            self.hide()
        else:
            self.restore()

    def contextMenuEvent(self, event):
        menu = self.make_menu()
        menu.exec(event.globalPos())
        menu.deleteLater()

    def install_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(QApplication.windowIcon(), self)
        self.tray.setToolTip("汐月 · 单击找回桌宠")
        self.tray.activated.connect(self.tray_clicked)
        self.tray.show()

    def tray_clicked(self, reason):
        if reason == QSystemTrayIcon.Trigger:
            self.restore()
        elif reason == QSystemTrayIcon.DoubleClick:
            self.show_panel()
        elif reason == QSystemTrayIcon.Context:
            from PySide6.QtGui import QCursor
            menu = self.make_menu()
            menu.exec(QCursor.pos())
            menu.deleteLater()

    def closeEvent(self, event):
        QApplication.quit()

    def shutdown(self):
        self.timer.stop()
        self.worker.stop()
        if self.tray:
            self.tray.hide()


def single_instance(app):
    """再次双击快捷方式时唤醒已有窗口，避免两个桌宠同时写入聊天记录。"""
    key = "Xiyue-" + hashlib.sha256(str(ROOT).casefold().encode()).hexdigest()[:16]
    socket = QLocalSocket()
    socket.connectToServer(key)
    if socket.waitForConnected(400):
        socket.disconnectFromServer()
        return None
    server = QLocalServer(app)
    server.setSocketOptions(QLocalServer.UserAccessOption)
    if not server.listen(key):
        raise RuntimeError("无法创建本地桌宠通信通道")
    return server


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("汐月")
    app.setFont(QFont("Microsoft YaHei UI", 10))
    app.setStyle("Fusion")
    app.setWindowIcon(QIcon(str(ROOT / "assets" / "xiyue.ico")))
    try:
        server = single_instance(app)
        if server is None:
            return 0
        pet = Pet(ChatWorker())
    except (FileNotFoundError, RuntimeError) as error:
        QMessageBox.warning(None, "汐月启动失败", str(error))
        return 1

    def wake_up():
        while server.hasPendingConnections():
            server.nextPendingConnection().deleteLater()
        pet.show_panel()

    server.newConnection.connect(wake_up)
    app.aboutToQuit.connect(pet.shutdown)
    app.screenRemoved.connect(lambda screen: pet.move_with_panel(pet.pos()))
    pet.show()
    pet.install_tray()
    pet.worker.start()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
