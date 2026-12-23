"""用 Qt 事件验证文件拖入。只模拟导入入口，没有读写真实曲库。"""
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDragMoveEvent, QDropEvent, QPixmap
from PySide6.QtWidgets import QApplication

from ui.dialogue import PendingMessage
from ui.pet_ui import ChatPanel


class MediaDropTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        sprite = QPixmap(120, 120)
        sprite.fill(Qt.white)
        self.panel = ChatPanel(sprite, (0, 0, 1))
        self.addCleanup(self.dispose)
        self.chat = SimpleNamespace(card=None, drop_file=Mock(), say=Mock())
        self.panel.dialogue.song_chat = self.chat
        self.panel.show()
        self.entry = self.panel.entry
        self.entry.setText("还没发的草稿")
        self.note = self.panel.add_bubble("唱歌吗？")
        self.app.processEvents()

    def dispose(self):
        self.panel.hide()
        self.panel.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def send(self, widget, event_type, *urls, text="", actions=Qt.CopyAction | Qt.MoveAction):
        data = QMimeData()
        if urls:
            data.setUrls(list(urls))
        if text:
            data.setText(text)
        event = event_type(QPointF(4, 4), actions, data, Qt.LeftButton, Qt.ShiftModifier)
        self.app.sendEvent(widget, event)
        return event.isAccepted(), event.dropAction()

    def test_chat_and_entry_accept_copy_preserve_draft_no_automatic_submit(self):
        sent = Mock()
        self.panel.submitted.connect(sent)
        for target, name in ((self.panel, "测试.mp3"), (self.note.viewport(), "歌手 - 歌名.MP4"),
                             (self.panel.scroll.viewport(), "录音.flac"), (self.entry, "歌曲 #2.wav")):
            path = Path.cwd() / name
            url = QUrl.fromLocalFile(str(path))
            self.chat.drop_file.reset_mock()
            for kind in (QDragEnterEvent, QDragMoveEvent, QDropEvent):
                self.assertEqual(self.send(target, kind, url), (True, Qt.CopyAction))
                self.assertEqual(self.panel.media_drop.isVisible(), kind != QDropEvent)
            self.chat.drop_file.assert_called_once_with(path)
            self.assertEqual(self.entry.text(), "还没发的草稿")
        sent.assert_not_called()

    def test_inline_editor_keeps_edited_text(self):
        self.panel.dialogue.messages.append(PendingMessage("待发的消息", bubble=self.note))
        self.assertTrue(self.panel.begin_edit(self.note))
        self.app.processEvents()
        editor = self.panel.editor.input
        url = QUrl.fromLocalFile(str(Path.cwd() / "测试.mp3"))
        self.send(editor, QDragEnterEvent, url)
        self.send(editor, QDropEvent, url)
        self.assertEqual(editor.text(), "待发的消息")
        self.assertEqual(self.entry.text(), "还没发的草稿")

    def test_leave_and_plain_text_use_normal_input_behaviour(self):
        url = QUrl.fromLocalFile(str(Path.cwd() / "音频.mp3"))
        self.send(self.entry, QDragEnterEvent, url)
        self.assertTrue(self.panel.media_drop.isVisible())
        self.app.sendEvent(self.entry, QDragLeaveEvent())
        self.assertFalse(self.panel.media_drop.isVisible())
        self.entry.clear()
        for kind in (QDragEnterEvent, QDragMoveEvent, QDropEvent):
            self.send(self.entry, kind, text="纯文本", actions=Qt.CopyAction)
            self.assertFalse(self.panel.media_drop.isVisible())
        self.assertEqual(self.entry.text(), "纯文本")
        self.chat.drop_file.assert_not_called()

    def test_disallow_remote_unsupported_and_multiple_without_exposing_path(self):
        url = QUrl.fromLocalFile(str(Path.cwd() / "private.mp3"))
        for urls in ((url, url), (QUrl("https://example.org/private.mp3"),),
                     (QUrl("file://server/share/private.mp3"),),
                     (QUrl.fromLocalFile(str(Path.cwd() / "private.txt")),),
                     (QUrl.fromLocalFile(str(Path.cwd() / "private")),)):
            self.send(self.entry, QDragEnterEvent, *urls)
            self.assertFalse(self.send(self.entry, QDropEvent, *urls)[0])
            self.assertFalse(self.panel.media_drop.isVisible())
            self.assertEqual(self.entry.text(), "还没发的草稿")
            self.assertNotIn("private", self.chat.say.call_args.args[0])
        self.assertFalse(self.send(self.entry, QDragEnterEvent, url, actions=Qt.MoveAction)[0])
        self.chat.drop_file.assert_not_called()

    def test_hidden_chat_cannot_start_import_and_active_card_survives_trimming(self):
        url = QUrl.fromLocalFile(str(Path.cwd() / "歌曲.wav"))
        self.send(self.entry, QDragEnterEvent, url)
        self.panel.pages.setCurrentWidget(self.panel.history_view)
        self.assertFalse(self.panel.media_drop.isVisible())
        self.send(self.entry, QDropEvent, url)
        self.chat.drop_file.assert_not_called()
        self.panel.close_page()
        self.chat.import_card = self.note
        self.panel.MAX_BUBBLES = 2
        self.panel.add_bubble("消息一")
        self.panel.add_bubble("消息二")
        self.assertEqual(self.panel.bubbles.indexOf(self.note), 0)
        self.assertEqual(self.panel.bubbles.count(), 2)
