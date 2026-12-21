"""见闻页与浏览调度。只有界面线程更新控件，网络任务可以随暂停、退出作废。"""
from threading import Event, Thread

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QMessageBox

from core import explore, video, video_vision
from services import config, diagnostics, platforms
from time_system.network_clock import beijing_now
from ui.explore_view import DouyinDialog
from ui.settings import require_idle


class ExploreController(QObject):
    finished = Signal(object, object, str)

    def __init__(self, pet):
        super().__init__(pet)
        self.pet = pet
        self.root = pet.settings.parent
        self.panel = pet.panel
        self.page = self.panel.info_pages["explore"]
        self.panel.explore_requested.connect(self.show)
        self.page.back_requested.connect(self.panel.close_page)
        self.page.browse_requested.connect(self.browse)
        self.page.share_requested.connect(self.share_douyin)
        self.page.auto_changed.connect(self.set_auto)
        self.page.open_requested.connect(self.open_original)
        self.page.copy_open_requested.connect(lambda key: self.open_original(key, copied=True))
        self.page.draft_changed.connect(self.save_draft)
        self.page.discuss_requested.connect(self.discuss)
        self.page.clear_requested.connect(self.clear)
        self.page.video_requested.connect(self.choose_video)
        self.page.pause_requested.connect(self.pause_video)
        self.page.stop_requested.connect(self.stop_video)
        self.player = None
        self.play_thread = None
        self.last_watch = None
        self.progress_timer = QTimer(self, interval=250)
        self.progress_timer.timeout.connect(self._progress)
        self.timer = QTimer(self, singleShot=True)
        self.timer.timeout.connect(self._check_again)
        self.finished.connect(self._done)
        self.job = None
        self.sharing = None
        self.auto_job = False
        self.note = ""

    @property
    def busy(self):
        return self.job is not None

    def start(self):
        # 启动只安排一次本地评估。是否出发由意愿、冷却、免打扰和连接状态决定。
        self.timer.start(45_000)

    def _check_again(self):
        self.timer.start(5 * 60_000)
        self.tick()

    def stop(self):
        self.page.flush_draft()
        self.timer.stop()
        self.progress_timer.stop()
        if self.sharing:
            self.sharing.reject()
        if self.job:
            self.job.set()
        if self.play_thread and self.play_thread.is_alive():
            self.play_thread.join(timeout=.6)

    def _data(self):
        try:
            state = explore.load(self.root)
            return dict(items=state["items"], auto=state["auto"], busy=self.busy, note=self.note)
        except (OSError, ValueError, RecursionError):
            return dict(items=[], auto=False, note="无法读取浏览经历，原文件已保留。")

    def show(self):
        if not self.panel.isVisible():
            self.pet.show_panel()
        if self.panel.pages.currentWidget() != self.page:
            self.panel.show_page("explore", self._data())

    def _refresh(self, note=""):
        self.note = note
        if self.panel.pages.currentWidget() == self.page:
            self.page.render(**self._data())

    def tick(self):
        pet = self.pet
        if (self.busy or self.sharing or self.page.confirming_clear() or not pet.connected or pet.thinking_mode != "联网"
                or pet.worker.check_job or self.panel.dialogue.messages
                or self.panel.dialogue.editing or not pet.is_idle(allow_page=self.page)
                or (self.page.isVisible() and self.page.draft.hasFocus())):
            return
        try:
            now = beijing_now()
            if (explore.due(explore.load(self.root), now)
                    and config.load_config(self.root)["thinking"]["mode"] == "联网"
                    and explore.wants_to_explore(self.root, now)):
                self.browse("all", automatic=True)
        except (OSError, ValueError, RecursionError):
            self.note = "浏览经历暂不可用，自动浏览已暂停。"

    def browse(self, source, *, automatic=False):
        if self.busy or self.sharing or not platforms.supports(source, "browse"):
            return
        self._collect(source, automatic=automatic)

    def share_douyin(self):
        if self.busy or self.sharing or not platforms.supports("douyin", "import"):
            return
        online = self.pet.connected and self.pet.thinking_mode == "联网" and self.pet.worker.client is not None
        self.sharing = DouyinDialog(self.page, online)
        self.sharing.finished.connect(self._share_done)
        self.sharing.open()

    def _share_done(self, result):
        dialog, self.sharing = self.sharing, None
        dialog.deleteLater()
        if result == DouyinDialog.Accepted and not self.busy:
            self._collect("douyin", row=dialog.row, reflect=dialog.reflect.isChecked())

    def _collect(self, source, *, automatic=False, row=None, reflect=False):
        worker = self.pet.worker
        client = worker.client if self.pet.connected and (row is None or reflect) else None
        self.auto_job = automatic
        self.job = job = Event()
        self._refresh()

        def cancelled():
            return job.is_set() or worker.closing.is_set() or (client is not None and worker.client is not client)

        def run():
            try:
                if row is not None:
                    item, note = explore.add_douyin(self.root, client, row, reflect=reflect, cancelled=cancelled)
                else:
                    item, note = explore.browse(self.root, client, source, automatic=automatic,
                                                cancelled=cancelled, include_clips=automatic)
            except (OSError, ValueError, RecursionError):
                item, note = None, "读写文件失败，原有记录已保留。"
            except Exception as error:
                diagnostics.record("request", error)
                item, note = None, "这次没逛成，等一会儿再试试吧。"
            try:
                self.finished.emit(job, item, note)
            except RuntimeError:
                pass  # 窗口已退出

        Thread(target=run, name="doro-explore", daemon=True).start()

    def _done(self, job, item, note):
        if job is not self.job:
            return
        was_video = self.player is not None
        if was_video:
            self.progress_timer.stop()
            self.play_thread = None
            self.player = self.last_watch = None
            self.page.show_video()
        self.job = None
        self._refresh(("已经停下啦。" if was_video else "") if job.is_set() else note)
        if item and not job.is_set() and platforms.supports(item["source"], "import"):
            self.page.select_item(item["id"])
        if (not was_video and not job.is_set() and self.auto_job and item
                and platforms.supports(item["source"], "replay") and item["rating"] >= 0 and item["opinion"]):
            self._start_video(row=item, automatic=True)
            return
        if (not job.is_set() and self.auto_job and item and item["rating"] > 0
                and not self.panel.isVisible() and not self.pet.hint and self.pet.can_greet()):
            self.pet.notify("我发现了个有意思的，来看看嘛～", action=self.show)

    def choose_video(self, action, key):
        if self.busy or self.sharing or action not in ("clip", "local", "attach", "again"):
            return
        row = self._item(key) if action in ("attach", "again") else None
        if action in ("attach", "again") and (not row or not platforms.supports(
                row["source"], "attach" if action == "attach" else "replay")):
            return
        path = None
        if action in ("local", "attach"):
            path, _ = QFileDialog.getOpenFileName(
                self.page, "选择有权分享的视频（最长 30 分钟）", "",
                "视频 (*.mp4 *.m4v *.mov *.mkv *.webm)", options=QFileDialog.DontUseNativeDialog)
            if not path:
                return
            message = ("Doro 会在本机抽帧和转写语音，将部分画面和转写文字交给 DeepSeek 理解。"
                       "每部最多请求 2 次，计入用量。\n\n本机保留观看笔记与感想，不保存原片或路径。"
                       "请选择有权分享的内容。")
            if row:
                message += f"\n这次的笔记会关联到当前{platforms.NAMES[row['source']]}作品，请确认片源一致。"
            if QMessageBox.question(self.page, "一起看这部视频？", message,
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
        if not self.busy:
            self.page.sources.buttons()[0].click()
            self._start_video(path, row)

    def pause_video(self):
        if self.player:
            event = self.player.manual
            if event.is_set():
                event.clear()
            else:
                event.set()
            self._progress()

    def stop_video(self):
        if self.player:
            self.player.stop.set()
            self._progress()

    def _progress(self):
        player = self.player
        if not player:
            return
        panel = self.panel
        if (panel.busy or panel.entry.drafting() or panel.dialogue.messages
                or panel.dialogue.editing or panel.dialogue.held or panel.dialogue.sync_pending):
            player.chatting.set()
        else:
            player.chatting.clear()
        if self.auto_job and (not self.pet.connected or self.pet.thinking_mode != "联网"
                              or explore.quiet(beijing_now(), self.pet.rules)):
            player.stop.set()
        if self.last_watch is not player.row and player.row and player.row["watch"]["parts"]:
            self.last_watch = player.row
            self._refresh()
        clock = f"{video.stamp(player.position)} / {video.stamp(player.duration)}" if player.duration else ""
        self.page.show_video(f"{player.status()}  {clock}", player.manual.is_set())

    def _start_video(self, path=None, row=None, automatic=False):
        if self.busy:
            return
        worker = self.pet.worker
        client = worker.client if self.pet.connected else None
        self.player = player = video.Playback()
        self.job = player.stop
        self.auto_job = automatic
        self._progress()
        self._refresh()
        self.progress_timer.start()

        def disconnected():
            return worker.closing.is_set() or (client is not None and worker.client is not client)

        def run():
            item = None
            try:
                note = video.watch(self.root, client, player, path=path, row=row, automatic=automatic,
                                   disconnected=disconnected)
                item = player.row
            except InterruptedError:
                note = "已停下，保留看过的部分。"
            except video_vision.Unavailable as error:
                note = str(error)
            except (ValueError, OSError, ImportError, RecursionError) as error:
                diagnostics.record("request", error)
                note = "视频或记录读取失败，请检查片源、网络和解码环境。"
            except Exception as error:
                diagnostics.record("request", error)
                note = "画面理解暂时失败，没看清的部分不会记下来。"
            try:
                self.finished.emit(player.stop, item, note)
            except RuntimeError:
                pass

        self.play_thread = Thread(target=run, name="doro-video", daemon=True)
        self.play_thread.start()

    def _save(self, **fields):
        try:
            explore.change(self.root, **fields)
            self._refresh()
        except (OSError, ValueError, RecursionError):
            self._refresh("没能保存操作，原有记录已保留。")

    def set_auto(self, enabled):
        if not enabled and self.busy and self.auto_job:
            self.job.set()
        self._save(auto=enabled)

    def clear(self):
        if self.busy or self.sharing or not self.page.isVisible() or not self.page.confirming_clear():
            return
        self._save(items=[])

    def _item(self, key):
        return next((row for row in self._data()["items"] if row["id"] == key), None)

    def save_draft(self, key, text):
        try:
            saved = explore.save_draft(self.root, key, text)
        except (OSError, ValueError, RecursionError):
            saved = False
        self.page.draft_result(key, saved)

    def open_original(self, key, *, copied=False):
        row = self._item(key)
        opened = (row and platforms.supports(row["source"], "open")
                  and platforms.valid_url(row["source"], row["url"])
                  and QDesktopServices.openUrl(QUrl(row["url"])))
        if copied:
            self._refresh("已复制并请求打开原作，未发布。" if opened else "已复制草稿，未能打开原作。")
        elif row and not opened:
            self._refresh("浏览器暂时打不开，稍后再试试。")

    def discuss(self, key):
        row = self._item(key)
        if not row:
            return
        try:
            require_idle(self.pet)
        except ValueError as error:
            self._refresh(str(error))
            return
        panel = self.panel
        if panel.entry.drafting() or panel.dialogue.messages or panel.dialogue.editing:
            self._refresh("输入框还有没发完的话，先帮你留着啦。")
            return
        panel.close_page()
        panel.entry.setText(explore.question(row))
        panel.entry.setFocus()
