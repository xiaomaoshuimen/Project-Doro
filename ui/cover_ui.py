"""桌面点歌。聊天和手动面板共用一个任务与播放器，只有手动打开才显示窗口。"""
from dataclasses import replace
from functools import partial
from math import isfinite
from pathlib import Path
from threading import Event, Thread

from PySide6.QtCore import QElapsedTimer, QProcess, QProcessEnvironment, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
                               QProgressBar, QPushButton, QVBoxLayout)

from character import music_taste
from character.identity import NAME
from services import douyin, song_versions
from services import cloud_cover, cover, diagnostics, music_library, song_catalog, song_recordings, song_requests, song_sources
from services.song_clips import Clip
from services.song_requests import Order
from services.song_player import Player
from ui.lyric_view import LyricView
from ui.settings.window import STYLE


def _timestamp(seconds):
    minutes, rest = divmod(round(seconds, 3), 60)
    return f"{int(minutes):02}:{rest:06.3f}".rstrip("0").rstrip(".")


def _section_note(section):
    if not section:
        return ""
    start, duration, method = section
    return f"{method} · {_timestamp(start)}–{_timestamp(start + duration)}"


class SegmentRow(QHBoxLayout):
    """面板选歌、选择本机文件和聊天点歌共用同一种片段描述。"""
    def __init__(self):
        super().__init__()
        self.mode = QComboBox()
        self.mode.setAccessibleName("翻唱范围")
        for text, value in (("整首", ""), ("一小段", "excerpt"), ("副歌", "chorus"),
                            ("指定时段", "range"), ("从歌词开始", "lyric")):
            self.mode.addItem(text, value)
        self.detail = QLineEdit()
        self.detail.setMaxLength(160)
        self.occurrence = QComboBox()
        self.occurrence.setAccessibleName("副歌段落")
        for label, index in (("推荐", 0), ("第一段", 1), ("第二段", 2), ("第三段", 3),
                             ("第四段", 4), ("第五段", 5), ("最后一段", -1)):
            self.occurrence.addItem(label, index)
        self.duration = QDoubleSpinBox()
        self.duration.setDecimals(3)
        self.duration.setRange(.7, 600)
        self.duration.setValue(25)
        self.duration.setSuffix(" 秒")
        self.duration.setAccessibleName("片段时长")
        self.addWidget(self.mode)
        self.addWidget(self.occurrence, 1)
        self.addWidget(self.detail, 1)
        self.addWidget(self.duration)
        self.mode.currentIndexChanged.connect(self._refresh)
        self._refresh()

    def _refresh(self):
        kind = self.mode.currentData()
        chorus = kind == "chorus"
        self.occurrence.setVisible(chorus)
        self.occurrence.setCurrentIndex(0)
        was_auto = self.duration.value() == 0
        self.duration.setMinimum(0 if chorus else .7)
        self.duration.setSpecialValueText("自动时长" if chorus else "")
        self.duration.setToolTip("自动唱到这段结束。也可指定秒数，调回 0 恢复自动。" if chorus else "")
        if chorus or was_auto:
            self.duration.setValue(0 if chorus else 25)
        self.detail.clear()
        self.detail.setVisible(kind in ("range", "lyric"))
        self.duration.setVisible(kind in ("excerpt", "chorus", "lyric"))
        example = "00:45-01:15" if kind == "range" else "输入一句歌词"
        self.detail.setPlaceholderText(example)
        self.detail.setAccessibleName(example)

    def display(self, clip):
        self.mode.setCurrentIndex(self.mode.findData(clip.kind if clip else ""))
        self.duration.setValue(0 if clip and clip.natural else clip.seconds if clip else 25)
        if clip and clip.kind == "chorus":
            if self.occurrence.findData(clip.occurrence) < 0:
                self.occurrence.addItem(f"第{clip.occurrence}段", clip.occurrence)
            self.occurrence.setCurrentIndex(self.occurrence.findData(clip.occurrence))
        if clip and clip.kind == "range":
            self.detail.setText(f"{_timestamp(clip.start)}-{_timestamp(clip.start + clip.seconds)}")
        elif clip and clip.kind == "lyric":
            self.detail.setText(clip.lyric)

    def value(self):
        kind = self.mode.currentData()
        text = self.detail.text().strip()
        if not kind:
            return None
        if kind == "chorus":
            seconds = self.duration.value()
            if 0 < seconds < .7:
                raise ValueError("副歌至少唱 0.7 秒，填 0 可以自动选择时长。")
            return Clip(kind, seconds or 25, occurrence=self.occurrence.currentData(), fixed=seconds == 25)
        if kind == "range":
            parsed = song_requests.parse_manual(f"《歌曲》{text}")
            if not parsed.clip or parsed.clip.kind != "range":
                raise ValueError("请填写起止时间，例如 00:45-01:15。")
            return parsed.clip
        if kind == "lyric" and sum(c.isalnum() for c in text) < 2:
            raise ValueError("请输入至少两个字的歌词。")
        return Clip(kind, self.duration.value(), lyric=text if kind == "lyric" else "")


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


