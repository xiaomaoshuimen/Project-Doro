"""离屏启动聊天线程和桌宠，用临时 MP3 验证退出、恢复、重听。"""
from contextlib import nullcontext
from pathlib import Path
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import QPoint, Qt

from tests import test_cover_ui as ui
from tests.test_song_recordings import recording
from core import chat
from memory import conversations as history
from services import song_recordings, storage
from ui.pet_worker import ChatWorker
from ui.song_card import SongCard


class ReplayTests(TestCase):
    setUpClass = classmethod(ui.CoverUITests.setUpClass.__func__)
    dispose = ui.CoverUITests.dispose
    wait = ui.CoverUITests.wait
    submit = ui.CoverUITests.chat
    fake_cloud = ui.CoverUITests.fake_cloud

    def setUp(self):
        ui.CoverUITests.setUp(self)
        self.path = self.root / storage.HISTORY
        self.enterContext(patch.object(chat, "HISTORY_FILE", self.path))
        self.enterContext(patch.object(chat, "chat_client", side_effect=lambda: nullcontext(None)))
        self.enterContext(patch("time_system.session.clock.sync", return_value=False))
        self.enterContext(patch("services.onboarding.local_only", return_value=True))
        self.note = self.enterContext(patch.object(ChatWorker, "request_feedback", return_value=False))
        self.output = recording(self.root, "夏天的风", card="3090")
        self.run_cloud = self.fake_cloud()
        self.run_cloud.return_value = self.output

    def start(self):
        self.enterContext(patch.object(self.pet.explorer, "start"))
        self.enterContext(patch.object(self.pet.updater, "start"))
        self.pet.worker.start()
        self.wait(lambda: self.pet.worker.started and not self.panel.busy)
        self.pet.show_panel()

    def restart(self):
        self.dispose()
        self.pet = ui.desktop.Pet(ChatWorker(), self.root / "settings.json")
        self.panel = self.pet.panel
        self.pet.show()
        self.start()

    def rows(self):
        return history.display_records(history.load_book(self.path))

    def send_local(self, text):
        self.assertTrue(self.panel.send(text))
        self.wait(lambda: not self.panel.busy)

    def test_immediate_restart_then_pause_replay_without_new_job_or_note(self):
        self.start()
        self.submit("唱《夏天的风》")
        self.wait(lambda: self.player.play.called)
        self.player.play.reset_mock()
        self.note.reset_mock()
        self.restart()
        self.assertEqual(len(self.rows()), 1)
        self.assertNotIn(str(self.root), str(self.rows()))
        self.assertFalse(self.pet.cover_dialog)
        self.player.play.assert_not_called()
        card = self.panel.bubbles.itemAt(0).widget()
        self.assertIsInstance(card, SongCard)
        self.assertEqual(card.action.text(), "重听")
        self.assertTrue(card.action.voice)
        self.assertEqual(card.action.caption, "夏天的风")
        self.assertEqual(card.action.clock, "2″")
        self.assertEqual(card.action.width(), card.width())
        self.panel.entry.setText("未发送")
        ui.QTest.mouseClick(card.action, Qt.LeftButton, pos=QPoint(32, 14))
        self.player.play.assert_called_once_with(Path(self.output["mp3"]))
        self.assertEqual(card.action.text(), "暂停")
        self.assertTrue(card.action.pulse.isActive())
        ui.QTest.mouseClick(card.action, Qt.LeftButton, pos=QPoint(94, 38))
        self.assertEqual(card.action.text(), "继续")
        self.assertFalse(card.action.pulse.isActive())
        self.panel.song_bar.stop.click()
        self.assertEqual(card.action.text(), "重听")
        self.assertEqual(self.panel.entry.text(), "未发送")
        self.panel.show_history(self.rows())
        self.panel.history_view.rows.itemAt(1).widget().action.click()
        self.assertFalse(self.panel.reading_page())
        self.assertEqual(card.action.text(), "暂停")
        self.assertEqual(self.player.play.call_count, 2)
        self.assertEqual(len(self.rows()), 1)
        self.run_cloud.assert_called_once()
        self.assert_no_generation()

    def assert_no_generation(self):
        self.command.assert_not_called()
        self.note.assert_not_called()

    def test_imported_song_survives_restart_without_another_cloud_job(self):
        from tests.test_song_import import SongImportTests
        self.start()
        chat = self.panel.dialogue.song_chat
        chat.drop_file(SongImportTests.wav(self, "小雨 - 夏天的风.wav"))
        self.wait(lambda: chat.import_card and chat.import_card.media)
        self.submit("唱整首吧")
        self.wait(lambda: self.player.play.called)
        self.restart()
        self.assertEqual(len(self.rows()), 1)
        self.assertNotIn(str(self.root), str(self.rows()))
        card = self.panel.bubbles.itemAt(0).widget()
        self.assertEqual(card.name, "夏天的风")
        card.action.click()
        self.assertEqual(self.player.play.call_count, 2)
        self.run_cloud.assert_called_once()

    def test_changed_recording_cannot_be_replayed_or_cached_by_dragging_again(self):
        from tests.test_song_import import SongImportTests
        self.start()
        chat = self.panel.dialogue.song_chat
        source = SongImportTests.wav(self, "小雨 - 夏天的风.wav")
        chat.drop_file(source)
        self.wait(lambda: chat.import_card and chat.import_card.media)
        self.submit("整首")
        self.wait(lambda: self.player.play.called)
        Path(self.output["mp3"]).write_bytes(b"wrong")
        self.submit("再放一遍")
        chat.drop_file(source)
        self.wait(lambda: chat.import_card and chat.import_card.media)
        self.submit("整首")
        self.wait(lambda: not self.pet.cover_dialog.busy)
        self.assertEqual(self.player.play.call_count, 1)
        self.run_cloud.assert_called_once()

    def test_archive_with_empty_history_replays_without_creating_a_message(self):
        self.pet.show_panel()
        self.panel.show_history([])
        view = self.panel.history_view
        view.songs.click()
        self.assertEqual(view.heading.text(), "唱过的歌")
        self.assertEqual(len(view.records), 1)
        view.go_back()
        self.assertEqual(view.records, [])
        view.songs.click()
        card = view.rows.itemAt(1).widget()
        self.assertIn("00:02", card.detail)
        card.action.click()
        self.app.sendPostedEvents(None, ui.QEvent.DeferredDelete)
        self.panel.song_bar.pause.click()
        self.assertEqual(self.panel.song_bar.pause.text(), "继续")
        self.player.play.assert_called_once_with(Path(self.output["mp3"]))
        self.assertFalse(self.path.exists())
        self.assertFalse(self.panel.reading_page())
        self.assertEqual(self.panel.bubbles.count(), 0)
        self.run_cloud.assert_not_called()
        self.assert_no_generation()

    def test_switch_during_generation_keeps_card_in_original_session(self):
        self.start()
        release = Event()
        self.addCleanup(release.set)
        self.run_cloud.side_effect = lambda *args: self.output if release.wait(5) else None
        self.submit("唱《夏天的风》")
        self.wait(lambda: self.run_cloud.called)
        self.send_local("新建对话")
        self.wait(lambda: self.pet.worker.song_anchor[0] == 2)
        release.set()
        self.wait(lambda: self.player.play.called)
        self.send_local("查看聊天记录")
        self.assertEqual(self.panel.history_view.records, [])
        self.panel.close_page()
        self.send_local("切换对话 1")
        self.assertEqual(self.rows()[0]["song"]["title"], "夏天的风")
        self.assertIsInstance(self.panel.bubbles.itemAt(0).widget(), SongCard)
        self.player.play.assert_called_once()

    def test_tampered_mp3_after_display_does_not_launch_cover(self):
        self.pet.show_panel()
        item = song_recordings.catalog()[0]
        self.panel.restore_messages([dict(role="song", song=item)])
        Path(self.output["mp3"]).write_bytes(b"tampered")
        card = self.panel.bubbles.itemAt(0).widget()
        card.action.click()
        self.assertEqual(card.status.text(), "录音不可用")
        self.assertFalse(card.action.isEnabled())
        self.player.play.assert_not_called()
        self.run_cloud.assert_not_called()
        self.assert_no_generation()

    def test_pending_save_during_confirmation_respects_clear_generation(self):
        worker = self.pet.worker
        worker.bind_history(self.root, history.load_book(self.path))
        worker.save_song(worker.song_anchor, dict(song_recordings.catalog()[0], id="f" * 32))
        worker.inbox.put("确认删除")
        worker.confirm.disconnect()
        self.assertEqual(worker.read(True), "确认删除")
        self.assertFalse(self.path.exists())
        worker.history_cleared(1)
        worker._flush_songs()
        self.assertFalse(self.path.exists())

    def test_card_does_not_affect_history_numbering_when_paging(self):
        self.pet.show_panel()
        rows = [dict(role="user", content="你好"), dict(role="song", song=song_recordings.catalog()[0]),
                dict(role="assistant", content="嗨")]
        view = self.panel.history_view
        view.PAGE = 2
        self.panel.show_history(rows)
        self.assertEqual(view.rows.itemAt(2).widget().toolTip(), "第 2 条消息")
        view.earlier.click()
        self.assertEqual(view.rows.itemAt(1).widget().toolTip(), "第 1 条消息")
        view.songs.click()
        view.songs.click()
        self.assertEqual(view.records, rows)
