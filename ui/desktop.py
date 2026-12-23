"""启动 Doro 桌宠。双击桌面快捷方式，或从项目目录运行 python pet.py。"""
import hashlib
import json
import random
import sys
from contextlib import closing

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QRect, QRectF, QSize, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QIcon, QMovie, QPainter, QPen
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QStyle, QSystemTrayIcon, QWidget

from ui.dialogue import OperationReplies
from ui.dialog_position import DialogPlacement
from ui import looks
from ui.chat_widgets import icon as chat_icon
from ui.bubble_flow import BubbleFlow
from ui.hint_bubble import HintBubble
from ui.onboarding import HELLO, IntroDialog
from character.identity import NAME
from core.initiative import acknowledge, quiet
from time_system.network_clock import beijing_now
from time_system.time_chat import time_query
from ui.personality_ui import DiagnosticsDialog, confirm_proactive, show_profile
from ui.settings import require_idle
from ui.settings.awareness import DesktopAwareness
from ui.settings.appearance import MAXIMUM, install_size_control, sprite_height, valid_size
from ui.settings.background import load_background
from ui.settings.window import SettingsDialog
from services import cloud_cover, config, diagnostics, onboarding
from ui.pet_ui import ChatPanel, FLAGS, MENU_STYLE
from ui.pet_worker import ChatWorker
from ui.cover_ui import CoverDialog
from ui.song_chat import SongChat
from ui.update_ui import UpdateController
from ui.explore_controller import ExploreController
from services.storage import DataSessionError, ASSETS, DATA_DIR, PET_SETTINGS, ROOT, data_session, save_json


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


def side_position(frame, row, size, area, obstacles):
    """让子菜单紧贴主菜单的对应行，选出遮挡最少的一侧。"""
    xs = (frame.right() + 1, frame.left() - size.width())
    ys = (row.top(), row.bottom() + 1 - size.height())
    boxes = (QRect(clamp(QPoint(x, y), size, area), size) for x in xs for y in ys)
    return min(boxes, key=lambda box: covered_areas(box, [frame, *obstacles]))


