"""桌面点歌。翻唱用独立环境，关掉窗口后可从原入口回来。"""
from pathlib import Path

from PySide6.QtCore import QElapsedTimer, QProcess, QProcessEnvironment, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QDialog, QFileDialog, QHBoxLayout, QLabel,
                               QProgressBar, QPushButton, QVBoxLayout)

from character.identity import NAME
from services import cover
from ui.settings.window import STYLE


def _environment():
    # 不将聊天密钥等无关配置带进独立的翻唱环境。
    system = QProcessEnvironment.systemEnvironment()
    worker = QProcessEnvironment()
    keep = {"SYSTEMROOT", "WINDIR", "APPDATA", "LOCALAPPDATA", "USERPROFILE", "PROGRAMDATA",
            "PATH", "TEMP", "TMP", "COMSPEC", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE"}
    for key in system.keys():
        if key.upper() in keep or key.upper().startswith(("ROCM_", "HIP_")):
            worker.insert(key, system.value(key))
    return worker


class CoverDialog(QDialog):
    def __init__(self, pet):
        super().__init__(pet, Qt.Dialog | Qt.WindowStaysOnTopHint | Qt.WindowCloseButtonHint)
        self.pet = pet
        self.setWindowTitle(f"{NAME} · 本地翻唱")
        self.setStyleSheet(STYLE + """
            QProgressBar {background:#dfeafc; border:0; border-radius:4px;}
            QProgressBar::chunk {background:#3474ea; border-radius:4px;}
        """)
        self.setFixedWidth(min(430, pet.screen().availableGeometry().width() - 14))
        body = QVBoxLayout(self)
        body.setContentsMargins(22, 18, 22, 20)
        body.setSpacing(12)
        title = QLabel("想听我唱哪首歌呀？")
        title.setObjectName("title")
        body.addWidget(title)
        self.hint = QLabel()
        self.hint.setObjectName("note")
        self.hint.setWordWrap(True)
        body.addWidget(self.hint)
        file_row = QHBoxLayout()
        self.track = QLabel()
        self.track.setObjectName("report")
        self.track.setTextFormat(Qt.PlainText)
        file_row.addWidget(self.track, 1)
        self.pick = QPushButton("选择文件")
        self.pick.clicked.connect(self._choose)
        file_row.addWidget(self.pick)
        body.addLayout(file_row)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        self.status.setMinimumHeight(42)
        body.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setAccessibleName("翻唱进度")
        self.progress.setFixedHeight(8)
        body.addWidget(self.progress)
        actions = QHBoxLayout()
        self.elapsed = QLabel()
        self.elapsed.setObjectName("note")
        actions.addWidget(self.elapsed)
        actions.addStretch()
        self.clock = QElapsedTimer()
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.timeout.connect(self._tick)
        self.folder = QPushButton("打开文件夹")
        self.folder.clicked.connect(lambda: self._open("folder"))
        self.play = QPushButton("播放")
        self.play.setObjectName("apply")
        self.play.clicked.connect(lambda: self._open("audio"))
        self.cancel = QPushButton("取消翻唱")
        self.cancel.clicked.connect(self._cancel)
        self.start = QPushButton("开始翻唱")
        self.start.setObjectName("apply")
        self.start.clicked.connect(self._start)
        for button in (self.folder, self.play, self.cancel, self.start):
            actions.addWidget(button)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
            button.setCursor(Qt.PointingHandCursor)
        body.addLayout(actions)

        self.process = QProcess(self)
        self.process.setStandardErrorFile(QProcess.nullDevice())
        self.process.readyReadStandardOutput.connect(self._read)
        self.process.errorOccurred.connect(self._process_error)
        self.process.finished.connect(self._finished)
        self.busy = self.cancelled = False
        self.source = self.output = None
        self._select(None)

    def present(self, request=""):
        if not self.busy:
            problem = cover.environment_error()
            if request:
                # 只有点名时才在专用曲库中查找，找不到时不能误用上一首歌。
                path = Path(request)
                if not path.is_absolute() or str(path).startswith(("\\\\", "//")):
                    path = cover.find_song(request)
                # 再次点同一首时直接回到成品，避免重复占用显卡。
                if not self.output or self.source != path:
                    self._select(path, request)
            elif not problem and not self.pick.isEnabled():
                self._select(self.source)
            if not self.output:
                self.pick.setEnabled(not problem)
                self.start.setEnabled(not problem and self.source is not None)
                if problem:
                    self.status.setText(problem)
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _choose(self):
        file, _ = QFileDialog.getOpenFileName(self, "选择一首歌或视频", "", cover.source_filter())
        if file:
            self._select(Path(file))

    def _select(self, path, title=""):
        self.source = path
        self.output = None
        text = path.name if path else title or "尚未选歌"
        self.track.setText(self.track.fontMetrics().elidedText(text, Qt.ElideMiddle, self.width() - 184))
        self.track.setToolTip(str(path) if path else "")
        if path:
            message = "选好啦，点「开始翻唱」就可以了。"
        elif title:
            message = "没能在本地曲库确定这首歌，请选一下原曲文件。"
        else:
            message = "选一份带人声的歌曲或视频，我会保留伴奏。"
        self._idle(message)

    def _tick(self):
        if self.busy and not self.cancelled:
            minutes, seconds = divmod(self.clock.elapsed() // 1000, 60)
            self.elapsed.setText(f"已用时 {minutes:02d}:{seconds:02d}")

    def _idle(self, message):
        self.hint.setText("本机翻唱，按电脑负载自动调节显卡占用。")
        self.busy = False
        self.timer.stop()
        self.elapsed.hide()
        self.pick.setEnabled(True)
        self.cancel.hide()
        self.progress.hide()
        self.start.setVisible(not self.output)
        self.start.setEnabled(self.source is not None)
        self.play.setVisible(bool(self.output))
        self.folder.setVisible(bool(self.output))
        self.status.setText(message)
        self.adjustSize()

    def _start(self):
        if self.busy or not self.source:
            return
        try:
            command = cover.cover_command(self.source)
        except (OSError, ValueError) as error:
            self.status.setText(str(error))
            return
        self.busy = True
        self.cancelled = False
        self.failure = ""
        self.output = None
        self.pick.setEnabled(False)
        self.start.hide()
        self.cancel.setEnabled(True)
        self.cancel.show()
        self.clock.start()
        self._tick()
        self.elapsed.show()
        self.timer.start(1000)
        self.progress.setValue(0)
        self.progress.show()
        self.status.setText("正在准备翻唱…\n收起窗口后会继续，退出 Doro 会停止。")
        self.adjustSize()
        self.process.setProcessEnvironment(_environment())
        self.process.start(command[0], command[1:])

    def _read(self, final=False):
        # 信号可能只交付半行，等换行后再解码，避免拆开中文字符。
        while self.process.canReadLine() or (final and self.process.bytesAvailable()):
            line = bytes(self.process.readLine()).decode("utf-8", "replace")
            if self.cancelled:
                continue
            event = cover.parse_event(line)
            if not event:
                continue
            if event["kind"] == "done":
                self.output = event
            elif event["kind"] == "error":
                self.failure = event["message"] or "翻唱失败了，请重新试试。"
            else:
                percent = event["percent"]
                self.progress.setValue(percent)
                target = event.get("gpu_target")
                if type(target) is int and target in (30, 50, 70, 100):
                    label = "不限速" if target == 100 else f"目标 {target}%"
                    self.hint.setText(f"翻唱显卡占用 · {label} · 自动调节中")
                elif percent >= 91:
                    self.hint.setText("歌声已生成，正在本机处理音频。")
                hint = ("首段可能需要几分钟，收起窗口后会继续。" if percent == 26
                        else "收起窗口后会继续，退出 Doro 会停止。")
                self.status.setText(f"{event['message']}  {percent}%\n{hint}")

    def _process_error(self, error):
        if error == QProcess.FailedToStart:
            self._idle("没能启动本地翻唱，请检查翻唱环境。")

    def _finished(self, code, state):
        self._read(final=True)
        if self.cancelled:
            self.output = None
            self._idle("已取消。想再试试的话，可以重新开始。")
            return
        if code or state != QProcess.NormalExit or self.failure or not self.output:
            self.output = None
            self._idle(self.failure or "这次没能完整唱完，请检查本地环境后再试。")
        else:
            self._idle("唱好啦！点「播放」就能听到带伴奏的版本。")
        if (not self.isVisible() or self.isMinimized()) and self.pet.isVisible():
            message = "唱好啦，点这里听听吧～" if self.output else "翻唱没成功，点这里看看。"
            self.pet.notify(message, action=self.present)

    def _open(self, key):
        if self.output:
            path = Path(self.output[key])
            if not path.exists() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                self.status.setText("暂时打不开，请检查成品文件和默认播放器。")

    def _cancel(self):
        if self.busy:
            self.cancelled = True
            self.timer.stop()
            self.cancel.setEnabled(False)
            self.status.setText("正在取消…")
            self.process.kill()

    def stop(self):
        """仅在退出整个桌宠时调用，关闭此对话框不打断翻唱。"""
        if self.busy:
            self._cancel()
            self.process.waitForFinished(1500)
