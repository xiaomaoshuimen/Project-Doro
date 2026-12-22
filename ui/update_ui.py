"""版本检查与安装确认。网络和文件处理留在工作线程，所有窗口操作在主线程。"""
from threading import Event, Thread
from time import monotonic

from PySide6.QtCore import QObject, QTimer, Qt, Signal
from PySide6.QtWidgets import (QApplication, QDialog, QHBoxLayout, QLabel, QPlainTextEdit,
                               QProgressBar, QPushButton, QVBoxLayout)

from character.identity import NAME
from services import diagnostics, update_install, updates
from ui.settings.window import STYLE


class UpdateDialog(QDialog):
    def __init__(self, pet):
        super().__init__(pet, Qt.Dialog | Qt.WindowStaysOnTopHint | Qt.WindowCloseButtonHint)
        self.pet = pet
        self.setWindowTitle(f"{NAME} · 检查更新")
        self.setStyleSheet(STYLE + """
            QProgressBar {background:#dfeafc; border:0; border-radius:4px; height:8px;}
            QProgressBar::chunk {background:#3474ea; border-radius:4px;}
            QPlainTextEdit {border:1px solid #dce7fa; border-radius:12px; padding:10px;}
        """)
        self.setFixedWidth(min(432, pet.screen().availableGeometry().width() - 14))
        body = QVBoxLayout(self)
        body.setContentsMargins(22, 20, 22, 20)
        body.setSpacing(14)
        header = QHBoxLayout()
        header.setSpacing(12)
        face = QLabel()
        face.setPixmap(pet.panel.face.pixmap().scaled(46, 46, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        header.addWidget(face)
        titles = QVBoxLayout()
        titles.setSpacing(3)
        self.heading = QLabel()
        self.heading.setObjectName("title")
        self.version = QLabel()
        self.version.setObjectName("note")
        self.version.setTextFormat(Qt.PlainText)
        titles.addWidget(self.heading)
        titles.addWidget(self.version)
        header.addLayout(titles, 1)
        body.addLayout(header)
        self.notes = QPlainTextEdit()
        self.notes.setReadOnly(True)
        self.notes.setAccessibleName("更新内容")
        self.notes.setFixedHeight(min(158, pet.screen().availableGeometry().height() // 4))
        body.addWidget(self.notes)
        self.progress = QProgressBar()
        self.progress.setAccessibleName("下载进度")
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        body.addWidget(self.progress)
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.PlainText)
        body.addWidget(self.message)
        controls = QHBoxLayout()
        controls.addStretch()
        self.cancel = QPushButton()
        self.cancel.clicked.connect(self.reject)
        self.action = QPushButton()
        self.action.setObjectName("apply")
        self.action.clicked.connect(pet.updater.proceed)
        for button in (self.cancel, self.action):
            button.setAutoDefault(False)
            button.setCursor(Qt.PointingHandCursor)
            controls.addWidget(button)
        body.addLayout(controls)

    def display(self, heading, message, *, action="", cancel="关闭", release=None, progress=False):
        self.heading.setText(heading)
        try:
            version = "当前版本 v" + updates.current_version()
        except (OSError, ValueError, KeyError, updates.UpdateError):
            version = "暂时读不到当前版本"
        if release:
            version += f"    →    v{release.version}    ·    {release.size / 1048576:.1f} MiB"
        self.version.setText(version)
        self.notes.setVisible(bool(release and release.notes))
        if release and release.notes != self.notes.toPlainText():
            # 更新说明只作为纯文本渲染。
            self.notes.setPlainText(release.notes)
        self.progress.setVisible(progress)
        self.progress.setValue(0)
        self.message.setText(message)
        self.cancel.setText(cancel)
        self.cancel.setEnabled(bool(cancel))
        self.cancel.setVisible(bool(cancel))
        self.action.setVisible(bool(action))
        self.action.setText(action)
        self.layout().activate()
        self.adjustSize()

    def reject(self):
        if not self.pet.updater.installing:
            super().reject()


class UpdateController(QObject):
    finished = Signal(object, str)
    progress = Signal(int, int)

    def __init__(self, pet):
        super().__init__(pet)
        self.pet = pet
        self.root = pet.settings.parent
        self.dialog = None
        self.pending = self.idle_since = None
        self.release = self.installer = None
        self.operation = ""
        self.closed = Event()
        self.cancel = Event()
        self.interrupted = False
        self.finished.connect(self._complete)
        self.progress.connect(self._progress)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        pet.panel.submitted.connect(self._chat_activity)
        pet.panel.entry.textChanged.connect(self._chat_activity)
        pet.panel.entry.composing.connect(self._chat_activity)

    @property
    def installing(self):
        return self.operation == "install"

    def _chat_activity(self):
        self.idle_since = None
        if self.operation == "download":
            self.interrupted = True

    def start(self):
        # 安装版首次引导结束、聊天线程就绪后才开始自动检查，源码版只允许手动检查。
        if (not self.closed.is_set() and self.pet.intro is None
                and update_install.available() and updates.configured()):
            self.timer.start(15_000)

    def stop(self):
        self.closed.set()
        self.timer.stop()
        self.cancel.set()
        if self.dialog:
            self.dialog.hide()

    def tick(self):
        self.timer.setInterval(60_000)
        if self.closed.is_set() or self.operation or self.dialog or self.pet.intro is not None:
            return
        if updates.due(self.root):
            self._run("auto", lambda: updates.check(self.root))
        elif self.pending:
            self._offer()

    def _offer(self):
        """重要修复等到首次空闲，普通更新再等两分钟。两者均遵守勿扰和忙闲规则。"""
        pet = self.pet
        if (pet.panel.isVisible() or pet.unread or pet.hint or pet.worker.check_job
                or not pet.is_idle() or not pet.awareness.can_contact()):
            self.idle_since = None
            return
        release = self.pending
        if not release.important:
            if self.idle_since is None:
                self.idle_since = monotonic()
            if monotonic() - self.idle_since < 120:
                return
        self.pending = self.idle_since = None
        line = "有重要修复，点这里看看吧" if release.important else "我有新版本啦，点我看看～"
        pet.notify(line, action=lambda: self.open(release))

    def open(self, release=None):
        if self.closed.is_set() or self.pet.intro is not None:
            return
        if not self.dialog:
            self.dialog = UpdateDialog(self.pet)
            self.dialog.finished.connect(self._dismiss)
            self.pending = self.idle_since = None
            if self.pet.hint_bubble.action is not None:
                self.pet.notify("")
            if release:
                self._details(release)
            else:
                self._check()
            self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()

    def _dismiss(self):
        self.dialog.deleteLater()
        self.dialog = None
        if self.operation == "download":
            self.cancel.set()
        if self.release:
            try:
                updates.snooze(self.root, self.release)
            except (OSError, updates.UpdateError) as error:
                diagnostics.record("config_save", error)
        self.release = self.installer = None

    def _check(self):
        if not updates.configured():
            self.dialog.display("当前版本", "这个版本暂未配置正式更新渠道。")
            return
        self.dialog.display("正在检查更新…", "我去看看有没有新版本～")
        if not self.operation:
            self._run("manual", lambda: updates.check(self.root, manual=True))

    def _details(self, release, message=""):
        self.release = release
        heading = "有重要修复" if release.important else "发现新版本"
        if not update_install.available():
            self.dialog.display(heading, "当前程序不支持覆盖安装，请通过原来的获取方式更新。",
                                release=release)
            return
        tip = "安装前会备份聊天记录和设置，更新后自动重启 Doro。"
        self.dialog.display(heading, message or tip, release=release, cancel="稍后提醒",
                            action="重启安装" if self.installer else "立即更新")

    def _blocked(self):
        pet = self.pet
        cover = getattr(pet, "cover_dialog", None)
        if cover and (cover.busy or cover.playback_active):
            return "歌曲还在准备、播放或暂停中，请在聊天窗或「点歌翻唱」里停止，或等歌曲结束。"
        if getattr(getattr(pet, "explorer", None), "player", None) is not None:
            return "正在看视频，请先在「随便逛逛」里结束观看。"
        panel, worker = pet.panel, pet.worker
        d = panel.dialogue
        if panel.entry.drafting() or panel.entry.text() or d.messages or d.editing:
            return "还有没发完的话，请先处理好草稿和待发消息。"
        if d.held or d.paused_input:
            return "还有暂停的回复，请先听完或输入「算了」。"
        if pet.unread:
            return "还有没看的回复，请先打开聊天窗看看。"
        if panel.reading_page() or QApplication.activeModalWidget() or QApplication.activePopupWidget():
            return "请先处理好正在查看或编辑的内容，返回聊天页后再更新。"
        if (not worker.started or worker.closing.is_set() or panel.busy or d.current or d.deferred
                or d.playing or d.sync_pending or worker.check_job or pet.feedback.pending or pet.feedback.waiting):
            return "我还在忙，等这轮结束后再点一下吧。"
        return ""

    def proceed(self):
        if self.operation or not self.dialog:
            return
        if not self.release:
            self._check()
            return
        if not update_install.available():
            self._details(self.release)
            return
        reason = self._blocked()
        if reason:
            self._details(self.release, reason)
            return
        release = self.release
        if not self.installer:
            self.interrupted = False
            self.dialog.display("正在下载更新", "正在连接下载源…", progress=True,
                                release=release, cancel="取消下载")
            self._run("download", lambda: updates.download(
                self.root, release, self.progress.emit, self.cancel.is_set))
            return

        installer = self.installer
        # 最后一次检查与锁定界面在同一个 Qt 事件内完成。
        self.pet.panel.setEnabled(False)
        self.dialog.hide()
        self.dialog.setWindowModality(Qt.ApplicationModal)
        self.dialog.display("正在准备安装", "正在备份，请稍候。完成后我会自己回来～", cancel="")
        self.dialog.show()
        self._run("install", lambda: update_install.launch(installer, release))

    def _progress(self, received, total):
        if (self.operation != "download" or not self.dialog or self.cancel.is_set() or total <= 0):
            return
        percent = min(100, received * 100 // total)
        self.dialog.progress.setValue(percent)
        self.dialog.message.setText("下载完成，正在校验安装包…" if percent == 100
                                    else f"已下载 {percent}% · 完成后自动重启 Doro")

    def _run(self, operation, task):
        self.operation = operation
        self.cancel = Event()

        def work():
            result, problem = None, ""
            try:
                result = task()
            except updates.UpdateError as error:
                problem = str(error) or "本次更新未完成，请稍后再试。"
            except Exception as error:
                diagnostics.record("upgrade", error)
                problem = "本次更新未完成，请稍后再试。"
            if not self.closed.is_set():
                self.finished.emit(result, problem)

        try:
            Thread(target=work, daemon=True, name="doro-update").start()
        except RuntimeError:
            self._complete(None, "更新任务暂时无法启动，请稍后再试。")

    def _complete(self, result, problem):
        if self.closed.is_set():
            return
        operation, self.operation = self.operation, ""
        if operation == "install":
            if not problem:
                self.release = None
                self.dialog.hide()
                QApplication.quit()
                return
            self.pet.panel.setEnabled(True)
            self.dialog.hide()
            self.dialog.setWindowModality(Qt.NonModal)
            self.installer = None
            self._details(self.release, "没有启动安装，当前版本仍可使用。请检查磁盘空间后重试。")
            self.dialog.show()
        elif self.cancel.is_set():
            if self.dialog:  # 取消下载后立即重新从菜单打开。
                self._check()
        elif not self.dialog:
            if operation == "auto" and result:
                self.pending = result
                self._offer()
        elif operation == "download":
            if problem:
                self._details(self.release, problem)
            else:
                self.installer = result
                if self.interrupted or self._blocked():
                    self._details(self.release, "安装包已校验。等你聊完，点「重启安装」就好。")
                else:
                    self.proceed()
        elif operation == "auto" and not result:
            self._check()  # 手动打开时忽略自动检查的「稍后提醒」。
        elif problem:
            self.dialog.display("暂时无法检查更新", problem, action="重新检查")
        elif result:
            self._details(result)
        else:
            self.dialog.display("已经是最新版本", "嗯嗯，暂时没有新版本啦～")
