"""聊天中收歌。文件留在本地，明确选段后才把原卡片交给翻唱播放器。"""
from threading import Event, Thread
from time import monotonic

from PySide6.QtCore import Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from core import song_context
from services import douyin_audio, lx_music, song_import, song_requests
from services.song_sources import LocalLibrary, Song
from ui.cover_ui import _lookup
from ui.song_card import SongCard
from ui.song_chat import _chorus_name, _scope


class ImportCard(SongCard):
    resolved = Signal(object, object, str)

    def __init__(self, chat, share=None, *, lx=None):
        if lx:
            super().__init__(lx.title, "洛雪点歌")
            self.set_subtitle("洛雪可能弹窗")
            self.action.setToolTip("取消等候。洛雪里已经开始的下载可能会继续。")
        else:
            super().__init__((share.title or "抖音视频") if share else "正在收歌",
                             "抖音分享" if share else "本地导入")
        self.chat = chat
        self.share = share
        self.lx = lx
        self.preset = lx.clip if lx and lx.clip and lx.clip.kind == "chorus" else None
        self.pending_url = None
        self.anchor = chat.pet.worker.song_anchor
        self.ticket = Event()
        self.media = None
        self.store_only = False
        self.cloud = False
        self.prompt = self
        self.proposed = None
        self.until = 0
        self.timeout = QTimer(self, singleShot=True)
        self.timeout.setTimerType(Qt.PreciseTimer)
        self.timeout.timeout.connect(self.dismiss)
        self.state("正在搜索和下载" if lx else "正在查找视频音轨" if share else "正在读取音轨", "取消")
        self.action.clicked.connect(self._action)
        self.resolved.connect(self._received, Qt.QueuedConnection)
        self.footer = QWidget()
        self.footer.setStyleSheet("""
            QPushButton {color:#2660b7; background:#eaf2ff; border-radius:13px;}
            QPushButton:hover, QPushButton:focus {background:#d3e5ff;}
            QPushButton#whole {color:white; background:#3474ea;}
            QPushButton#whole:hover {background:#205fd6;}
            QLabel#notice {color:#506d94; font-size:11px;}
        """)
        layout = QVBoxLayout(self.footer)
        layout.setContentsMargins(12, 0, 12, 9)
        layout.setSpacing(5)
        question = "视频里这段，想听我从头唱到尾吗？" if share else "想听我唱整首，还是挑一段呀？"
        if self.preset:
            question = f"{_scope(self.preset)}，唱这段吗？"
        layout.addWidget(QLabel(question))
        choices = QHBoxLayout()
        choices.setSpacing(5)
        for text in ("整首", "副歌", "一小段", "只入库"):
            label = "整段" if share and text == "整首" else text
            if self.preset and text == "副歌":
                label = _chorus_name(self.preset)
            button = QPushButton(label)
            if text == ("副歌" if self.preset else "整首"):
                button.setObjectName("whole")
            button.setFixedHeight(27)
            button.setFocusPolicy(Qt.TabFocus)
            button.setCursor(Qt.PointingHandCursor)
            button.setAutoDefault(False)
            button.clicked.connect(lambda checked=False, value=text: self.handle(value, echo=False))
            choices.addWidget(button, len(label))
        layout.addLayout(choices)
        self.notice = QLabel(objectName="notice")
        layout.addWidget(self.notice)
        self.layout().addWidget(self.footer)
        self.footer.hide()

    def read(self, source):
        task, value = song_import.import_media, source
        if self.share:
            self.pending_url = source
            task, value = douyin_audio.import_link, (source, self.share.title)
        elif self.lx:
            task = lx_music.import_song
        try:
            Thread(target=_lookup, name="DoroMusicImport", daemon=False,
                   args=(self.resolved, self.ticket, task, value)).start()
        except RuntimeError:
            self._received(self.ticket, None, "没能开始导入，稍后再试吧。")

    def _active(self):
        return self.chat.import_card is self and self.chat.panel.dialogue.song_chat is self.chat

    def _same_session(self, anchor):
        return (not self.chat.pet.worker.closing.is_set() and not self.chat.panel.dialogue.changing_session()
                and (anchor and anchor[::2]) == (self.anchor and self.anchor[::2]))

    def _action(self):
        if self._active():
            self.dismiss()
        elif self.output or self.recording:
            self.chat._click(self)

    @Slot(object, object, str)
    def _received(self, ticket, result, error):
        if not self._active() or ticket is not self.ticket or ticket.is_set():
            return
        self.pending_url = None
        self.action.setToolTip("")
        if not self._same_session(self.chat.pet.worker.song_anchor):
            self.dismiss()
            return
        if error or not result:
            self.dismiss()
            self.state("没取到视频音轨" if self.share else "导入失败")
            reason = error or "这首歌没读出来，换一份文件试试吧～"
            if self.share and not self.store_only:
                self.chat.link_failed(self.share, reason)
            else:
                self.chat.say(reason)
            return
        self.media = result
        self.offer()

    def offer(self):
        track = self.media.track
        minutes, seconds = divmod(round(track.seconds), 60)
        self.describe(track.title, "")
        self.title.setText(self.title.fontMetrics().elidedText(self.name, Qt.ElideRight, 180))
        artist = track.artist or ("抖音视频" if self.share else "歌手未知")
        self.set_subtitle(f"{artist} · {minutes}:{seconds:02d}")
        short = self.subtitle.fontMetrics().elidedText(artist, Qt.ElideRight, 120)
        self.subtitle.setText(f"{short} · {minutes}:{seconds:02d}")
        if self.share:
            self.state("已入库，链接未缓存" if not self.media.link_saved else
                       "已找到本地缓存" if self.media.duplicate else "已提取视频音轨")
        else:
            self.state("曲库里已经有啦" if self.media.duplicate else
                       "已提取音轨并入库" if self.media.video else "已加入本地曲库")
        if self.store_only:
            self.dismiss()
            return
        self.cloud = self.chat.pet.cover_controls().cloud.isChecked()
        self.proposed = self.preset or ("whole" if self.share else None)
        self.prompt = self
        if track.seconds >= 75:
            hint = "也可回「最后一段副歌」或 00:45-01:15"
        elif track.seconds >= 2:
            hint = f"也可以回复时间段，如 00:00-00:{min(15, int(track.seconds)):02d}"
        else:
            hint = "这段很短，选整段就能听完整啦" if self.share else "这段很短，选整首就能听完整啦"
        self.notice.setText(hint + ("\n选副歌时可用点歌信息联网查歌词" if self.lx else "") + "\n" +
                            ("云端翻唱会上传音频和音色模型，按量计费" if self.cloud else "翻唱将使用本机显卡"))
        self.footer.show()
        self.setFixedHeight(78 + self.footer.sizeHint().height())
        self.until = monotonic() + 120
        self.timeout.start(120000)
        QTimer.singleShot(0, self.chat.panel, self.chat.panel.show_latest)

    def dismiss(self):
        if not self._active():
            return
        self.ticket.set()
        self.pending_url = None
        self.timeout.stop()
        self.footer.hide()
        self.setFixedHeight(78)
        if self.media is None:
            if self.lx:
                self.describe(self.lx.title, "洛雪点歌")
            elif not self.share:
                self.describe("本地歌曲", "本地导入")
            self.state("已取消等候" if self.lx else "已取消导入")
        self.chat.import_card = None

    def handle(self, text, *, echo=True):
        if not self._active():
            return False
        if self.until and monotonic() >= self.until:
            self.dismiss()
            return False
        try:
            if echo and self.chat.latest(self.prompt) and song_context.affirmative(text):
                # 只有卡片已经问了具体范围才可点头。下载中、只入库、范围未定都不能默认整首。
                if not self.media or self.store_only or not self.proposed:
                    self.chat.panel.add_bubble(text, mine=True)
                    self.chat.say("想听整首，还是只听一段呀？" if self.media else "我还在收歌，等卡片准备好再选呀～")
                    return True
                choice = self.proposed
            elif self.preset and text == "副歌":
                choice = self.preset
            elif self.lx and text in ("取消下载", "取消洛雪下载", "取消落雪下载"):
                choice = "cancel"
            else:
                choice = song_requests.import_choice(text.replace("整段", "整首") if self.share else text)
        except ValueError:
            self.chat.say("可以回我起止时间，比如 00:45-01:15，至少留 0.7 秒哦～")
            return True
        if choice is None:
            # 不把换话题之后的「整首」误解成对这张卡片的授权。
            if self.lx and not self.media and song_requests.lx_order(text) == self.lx:
                return False
            if self.media or self.share or self.lx:
                self.dismiss()
            else:
                self.store_only = True
            return False
        if echo:
            self.chat.panel.add_bubble(text, mine=True)
        if choice == "store" and self.media is None:
            self.store_only = True
            self.state("正在入库", "取消")
            return True
        if choice in ("cancel", "store"):
            self.dismiss()
            return True
        if self.media is None:
            self.chat.say("还在等洛雪的音频，等卡片准备好再选吧～" if self.lx else "还在读音轨呢，等卡片准备好再选吧～")
            return True
        if choice == "status":
            self.chat.say("收好啦，挑好想听的部分我就开唱～")
            return True
        anchor = self.chat.pet.worker.song_anchor
        if not self._same_session(anchor):
            self.dismiss()
            return True
        dialog = self.chat.pet.cover_controls()
        if dialog.busy:
            self.chat.say("等我把上一首准备好再选吧～")
            return True
        if self.cloud != dialog.cloud.isChecked():
            self.offer()
            self.proposed = choice
            mode = "云端会上传音频和音色模型，按量计费" if self.cloud else "会使用本机显卡"
            scope = ("整段" if self.share else "整首") if choice == "whole" else _scope(choice)
            self.prompt = self.chat.panel.add_bubble(f"翻唱方式变啦，{mode}。还要我唱{scope}吗？")
            return True
        clip = None if choice == "whole" else choice
        track = self.media.track
        if clip and clip.kind == "range" and clip.start + clip.seconds > track.seconds + .02:
            self.chat.say("这段超出歌曲时长啦，换个起止时间吧～")
            return True
        if not self.media.stamp:
            self.dismiss()
            self.state("请重发链接" if self.share else "请重新拖入")
            return True
        # 只沿用用户主动提交给洛雪的查询词，文件名和音频标签不参与联网搜词。
        song = Song(LocalLibrary(), track.title, track.artist, path=track.path, seconds=track.seconds,
                    clip=clip, file_stamp=self.media.stamp,
                    lyric_query=(self.lx.title, self.lx.artist) if self.lx else None)
        self.dismiss()
        dialog.sing_imported(self.chat, self, song, anchor)
        return True
