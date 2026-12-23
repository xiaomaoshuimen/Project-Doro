"""用离屏桌宠和临时曲库验证点歌确认、回听和旧请求隔离。"""
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from tests import test_cover_ui as ui
from tests.test_song_recordings import recording
from ui.song_card import SongCard


class FuzzyChatTests(TestCase):
    setUpClass = classmethod(ui.CoverUITests.setUpClass.__func__)
    dispose = ui.CoverUITests.dispose
    wait = ui.CoverUITests.wait
    chat = ui.CoverUITests.chat
    lines = ui.CoverUITests.lines
    fake_cloud = ui.CoverUITests.fake_cloud
    music_fixture = ui.CoverUITests.music_fixture

    def setUp(self):
        ui.CoverUITests.setUp(self)
        self.run_cloud = self.fake_cloud()
        self.note = self.enterContext(patch.object(self.pet.worker, "request_feedback", return_value=False))
        self.pet.show_panel()

    def order(self, text="给我唱浪人琵琶"):
        self.chat(text)
        d = self.pet.cover_dialog
        self.wait(lambda: not d.busy)
        return d

    def cards(self):
        messages = self.panel.bubbles
        return [w for i in range(messages.count())
                if isinstance(w := messages.itemAt(i).widget(), SongCard)]

    def test_one_similar_title_needs_explicit_confirmation(self):
        track = self.track.with_name("浪人琵琶.mp3")
        track.touch()
        d = self.order("给我唱浪人枇杷")
        self.assertIsNone(d.song)
        self.assertFalse(d.isVisible() or d.start.isEnabled())
        self.assertIn("浪人琵琶", self.lines()[-1])
        self.assertIn("云端会计费", self.lines()[-1])
        self.run_cloud.assert_not_called()
        self.player.play.assert_not_called()
        card, = self.cards()
        self.assertEqual((card.name, card.action.text()), ("浪人琵琶", "确认"))
        self.assertIn("确认", card.status.text())
        self.order("就这首")
        self.assertEqual(self.run_cloud.call_args.args[0], track)
        self.assertEqual(self.cards(), [card])
        self.assertEqual(card.name, "浪人琵琶")
        self.player.play.assert_called_once()

    def test_yes_on_fuzzy_title_requires_new_consent_after_switching_to_cloud(self):
        dialog = self.pet.cover_controls()
        dialog.cloud.setChecked(False)
        self.order("唱《夏天的枫》")
        dialog.cloud.setChecked(True)
        self.chat("对，就是这首")
        self.run_cloud.assert_not_called()
        self.assertIn("云端翻唱会计费", self.lines()[-1])
        self.order("好呀")
        self.run_cloud.assert_called_once()
        self.assertEqual(self.run_cloud.call_args.args[0], self.track)

    def test_button_respects_cloud_change_and_cannot_charge_twice(self):
        d = self.pet.cover_controls()
        d.cloud.setChecked(False)
        self.order("唱《夏天的枫》")
        card, = self.cards()
        d.cloud.setChecked(True)
        card.action.click()
        self.assertIn("计费", self.lines()[-1])
        self.run_cloud.assert_not_called()
        card.action.click()
        card.action.click()
        self.wait(lambda: not d.busy)
        self.run_cloud.assert_called_once()
        self.player.play.assert_called_once()

    def test_cancel_and_topic_change_clear_confirmation(self):
        d = self.order("唱《夏天的枫》")
        self.order("取消点歌")
        self.assertFalse(d.choices.count())
        self.order("唱《夏天的枫》")
        chat = self.panel.dialogue.song_chat
        card = chat.card
        self.assertFalse(chat.handle("我先去吃饭"))
        self.assertFalse(card.action.isEnabled())
        card.action.click()
        self.assertFalse(chat.handle("就这首"))
        self.assertFalse(chat.handle("1"))
        self.run_cloud.assert_not_called()

    def test_unquoted_artist_is_only_a_clue_and_can_find_an_old_trial(self):
        recording(self.root, "浪人琵琶", trial=True, seconds=7.2)
        self.order("给我唱胡66的浪人琵琶")
        card, = self.cards()
        self.assertEqual((card.name, card.action.text()), ("浪人琵琶", "试听"))
        self.run_cloud.assert_not_called()
        self.player.play.assert_not_called()

    def test_missing_audio_offers_trial_in_place_and_only_replays_on_click(self):
        data = recording(self.root, "浪人琵琶", trial=True, seconds=7.2)
        self.music_fixture()
        self.search_wy.return_value = [replace(self.recording, title="浪人琵琶", artist="歌手")]
        d = self.order()
        card, = self.cards()
        self.assertEqual((card.name, card.detail), ("浪人琵琶", "试唱 · 7.2 秒"))
        self.assertEqual(card.action.text(), "试听")
        self.assertFalse(d.isVisible() or d.start.isEnabled())
        self.assertTrue(d.song.discovery_only)
        self.player.play.assert_not_called()
        card.action.click()
        self.player.play.assert_called_once_with(Path(data["mp3"]))
        self.assertEqual(card.action.text(), "暂停")
        card.action.click()
        self.assertEqual(card.action.text(), "继续")
        self.assertFalse(d.recordings.count())
        self.note.assert_not_called()
        self.command.assert_not_called()
        self.run_cloud.assert_not_called()

    def test_no_online_result_manual_panel_and_tamper(self):
        data = recording(self.root, "浪人琵琶", trial=True, seconds=7.2)
        self.pet.open_cover("浪人枇杷")
        d = self.pet.cover_dialog
        self.wait(lambda: not d.busy)
        self.assertTrue(d.relisten.isVisible())
        self.assertIn("浪人琵琶", d.recordings.currentText())
        self.assertFalse(d.start.isEnabled())
        self.player.play.assert_not_called()
        Path(data["mp3"]).write_bytes(b"changed")
        d.relisten.click()
        self.assertIn("改动", d.status.text())
        self.player.play.assert_not_called()
        self.run_cloud.assert_not_called()

    def test_offline_can_still_play_locally_without_any_model(self):
        recording(self.root, "浪人琵琶", trial=True, seconds=7.2)
        self.env.return_value = "缺少翻唱环境"
        d = self.pet.cover_controls()
        d.cloud.setChecked(False)
        with patch("services.song_sources.lookup", side_effect=ValueError("搜索暂时不可用")):
            self.order("给我唱浪人琵")
        self.assertIn("浪人琵琶", self.lines()[-1])
        self.assertFalse(d.recordings.isHidden())
        self.player.play.assert_not_called()
        d.relisten.click()
        self.player.play.assert_called_once()
        self.command.assert_not_called()
        self.note.assert_not_called()
        self.run_cloud.assert_not_called()

    def test_cancelled_lookup_does_not_show_old_recordings(self):
        recording(self.root, "浪人琵琶", trial=True, seconds=7.2)
        started, finished = Event(), Event()

        def delayed(request, cancel):
            started.set()
            cancel.wait(3)
            finished.set()
            return []

        with patch("services.song_sources.search", side_effect=delayed):
            self.chat("给我唱浪人琵琶")
            self.wait(started.is_set)
            self.chat("取消点歌")
            self.wait(finished.is_set)
        self.assertFalse(any(c.recording for c in self.cards()))
        self.assertFalse(self.pet.cover_dialog.recordings.count())
        self.player.play.assert_not_called()

    def test_lyrics_require_confirmation_for_fuzzy_result(self):
        self.music_fixture()
        self.search_wy.return_value = [replace(self.recording, fuzzy=True)]
        self.chat("查歌词 夏天的枫")
        view = self.pet.cover_dialog.music
        self.wait(lambda: view.pending is None)
        self.words.assert_not_called()
        self.assertIn("第一首歌词", self.lines()[-1])
        self.chat("第一首歌词")
        self.wait(lambda: view.pending is None)
        self.words.assert_called_once()
        self.run_cloud.assert_not_called()

    def test_local_phrase_matches_across_lines_never_leaves_this_machine(self):
        ui.CoverUITests.wav_fixture(self)
        self.track.with_suffix(".lrc").write_text("[00:00.1]窗边的风\n[00:00.8]吹过书页", "utf-8")
        with patch("services.song_sources.sources") as providers:
            d = self.order("按歌词找歌「窗边的风，吹过」")
            self.assertIn("夏天的风", self.lines()[-1])
            self.assertEqual(d.request.clip.lyric, "窗边的风，吹过")
            self.run_cloud.assert_not_called()
            self.order("就这首")
            self.run_cloud.assert_called_once()
            self.assertEqual(d.section[0], .1)
            self.order("用歌词搜歌 没有这一句")
            self.assertIn(".lrc", self.lines()[-1])
            providers.assert_not_called()
            self.run_cloud.assert_called_once()
