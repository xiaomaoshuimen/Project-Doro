"""离屏操作真实桌宠入口，用短命 Python 子进程模拟输出，不启动任何模型或播放器。"""
import json
import os
import sys
import time
import unittest
import wave
from threading import Event
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QProcess
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from services import cover, netease, song_sources
from tests.look_fixtures import make_look_pack
from ui import desktop
from ui.pet_worker import ChatWorker
from ui.song_card import SongCard


def event(kind, message, percent, **data):
    return cover.EVENT_MARK + json.dumps(dict(kind=kind, message=message, percent=percent, **data),
                                         ensure_ascii=False)


class CoverUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.enterContext(patch("ui.cover_ui.cloud_cover.enabled", return_value=False))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(desktop, "ASSETS", self.root / "assets"))
        self.enterContext(patch.object(cover, "HOME", self.root))
        self.env = self.enterContext(patch.object(cover, "environment_error", return_value=""))
        self.command = self.enterContext(patch.object(cover, "cover_command"))
        self.launch = self.enterContext(patch("ui.cover_ui.QDesktopServices.openUrl", return_value=True))
        self.player = self.enterContext(patch("ui.cover_ui.Player")).return_value
        self.player.play.return_value = self.player.playing.return_value = True
        self.taste = self.enterContext(patch("ui.cover_ui.music_taste"))
        self.taste.begin.return_value = None
        self.player.played_seconds.return_value = self.player.total_seconds.return_value = None
        self.online = self.enterContext(patch("services.ccmixter.CCMixter.search", return_value=[]))
        for provider in ("openverse.Openverse", "openverse.WikimediaCommons", "song_catalog.MusicBrainz", "netease.Netease"):
            self.enterContext(patch(f"services.{provider}.search", return_value=[]))
        self.track = self.root / "songs" / "夏天的风.mp3"
        self.track.parent.mkdir()
        self.track.touch()
        (self.root / "cover-profile.json").touch()
        make_look_pack(self.root)
        self.pet = desktop.Pet(ChatWorker(), self.root / "settings.json")
        self.addCleanup(self.dispose)
        self.pet.show()
        self.panel = self.pet.panel
        self.panel.dialogue.answered("我在听")

    def dispose(self):
        self.pet.shutdown()
        self.pet.hide()
        self.panel.deleteLater()
        self.pet.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def wait(self, condition):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            QTest.qWait(5)
            time.sleep(.005)  # 让后台解码线程也能拿到 Python 解释器。
            if condition():
                return
        self.fail("等待翻唱界面更新超时")

    def run_job(self, code):
        self.command.return_value = [sys.executable, "-I", "-B", "-u", "-X", "utf8", "-c", code]
        self.pet.open_cover("夏天的风")
        dialog = self.pet.cover_dialog
        return dialog

    def chat(self, text):
        self.panel.entry.setText(text)
        self.panel.submit()
        self.assertFalse(self.panel.entry.text())

    def lines(self):
        return [self.panel.bubbles.itemAt(i).widget().toPlainText()
                for i in range(self.panel.bubbles.count())]

    def fake_cloud(self):
        self.enterContext(patch("ui.cover_ui.cloud_cover.enabled", return_value=True))
        output = dict(card="3090", folder=str(self.root))
        for key, name in (("mp3", "mix.mp3"), ("audio", "mix.wav"), ("dry", "dry.wav")):
            path = self.root / name
            path.touch()
            output[key] = str(path)
        return self.enterContext(patch("ui.cover_ui.cloud_cover.run", return_value=output))

    def wav_fixture(self):
        self.track = self.track.rename(self.track.with_suffix(".wav"))
        with wave.open(str(self.track), "wb") as stream:
            stream.setparams((1, 2, 16000, 0, "NONE", ""))
            stream.writeframes(b"\x00\x20\x00\xe0" * 32000)

    def music_fixture(self):
        self.recording = song_sources.Song(netease.Netease(), "夏天的风", "温岚",
            page="https://music.163.com/song?id=298213", discovery_only=True,
            track_id=298213, album="温式效应", seconds=4, duration="00:04")
        self.other = song_sources.Song(netease.Netease(), "夏天的风", "另一位",
            discovery_only=True, track_id=1122, album="别的专辑", seconds=74, duration="01:14")
        self.search_wy = self.enterContext(patch.object(netease.Netease, "search", return_value=[self.recording]))
        self.words = self.enterContext(patch.object(netease.Netease, "lyric",
            return_value="[00:01.00]测试唱句\n[00:02.00]下一行"))
        self.pet.show_panel()

    def test_netease_lyrics_in_chat_to_local_clip_without_charging_for_query(self):
        self.music_fixture()
        self.wav_fixture()
        run = self.fake_cloud()
        self.chat("查歌词 温岚 - 夏天的风")
        d = self.pet.cover_dialog
        view = d.music
        self.wait(lambda: view.pending is None)
        self.assertFalse(d.isVisible() or view.isVisible())
        self.assertIn("温式效应", self.lines()[-1])
        self.assertNotIn("测试唱句", "".join(self.lines()))
        self.assertEqual(view.lines.toPlainText(), self.words.return_value)
        self.assertTrue(self.pet.worker.inbox.empty())
        self.online.assert_not_called()
        run.assert_not_called()
        self.player.play.assert_not_called()
        self.chat("查看完整歌词")
        self.assertTrue(view.isVisible())
        view.close()
        self.chat("唱《夏天的风》从「测试唱句」开始2秒")
        self.wait(lambda: not d.busy)
        self.assertEqual(d.section[:2], (1, 2))
        self.assertIn("网易云", d.section[2])
        self.assertFalse(self.track.with_suffix(".lrc").exists())
        run.assert_called_once()
        self.words.assert_called_once()

    def test_netease_search_pick_lyrics_does_not_order_song(self):
        self.music_fixture()
        run = self.fake_cloud()
        self.search_wy.return_value = [self.recording, self.other]
        self.chat("网易云搜《夏天的风》")
        view = self.pet.cover_dialog.music
        self.wait(lambda: view.pending is None)
        self.assertIn("另一位", self.lines()[-1])
        self.words.assert_not_called()
        self.chat("第二首歌词")
        self.wait(lambda: view.pending is None)
        self.assertEqual(self.words.call_args.args[0], self.other)
        self.assertEqual(view.timeline.song.track_id, 1122)
        self.pet.open_cover()
        self.pet.cover_dialog.music_button.click()
        self.assertTrue(view.isVisible())
        view.tracks.setCurrentRow(0)
        view.read_button.click()
        self.wait(lambda: view.pending is None)
        self.assertEqual(view.timeline.song.track_id, 298213)
        self.assertEqual(view.tracks.count(), 2)
        view.page.click()
        self.assertEqual(self.launch.call_args.args[0].toString(), self.recording.page)
        self.player.play.assert_not_called()
        run.assert_not_called()

    def test_netease_id_without_local_model_and_error(self):
        self.music_fixture()
        self.env.return_value = "未安装语音环境"
        self.pet.open_cover()
        d = self.pet.cover_dialog
        d.music_button.click()
        view = d.music
        self.words.side_effect = ValueError("这版还没有歌词。")
        with patch.object(netease.Netease, "by_id", return_value=self.recording) as by_id:
            view.query.setText("https://music.163.com/song?id=298213&userid=456")
            view.find.click()
            self.wait(lambda: view.pending is None)
            self.assertEqual(by_id.call_args.args[0], 298213)
        self.assertNotIn("userid", view.query.text())
        self.assertIn("没有歌词", view.status.text())
        self.assertFalse(view.lines.toPlainText())
        self.assertTrue(view.read_button.isEnabled())
        self.assertIsNone(view.timeline)
        self.command.assert_not_called()
        self.search_wy.assert_not_called()

    def test_netease_detach_cancels_result_and_protects_draft(self):
        self.music_fixture()
        started, finish = Event(), Event()
        self.addCleanup(finish.set)
        def slow(title, cancel, artist):
            started.set()
            finish.wait(3)
            return [self.recording]
        self.search_wy.side_effect = slow
        self.chat("查歌词 温岚 - 夏天的风")
        self.wait(started.is_set)
        view = self.pet.cover_dialog.music
        ticket = view.pending
        self.panel.entry.setText("我的草稿")
        self.panel.dialogue.song_chat.detach()
        self.assertTrue(ticket.is_set())
        finish.set()
        view._resolved(ticket, [self.recording], "")
        self.assertFalse(view.songs)
        self.assertEqual(self.panel.entry.text(), "我的草稿")
        self.words.assert_not_called()

    def test_share_search_choose_clip_prepare_before_cloud_and_cache(self):
        run = self.fake_cloud()
        request = self.enterContext(patch.object(self.pet.worker, "request_feedback", return_value=False))
        self.wav_fixture()
        inspected = []
        def observe(source, cancel, progress):
            with wave.open(str(source)) as data:
                inspected.append((source, data.getnframes() / data.getframerate()))
            return run.return_value.copy()
        run.side_effect = observe
        self.pet.show_panel()
        self.enterContext(patch("services.douyin_audio.import_link", side_effect=ValueError("取不到视频音轨。")))
        self.chat("听歌吧 《夏天的风》 https://v.douyin.com/6Xn9gpA1LSE/")
        self.wait(lambda: self.pet.cover_dialog is not None)
        dialog = self.pet.cover_dialog
        self.wait(lambda: not dialog.busy)
        self.assertNotIn("6Xn9gp", "".join(self.lines()))
        self.assertIn("和视频里的剪辑可能不同", self.lines()[-1])
        self.assertIn("云端会计费", self.lines()[-1])
        self.chat("第二首整首")
        self.assertEqual(dialog.segment.value().kind, "excerpt")
        run.assert_not_called()
        self.chat("第一首 00:01-00:03")
        self.wait(lambda: not dialog.busy)
        self.assertFalse(dialog.isVisible())
        self.assertIn("00:01–00:03", self.lines()[-2])
        self.assertEqual(request.call_args.args[1].event, "clip_ready")
        self.assertEqual(inspected[0][1], 2)
        self.assertNotEqual(inspected[0][0], self.track)
        self.assertFalse(inspected[0][0].exists())
        self.assertTrue(self.track.is_file())
        self.chat("唱《夏天的风》00:01-00:03")
        self.wait(lambda: not dialog.busy)
        run.assert_called_once()
        request.assert_called_once()
        self.assertEqual(self.player.play.call_count, 2)
        self.chat("唱《夏天的风》00:01-00:02")
        self.wait(lambda: not dialog.busy)
        self.assertEqual(inspected[1][1], 1)
        self.online.assert_not_called()

    def test_search_then_unavailable_lyrics_never_fall_back_to_whole(self):
        run = self.fake_cloud()
        self.pet.show_panel()
        self.chat("搜歌 夏天的风")
        dialog = self.pet.cover_dialog
        self.wait(lambda: not dialog.busy)
        self.assertIn("第一首", self.lines()[-1])
        self.chat("第一首从「夏天」开始2秒")
        self.wait(lambda: not dialog.busy)
        self.assertIn(".lrc", self.lines()[-1])
        run.assert_not_called()
        self.assertFalse(list((self.root / "temp").iterdir()))
        self.player.play.assert_not_called()

    def test_manual_range_and_metadata_only(self):
        run = self.fake_cloud()
        self.wav_fixture()
        self.pet.open_cover()
        dialog = self.pet.cover_dialog
        self.online.return_value = [song_sources.Song(
            song_sources.MusicBrainz(), "夜空", "小星", page="https://musicbrainz.org/", discovery_only=True)]
        dialog.query.setText("夜空")
        dialog.search.click()
        self.wait(lambda: not dialog.busy)
        self.assertTrue(dialog.website.isVisible())
        self.assertFalse(dialog.start.isEnabled())
        self.assertIn("曲目信息", dialog.status.text())
        dialog._select(self.track)
        dialog.segment.mode.setCurrentIndex(dialog.segment.mode.findData("range"))
        dialog.segment.detail.setText("00:02-00:01")
        dialog.start.click()
        self.assertFalse(dialog.busy)
        run.assert_not_called()
        dialog.segment.detail.setText("00:01-00:02")
        dialog.start.click()
        self.wait(lambda: not dialog.busy)
        self.assertEqual(dialog.section[:2], (1, 1))
        run.assert_called_once()
        self.assertNotEqual(run.call_args.args[0], self.track)
        self.player.play.assert_called_once()

    def test_chat_request_in_background_and_menu_opens_same_dialog(self):
        menu = self.pet.make_menu()
        next(a for a in menu.actions() if a.text() == "点歌翻唱").trigger()
        dialog = self.pet.cover_dialog
        self.assertTrue(dialog.isVisible())
        self.assertFalse(dialog.isModal())
        self.assertFalse(dialog.start.isEnabled())
        dialog.close()
        self.panel.entry.setText("还在写的草稿")
        self.panel.menu.items["点歌翻唱"].click()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(self.panel.entry.text(), "还在写的草稿")
        dialog.close()
        self.command.return_value = [sys.executable, "-c", "import time; time.sleep(5)"]
        self.panel.entry.setText("Doro，唱《夏天的风》")
        self.panel.submit()
        self.assertIs(dialog, self.pet.cover_dialog)
        self.assertFalse(dialog.isVisible())
        self.wait(lambda: dialog.source == self.track)
        self.command.assert_called_once_with(self.track)
        self.online.assert_not_called()
        dialog.cancel.click()
        self.wait(lambda: not dialog.busy)
        self.assertEqual(self.panel.entry.text(), "")
        self.assertTrue(self.panel.send("翻唱 另一首"))
        self.wait(lambda: not dialog.busy)
        self.assertEqual(self.online.call_args.args[0], "另一首")
        self.assertIn("没找到", self.lines()[-1])
        self.assertFalse(dialog.isVisible())
        self.assertIsNone(dialog.source)
        self.assertFalse(dialog.start.isEnabled())
        with patch("ui.cover_ui.QFileDialog.getOpenFileName", return_value=(str(self.track), "")):
            dialog.pick.click()
        self.assertEqual(dialog.source, self.track)
        self.assertTrue(dialog.start.isEnabled())
        self.assertTrue(self.pet.worker.inbox.empty())
        self.assertFalse(self.panel.dialogue.messages)
        self.command.assert_called_once()

    def test_card_plays_before_personal_note_and_requests_it_only_for_a_new_cover(self):
        run = self.fake_cloud()
        request = self.enterContext(patch.object(self.pet.worker, "request_feedback", return_value=True))
        self.pet.show_panel()
        self.chat("唱《夏天的风》")
        d = self.pet.cover_dialog
        self.wait(lambda: not d.busy)
        card = self.panel.dialogue.song_chat.card
        self.assertEqual(len(self.lines()), 3)
        self.assertRegex(self.lines()[1], "先听|先学")
        self.assertTrue(card.action.voice)
        self.assertEqual(card.action.caption, "夏天的风")
        self.assertTrue(d.playback_active)
        self.assertEqual(card.action.text(), "暂停")
        plan = request.call_args.args[1]
        self.assertEqual((plan.event, plan.recent), ("song_ready", ()))
        self.assertNotIn("夏天的风", str(plan))
        self.panel.entry.setText("待发草稿")
        self.pet.worker.feedback_ready.emit(plan, "这首我想挨着你一起听呀～")
        self.pet.worker.feedback_ready.emit(plan, "迟到的重复回应")
        self.assertEqual(self.lines()[3:], ["这首我想挨着你一起听呀～"])
        card.action.click()
        self.assertEqual(card.action.text(), "继续")
        self.assertEqual(self.panel.song_bar.pause.text(), "继续")
        self.panel.song_bar.pause.click()
        self.assertEqual(card.action.text(), "暂停")
        self.player.playing.return_value = False
        d._poll()
        self.assertEqual(card.action.text(), "重听")
        card.action.click()
        self.assertTrue(d.playback_active)
        self.assertEqual(card.action.text(), "暂停")
        self.assertEqual(self.panel.entry.text(), "待发草稿")
        self.assertEqual(len(self.lines()), 4)
        self.assertEqual(self.player.play.call_count, 2)
        self.assertTrue(self.pet.worker.inbox.empty())
        run.assert_called_once()
        request.assert_called_once()

    def test_mood_is_read_before_and_after_singing_without_a_second_model_call(self):
        run = self.fake_cloud()
        finish = Event()
        self.addCleanup(finish.set)
        run.side_effect = lambda *args: run.return_value if finish.wait(4) else None
        request = self.enterContext(patch.object(self.pet.worker, "request_feedback", return_value=False))
        mood = self.enterContext(patch("ui.dialogue.emotions.load_mood", return_value={"害羞": 55}))
        self.pet.show_panel()
        self.chat("唱《夏天的风》")
        self.wait(lambda: run.called)
        self.assertRegex(self.lines()[-1], "偷偷|害羞|小声")
        request.assert_not_called()
        mood.return_value = {"期待": 60}
        finish.set()
        self.wait(lambda: self.player.play.called)
        request.assert_called_once()
        self.assertEqual(request.call_args.args[2], mood.return_value)
        self.assertEqual(self.lines()[-1], request.call_args.args[1].fallback)
        self.assertIn("播放中", self.lines()[-2])
        self.assertEqual(len(self.lines()), 4)

    def test_slow_song_note_falls_back_once_and_never_crosses_chats(self):
        self.fake_cloud()
        request = self.enterContext(patch.object(self.pet.worker, "request_feedback", return_value=True))
        self.chat("唱《夏天的风》")
        d = self.pet.cover_dialog
        self.wait(lambda: not d.busy)
        plan = request.call_args.args[1]
        self.pet.feedback._timeout()
        self.pet.worker.feedback_ready.emit(plan, "旧请求")
        self.assertEqual(self.lines()[3:], [plan.fallback])
        d.cache.clear()
        self.chat("唱《夏天的风》")
        self.wait(lambda: not d.busy)
        plan = request.call_args.args[1]
        self.assertIs(self.pet.feedback.pending, plan)
        self.pet.clear_chat_view()
        self.pet.worker.feedback_ready.emit(plan, "这条不能出现在新对话")
        self.assertEqual(self.lines(), [])
        self.assertIsNone(self.pet.feedback.pending)
        self.assertIsNone(self.pet.feedback.song_target)

    def test_old_card_replays_its_own_file_and_missing_file_cannot_start_a_job(self):
        run = self.fake_cloud()
        other = self.track.with_name("春日.mp3")
        other.touch()
        second_mix = self.root / "spring.mp3"
        second_mix.touch()
        run.side_effect = [run.return_value, dict(run.return_value, mp3=str(second_mix))]
        self.chat("唱《夏天的风》")
        d = self.pet.cover_dialog
        self.wait(lambda: not d.busy)
        first = self.panel.dialogue.song_chat.card
        self.chat("唱《春日》")
        self.wait(lambda: not d.busy)
        second = self.panel.dialogue.song_chat.card
        self.assertIsNot(first, second)
        self.assertEqual(first.action.text(), "重听")
        self.assertEqual(second.action.text(), "暂停")
        first.action.click()
        self.player.play.assert_called_with(self.root / "mix.mp3")
        self.assertIn("夏天的风", self.panel.song_bar.label.text())
        self.assertEqual(second.action.text(), "重听")
        self.assertEqual(first.action.text(), "暂停")
        second_mix.unlink()
        second.action.click()
        self.assertFalse(second.action.isEnabled())
        self.assertIn("找不到", self.lines()[-1])
        self.assertEqual(first.action.text(), "暂停")
        self.assertEqual(run.call_count, 2)
        self.assertEqual(self.player.play.call_count, 3)

    def test_pending_card_survives_chat_trimming_and_never_reports_success_on_failure(self):
        run = self.fake_cloud()
        run.side_effect = ValueError("测试任务失败")
        self.panel.MAX_BUBBLES = 4
        self.chat("唱《夏天的风》")
        d = self.pet.cover_dialog
        card = self.panel.dialogue.song_chat.card
        for i in range(10):
            self.panel.add_bubble(str(i))
        self.wait(lambda: not d.busy)
        self.assertEqual(card.status.text(), "没能唱完")
        self.assertFalse(card.action.isEnabled())
        self.assertEqual(self.lines()[-1], "测试任务失败")
        self.assertIsNone(self.pet.feedback.pending)
        self.player.play.assert_not_called()

    def test_chat_song_bar_preserves_draft_and_shares_playback_with_manual_controls(self):
        run = self.fake_cloud()
        self.pet.show_panel()
        bar = self.panel.song_bar
        self.assertFalse(bar.isVisible())
        self.chat("唱《夏天的风》")
        d = self.pet.cover_dialog
        self.wait(lambda: not d.busy)
        self.assertTrue(bar.isVisible())
        self.assertIn("夏天的风", bar.label.text())
        self.assertFalse(d.isVisible())
        before = self.lines()
        self.panel.entry.setText("还没写完")
        bar.pause.click()
        self.assertEqual(bar.pause.text(), "继续")
        self.assertIn("已暂停", bar.label.text())
        self.assertFalse(d.poll.isActive())
        self.assertIn("点歌翻唱", self.pet.updater._blocked())
        self.player.playing.reset_mock()
        d._poll()
        self.player.playing.assert_not_called()
        self.panel.hide()
        self.pet.show_panel()
        self.assertTrue(bar.isVisible())
        self.assertEqual(bar.pause.text(), "继续")
        self.pet.open_cover()
        self.assertTrue(d.pause_button.isVisible())
        self.assertEqual(d.pause_button.text(), "继续")
        d.pause_button.click()
        self.assertEqual(bar.pause.text(), "暂停")
        self.assertTrue(d.poll.isActive())
        self.player.resume.assert_called_once()
        d.close()
        bar.pause.click()
        bar.stop.click()
        self.assertFalse(bar.isVisible())
        self.assertFalse(d.playback_active)
        self.assertEqual(d.play.text(), "播放")
        self.assertEqual(self.panel.entry.text(), "还没写完")
        self.assertEqual(self.lines(), [line.replace("播放中", "已唱好") for line in before])
        self.player.play.assert_called_once()
        self.launch.assert_not_called()
        run.assert_called_once()

    def test_chat_commands_pause_resume_and_finish_without_rerunning_cover(self):
        run = self.fake_cloud()
        self.pet.show_panel()
        self.chat("暂停播放")
        self.assertIsNone(self.pet.cover_dialog)
        self.assertIn("没在放歌", self.lines()[-1])
        self.chat("唱《夏天的风》")
        d = self.pet.cover_dialog
        self.wait(lambda: not d.busy)
        bar = self.panel.song_bar
        self.chat("暂停播放")
        self.chat("先暂停一下吧")
        self.chat("翻唱进度")
        self.assertIn("暂停", self.lines()[-1])
        self.player.pause.assert_called_once()
        self.assertEqual(bar.pause.text(), "继续")
        self.chat("Doro，继续播放")
        self.chat("接着放")
        self.player.resume.assert_called_once()
        self.assertEqual(bar.pause.text(), "暂停")
        self.player.play.assert_called_once()
        self.player.playing.return_value = False
        d._poll()
        self.assertFalse(bar.isVisible())
        self.chat("继续播放")
        self.assertIn("再放一遍", self.lines()[-1])
        self.player.resume.assert_called_once()
        self.chat("再放一遍")
        self.assertTrue(bar.isVisible())
        self.player.playing.return_value = True
        self.chat("暂停音乐")
        self.chat("停止播放")
        self.assertFalse(bar.isVisible())
        self.assertFalse(d.playback_active)
        self.assertTrue(self.pet.worker.inbox.empty())
        run.assert_called_once()

    def test_music_taste_waits_for_confirmed_progress_and_survives_pause(self):
        ticket = object()
        self.taste.begin.return_value = ticket
        self.player.total_seconds.return_value = 180
        self.fake_cloud()
        self.pet.show_panel()
        self.chat("唱《夏天的风》")
        d = self.pet.cover_dialog
        self.wait(lambda: not d.busy)
        self.taste.begin.assert_called_once_with(self.root, self.root / "mix.mp3", "夏天的风")
        self.player.played_seconds.return_value = 23.999
        d._poll()
        self.assertTrue(d.set_paused(True))
        self.player.played_seconds.return_value = 24.25
        d._poll()
        self.taste.submit.assert_not_called()
        self.assertTrue(d.set_paused(False))
        d._poll()
        d._poll()
        self.taste.submit.assert_called_once_with(ticket, 24.25)
        self.taste.begin.assert_called_once()

    def test_music_taste_clip_unknown_length_and_replay(self):
        d = self.pet.cover_controls()
        d.output = {"mp3": str(self.track)}
        for length, threshold in ((7.2, 6.2), (5, 4.5), (None, 6)):
            with self.subTest(length=length):
                ticket = object()
                self.taste.begin.return_value = ticket
                self.taste.submit.reset_mock()
                self.player.total_seconds.return_value = length
                d._listen(cached=True, replay=True)
                self.taste.begin.assert_called_with(self.root, self.track, "")
                for value in (None, float("nan"), threshold - 0.001):
                    self.player.played_seconds.return_value = value
                    d._poll()
                self.taste.submit.assert_not_called()
                self.player.played_seconds.return_value = threshold
                d._poll()
                self.taste.submit.assert_called_once_with(ticket, threshold)
                d.stop_playback()

    def test_music_taste_overreported_duration_uses_only_confirmed_progress(self):
        d = self.pet.cover_controls()
        d.output = {"mp3": str(self.track)}
        ticket = object()
        self.taste.begin.return_value = ticket
        self.player.total_seconds.return_value = 13
        self.player.played_seconds.return_value = 9.25
        d._listen(cached=True, replay=True)
        d._poll()
        self.taste.submit.assert_not_called()
        self.player.playing.return_value = False
        d._poll()
        self.taste.submit.assert_called_once_with(ticket, 9.25)
        self.player.played_seconds.assert_called_once()

    def test_music_taste_skips_failure_short_tracks_and_cancelled_playback(self):
        d = self.pet.cover_controls()
        d.output = {"mp3": str(self.track)}
        self.player.play.return_value = False
        d._listen()
        self.taste.begin.assert_not_called()
        self.player.play.return_value = True
        d._listen()
        d._poll()
        self.player.total_seconds.assert_not_called()  # 没有观察许可
        self.taste.begin.return_value = object()
        self.player.total_seconds.return_value = 4.0
        d._listen()
        d._poll()
        self.player.played_seconds.assert_not_called()
        self.player.total_seconds.return_value = 180
        self.player.played_seconds.return_value = 30
        d._listen()
        self.player.playing.return_value = False
        d._poll()
        self.player.played_seconds.assert_not_called()
        self.player.playing.return_value = True
        for cancel in (d.stop_playback, lambda: d._select(None), d.stop):
            d.output = {"mp3": str(self.track)}
            d._listen()
            cancel()
            d._poll()
            self.assertIsNone(d._pending_listen)
        self.taste.submit.assert_not_called()

    def test_music_taste_exceptions_do_not_interrupt_or_retry_playback(self):
        d = self.pet.cover_controls()
        d.output = {"mp3": str(self.track)}
        self.taste.begin.side_effect = [ValueError, object(), object()]
        self.player.played_seconds.side_effect = [OSError, 10.0]
        self.taste.submit.side_effect = RuntimeError
        for _ in range(3):
            d._listen()
            d._poll()
            d._poll()
            self.assertTrue(d.playback_active)
            d.stop_playback()
        self.taste.submit.assert_called_once()

    def test_failed_pause_and_resume_do_not_flip_chat_button(self):
        self.fake_cloud()
        self.pet.show_panel()
        self.chat("唱《夏天的风》")
        d = self.pet.cover_dialog
        self.wait(lambda: not d.busy)
        bar = self.panel.song_bar
        self.player.pause.side_effect = [False, True]
        self.chat("暂停播放")
        self.assertIn("没能暂停", self.lines()[-1])
        self.assertTrue(d.poll.isActive())
        self.assertEqual(bar.pause.text(), "暂停")
        bar.pause.click()
        self.player.resume.return_value = False
        self.chat("继续播放")
        self.assertIn("没能继续", self.lines()[-1])
        self.assertEqual(bar.pause.text(), "继续")
        self.assertTrue(d.paused)
        d.play.click()
        self.assertFalse(bar.isVisible())
        self.launch.assert_not_called()

    def test_chat_cloud_completion_is_announced_before_autoplay_and_keeps_draft(self):
        run = self.fake_cloud()
        finish = Event()
        self.addCleanup(finish.set)
        def work(source, cancel, progress):
            progress(37, "不应该显示在聊天里")
            finish.wait(4)
            return run.return_value
        run.side_effect = work
        announced = []
        self.player.play.side_effect = lambda path: announced.append(self.lines()[-1]) or True
        self.pet.show_panel()
        order = "Doro，给我唱一首《夏天的风》吧～"
        self.chat(order)
        d = self.pet.cover_dialog
        self.assertFalse(d.isVisible())
        self.assertEqual(self.lines()[-2], order)
        self.assertIn("准备《夏天的风》", self.lines()[-1])
        card = self.panel.bubbles.itemAt(1).widget()
        self.assertIsInstance(card, SongCard)
        self.assertEqual(card.status.text(), "准备中")
        self.assertTrue(card.isHidden())
        self.assertFalse(card.action.isEnabled())
        self.wait(lambda: d.progress.value() == 37)
        self.assertTrue(card.isHidden())
        self.assertRegex(self.lines()[-1], "先听|先学")
        self.panel.dialogue.song_chat.learning(None)
        self.assertEqual(len(self.lines()), 3)
        self.assertFalse(self.panel.song_bar.isVisible())
        self.chat("暂停播放")
        self.chat("继续播放")
        self.assertIn("还没开始播放", self.lines()[-1])
        self.assertFalse(d.cancelled)
        self.player.pause.assert_not_called()
        self.player.resume.assert_not_called()
        self.assertNotIn("不应该显示", "".join(self.lines()))
        self.chat("唱好了吗？")
        self.assertIn("还在准备", self.lines()[-1])
        self.chat(order)
        self.assertIn("上一首", self.lines()[-1])
        self.assertTrue(self.pet.worker.inbox.empty())
        self.chat("我今天有件好事")
        self.panel.entry.setText("还没打完呢")
        finish.set()
        self.wait(lambda: not d.busy)
        self.assertFalse(d.isVisible())
        self.assertIn("准备好啦", announced[0])
        self.assertIs(self.panel.bubbles.itemAt(self.panel.bubbles.count() - 2).widget(), card)
        self.assertTrue(card.action.isVisible())
        self.assertTrue(card.action.voice)
        self.assertEqual(card.action.text(), "暂停")
        self.assertIn("我今天有件好事", self.lines()[-3])
        self.assertEqual(self.panel.entry.text(), "还没打完呢")
        self.assertEqual(self.panel.dialogue.lines, ["我今天有件好事"])
        self.player.play.assert_called_once_with(self.root / "mix.mp3")
        self.assertFalse(self.pet.hint)
        self.panel.entry.clear()
        self.chat("停止播放")
        self.assertFalse(d.poll.isActive())
        self.chat("再放一遍")
        self.assertTrue(d.poll.isActive())
        self.assertEqual(self.player.play.call_count, 2)
        self.chat(order)
        self.wait(lambda: not d.busy)
        self.assertEqual(self.player.play.call_count, 3)
        self.assertEqual(sum("先学" in line or "先听" in line for line in self.lines()), 1)
        run.assert_called_once()
        self.command.assert_not_called()
        self.launch.assert_not_called()

    def test_title_then_version_in_chat_and_result_when_panel_hidden(self):
        run = self.fake_cloud()
        other = self.track.with_suffix(".wav")
        other.touch()
        self.pet.show_panel()
        self.chat("Doro，唱首歌吧")
        self.assertIsNone(self.pet.cover_dialog)
        self.assertIn("歌名", self.lines()[-1])
        self.chat("《夏天的风》")
        d = self.pet.cover_dialog
        self.wait(lambda: not d.busy)
        self.assertIn("1. 夏天的风.mp3", self.lines()[-1])
        self.assertIn("2. 夏天的风.wav", self.lines()[-1])
        self.assertFalse(d.isVisible())
        self.chat("选第三个")
        self.assertIn("2 个版本", self.lines()[-1])
        run.assert_not_called()
        self.chat("第二首")
        self.panel.hide()
        self.wait(lambda: not d.busy)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], other)
        self.assertFalse(d.isVisible())
        self.assertFalse(self.panel.isVisible())
        self.assertIn("准备好啦", self.pet.hint)
        self.assertTrue(self.lines()[-1])
        self.assertEqual(self.panel.dialogue.song_chat.card.action.text(), "暂停")
        self.player.play.assert_called_once()
        self.assertTrue(self.pet.worker.inbox.empty())

    def test_switch_chat_does_not_leak_result_or_open_window(self):
        self.fake_cloud()
        self.pet.show_panel()
        self.chat("我想听你唱夏天的风")
        d = self.pet.cover_dialog
        self.pet.clear_chat_view()
        self.wait(lambda: not d.busy)
        self.assertEqual(self.lines(), [])
        self.assertIn("准备好啦", self.pet.hint)
        self.assertNotIn("夏天的风", self.pet.hint)
        self.assertFalse(d.isVisible())
        self.player.play.assert_called_once()

    def test_cancelled_chat_cloud_job_reports_shutdown_error_and_never_plays(self):
        run = self.fake_cloud()
        def wait_until_cancelled(source, cancel, progress):
            cancel.wait(4)
            raise ValueError("还没确认云端关机，请核对。")
        run.side_effect = wait_until_cancelled
        self.chat("我想听《夏天的风》")
        d = self.pet.cover_dialog
        self.wait(lambda: run.called)
        card = self.panel.dialogue.song_chat.card
        self.chat("不用唱了")
        self.wait(lambda: not d.busy)
        self.assertTrue(run.call_args.args[1].is_set())
        self.assertIn("还没确认云端关机", self.lines()[-1])
        self.assertEqual(card.status.text(), "已取消")
        self.assertFalse(card.action.isEnabled())
        self.assertFalse(d.isVisible())
        self.player.play.assert_not_called()
        self.command.assert_not_called()

    def test_numbers_after_topic_change_do_not_order_cloud_song(self):
        run = self.fake_cloud()
        self.track.with_suffix(".wav").touch()
        self.chat("唱《夏天的风》")
        d = self.pet.cover_dialog
        self.wait(lambda: not d.busy)
        self.chat("我喜欢听这首歌")
        self.chat("2")
        self.assertEqual(self.panel.dialogue.lines, ["我喜欢听这首歌", "2"])
        self.assertFalse(d.busy)
        run.assert_not_called()

    def test_background_progress_reopen_manual_play_and_no_api_key(self):
        folder = self.root / "output" / "试听"
        folder.mkdir(parents=True)
        files = dict(audio="翻唱.wav", dry="人声.wav", mp3="翻唱.mp3")
        for name in files.values():
            (folder / name).touch()
        progress = event("progress", "分离人声", 38).encode()
        done = event("done", "完成", 100, folder=str(folder), **{k: str(folder / v) for k, v in files.items()})
        with patch.dict(os.environ, {"DO_NOT_PASS_TEST_KEY": "local-test"}):
            dialog = self.run_job(
                "import sys, time, os\n"
                "assert 'DO_NOT_PASS_TEST_KEY' not in os.environ\n"
                "print('模型日志')\n"
                f"sys.stdout.buffer.write({progress[:8]!r})\ntime.sleep(.02)\n"
                f"sys.stdout.buffer.write({progress[8:]!r} + b'\\n')\n"
                f"time.sleep(.25)\nprint({done!r}, end='')"
            )
        self.wait(lambda: dialog.progress.value() == 38)
        self.assertIn("点歌翻唱", self.pet.updater._blocked())
        self.assertIn("分离人声", dialog.status.text())
        dialog.close()
        self.assertTrue(dialog.busy)
        self.wait(lambda: not dialog.busy)
        self.assertFalse(dialog.isVisible())
        self.assertFalse(dialog.timer.isActive())
        self.launch.assert_not_called()
        self.player.play.assert_called_once_with(folder / files["mp3"])
        self.assertIn("点歌翻唱", self.pet.updater._blocked())
        self.assertIn("唱好啦", self.pet.hint)
        self.pet.open_cover("夏天的风")
        self.wait(lambda: not dialog.busy)
        self.command.assert_called_once_with(self.track)
        self.assertEqual(self.player.play.call_count, 2)
        self.assertTrue(dialog.play.isVisible())
        self.assertEqual(dialog.play.text(), "停止")
        dialog.play.click()
        self.assertFalse(dialog.poll.isActive())
        dialog.play.click()
        dialog.folder.click()
        self.assertEqual([Path(call.args[0].toLocalFile()) for call in self.launch.call_args_list],
                         [folder / files["audio"], folder])

    def test_cancel_after_backgrounding_keeps_current_track(self):
        dialog = self.run_job(f"import time\nprint({event('progress', '载入音色', 26)!r})\ntime.sleep(30)")
        self.wait(lambda: dialog.progress.value() == 26)
        self.assertIn("首段", dialog.status.text())
        dialog.close()
        self.wait(lambda: dialog.elapsed.text() != "已用时 00:00")
        self.pet.open_cover("另一首歌")
        self.assertTrue(dialog.elapsed.isVisible())
        self.assertRegex(dialog.elapsed.text(), r"已用时 00:0[1-9]")
        self.assertEqual(dialog.progress.value(), 26)
        self.assertEqual(dialog.source, self.track)
        self.command.assert_called_once_with(self.track)
        dialog.cancel.click()
        self.assertFalse(dialog.timer.isActive())
        self.wait(lambda: not dialog.busy)
        self.assertFalse(dialog.elapsed.isVisible())
        self.assertIn("已取消", dialog.status.text())
        self.assertTrue(dialog.start.isEnabled())
        self.assertFalse(dialog.play.isVisible())
        self.launch.assert_not_called()

    def test_auto_gpu_target_keeps_task_progress_and_clears_on_cancel(self):
        events = [event("progress", "主唱准备中", 26, gpu_target=t) for t in (50, 70, 100, 30)]
        dialog = self.run_job("import time\n" + "".join(
            f"print({s!r})\ntime.sleep(.35)\n" for s in events) + "time.sleep(10)")
        for label in ("目标 50%", "目标 70%", "不限速", "目标 30%"):
            self.wait(lambda: label in dialog.hint.text())
            self.assertTrue(dialog.busy)
            self.assertEqual(dialog.progress.value(), 26)
            self.assertIn("主唱准备中", dialog.status.text())
        dialog.cancel.click()
        self.wait(lambda: not dialog.busy)
        self.assertNotIn("目标", dialog.hint.text())
        self.assertIn("自动调节", dialog.hint.text())

    def test_search_from_dialog_choose_same_name_and_never_use_network(self):
        other = self.track.with_suffix(".wav")
        other.touch()
        self.pet.open_cover()
        dialog = self.pet.cover_dialog
        dialog.query.setText("夏天的风")
        dialog.query.returnPressed.emit()
        self.wait(lambda: not dialog.busy)
        self.assertTrue(dialog.choices.isVisible())
        self.assertFalse(dialog.start.isEnabled())
        self.command.assert_not_called()
        dialog.choices.setCurrentIndex(2)
        self.command.return_value = [sys.executable, "-c", "print('no output')"]
        dialog.start.click()
        self.wait(lambda: not dialog.busy)
        self.command.assert_called_once_with(other)
        self.online.assert_not_called()
        self.player.play.assert_not_called()

    def test_cancel_search_and_ignore_late_arrival(self):
        arrived, resume, finished = Event(), Event(), Event()

        def lookup(title, cancelled):
            arrived.set()
            resume.wait(3)
            finished.set()
            return [song_sources.Song(song_sources.LocalLibrary(), title, path=self.track)]

        self.online.side_effect = lookup
        self.pet.open_cover("上一首")
        dialog = self.pet.cover_dialog
        self.wait(arrived.is_set)
        dialog.cancel.click()
        self.assertFalse(dialog.busy)
        self.assertIn("已取消", dialog.status.text())
        dialog._select(self.track)
        resume.set()
        self.wait(finished.is_set)
        QTest.qWait(30)
        self.command.assert_not_called()
        self.player.play.assert_not_called()
        self.assertEqual(dialog.source, self.track)

    def test_remote_entry_cleanup_attribution_and_unavailable_player(self):
        from services.ccmixter import CCMixter
        from tests.test_song_sources import TRACK
        track = CCMixter()._track(TRACK)
        self.online.return_value = [track]
        folder = self.root / "output" / "test"
        folder.mkdir(parents=True)
        files = dict(audio="成品.wav", dry="干声.wav", mp3="成品.mp3")
        for file in files.values():
            (folder / file).touch()
        done = event("done", "完成", 100, folder=str(folder), **{k: str(folder / v) for k, v in files.items()})
        self.command.return_value = [sys.executable, "-B", "-X", "utf8", "-c", f"print({done!r})"]

        def download(song, dest, cancel):
            f = dest / "track.mp3"
            f.write_bytes(b"test")
            return f

        self.player.play.return_value = False
        with patch.object(track.source, "prepare", side_effect=download) as fetch:
            self.panel.entry.setText("Doro，唱一首《So Hot》")
            self.panel.submit()
            dialog = self.pet.cover_dialog
            self.wait(lambda: not dialog.busy)
            self.assertEqual(self.online.call_args.args[0], "So Hot")
            self.assertFalse(dialog.isVisible())
            self.assertIn("没放出声", self.lines()[-1])
            self.assertTrue(self.panel.song_bar.isHidden())
            self.pet.open_cover()
            self.assertTrue(dialog.website.isVisible())
            self.assertIn("默认播放器", dialog.status.text())
            self.assertFalse(self.command.call_args.args[0].parent.exists())
            self.assertIn(track.page, (folder / "原作与许可.txt").read_text(encoding="utf-8"))
            self.pet.open_cover("So Hot")
            self.wait(lambda: not dialog.busy)
            self.assertEqual(self.player.play.call_count, 2)
            self.assertEqual(fetch.call_count, 1)
            self.command.assert_called_once()
        self.assertTrue(self.pet.worker.inbox.empty())
        self.launch.assert_not_called()

    def test_error_while_preparing_never_replays_the_previous_song(self):
        from services.ccmixter import CCMixter
        from tests.test_song_sources import TRACK
        song = CCMixter()._track(TRACK)
        self.online.return_value = [song]
        self.pet.open_cover()
        dialog = self.pet.cover_dialog
        dialog._select(self.track)
        dialog.query.setText("So Hot")
        with patch.object(song.source, "prepare", side_effect=ValueError("HTTP 403")):
            dialog.order.click()
            self.wait(lambda: not dialog.busy)
        self.assertIsNone(dialog.source)
        self.assertIn("403", dialog.status.text())
        self.assertTrue(dialog.website.isVisible())
        self.assertTrue(dialog.pick.isEnabled())
        self.command.assert_not_called()
        self.player.play.assert_not_called()

    def test_missing_setup_and_errors_can_retry_without_playback(self):
        self.env.return_value = "缺少环境"
        self.pet.open_cover("夏天的风")
        dialog = self.pet.cover_dialog
        self.assertFalse(dialog.start.isEnabled())
        self.assertEqual(dialog.status.text(), "缺少环境")
        self.env.return_value = ""
        self.command.return_value = [str(self.root / "missing.exe")]
        self.pet.open_cover()
        self.assertNotIn("缺少环境", dialog.status.text())
        self.pet.open_cover("夏天的风")
        self.wait(lambda: not dialog.busy)
        self.assertIn("没能启动", dialog.status.text())
        self.assertFalse(dialog.timer.isActive())
        self.run_job(f"print({event('error', '找不到人声', 17)!r})\nraise SystemExit(1)")
        self.wait(lambda: not dialog.busy)
        self.assertEqual(dialog.status.text(), "找不到人声")
        self.run_job("print('无结果')")
        self.wait(lambda: not dialog.busy)
        self.assertIn("没能完整唱完", dialog.status.text())
        self.assertFalse(dialog.play.isVisible())
        self.launch.assert_not_called()