def _search_order(order, cancel, *, root=None):
    """搜索和回听分两路。旧录音永远不会作为原曲交给翻唱引擎。"""
    if order.provider in ("hifive", "jamendo"):
        songs = song_sources.search(order, cancel)
        if not songs:
            source = "HIFIVE 免费测试曲库" if order.provider == "hifive" else "Jamendo"
            raise ValueError(f"{source}没有找到匹配的歌。")
        return [song for song in songs if not song.discovery_only] or songs, []
    if order.provider == "local_lyrics":
        matches = song_sources.search(order, cancel)
        if not matches:
            raise ValueError("本地曲库的同名 .lrc 歌词里没找到这句，换一句试试吧～")
        return matches, []
    try:
        songs = song_sources.search(order, cancel)
    except InterruptedError:
        raise
    except (ValueError, OSError):
        recordings = song_recordings.find_recordings(order.title, cancel, order.artist)
        if not recordings:
            raise
        return [], recordings
    if songs and not songs[0].discovery_only:
        return song_versions.rank(songs, order, root, cancel), []
    return songs, song_recordings.find_recordings(order.title, cancel, order.artist)


def _lookup(notify, cancel, task, value):
    """后台完成检索、下载与校验。取消后即使收到了结果也不再处理。"""
    result, message = None, ""
    try:
        result = task(value, cancel)
    except InterruptedError:
        pass
    except ValueError as exc:
        message = str(exc)
    except Exception:
        message = "暂时没法准备好歌曲，请重试或选择本机文件。"
    if not cancel.is_set():
        try:
            notify.emit(cancel, result, message)
            return
        except RuntimeError:
            pass  # 桌宠已退出
    if isinstance(result, song_sources.Prepared):
        result.close()


def _cloud_worker(progress, finished, cancel, source, prepared):
    """退出桌宠后仍让工作线程负责关机及清理下载的原曲。"""
    def update(percent, message):
        try:
            progress.emit(cancel, percent, message)
        except RuntimeError:  # 窗口已销毁
            cancel.set()

    result, error = None, ""
    try:
        if not cancel.is_set():
            result = cloud_cover.run(source, cancel, update)
    except InterruptedError:
        pass
    except ValueError as exc:
        error = str(exc) or "云端翻唱失败，请到优云智算控制台确认实例已关机。"
    except Exception:
        error = "云端翻唱意外中断，请到优云智算控制台确认实例已关机。"
    finally:
        if prepared:
            try:
                prepared.close()
            except OSError:
                # 原曲被占用时，也要把关机结果交回界面。
                warning = "下载的临时原曲仍被占用，请检查翻唱临时目录。"
                if result:
                    result["cleanup_warning"] = warning
                else:
                    error = error or warning
    # 取消后仍需报告关机失败，不能像搜歌那样丢弃结果。
    try:
        finished.emit(cancel, result, error)
    except RuntimeError:
        pass


