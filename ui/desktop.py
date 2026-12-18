"""启动 Doro 桌宠。双击桌面快捷方式，或从项目目录运行 python pet.py。"""
import hashlib
import json
import random
import sys
from contextlib import closing

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, QTimer, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QIcon, QMovie, QPainter, QPen, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon, QWidget

from character.identity import NAME
from core.initiative import acknowledge, quiet
from time_system.network_clock import beijing_now
from ui.personality_ui import DiagnosticsDialog, confirm_proactive, show_profile
from ui.settings import require_idle
from ui.settings.appearance import sprite_height, valid_size
from ui.settings.background import load_background
from ui.settings.window import SettingsDialog
from services import config, diagnostics
from ui.pet_ui import ChatPanel, FLAGS, MENU_STYLE
from ui.pet_worker import ChatWorker
from services.storage import DataSessionError, ASSETS, DATA_DIR, PET_SETTINGS, ROOT, data_session, save_json


ICON = ASSETS / "doro-four.ico"
# 名称、图片、头像裁剪比例（左、上、边长）、立绘相对高度。
LOOKS = {
    "doro": (f"{NAME} · 摇摆", ASSETS / "doro-motion.webp", (.15, .079, .62), 1),
    "doro_still": (f"{NAME} · 歪头", ASSETS / "doro-standing.png", (.108, .098, .675), 1),
    "doro_four": (f"{NAME} · 四脚", ASSETS / "doro.png", (.045, .09, .64), .76),
}
SETTINGS = DATA_DIR / PET_SETTINGS


def clamp(point, size, area):
    """窗口即使在屏幕边缘也要留在工作区内，避免遮挡任务栏。"""
    x = max(area.x(), min(point.x(), area.x() + area.width() - size.width()))
    y = max(area.y(), min(point.y(), area.y() + area.height() - size.height()))
    return QPoint(x, y)


def covered_areas(box, obstacles):
    """按保护顺序计算菜单与各个窗口的重叠面积，优先让前面的窗口保持可见。"""
    overlaps = [box.intersected(rect) for rect in obstacles]
    return tuple(rect.width() * rect.height() for rect in overlaps)


