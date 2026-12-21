"""真实 Qt 事件与合成短片，隔离网络、对话和账户。"""
import unittest
from unittest.mock import Mock, patch

from tests import test_explore_desktop as desktop
from tests.test_video import note
from tests.test_video_media import make_clip
from services import video_sources, video_speech
from core import video, explore
from ui.explore_controller import QFileDialog, QMessageBox


class VideoDesktopTests(unittest.TestCase):
    setUpClass = classmethod(desktop.TestExploreDesktop.setUpClass.__func__)
    dispose = desktop.TestExploreDesktop.dispose
    wait = desktop.TestExploreDesktop.wait
    start = desktop.TestExploreDesktop.start
    bubble_texts = desktop.TestExploreDesktop.bubble_texts

    def setUp(self):
        desktop.TestExploreDesktop.setUp(self)
        self.clip = self.root / "私有片.mp4"
        make_clip(self.clip, False)
        self.dialog = self.enterContext(patch.object(QFileDialog, "getOpenFileName",
                                                     return_value=(str(self.clip), "")))
        self.download = self.enterContext(patch.object(video_sources, "download", return_value=self.clip))
        self.enterContext(patch.object(video_speech, "available", return_value=False))
        self.pet.connected = True
        self.worker.client = Mock()
        self.request = self.worker.client.with_options.return_value.chat.completions.create
        self.request.return_value = note()
        self.controller.show()

    def test_local_consent_and_chat_pauses_do_not_disturb_draft(self):
        self.page.video_requested.emit("local", "")
        self.assertFalse(self.controller.busy)
        self.request.assert_not_called()
        self.confirm.return_value = QMessageBox.Yes
        self.page.video_requested.emit("local", "")
        self.wait(lambda: video.current(self.root))
        self.assertTrue(self.page.playback.isVisible())
        self.assertFalse(self.page.video_button.isEnabled())
        self.page.pause_button.click()
        self.assertTrue(self.controller.player.manual.is_set())
        self.page.back.click()
        self.panel.entry.setText("草稿")
        self.controller.show()
        self.page.pause_button.click()
        self.assertTrue(self.controller.player.chatting.is_set())
        self.assertFalse(self.controller.player.manual.is_set())
        self.assertIn("先陪你聊", self.page.progress.text())
        self.page.stop_button.click()
        self.wait(lambda: not self.controller.busy)
        self.assertFalse(self.page.playback.isVisible())
        self.assertEqual(self.panel.entry.text(), "草稿")
        self.request.assert_not_called()
        self.download.assert_not_called()
        self.assertFalse(explore.load(self.root)["items"])
        self.assertFalse(self.history.exists())

    def test_select_open_clip_pause_end_and_display(self):
        with patch.object(video.Playback, "wait", lambda self, end, cancel: setattr(self, "position", end)):
            self.page.video_requested.emit("clip", "")
            self.wait(lambda: not self.controller.busy)
        self.assertIn("已看完", self.page.source_label.text())
        self.assertIn("红色画面", self.page.story.toPlainText())
        self.assertEqual(self.page.draft.toPlainText(), "好暖的颜色")
        self.assertTrue(self.page.video_button.isEnabled())
        self.assertLessEqual(self.page.minimumSizeHint().width(), self.panel.width())
        self.assertLessEqual(self.page.minimumSizeHint().height(), self.panel.height())
        self.page.open_button.click()
        self.open_url.assert_called_once()
        self.page.discuss.click()
        self.assertIn("部短片", self.panel.entry.text())
        self.request.assert_called_once()
        self.assertEqual(self.bubble_texts(), self.before)
        self.model.assert_not_called()

    def test_automatic_selection_can_watch_without_a_click(self):
        from tests.test_explore import opinion
        self.fetch.return_value = ([], [])
        self.request.side_effect = [opinion(), note()]
        with patch.object(video.Playback, "wait", lambda self, end, cancel: setattr(self, "position", end)):
            self.controller.browse("all", automatic=True)
            self.wait(lambda: not self.controller.busy)
        self.assertEqual(self.request.call_count, 2)
        self.download.assert_called_once()
        self.assertTrue(explore.load(self.root)["items"][0]["watch"]["complete"])
        self.dialog.assert_not_called()
        self.confirm.assert_not_called()

    def test_cancelling_auto_stops_video_and_stale_updates(self):
        from tests.test_explore import opinion
        self.fetch.return_value = ([], [])
        self.request.side_effect = [opinion(), note()]
        self.controller.browse("all", automatic=True)
        self.wait(lambda: video.current(self.root))
        self.page.auto_button.click()
        self.wait(lambda: not self.controller.busy)
        self.assertEqual(self.request.call_count, 1)
        self.assertNotIn("watch", explore.load(self.root)["items"][0])
        self.assertIsNone(video.current(self.root))