class CoverDialog(QDialog):
    resolved = Signal(object, object, str)
    summary_ready = Signal(object, object, str)
    cloud_progress = Signal(object, int, str)
    cloud_finished = Signal(object, object, str)
    playback_changed = Signal(str, bool)

    def __init__(self, pet):
        super().__init__(pet, Qt.Dialog | Qt.WindowStaysOnTopHint | Qt.WindowCloseButtonHint)
        self.pet = pet
        settings = getattr(pet, "settings", None)
        self.data_root = settings.parent if isinstance(settings, Path) else None
        self.setWindowTitle(f"{NAME} · 点歌翻唱")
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
        heading = QHBoxLayout()
        heading.addWidget(title, 1)
        self.music = LyricView(pet)
        self.music_button = QPushButton("网易云 · 歌词")
        self.music_button.clicked.connect(lambda: self.music.present(self.query.text()))
        heading.addWidget(self.music_button)
        body.addLayout(heading)
        self.cloud = QCheckBox("使用优云智算翻唱（按量计费）")
        self.cloud.setChecked(cloud_cover.enabled())
        self.cloud.setVisible(self.cloud.isChecked())
        self.cloud.toggled.connect(self._mode_changed)
        body.addWidget(self.cloud)
        self.hint = QLabel()
        self.hint.setObjectName("note")
        self.hint.setWordWrap(True)
        body.addWidget(self.hint)
        search_row = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText("输入歌名或粘贴抖音分享")
        self.query.setAccessibleName("歌名")
        self.query.setMaxLength(4096)
        self.query.setToolTip("粘贴抖音视频后点「点歌」导入音轨，点「只搜歌」仅根据文案找同名歌曲。\n"
                              "输入「洛雪下载 歌手 - 歌名」点「点歌」，获取音频后回聊天选段。只搜歌不会下载。\n"
                              "输入「我的曲库」查看本机存量，或用「查曲库 歌名」离线查询。\n"
                              "指定平台可输入「HIFIVE搜歌 歌名」或「Jamendo搜歌 歌名」。")
        self.query.returnPressed.connect(self._request)
        self.search = QPushButton("只搜歌")
        self.search.clicked.connect(lambda: self._request(search_only=True))
        self.order = QPushButton("点歌")
        self.order.setObjectName("apply")
        self.order.clicked.connect(self._request)
        search_row.addWidget(self.query, 1)
        search_row.addWidget(self.search)
        search_row.addWidget(self.order)
        body.addLayout(search_row)
        self.segment = SegmentRow()
        body.addLayout(self.segment)
        self.choices = QComboBox()
        self.choices.setAccessibleName("选择歌曲版本")
        self.choices.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.choices.currentIndexChanged.connect(self._version)
        body.addWidget(self.choices)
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
        previous = QHBoxLayout()
        self.recordings = QComboBox()
        self.recordings.setAccessibleName("以前的录音")
        self.recordings.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        previous.addWidget(self.recordings, 1)
        self.relisten = QPushButton("听旧录音")
        self.relisten.clicked.connect(self._relisten)
        previous.addWidget(self.relisten)
        body.addLayout(previous)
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
        self.play.clicked.connect(self._toggle)
        self.pause_button = QPushButton("暂停")
        self.pause_button.clicked.connect(self.toggle_pause)
        self.website = QPushButton("作品页")
        self.website.clicked.connect(self._website)
        self.cancel = QPushButton("取消翻唱")
        self.cancel.clicked.connect(self.cancel_request)
        self.start = QPushButton("开始翻唱")
        self.start.setObjectName("apply")
        self.start.clicked.connect(self._start)
        for button in (self.website, self.folder, self.pause_button, self.play, self.cancel, self.start):
            actions.addWidget(button)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
            button.setCursor(Qt.PointingHandCursor)
        body.addLayout(actions)
        attribution = QLabel("部分搜索由 Openverse 提供，Doro 未获 Openverse 背书或认证。")
        attribution.setObjectName("note")
        attribution.setWordWrap(True)
        body.addWidget(attribution)

        self.process = QProcess(self)
        self.process.setStandardErrorFile(QProcess.nullDevice())
        self.process.readyReadStandardOutput.connect(self._read)
        self.process.errorOccurred.connect(self._process_error)
        self.process.finished.connect(self._finished)
        self.busy = self.cancelled = False
        self.source = self.output = None
        self.resolved.connect(self._resolved, Qt.QueuedConnection)
        self.summary_ready.connect(self._show_summary, Qt.QueuedConnection)
        self.summary_task = None
        self.cloud_progress.connect(self._cloud_progress, Qt.QueuedConnection)
        self.cloud_finished.connect(self._cloud_finished, Qt.QueuedConnection)
        self.cloud_job = None
        self.chat = None
        self.stopping = False
        self.pending = self.prepared = self.song = None
        self.player = Player()
        self.paused = False
        self._pending_listen = None
        self.playback_note = ""
        self.poll = QTimer(self)
        self.poll.timeout.connect(self._poll)
        self.cache = {}
        self.cache_key = None
        self.recording = None
        self._select(None)

    def present(self, request=""):
        if not self.busy:
            if request or not self.pick.isEnabled():
                self.query.setText(request)
                self._select(None)
            if not self.cloud.isChecked() and (problem := cover.environment_error()):
                self._controls(False)
                self.start.setEnabled(False)
                self.status.setText(problem)
            elif request:
                if self._request(request):
                    return
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def request_in_chat(self, request, chat):
        if not self.busy:
            self._request(request, chat=chat)

    def sing_imported(self, chat, card, song, anchor):
        """直接沿用用户确认过的文件，避免重新按歌名搜索到另一版。"""
        self._select(None, song.title)
        # 不将导入文件名或内部标签自动填到联网搜索框。
        self.query.setText(song.lyric_query[0] if song.lyric_query else "")
        self.segment.display(song.clip)
        self.request = Order(song.title, song.artist, song.clip)
        self.song = song
        self.chat = chat
        chat.attached = True
        chat.card = card
        chat.order_anchor = anchor
        self._sing()

    def choose_version(self, index, clip=None):
        if not self.busy and 0 < index < self.choices.count():
            self.choices.setCurrentIndex(index)
            self.segment.display(clip)
            if self.song and not self.song.discovery_only:
                self._start()

    def replay_in_chat(self, chat):
        if not self.busy and self.output:
            self.chat = chat
            self._silence()
            if self.recording:
                try:
                    self.output = song_recordings.resolve(self.recording)
                except ValueError:
                    chat.report("那份录音找不到或被改动了，暂时没法重听啦。")
                    return
            self.chat.report("好呀，再放给你听～")
            self._listen(cached=True, replay=True)

    def play_card(self, chat, card):
        """恢复这条消息对应的成品，只调用播放器，不重新搜歌或翻唱。"""
        if self.busy or not card.output or not card.song:
            return
        self._play_recording(card.song, card.output, chat, card, ref=card.recording)

    def _relisten(self):
        item = self.recordings.currentData()
        if self.busy or not item:
            return
        try:
            output = song_recordings.resolve(item["ref"])
        except ValueError:
            self.status.setText("录音已丢失或被改动，请重新搜索。")
            return
        song = song_sources.Song(song_sources.LocalLibrary(), item["title"])
        self._play_recording(song, output, ref=item["ref"])

    def _play_recording(self, song, output, chat=None, card=None, *, ref=None):
        self._select(None)
        self.recording = ref
        self.chat = chat
        if self.chat:
            self.chat.card = card
        self.song = song
        self.source = self.song.path
        self.output = output
        self.section = self.output.get("section")
        self.query.setText(song.lyric_query[0] if song.lyric_query else "")
        self._label(self.song.label())
        self.segment.display(self.song.clip)
        self._idle("正在打开这首歌…")
        self._listen(cached=True, replay=True)

    def clear_selection(self):
        if not self.busy:
            self.query.clear()
            self.segment.display(None)
            self._select(None)

    def _show_summary(self, ticket, result, error):
        if not self.summary_task or ticket is not self.summary_task[0] or self.stopping:
            return
        _, chat = self.summary_task
        self.summary_task = None
        if chat:
            chat.report(error or result, hint="曲库暂时打不开。" if error else "曲库整理好啦～")
        elif not self.busy:
            self.status.setText(error or result)

    def _request(self, request=None, *, chat=None, search_only=False):
        if self.busy:
            return
        text = request if isinstance(request, str) else self.query.text()
        if not isinstance(request, Order) and not text.strip():
            self.query.setFocus()
            return
        try:
            if isinstance(request, Order):
                order = request
            else:
                order = song_requests.parse_manual(text)
                if order.provider == "lx" and search_only:
                    order = replace(order, provider="", search_only=True)
                if (order.shared or order.provider == "lx") and not search_only:
                    handler = self.pet.panel.dialogue.song_chat
                    if handler and (handler.import_lx(order) if order.provider == "lx" else
                                    handler.import_link(douyin.parse(text)["url"], order)):
                        self.query.clear()
                        self.hide()
                        self.pet.panel.close_page()
                        self.pet.show_panel()
                        return True
                    self.status.setText("聊天还没准备好，稍后再试试吧。")
                    return
                if not order.provider:
                    order = replace(order, clip=order.clip or self.segment.value(),
                                    search_only=search_only or order.search_only)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        if self.summary_task:
            self.summary_task[0].set()
            self.summary_task = None
        if order.provider == "library_summary":
            # 只读概览不重置选歌或中断当前播放器。
            ticket = Event()
            self.summary_task = ticket, chat
            try:
                Thread(target=_lookup, daemon=True, args=(self.summary_ready, ticket,
                       lambda _, cancel: music_library.summary(cancel), None)).start()
            except RuntimeError:
                self._show_summary(ticket, None, "没能刷新曲库，稍后再试试吧。")
            return
        if order.provider == "netease":
            self.music.search(order, chat)
            if not chat:
                self.music.present()
            return
        if not order.title:
            self.status.setText("还没认出歌名，请补充《歌名》再搜。")
            return
        if order.provider == "local_lyrics":
            self.query.clear()
        elif order.provider in ("library", "jamendo", "hifive"):
            command = {"library": "查曲库", "jamendo": "Jamendo搜歌", "hifive": "HIFIVE搜歌"}
            self.query.setText(f"{command[order.provider]} 《{order.title}》")
        else:
            self.query.setText(f"{order.artist} - {order.title}" if order.artist else order.title)
        self._select(None, order.title)
        self.request = order
        self.segment.display(order.clip)
        self.chat = chat
        if self.chat and not order.search_only:
            self.chat.prepare(order.title, order.clip)
        messages = {"local_lyrics": "正在本地曲库里找这句歌词…", "library": "正在查询本地曲库…",
                    "hifive": "正在查 HIFIVE 免费测试曲库…", "jamendo": "正在查 Jamendo…"}
        search = partial(_search_order, root=self.data_root)
        self._lookup(search, order, messages.get(order.provider, "先找本地歌曲，未命中时再查询在线曲库…"))

    def _lookup(self, task, value, message):
        self.pending = Event()
        self._begin(message)
        self.progress.setRange(0, 0)
        try:
            Thread(target=_lookup, args=(self.resolved, self.pending, task, value), daemon=True).start()
        except RuntimeError:
            self.pending = None
            self._failed("没能开始找歌，稍后再试试吧。")

    def _resolved(self, ticket, result, error):
        if ticket is not self.pending:
            if isinstance(result, song_sources.Prepared):
                result.close()
            return
        self.pending = None
        if error:
            if (not self.stopping and self.chat and self.song and self.song.file_stamp
                    and self.song.clip and self.chat.retry_segment()):
                self.chat.report(error)
                self.chat = self.song = self.request = None
                self._idle(error)
                return
            self._failed(error)
        elif isinstance(result, song_sources.Prepared):
            self.prepared = result
            self.source = result.path
            self.section = result.section
            self._launch()
        else:
            self._show_results(*result)

    def _show_results(self, result, recordings):
        if recordings:
            for item in recordings:
                label = " · ".join(filter(None, [item["title"], item.get("artist"), item["detail"]]))
                self.recordings.addItem(label, item)
            self.recordings.show()
            self.relisten.show()
        if not result and recordings:
            self._idle("还没找到可翻唱的原曲，可以先听以前的录音。")
            if self.chat and not self.stopping:
                self.chat.offer_recordings(recordings, self.request)
        elif not result:
            self._failed("没找到同名的可用歌曲。可以检查歌名，或选一份本地原曲。",
                         "没找到这首歌呢。看看歌名对不对，或者去「点歌翻唱」里选一份原曲吧～")
        elif len(result) == 1 and not song_catalog.requires_choice(result[0], self.request):
            self.song = result[0]
            self._label(self.song.label())
            self._sing()
        else:
            fuzzy = any(song.fuzzy for song in result)
            self.choices.addItem("请确认你想听的歌" if fuzzy else "请选择一个版本")
            for song in result:
                self.choices.addItem(song.label(), song)
            if result[0].discovery_only:
                self.choices.setCurrentIndex(1)
                self.song = result[0]
                self._label(self.song.label())
                self._idle("查到了曲目信息。可以听以前的录音，或选择本机原曲。" if recordings else
                           "查到了曲目信息，还需要选择本机原曲才能翻唱。")
            else:
                self._idle("找到了相近的歌，请先确认曲名和版本，再点「开始翻唱」。" if fuzzy else
                           "选好版本和范围后点「开始翻唱」。")
            if self.chat and not self.stopping:
                if recordings:
                    if self.request.provider == "library":
                        self.chat.versions(result, self.request, self.cloud.isChecked())
                    self.chat.offer_recordings(recordings, self.request)
                else:
                    self.chat.versions(result, self.request, self.cloud.isChecked())

    def _version(self, index):
        if index >= 0 and not self.busy:
            self.song = self.choices.itemData(index)
            self.source = None
            self._label(self.song.label() if self.song else "尚未选择版本")
            if self.song and self.song.discovery_only:
                self._idle("这条仅有曲目信息，可以打开作品页。" if self.song.page else "这里只保存了曲目资料。")
            else:
                self._idle("选好版本后点「开始翻唱」。")

    def _sing(self):
        if not self.song or self.song.discovery_only:
            return
        if self.chat:
            self.chat.choice_until = 0
            self.chat.prepare(self.song.title, self.song.clip)
        try:
            self.song.check_import()
        except ValueError as exc:
            self._failed(str(exc))
            return
        if not self.cloud.isChecked() and (problem := cover.environment_error()):
            self._failed(problem)
            return
        song = self.song
        timeline = self.music.timeline
        # 手动查过的时间轴可以在本机匹配导入曲目，后台仍需核对版本和时长。
        if (song.path and song.clip and song.clip.kind != "range" and timeline
                and song_catalog.key(song.title) == song_catalog.key(timeline.song.title)):
            song = replace(song, timeline=timeline)
        key = song.cache_key()
        self.cache_key = (self.cloud.isChecked(), key) if key else None
        previous, ref = self.cache.get(self.cache_key, (None, None))
        if ref:
            try:
                previous = {**previous, **song_recordings.resolve(ref)}
            except ValueError:
                self.cache.pop(self.cache_key, None)
                self._failed("上次那份录音已丢失或更改。想重新翻唱的话，再点一次吧～")
                return
        if previous and all(Path(previous[k]).is_file() for k in ("audio", "mp3", "dry")):
            self.recording = ref
            self.output = previous
            self.section = previous.get("section")
            self.source = song.path
            self._idle("上次唱好的版本还在，直接放给你听～")
            self._listen(cached=True)
            return
        self._lookup(song_sources.prepare, song, "正在本机选取片段…" if song.clip else
                     "正在核对作品授权并下载原曲…" if song.page else "正在准备本地歌曲…")

    def _choose(self):
        file, _ = QFileDialog.getOpenFileName(self, "选择一首歌或视频", "", cover.source_filter())
        if file:
            self.query.clear()
            self._select(Path(file))

    def _select(self, path, title=""):
        self._silence()
        if self.chat:
            self.chat.finish_card("已取消")
        self.chat = None
        self.request = None
        self.section = None
        self.choices.clear()
        self.recordings.clear()
        self.recordings.hide()
        self.relisten.hide()
        self.song = self.cache_key = None
        self.recording = None
        self.source = path
        self.output = None
        self._label(path.name if path else title or "尚未选歌", str(path) if path else "")
        self._idle("选好啦，点「开始翻唱」就可以了。" if path else
                   "点歌后我会自动翻唱并播放。也可以直接选带人声的本地歌曲或视频。")

    def _label(self, text, tip=""):
        self.track.setText(self.track.fontMetrics().elidedText(text, Qt.ElideMiddle, self.width() - 184))
        self.track.setToolTip(tip or text)

    def _controls(self, enabled):
        for widget in (self.query, self.order, self.choices, self.pick, self.segment.mode,
                       self.segment.duration, self.segment.detail, self.segment.occurrence):
            widget.setEnabled(enabled)
        self.search.setEnabled(not self.busy)
        self.query.setEnabled(not self.busy)
        self.cloud.setEnabled(not self.busy)

    def _mode_changed(self):
        if self.cloud.isChecked():
            self.hint.setText("会上传歌曲音频和 Doro 音色模型。优先用 3090，缺货时用 4090，"
                              "任务结束自动关机。")
            if not self.busy and not self.pick.isEnabled():
                self._controls(True)
                self.status.setText("云端翻唱已选好，输入歌名或选一份原曲吧。")
        else:
            self.hint.setText("先查本地，再查在线曲库。显卡自动调节，搜歌不启动翻唱。")
        self.adjustSize()

    def _tick(self):
        if self.busy and not self.cancelled:
            minutes, seconds = divmod(self.clock.elapsed() // 1000, 60)
            self.elapsed.setText(f"已用时 {minutes:02d}:{seconds:02d}")

    def _idle(self, message):
        self.busy = False
        self.timer.stop()
        self.elapsed.hide()
        self._controls(True)
        self.cancel.hide()
        self.progress.hide()
        self.choices.setVisible(self.choices.count() > 0 and not self.output)
        self.website.setVisible(bool(self.song and self.song.page))
        self.start.setVisible(not self.output)
        self.start.setEnabled(bool(self.source or (self.song and not self.song.discovery_only)))
        self.play.setVisible(bool(self.output))
        self.folder.setVisible(bool(self.output))
        self.status.setText(message)
        self._mode_changed()

    def _failed(self, message, reply=""):
        self._idle(message)
        if self.stopping:
            return
        if self.chat:
            self.chat.report(reply or message)
            self.chat.finish_card("没能唱完")
        else:
            self._notify_if_hidden(message)

    def _start(self):
        if self.busy:
            return
        try:
            clip = self.segment.value()
        except ValueError as exc:
            self._failed(str(exc))
            return
        if not self.song and self.source and clip:
            singer, _, name = self.source.stem.rpartition(" - ")
            self.song = song_sources.Song(song_sources.LocalLibrary(), name, singer, path=self.source)
        if self.song:
            self.song = replace(self.song, clip=clip)
            self._sing()
        elif self.source:
            self._launch()

    def _launch(self):
        if self.song and self.song.file_stamp:
            try:
                self.song.check_import()
            except ValueError as exc:
                self._release()
                self._failed(str(exc))
                return
        if self.chat and self.song:
            self.chat.learning(self.song.clip)
        if self.cloud.isChecked():
            self._begin("正在准备云端翻唱…\n收起窗口后会继续，退出 Doro 会取消并关机。")
            self.cloud_job = Event()
            worker = Thread(target=_cloud_worker, name="DoroCloudCover", daemon=False,
                            args=(self.cloud_progress, self.cloud_finished, self.cloud_job,
                                  self.source, self.prepared))
            try:
                worker.start()
            except RuntimeError:
                self.cloud_job = None
                self._release()
                self._failed("没能启动云端翻唱，请重试。")
                return
            if self.prepared and self.prepared.temporary:
                self.source = None
            self.prepared = None  # 临时文件的清理已交给工作线程
            return
        try:
            command = cover.cover_command(self.source)
        except (OSError, ValueError) as error:
            self._release()
            self._failed(str(error))
            return
        self._begin("正在准备翻唱…\n收起窗口后会继续，退出 Doro 会停止。")
        self.process.setProcessEnvironment(_environment())
        self.process.start(command[0], command[1:])

    def _cloud_progress(self, ticket, percent, message):
        if ticket is self.cloud_job and not self.cancelled:
            self.progress.setValue(percent)
            self.status.setText(f"{message}  {percent}%\n收起窗口后会继续，退出 Doro 会取消并关机。")

    def _cloud_finished(self, ticket, result, error):
        if ticket is not self.cloud_job:
            return
        self.cloud_job = None
        if error:
            self._failed(error)
        elif self.stopping or self.cancelled or not result:
            if self.chat:
                self.chat.finish_card("已取消")
            self._idle("已取消。")
        else:
            self.output = result
            self._complete()

    def _begin(self, message):
        self.busy = True
        self.cancelled = False
        self.failure = ""
        self.output = None
        self._controls(False)
        self.website.hide()
        self.choices.hide()
        self.start.hide()
        self.cancel.setText("取消" if self.pending else "取消翻唱")
        self.cancel.setEnabled(True)
        self.cancel.show()
        self.clock.start()
        self._tick()
        self.elapsed.show()
        self.timer.start(1000)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.show()
        self.status.setText(message)
        self.adjustSize()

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
            self._release()
            self._failed("没能启动本地翻唱，请检查翻唱环境。")

    def _finished(self, code, state):
        self._read(final=True)
        self._release()
        if self.cancelled:
            self.output = None
            self._idle("已取消。想再试试的话，可以重新开始。")
            return
        if code or state != QProcess.NormalExit or self.failure or not self.output:
            self.output = None
            self._failed(self.failure or "这次没能完整唱完，请检查本地环境或换一首歌曲再试。")
            return
        self._complete()

    def _complete(self):
        if self.section:
            self.output["section"] = self.section
        try:
            self.recording = song_recordings.capture(self.output)
        except ValueError:
            self.recording = None
        if self.cache_key:
            self.cache[self.cache_key] = self.output, self.recording
        self._idle("唱好啦！")
        self._listen()
        if not self.chat:
            self._notify_if_hidden(self.status.text())

    def _notify_if_hidden(self, message):
        if not self.stopping and (not self.isVisible() or self.isMinimized()) and self.pet.isVisible():
            self.pet.notify(message, action=self.present)

    def _release(self):
        if self.prepared:
            if self.prepared.temporary:
                self.source = None
            self.prepared.close()
            self.prepared = None

    def _website(self):
        if self.song and self.song.page:
            QDesktopServices.openUrl(QUrl(self.song.page))

    def _listen(self, cached=False, *, replay=False):
        if self.stopping:
            return
        note = ""
        if not cached and self.output.get("card") in ("3090", "4090"):
            note = f" RTX {self.output['card']} 已关机。"
            note += self.output.get("cleanup_warning", "")
        if not cached and self.song and self.song.page:
            try:
                (Path(self.output["folder"]) / "原作与许可.txt").write_text(
                    self.song.credit(), encoding="utf-8")
            except OSError:
                note += " 署名未保存，分享前请核对作品页。"
        if self.section:
            note += "\n" + _section_note(self.section)
        if self.chat and not replay:
            self.chat.ready(self.song, self.output, _section_note(self.section).rsplit(" · ", 1)[-1])
        self._pending_listen = None
        path = Path(self.output["mp3"])
        if self.player.play(path):
            if self.data_root:
                song_versions.played(self.data_root, self.song, replay=replay, recording=self.recording)
            if self.chat:
                self.chat.played_edition = self.song.edition if self.song else None
            self._begin_listen(path)
            self.playback_note = note
            self._show_playback(paused=False)
            self.status.setText("唱好啦，正在放给你听～" + note)
            if self.chat and not replay:
                self.chat.after_song(self.section, cached)
        else:
            self.status.setText("唱好啦，自动播放未能启动，点「播放」试试默认播放器。" + note)
            if self.chat:
                if not replay:
                    self.chat.after_song(self.section, cached=True)
                self.chat.report("歌唱好了，可是没放出声。去「点歌翻唱」里点「播放」试试吧。")
        if self.chat and not cached and (self.output.get("cleanup_warning") or "署名未保存" in note):
            self.chat.report(note.strip())

    def _begin_listen(self, path):
        """播放成功后才开始观察，短片段尽量等到尾声。"""
        try:
            if self.data_root is None:
                return
            ticket = music_taste.begin(self.data_root, path, self.song.title if self.song else "")
            if ticket is None:
                return
            total = self.player.total_seconds()
            threshold = 6.0
            if total is not None and isfinite(total):
                if total <= 4.5:
                    return
                threshold = max(4.5, min(24.0, total - 1.0))
            self._pending_listen = ticket, threshold, 0.0
        except Exception as error:
            diagnostics.record("growth", error)

    def _observe_listen(self, *, ended=False):
        """只依据播放器的实际位置，暂停时间不算。同一次播放最多提交一次。"""
        if self._pending_listen is None:
            return
        ticket, threshold, confirmed = self._pending_listen
        try:
            # 可变码率的录音有时被报得过长。播放器已经停止时只取上次确实播过的位置。
            seconds = confirmed if ended else self.player.played_seconds()
            if seconds is None or not isfinite(seconds) or seconds < 4.5:
                return
            if not ended and seconds < threshold:
                self._pending_listen = ticket, threshold, seconds
                return
            self._pending_listen = None
            music_taste.submit(ticket, seconds)
        except Exception as error:
            self._pending_listen = None
            diagnostics.record("growth", error)

    @property
    def playback_active(self):
        return self.paused or self.poll.isActive()

    def _show_playback(self, paused):
        self.paused = paused
        if paused:
            self.poll.stop()
        else:
            self.poll.start(500)
        self.play.setText("停止")
        self.pause_button.setText("继续" if paused else "暂停")
        self.pause_button.show()
        title = self.song.title if self.song else ""
        if not title and self.source:
            title = self.source.stem
        if self.chat:
            self.chat.playback(True, paused)
        self.playback_changed.emit(title or f"{NAME} 的翻唱", paused)

    def set_paused(self, paused):
        if not self.playback_active:
            return False
        if self.paused == paused:
            return True
        if paused:
            self._poll()  # 点击前一瞬间可能已经播完。
            if not self.playback_active:
                return False
        action = self.player.pause if paused else self.player.resume
        if not action():
            self.status.setText(("没能暂停播放。" if paused else "没能继续播放。") + self.playback_note)
            return False
        self._show_playback(paused)
        self.status.setText(("已暂停，点「继续」接着听。" if paused else "正在放给你听～") + self.playback_note)
        return True

    def toggle_pause(self):
        if not self.set_paused(not self.paused):
            self._notify_if_hidden(self.status.text())

    def _silence(self):
        self._pending_listen = None
        self.poll.stop()
        self.player.stop()
        self.paused = False
        self.pause_button.hide()
        self.play.setText("播放")
        if self.chat:
            self.chat.playback(False)
        self.playback_changed.emit("", False)

    def _poll(self):
        if not self.poll.isActive() or self.paused:
            return
        if self.player.playing():
            self._observe_listen()
        else:
            self._observe_listen(ended=True)
            self._silence()
            self.status.setText("唱完啦，还想再听一次吗？")

    def _toggle(self):
        if self.playback_active:
            self.stop_playback()
        else:
            self._open("audio")

    def stop_playback(self):
        self._silence()
        self.status.setText("已停止播放。")

    def _open(self, key):
        if self.output:
            path = Path(self.output[key])
            if not path.exists() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                self.status.setText("暂时打不开，请检查成品文件和默认播放器。")

    def cancel_request(self):
        if self.busy:
            self.cancelled = True
            if self.chat:
                self.chat.finish_card("已取消")
            if self.pending:
                self.pending.set()
                self.pending = None
                self._idle("已取消。")
                return
            self.timer.stop()
            self.cancel.setEnabled(False)
            if self.cloud_job is not None:
                self.cloud_job.set()
                self.status.setText("正在取消并检查云端关机状态…")
                return
            self.status.setText("正在取消…")
            self.process.kill()

    def stop(self):
        """仅在退出整个桌宠时调用，关闭此对话框不打断翻唱。"""
        self.stopping = True
        if self.summary_task:
            self.summary_task[0].set()
            self.summary_task = None
        self.music.cancel()
        self.music.close()
        self._silence()
        if self.busy:
            self.cancel_request()
            if self.process.state() != QProcess.NotRunning:
                self.process.waitForFinished(1500)