def menu_position(pet, size, area, click, panel=None):
    """优先避开桌宠和可见聊天窗，再选离右键点击处近的位置。坐标均为屏幕坐标。"""
    gap = 8
    obstacles = [pet]
    if panel is not None:
        obstacles.append(panel)

    # 菜单可与鼠标对齐，也可以靠在任一窗口的左、右、上、下。
    xs = [click.x() - size.width() // 2]
    ys = [click.y() - size.height() // 2]
    for rect in obstacles:
        xs.extend((rect.left() - size.width() - gap, rect.right() + 1 + gap))
        ys.extend((rect.top() - size.height() - gap, rect.bottom() + 1 + gap))

    def score(pos):
        menu = QRect(pos, size)
        return (*covered_areas(menu, obstacles), (menu.center() - click).manhattanLength())

    candidates = (clamp(QPoint(x, y), size, area) for x in xs for y in ys)
    return min(candidates, key=score)


def read_settings(path, *, current=None):
    try:
        options = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        options = {}
    if not isinstance(options, dict):
        options = {}
    current = current or config.load_config(path.parent, pet_path=path)
    options.pop("proactive", None)
    if current["initiative"]["enabled"]:
        options["proactive"] = True
    return options


class LookMenu(QMenu):
    """子菜单紧贴主菜单，给鼠标留出连续的移动路径。"""

    def showEvent(self, event):
        super().showEvent(event)
        menu = self.parentWidget()
        pet = menu.parentWidget()
        if not pet.isVisible():
            return
        area = menu.screen().availableGeometry()
        frame = menu.frameGeometry()
        row = menu.actionGeometry(self.menuAction()).translated(menu.mapToGlobal(QPoint()))
        # 从菜单项旁边横向进入子菜单。向上或向下对齐，可以避开聊天窗。
        xs = (frame.right() + 1, frame.left() - self.width())
        ys = (row.top(), row.bottom() + 1 - self.height())
        obstacles = [frame, pet.frameGeometry()]
        if pet.panel.isVisible():
            obstacles.append(pet.panel.frameGeometry())

        options = (clamp(QPoint(x, y), self.size(), area) for x in xs for y in ys)
        self.move(min(options, key=lambda pos: covered_areas(QRect(pos, self.size()), obstacles)))


class Pet(QWidget):
    def __init__(self, worker, settings=SETTINGS):
        super().__init__(None, FLAGS)
        self.setWindowTitle(NAME)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setCursor(Qt.PointingHandCursor)
        self.settings = settings
        initial, _ = config.initialize(settings.parent, pet_path=settings)
        self.rules = initial["initiative"]
        options = read_settings(settings, current=initial)
        # 旧版形象或丢失的文件自动回退到首个可用形象。
        for key in (str(options.get("look", "")), *LOOKS):
            if key in LOOKS:
                art = QPixmap(str(LOOKS[key][1]))
                if not art.isNull():
                    self.look, self.art = key, art
                    break
        else:
            raise FileNotFoundError("assets 中没有可用的桌宠立绘。")
        self.motion = options.get("motion", True) is not False
        self.proactive = options.get("proactive") is True
        self.greeting_timer = QTimer(self)
        self.greeting_timer.setInterval(60_000)
        self.greeting_timer.timeout.connect(self.check_greeting)
        self.thinking_timer = QTimer(self)
        self.thinking_timer.setSingleShot(True)
        self.thinking_timer.timeout.connect(self.check_thinking)
        self.thinking_mode = initial["thinking"]["mode"]
        self.drag_origin = None
        self.dragged = False
        self.panel = ChatPanel(self.art, LOOKS[self.look][2])
        load_background(self.panel, settings.parent)
        self.tray = None
        self.update_icon()
        self.hint = ""
        self.hint_timer = QTimer(self)
        self.hint_timer.setSingleShot(True)
        self.hint_timer.timeout.connect(lambda: self.notify(""))
        # 动图自己控制每帧的播放时长。只让桌宠重绘，头像保持静止。
        self.movie = QMovie(str(LOOKS["doro"][1]), parent=self)
        self.movie.setCacheMode(QMovie.CacheAll)
        self.movie.frameChanged.connect(self.update)
        self.reset_after = False
        self.clearing_history = None
        self.deleting_session = False
        self.connected = False
        self.unread = False
        self.worker = worker
        self.worker.ready.connect(self.ready)
        self.worker.connection_changed.connect(self.connection_changed)
        self.worker.playing.connect(self.play)
        self.worker.answered.connect(self.answered)
        self.worker.stopped.connect(self.stopped)
        self.worker.confirm.connect(self.confirm)
        self.worker.greeting_ready.connect(self.receive_greeting)
        self.worker.page_ready.connect(self.receive_page)
        self.panel.sessions_view.remove_requested.connect(self.delete_from_list)
        self.panel.entry.textChanged.connect(self.worker.cancel_greeting)
        self.panel.entry.composing.connect(self.worker.cancel_greeting)
        self.panel.submitted.connect(self.worker.cancel_greeting)
        self.panel.submitted.connect(self.worker.inbox.put)
        self.panel.profile_requested.connect(self.open_profile)
        self.panel.settings_requested.connect(self.open_settings)
        self.set_size(options.get("size"), save=False)
        xy = [options.get("x"), options.get("y")]
        if all(type(i) is int and abs(i) < 1000000 for i in xy) and QGuiApplication.screenAt(QPoint(*xy)):
            self.move_with_panel(QPoint(*xy))
        else:
            self.reset_position(save=False)

    def save_settings(self):
        options = {"x": self.x(), "y": self.y(), "size": self.size_name,
                   "motion": self.motion, "look": self.look}
        try:
            save_json(self.settings, options)
            return True
        except OSError as error:
            diagnostics.record("config_save", error)
            self.notify("设置暂时无法保存")
            return False

    def update_icon(self):
        icon = QIcon(self.panel.face.pixmap())
        self.setWindowIcon(icon)
        self.panel.setWindowIcon(icon)
        if self.tray:
            self.tray.setIcon(icon)

    def switch_look(self, key):
        if key == self.look:
            if key == "doro" and not self.motion:
                self.toggle_motion()
            return
        _, path, crop, _ = LOOKS[key]
        art = QPixmap(str(path))
        if art.isNull():
            self.notify("找不到这张图片")
            return
        self.look, self.art = key, art
        if key == "doro":
            self.motion = True  # 主动选择动态形象时开始播放，重启仍沿用上次的暂停状态。
        self.panel.set_avatar(art, crop)
        self.update_icon()
        self.set_size(self.size_name)
        self.sync_motion()

    def set_size(self, name, save=True):
        self.size_name = valid_size(name)
        base = self.pos() + QPoint(self.width() // 2, self.height())
        height = round(sprite_height(self.size_name) * LOOKS[self.look][3])
        width = round(height * self.art.width() / self.art.height())
        self.setFixedSize(max(166, width + 18), height + 60)
        self.sprite_size = QSize(width, height)
        # 静态图预先缩小到适合高分屏显示的大小。
        self.sprite = self.art.scaledToHeight(height * 2, Qt.SmoothTransformation)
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
        self.schedule_thinking()
        if self.proactive and connected:
            self.greeting_timer.start()
        self.panel.add("嘿，我来啦！")
        self.panel.add(opening)
        self.panel.dialogue.answered(self.status_text())
        if not self.panel.isVisible():
            self.notify("点我聊天吧")

    def connection_changed(self, connected, notice):
        self.connected = connected
        if self.thinking_mode == "联网":
            self.schedule_thinking()
        if self.proactive and connected:
            self.greeting_timer.start()
        else:
            self.greeting_timer.stop()
        self.panel.dialogue.online_label = self.status_text()
        if self.worker.started and not self.panel.busy:
            self.panel.dialogue.refresh()
        if (notice and self.isVisible() and not self.panel.busy and not self.panel.entry.text()
                and not quiet(beijing_now(), self.rules) and not QApplication.activeModalWidget()):
            if self.panel.isVisible():
                self.panel.add(notice)
            else:
                self.notify(notice)

    def status_text(self):
        return "我在听" if self.connected else "本地模式"

    def play(self, job):
        try:
            self.panel.dialogue.play(job)
            if job.shown and not self.panel.isVisible():
                self.unread = True
                self.notify("我回复啦")
        except Exception:
            job.done.set()
            raise

    def clear_chat_view(self):
        """已成功切换或清空对话。丢弃旧气泡和续说状态，保留输入框草稿。"""
        self.worker.cancel_greeting()
        self.worker.greeting = None
        self.panel.clear_messages()
        self.panel.dialogue.expiry.stop()
        self.panel.dialogue.expire()
        self.unread = False
        self.notify("")

    def clear_from_settings(self, dialog):
        self.clearing_history = dialog
        dialog.setEnabled(False)
        self.panel.dialogue.dispatch("清空全部聊天记录")

    def finish_clear(self, text):
        dialog, self.clearing_history = self.clearing_history, None
        dialog.setEnabled(True)
        if self.reset_after and text.startswith("已删除。"):
            self.clear_chat_view()
            dialog.reject()
            self.notify("聊天记录已清空")
        elif not text.startswith("已取消"):
            QMessageBox.warning(dialog, "未能清空聊天记录", text or "请检查记录文件后重试。")
        self.reset_after = False

    def delete_from_list(self, number):
        view = self.panel.sessions_view
        if self.deleting_session or not view.isVisible():
            return
        try:
            require_idle(self)
        except ValueError as error:
            QMessageBox.warning(self.panel, "暂时不能删除对话", str(error))
            return
        # 直接交给本地指令处理器，复用确认和写入检查，不把操作画成聊天气泡。
        self.deleting_session = True
        view.setEnabled(False)
        self.panel.dialogue.dispatch(f"删除对话 {number}")

    def receive_page(self, name, data, keyword):
        if name == "session_removed":
            rows, records = data
            in_list = self.panel.sessions_view.isVisible()
            if records is not None:
                self.clear_chat_view()
                self.panel.restore_messages(records)
            if in_list:
                self.panel.show_page("sessions", rows)
            self.reset_after = False
            return
        if name == "chat":
            self.clear_chat_view()
            self.panel.restore_messages(data)
        else:
            self.panel.show_page(name, data, keyword)

    def answered(self, text):
        if self.deleting_session:
            self.deleting_session = False
            self.reset_after = False
            self.panel.sessions_view.setEnabled(True)
            self.panel.dialogue.answered(self.status_text())
            if text and not text.startswith("已取消"):
                QMessageBox.warning(self.panel, "未能删除对话", text)
            return
        if self.clearing_history is not None:
            self.finish_clear(text)
            self.panel.dialogue.answered(self.status_text())
            return
        notice, separator, rest = text.partition("\n")
        if self.reset_after and notice.startswith(("已删除", "已忘记", "已经恢复最初的兴趣")):
            self.clear_chat_view()
            if notice.startswith("已删除。当前对话 ["):
                text = "已删除。" + separator + rest
        self.reset_after = False
        if text.startswith(("可以这样管理长期记忆", "聊天记录管理")):
            text = text.replace("列出当前对话中的消息编号", "在记录里悬停消息可看编号")
            text = text.replace("再单独输入「确认删除」。其他输入取消。", "再在弹窗中确认删除。")
            text = text.replace("每次删除都要再次输入「确认删除」。其他输入取消。", "每次删除都要在弹窗中确认。")
        self.panel.add(text)
        self.panel.dialogue.answered(self.status_text())
        if text and not self.panel.isVisible() and not self.unread:
            self.unread = True
            self.notify("我回复啦")

    def confirm(self, preview):
        if self.deleting_session:
            confirmed = self.panel.sessions_view.isVisible() and self.panel.confirm_delete(preview)
        elif self.clearing_history is not None:
            preview += "\n\n只影响当前保存位置。旧目录的副本和备份不会删除。"
            confirmed = self.panel.confirm_delete(preview, parent=self.clearing_history)
        else:
            self.show_panel()
            confirmed = self.panel.confirm_delete(preview)
        self.reset_after = confirmed
        self.worker.inbox.put("确认删除" if confirmed else "")

    def stopped(self, problem):
        if self.deleting_session:
            self.deleting_session = False
            self.panel.sessions_view.setEnabled(True)
            self.panel.close_page()
        if self.clearing_history is not None:
            self.finish_clear(problem)
        if not problem:
            QApplication.quit()
        else:
            self.panel.add(problem)
            self.panel.dialogue.online_label = ""
            self.panel.set_state("请重新启动", True)
            self.show_panel()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        mid = self.width() / 2
        p.setPen(Qt.NoPen)
        frame = self.sprite
        if self.look == "doro" and self.movie.currentFrameNumber() >= 0:
            frame = self.movie.currentPixmap()
        w, h = self.sprite_size.width(), self.sprite_size.height()
        p.drawPixmap(round(mid - w / 2), 48, w, h, frame)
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

    def sync_motion(self):
        playing = self.motion and self.isVisible()
        if self.look == "doro" and playing:
            self.movie.start()
        elif self.movie.state() == QMovie.Running:
            self.movie.setPaused(True)

    def showEvent(self, event):
        self.sync_motion()

    def hideEvent(self, event):
        self.worker.cancel_greeting()
        self.movie.setPaused(True)
        self.panel.hide()

    def toggle_motion(self):
        if self.look != "doro":
            return
        self.motion = not self.motion
        self.sync_motion()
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

    def apply_rules(self, rules):
        self.worker.cancel_greeting()
        self.greeting_timer.stop()
        self.rules = rules
        self.proactive = rules["enabled"]
        if self.proactive and self.connected:
            self.greeting_timer.start()

    def set_proactive(self, enabled):
        rules = config.load_config(self.settings.parent)["initiative"]
        if enabled and not confirm_proactive(self, rules):
            return
        try:
            saved = config.update_option(self.settings.parent, "initiative", "enabled", enabled)
        except (OSError, ValueError):
            self.apply_rules(dict(rules, enabled=False))
            QMessageBox.warning(self, "设置未保存", "本次运行已关闭主动聊天，请检查 data/config.json 是否可写。")
            return
        self.apply_rules(saved["initiative"])

    def open_settings(self):
        self.worker.cancel_greeting()
        # 设置可以从桌宠右键菜单打开，关闭旧快照，避免继续显示已删除的记忆。
        self.panel.close_page()
        dialog = SettingsDialog(self)
        if dialog.exec():
            self.notify("设置已保存")
        dialog.deleteLater()

    def open_diagnostics(self):
        self.worker.cancel_greeting()
        dialog = DiagnosticsDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def can_greet(self):
        return self.proactive and self.connected and self.is_idle()

    def is_idle(self):
        return (self.isVisible() and not self.panel.busy
                and not self.panel.reading_page()
                and not self.panel.entry.drafting() and not self.panel.dialogue.held
                and not quiet(beijing_now(), self.rules) and QApplication.activeModalWidget() is None)

    def schedule_thinking(self):
        self.thinking_timer.stop()
        # 沿用旧配置里明确选择的本地或暂停模式。默认联网时断线就停，重连后重新计时。
        if self.thinking_mode == "本地" or (self.thinking_mode == "联网" and self.connected):
            self.thinking_timer.start(random.randint(12, 28) * 60_000)

    def check_thinking(self):
        self.schedule_thinking()
        if self.thinking_timer.isActive() and self.is_idle():
            self.worker.request_greeting(self.settings.parent, thinking=True)

    def check_greeting(self):
        if self.can_greet():
            self.worker.request_greeting(self.settings.parent)

    def receive_greeting(self, draft):
        job = self.worker.check_job
        self.worker.check_job = None
        if not draft or job is None or job.is_set() or not self.can_greet():
            return
        try:
            notice = acknowledge(self.settings.parent, draft)
        except (OSError, ValueError, RecursionError) as error:
            diagnostics.record("greeting", error)
            return
        if notice:
            self.worker.greeting = notice
            self.panel.add(notice[1])
            if not self.panel.isVisible():
                self.unread = True
                self.notify("有话想和你说")

    def open_profile(self):
        show_profile(self.panel, self.panel.face.pixmap())

    def make_menu(self):
        menu = QMenu(self)
        menu.setStyleSheet(MENU_STYLE)
        menu.addAction(f"和 {NAME} 聊天", self.show_panel)
        looks = LookMenu("切换形象", menu)
        menu.addMenu(looks)
        for key, (name, path, _, _) in LOOKS.items():
            kind = "动态" if key == "doro" else "静态"
            action = looks.addAction(f"{name}（{kind}）")
            action.setCheckable(True)
            action.setChecked(self.look == key)
            action.setEnabled(path.is_file())
            action.triggered.connect(lambda checked, selected=key: self.switch_look(selected))
        if self.look == "doro":
            menu.addAction("暂停动画" if self.motion else "恢复动画", self.toggle_motion)
        menu.addAction("设置", self.open_settings)
        menu.addSeparator()
        proactive = menu.addAction("主动聊天")
        proactive.setCheckable(True)
        proactive.setChecked(self.proactive)
        proactive.triggered.connect(self.set_proactive)
        menu.addAction("运行诊断", self.open_diagnostics)
        menu.addSeparator()
        menu.addAction("回到右下角", self.home)
        if self.tray:
            menu.addAction(f"隐藏 {NAME}" if self.isVisible() else f"显示 {NAME}", self.toggle_visible)
        menu.addSeparator()
        menu.addAction(f"退出 {NAME}", QApplication.quit)
        return menu

    def toggle_visible(self):
        if self.isVisible():
            self.hide()
        else:
            self.restore()

    def contextMenuEvent(self, event):
        menu = self.make_menu()
        menu.ensurePolished()
        click = event.globalPos()
        screen = QGuiApplication.screenAt(click) or self.screen()
        panel = self.panel.frameGeometry() if self.panel.isVisible() else None
        pos = menu_position(self.frameGeometry(), menu.sizeHint(), screen.availableGeometry(), click, panel)
        menu.exec(pos)
        menu.deleteLater()

    def install_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        self.tray.setToolTip(f"{NAME} · 单击找回桌宠")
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
        self.greeting_timer.stop()
        self.thinking_timer.stop()
        self.panel.dialogue.expiry.stop()
        self.panel.dialogue.wait.stop()
        self.panel.dialogue.end_playback()
        self.movie.stop()
        self.worker.stop()
        if self.tray:
            self.tray.hide()


def single_instance(app):
    """再次双击快捷方式时唤醒已有窗口，避免两个桌宠同时写入聊天记录。"""
    # 沿用旧进程的通信标识，升级中也不要打开两个聊天进程。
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


def report_ui_error():
    QMessageBox.warning(None, f"{NAME} · 操作中断", "本次界面操作未完成，请右键 Doro 查看「运行诊断」。")


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName(NAME)
    app.setFont(QFont("Microsoft YaHei UI", 10))
    app.setStyle("Fusion")
    app.setWindowIcon(QIcon(str(ICON)))
    try:
        server = single_instance(app)
        if server is None:
            return 0
        with (closing(server), data_session(SETTINGS.parent),
              diagnostics.session(SETTINGS.parent, on_ui_error=report_ui_error)):
            return run_desktop(app, server)
    except DataSessionError as error:
        QMessageBox.warning(None, f"{NAME} 启动失败", str(error))
        return 1
    except Exception:
        QMessageBox.warning(None, f"{NAME} 启动失败", "请检查桌宠素材和数据目录，或查看 data/logs 中的启动记录。")
        return 1


def run_desktop(app, server):
    """成功取得数据使用权后再读取设置、启动聊天和后台任务。"""
    pet = Pet(ChatWorker())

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