def menu_position(pet, size, area, click, panel=None, preview=None, side=None):
    """优先避开桌宠和可见聊天窗，再选离右键点击处近的位置。坐标均为屏幕坐标。"""
    gap = 8
    obstacles = [pet]
    if panel is not None:
        obstacles.append(panel)
    if preview is not None:
        obstacles.append(preview)

    # 菜单可与鼠标对齐，也可以靠在任一窗口的左、右、上、下。
    xs = [click.x() - size.width() // 2]
    ys = [click.y() - size.height() // 2]
    for rect in obstacles:
        xs.extend((rect.left() - size.width() - gap, rect.right() + 1 + gap))
        ys.extend((rect.top() - size.height() - gap, rect.bottom() + 1 + gap))
    if side:
        row, child = side
        # 桌宠左右空间不足时，让滑块靠在桌宠上方或下方。
        body = preview if preview is not None else pet
        ys.extend((body.top() - gap - row.bottom() - 1, body.bottom() + 1 + gap - row.top()))

    def score(pos):
        menu = QRect(pos, size)
        covers = covered_areas(menu, obstacles)
        if side and not any(covers):
            box = side_position(menu, row.translated(pos), child, area, obstacles)
            covers += covered_areas(box, [menu, *obstacles])
        return (*covers, (menu.center() - click).manhattanLength())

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


class PetMenu(QMenu):
    """调整大小会移动菜单，鼠标经过时只高亮，点击或键盘展开后才让位。"""
    size_menu = None
    hovering_size = False

    def near_pet(self):
        pet = self.parentWidget()
        screen = QGuiApplication.screenAt(self.pet_click) or pet.screen()
        panel = pet.panel.frameGeometry() if pet.panel.isVisible() else None
        return menu_position(pet.frameGeometry(), self.sizeHint(), screen.availableGeometry(),
                             self.pet_click, panel)

    def restore_position(self):
        # 调整已保存或撤销，按此刻的大小重新贴近桌宠。
        if self.isVisible():
            self.move(self.near_pet())

    def mouseMoveEvent(self, event):
        size = self.size_menu
        hover = (size is not None and not size.isVisible()
                 and self.actionAt(event.position().toPoint()) is size.menuAction())
        if hover != self.hovering_size:
            self.hovering_size = hover
            self.update()
        if hover:
            self.setActiveAction(None)
            return
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self.hovering_size = False
        self.update()
        super().leaveEvent(event)

    def initStyleOption(self, option, action):
        super().initStyleOption(option, action)
        if self.hovering_size and self.activeAction() is None and action is self.size_menu.menuAction():
            option.state |= QStyle.State_Selected


class SideMenu(QMenu):
    """子菜单紧贴主菜单，给鼠标留出连续的移动路径。"""

    def showEvent(self, event):
        super().showEvent(event)
        menu = self.parentWidget()
        pet = menu.parentWidget()
        if not pet.isVisible():
            return
        area = menu.screen().availableGeometry()
        frame = menu.frameGeometry()
        row = menu.actionGeometry(self.menuAction())
        body = pet.frameGeometry()
        obstacles = [body]
        panel = pet.panel.frameGeometry() if pet.panel.isVisible() else None
        if panel is not None:
            obstacles.append(panel)
        if self is menu.size_menu and area.intersects(body):
            preview = pet.size_preview_bounds(area)
            obstacles.append(preview)
            # 只在展开滑块时让一次位置，拖动期间不追着预览移动。
            current = side_position(frame, row.translated(frame.topLeft()), self.size(), area, obstacles)
            if frame.intersects(preview) or any(current.intersects(r) for r in [frame, *obstacles]):
                target = menu_position(body, frame.size(), area, frame.center(),
                                       panel, preview, (row, self.size()))
                menu.move(target)
                frame = menu.frameGeometry()

        row = row.translated(menu.mapToGlobal(QPoint()))
        self.move(side_position(frame, row, self.size(), area, obstacles).topLeft())


class Pet(QWidget):
    cloud_warning = Signal(str)

    def __init__(self, worker, settings=SETTINGS):
        super().__init__(None, FLAGS)
        self.setWindowTitle(NAME)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setCursor(Qt.PointingHandCursor)
        self.settings = settings
        initial, _ = config.initialize(settings.parent, pet_path=settings)
        self.rules = initial["initiative"]
        options = read_settings(settings, current=initial)
        self.looks = looks.discover(ASSETS / "characters", settings.parent / "characters")
        self.load_initial_look(options.get("look"))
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
        self.panel = ChatPanel(*self.portrait())
        self.dialogs = DialogPlacement(self)
        self.panel.menu.pet_bounds = self.frameGeometry
        load_background(self.panel, settings.parent)
        self.tray = None
        self.update_icon()
        self.hint_bubble = HintBubble(self)
        self.pressed_hint = None
        # 只有正在使用的动态形象需要播放器，头像始终显示静态画面。
        self.movie = QMovie(parent=self)
        self.movie.frameChanged.connect(self.update)
        self.set_movie()
        self.reset_after = False
        self.clearing_history = None
        self.deleting_session = False
        self.connected = False
        self.unread = False
        self.worker = worker
        self.intro = None
        self.first_action = None
        self.reconnecting = False
        self.feedback = OperationReplies(self)
        self.awareness = DesktopAwareness(self, initial["awareness"]["enabled"])
        self.bubbles = BubbleFlow(self)
        self.updater = UpdateController(self)
        self.explorer = ExploreController(self)
        self.cover_dialog = None
        self.panel.dialogue.song_chat = SongChat(self)
        self.worker.ready.connect(self.ready)
        self.worker.connection_changed.connect(self.connection_changed)
        self.worker.playing.connect(self.play)
        self.worker.answered.connect(self.answered)
        self.worker.stopped.connect(self.stopped)
        self.worker.confirm.connect(self.confirm)
        self.worker.greeting_ready.connect(self.receive_greeting)
        self.worker.page_ready.connect(self.receive_page)
        self.worker.operation_result.connect(self.react)
        self.panel.sessions_view.remove_requested.connect(self.delete_from_list)
        self.panel.entry.textChanged.connect(self.worker.cancel_greeting)
        self.panel.entry.composing.connect(self.worker.cancel_greeting)
        self.panel.submitted.connect(self.worker.cancel_greeting)
        self.panel.submitted.connect(self.feedback.interrupt)
        self.panel.submitted.connect(self.awareness.tell)
        self.panel.submitted.connect(self.bubbles.submitted)
        self.panel.submitted.connect(self.worker.inbox.put)
        self.panel.profile_requested.connect(self.open_profile)
        self.panel.diagnostics_requested.connect(self.open_diagnostics)
        self.panel.settings_requested.connect(self.open_settings)
        self.panel.cover_requested.connect(self.open_cover)
        self.set_size(options.get("size"), save=False)
        xy = [options.get("x"), options.get("y")]
        if all(type(i) is int and abs(i) < 1000000 for i in xy) and QGuiApplication.screenAt(QPoint(*xy)):
            self.move_with_panel(QPoint(*xy))
        else:
            self.reset_position(save=False)

    def start(self):
        """首次见面完成后才启动聊天线程、联网校时和后台思考。"""
        step = onboarding.begin(self.settings.parent)
        if step == "done":
            self.worker.start()
            return

        self.awareness.timer.stop()
        self.intro = IntroDialog(self, step)
        self.intro.accepted.connect(self.finish_intro)
        self.intro.rejected.connect(lambda: self.notify("点我可以继续哦～"))
        self.arrival = QPropertyAnimation(self, b"pos", self.intro)
        self.arrival.setDuration(420)
        self.arrival.setStartValue(self.pos() + QPoint(0, 15))
        self.arrival.setEndValue(self.pos())
        self.arrival.setEasingCurve(QEasingCurve.OutCubic)
        self.arrival.start()
        if step == "welcome":
            self.notify("唔……这里是你的桌面呀？")
            QTimer.singleShot(1800, self.intro, self.invite)
        else:
            self.invite()

    def invite(self):
        if self.intro and not self.intro.isVisible():
            self.notify("你好呀，点我认识一下吧～" if self.intro.step == "welcome" else "点我继续上次的设置吧～")

    def finish_intro(self):
        if self.intro is None:
            return
        self.first_action = "hello" if self.intro.send_hello else "local"
        self.intro.deleteLater()
        self.intro = None
        if self.awareness.enabled:
            self.awareness.timer.start()
        self.worker.start()

    def save_settings(self):
        options = {"x": self.x(), "y": self.y(), "size": self.size_name,
                   "motion": self.motion, "look": self.preferred_look}
        try:
            save_json(self.settings, options)
            return True
        except OSError as error:
            diagnostics.record("config_save", error)
            self.notify("设置暂时无法保存")
            return False

    def load_initial_look(self, saved):
        # 素材暂时丢失时先显示备用形象。拖动或缩放不会覆盖原先选中的 ID。
        self.preferred_look = saved if isinstance(saved, str) and saved else None
        for key in dict.fromkeys([self.preferred_look, *self.looks]):
            if key in self.looks:
                art = looks.load_art(self.looks[key])
                if not art.isNull():
                    self.look, self.art = key, art
                    self.preferred_look = self.preferred_look or key
                    return
        # 没有任何图片时只留一个能打开聊天的入口，不添加可选装扮。
        backup = looks.Look("_fallback", "聊天", None, (0, 0, 1), .5)
        self.looks = {backup.key: backup}
        self.look, self.art = backup.key, chat_icon("chat", "#4285ef").pixmap(64, 64)

    def portrait(self):
        current = self.looks[self.look]
        face = looks.load_face(current.avatar)
        if not face.isNull():
            return face, (0, 0, 1)
        return self.art, current.crop

    def set_movie(self):
        self.movie.stop()
        current = self.looks[self.look]
        self.movie.setFileName(str(current.path) if current.animated else "")

    def update_icon(self):
        image = looks.load_icon(self.looks[self.look].icon)
        icon = QIcon(self.panel.face.pixmap() if image.isNull() else image)
        QApplication.setWindowIcon(icon)
        self.setWindowIcon(icon)
        self.panel.setWindowIcon(icon)
        if self.tray:
            self.tray.setIcon(icon)

    def switch_look(self, key):
        if key not in self.looks:
            return
        look = self.looks[key]
        if key == self.look:
            if look.path is not None and key != self.preferred_look:
                self.preferred_look = key
                self.save_settings()
            if look.animated and not self.motion:
                self.toggle_motion()
            return
        art = looks.load_art(look)
        if art.isNull():
            self.notify("这套形象暂时打不开")
            return
        self.look, self.art = key, art
        self.preferred_look = key
        self.set_movie()
        if look.animated:
            self.motion = True  # 主动选择动态形象时开始播放，重启仍沿用上次的暂停状态。
        self.panel.set_avatar(*self.portrait())
        self.update_icon()
        saved = self.set_size(self.size_name)
        self.sync_motion()
        if saved:
            self.react("appearance")

    def dimensions(self, name):
        height = round(sprite_height(name) * self.looks[self.look].scale)
        width = max(1, round(height * self.art.width() / self.art.height()))
        area = self.screen().availableGeometry()
        if width + 18 > area.width() or height + 60 > area.height():
            bound = QSize(max(1, area.width() - 18), max(1, area.height() - 60))
            width, height = QSize(width, height).scaled(bound, Qt.KeepAspectRatio).toTuple()
        return QSize(width, height), QSize(max(166, width + 18), height + 60)

    def size_preview_bounds(self, area):
        """提前给最大预览留位置，拖动滑块时菜单不用跟着移动。"""
        _, frame = self.dimensions(MAXIMUM)
        corner = self.pos() + QPoint(self.width() // 2 - frame.width() // 2, self.height() - frame.height())
        return QRect(clamp(corner, frame, area), frame)

    def set_size(self, name, save=True):
        size = valid_size(name)
        if getattr(self, "size_name", size) != size:
            self.feedback.size_changing()
        self.size_name = size
        base = self.pos() + QPoint(self.width() // 2, self.height())
        self.sprite_size, frame = self.dimensions(self.size_name)
        self.setFixedSize(frame)
        self.hint_bubble.arrange()
        # 静态图预先缩小到适合高分屏显示的大小。
        self.sprite = self.art.scaledToHeight(self.sprite_size.height() * 2, Qt.SmoothTransformation)
        self.update()
        if save:
            self.move_with_panel(base - QPoint(self.width() // 2, self.height()))
            return self.save_settings()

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
        if self.updater.installing:
            return
        self.unread = False
        self.notify("")
        self.show()
        if self.intro is not None:
            self.arrival.stop()
            if not self.intro.isVisible():
                self.intro.open()
            self.intro.raise_()
            self.intro.activateWindow()
            return
        self.place_panel(self.screen().availableGeometry())
        self.panel.show()
        self.panel.raise_()
        self.panel.activateWindow()
        self.panel.entry.setFocus()
        QTimer.singleShot(0, self.panel, self.panel.show_latest)

    def toggle_panel(self):
        if self.panel.isVisible():
            self.panel.hide()
        else:
            self.show_panel()

    @property
    def hint(self):
        return self.hint_bubble.text

    def notify(self, text, action=None):
        self.bubbles.visible = None
        self.hint_bubble.show_text(text, action)

    def react(self, event):
        self.feedback.react(event)

    def ready(self, opening, connected):
        self.connected = connected
        self.updater.start()
        self.explorer.start()
        self.schedule_thinking()
        if self.proactive and connected:
            self.greeting_timer.start()
        action, self.first_action = self.first_action, None
        if not action and not self.panel.bubbles.count():
            self.panel.add("嘿，我来啦！")
        elif action == "local":
            self.panel.add("先在这儿陪你啦～ 想聊天的时候，在「设置 → 模型连接」里找我就好。")
        self.panel.add(opening)
        self.panel.dialogue.answered(self.status_text())
        if action:
            self.show_panel()
            if action == "hello" and connected:
                self.panel.send(HELLO)
        elif not self.panel.isVisible():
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
        self.bubbles.clear(reset_habits=True)
        self.panel.clear_messages()
        self.panel.dialogue.sync_pending = False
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
        if name == "song_save_error":
            self.notify("录音还在，卡片没能写入聊天记录。可以在「唱过的歌」里找。")
            return
        if name == "history_startup":
            self.panel.restore_messages(data)
            return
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
        if self.reconnecting:
            self.reconnecting = False
            self.panel.dialogue.answered(self.status_text())
            self.notify("连接好啦～" if self.connected else "连接失败，请检查模型设置")
            return
        if text and time_query(self.panel.dialogue.current) == "同步时间":
            self.panel.dialogue.sync_pending = False  # 指令本身遇到错误，未能启动校时。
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
        if self.looks[self.look].animated and self.movie.currentFrameNumber() >= 0:
            frame = self.movie.currentPixmap()
        w, h = self.sprite_size.width(), self.sprite_size.height()
        p.drawPixmap(round(mid - w / 2), 48, w, h, frame)
        if self.unread:
            p.setPen(QPen(QColor("white"), 2))
            p.setBrush(QColor("#3385ff"))
            p.drawEllipse(QRectF(self.width() - 34, 60, 13, 13))
        p.end()

    def sync_motion(self):
        playing = self.motion and self.isVisible()
        if self.looks[self.look].animated and playing:
            self.movie.start()
        elif self.movie.state() == QMovie.Running:
            self.movie.setPaused(True)

    def showEvent(self, event):
        self.sync_motion()

    def hideEvent(self, event):
        self.pressed_hint = None
        self.worker.cancel_greeting()
        self.awareness.activity.reset()
        if self.awareness.enabled:
            self.worker.contact = False
        self.sync_motion()
        self.panel.hide()

    def toggle_motion(self):
        if not self.looks[self.look].animated:
            return
        self.motion = not self.motion
        self.sync_motion()
        self.update()
        if self.save_settings():
            self.react("motion_on" if self.motion else "motion_off")

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            if self.intro:
                self.arrival.stop()
            self.pressed_hint = None
            if self.hint_bubble.hit(event.position()):
                self.pressed_hint = (self.hint, self.bubbles.visible, self.hint_bubble.action)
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
            hint, self.pressed_hint = self.pressed_hint, None
            self.drag_origin = None
            self.setCursor(Qt.PointingHandCursor)
            if self.dragged:
                self.save_settings()
            elif hint:
                same = self.hint_bubble.hit(event.position()) and self.hint == hint[0] and self.bubbles.visible is hint[1]
                if hint[2] is not None:
                    if same and hint[2] is self.hint_bubble.action:
                        self.notify("")
                        hint[2]()
                    return
                self.show_panel()
                if same:
                    self.bubbles.click(hint[1])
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
        if not self.proactive:
            self.bubbles.clear()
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

    def cover_controls(self):
        if self.cover_dialog is None:
            self.cover_dialog = CoverDialog(self)
            bar = self.panel.song_bar
            self.cover_dialog.playback_changed.connect(bar.display)
            bar.pause.clicked.connect(self.cover_dialog.toggle_pause)
            bar.stop.clicked.connect(self.cover_dialog.stop_playback)
        return self.cover_dialog

    def open_cover(self, request=""):
        self.cover_controls().present(request)

    def open_settings(self):
        self.worker.cancel_greeting()
        # 设置可以从桌宠右键菜单打开，关闭旧快照，避免继续显示已删除的记忆。
        self.panel.close_page()
        dialog = SettingsDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def open_diagnostics(self):
        self.worker.cancel_greeting()
        dialog = DiagnosticsDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def can_greet(self):
        return self.proactive and self.connected and self.is_idle() and self.awareness.can_contact()

    def is_idle(self, *, allow_page=None):
        return (self.isVisible() and not self.panel.busy
                and self.drag_origin is None and QApplication.activePopupWidget() is None
                and not self.panel.dialogue.sync_pending
                and not self.feedback.pending and not self.feedback.waiting
                and (not self.panel.reading_page() or self.panel.pages.currentWidget() is allow_page)
                and not self.panel.menu.isVisible()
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
        try:
            if self.proactive and self.bubbles.reconsider():
                return
            if self.can_greet() and not self.hint:
                self.worker.request_greeting(self.settings.parent)
        except (OSError, ValueError, RecursionError) as error:
            self.bubbles.waiting = None
            diagnostics.record("greeting", error)

    def receive_greeting(self, draft):
        job = self.worker.check_job
        self.worker.check_job = None
        if not draft or job is None or job.is_set() or not self.proactive or not self.connected or not self.is_idle():
            return
        try:
            busy = not self.awareness.can_contact()
            if hasattr(draft, "hints"):
                self.bubbles.offer(draft, busy=busy or bool(self.hint))
                return
            if busy:
                return
            notice = acknowledge(self.settings.parent, draft, desktop=True)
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
        menu = PetMenu(self)
        menu.setStyleSheet(MENU_STYLE)
        if self.intro is not None:
            menu.addAction("继续初次设置", self.show_panel)
            menu.addAction("回到右下角", self.home)
            menu.addAction(f"退出 {NAME}", QApplication.quit)
            return menu
        menu.addAction(f"和 {NAME} 聊天", self.show_panel)
        menu.addAction("点歌翻唱", lambda: self.open_cover())
        outfits = SideMenu("切换形象", menu)
        for key, look in self.looks.items():
            if look.path is None:
                continue
            kind = "动态" if look.animated else "静态"
            action = outfits.addAction(f"{look.label.replace('&', '&&')}（{kind}）")
            action.setCheckable(True)
            action.setChecked(self.look == key)
            action.setEnabled(look.path.is_file())
            action.triggered.connect(lambda checked, selected=key: self.switch_look(selected))
        if not outfits.isEmpty():
            menu.addMenu(outfits)
        menu.size_menu = SideMenu("调整大小", menu)
        menu.addMenu(menu.size_menu)
        install_size_control(menu.size_menu, self)
        if self.looks[self.look].animated:
            menu.addAction("暂停动画" if self.motion else "恢复动画", self.toggle_motion)
        menu.addAction("设置", self.open_settings)
        menu.addAction("检查更新", self.updater.open)
        menu.addSeparator()
        proactive = menu.addAction("主动聊天")
        proactive.setCheckable(True)
        proactive.setChecked(self.proactive)
        proactive.triggered.connect(self.set_proactive)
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
        if self.intro is not None:
            menu.exec(event.globalPos())
            menu.deleteLater()
            return
        menu.ensurePolished()
        menu.pet_click = event.globalPos()
        menu.size_menu.aboutToHide.connect(menu.restore_position)
        menu.exec(menu.near_pet())
        menu.deleteLater()

    def install_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        self.tray.setToolTip(f"{NAME} · 单击找回桌宠")
        self.tray.activated.connect(self.tray_clicked)
        self.tray.show()

    def tray_clicked(self, reason):
        if self.updater.installing:
            return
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
        if self.updater.installing:
            event.ignore()
            return
        QApplication.quit()

    def shutdown(self):
        if self.panel.dialogue.song_chat is not None:
            self.panel.dialogue.song_chat.natural.cancel()
            self.panel.dialogue.song_chat.cancel_import()
        self.dialogs.stop()
        self.explorer.stop()
        if self.cover_dialog is not None:
            self.cover_dialog.stop()
        self.updater.stop()
        if self.intro is not None:
            self.intro.reject()
        self.bubbles.clear()
        self.feedback.stop()
        self.awareness.timer.stop()
        self.greeting_timer.stop()
        self.thinking_timer.stop()
        self.panel.dialogue.expiry.stop()
        self.panel.dialogue.wait.stop()
        self.panel.dialogue.end_playback()
        self.movie.stop()
        self.movie.setFileName("")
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
    QMessageBox.warning(None, f"{NAME} · 操作中断", "本次界面操作未完成，请在聊天框输入「查看诊断」。")


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName(NAME)
    app.setFont(QFont("Microsoft YaHei UI", 10))
    app.setStyle("Fusion")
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
    pet.cloud_warning.connect(pet.notify, Qt.QueuedConnection)
    cloud_cover.recover_on_startup(pet.cloud_warning.emit)
    pet.start()
    return app.exec()
