"""本地测试仅使用临时文件和内存响应，不要求开发者凭据。"""
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch
import wave

from services import cover, hifive, jamendo, music_library as library, song_sources as sources, storage
from services.song_requests import parse
from tests import test_cover_ui as ui
from tests.test_song_recordings import recording
from ui.song_card import SongCard


class LibraryTests(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(cover, "HOME", self.home))
        self.enterContext(patch.object(storage, "ROOT", self.home))
        self.enterContext(patch.dict(os.environ, JAMENDO_CLIENT_ID=""))
        self.cancel = Event()
        self.folder = self.home / "songs"
        self.folder.mkdir()
        self.db = self.home / library.DB_NAME

    def test_index_reuses_duration_and_detects_sidecar_change_rename_and_removal(self):
        track = self.folder / "歌手 - 晴天.wav"
        with wave.open(str(track), "wb") as audio:
            audio.setparams((1, 2, 8000, 0, "NONE", ""))
            audio.writeframes(b"\0\0" * 8000)
        with patch.object(library, "_inspect", wraps=library._inspect) as inspect:
            (row,), saved = library.refresh(self.cancel)
            self.assertTrue(saved)
            self.assertEqual((row.artist, row.title, row.seconds, row.lyrics), ("歌手", "晴天", 1., False))
            track.with_suffix(".lrc").write_text("[00:00]TEST_LYRIC", encoding="utf-8")
            self.assertTrue(library.refresh(self.cancel)[0][0].lyrics)
            inspect.assert_called_once()
            track.write_bytes(b"short")
            self.assertEqual(library.refresh(self.cancel)[0][0].seconds, 0.)
            track = track.rename(self.folder / "大鱼.wav")
            self.assertEqual(library.refresh(self.cancel)[0][0].title, "大鱼")
            track.unlink()
            self.assertEqual(library.refresh(self.cancel), ([], True))
        with library._open() as db:
            self.assertFalse(db.execute("SELECT * FROM files").fetchall())
        self.assertNotIn(b"TEST_LYRIC", self.db.read_bytes())

    def test_tag_match_requires_confirmation_and_stays_offline(self):
        (self.folder / "track03.mp3").touch()
        with patch.object(library, "_inspect", return_value=("浪人琵琶", "胡66", 192.)):
            library.refresh(self.cancel)
        with patch.object(sources, "sources", side_effect=AssertionError("不能联网")):
            song, = sources.search(parse("查曲库 《浪人琵琶》"), self.cancel)
        self.assertTrue(song.fuzzy)
        self.assertEqual(song.artist, "胡66")
        self.assertIn("浪人琵琶", song.label())

    def test_broken_index_does_not_block_file_search_or_replace_original(self):
        self.db.write_bytes(b"corrupt")
        (self.folder / "暖暖.mp3").touch()
        items, saved = library.refresh(self.cancel)
        self.assertFalse(saved)
        self.assertEqual(items[0].title, "暖暖")
        self.assertEqual(self.db.read_bytes(), b"corrupt")
        self.cancel.set()
        with self.assertRaises(InterruptedError):
            library.refresh(self.cancel)
        with self.assertRaises(InterruptedError):
            library.references("暖暖", self.cancel)

    def test_deduplicate_and_never_restore_audio_rights_or_web_tokens(self):
        song = sources.Song(sources.MusicBrainz(), "浪人琵琶", "胡66", page="https://example.org/private",
                            url="https://example.org/secret", duration="03:42")
        excluded = sources.Song(jamendo.Jamendo("secret"), "大鱼")
        library.remember([song, song, excluded], self.cancel)
        library.remember([song], self.cancel)
        result, = sources.search(parse("查曲库 浪人枇杷"), self.cancel)
        self.assertTrue(result.discovery_only and result.fuzzy)
        self.assertFalse(result.page or result.url or result.path or result.track_id)
        with self.assertRaises(ValueError):
            sources.prepare(result, self.cancel)
        self.assertIn("1 条在线曲目资料", library.summary(self.cancel))
        self.assertNotIn(b"example.org", self.db.read_bytes())
        self.assertFalse(library.references("大鱼", self.cancel))
        with patch.object(sources, "lookup", side_effect=OSError):
            cached, = sources.search("浪人琵琶", self.cancel)
        self.assertTrue(cached.discovery_only)

    def test_netease_results_remain_locally_searchable(self):
        from services.netease import Netease
        song = sources.Song(Netease(), "晴天", "歌手", discovery_only=True, track_id=22)
        with patch.object(Netease, "search", return_value=[song]):
            sources.search(parse("网易云搜歌 晴天"), self.cancel)
        result, = sources.search(parse("查曲库 晴天"), self.cancel)
        self.assertTrue(result.discovery_only)
        self.assertEqual((result.title, result.artist, result.track_id), ("晴天", "歌手", 0))

    def test_integrations_are_optional_and_hifive_is_only_explicit(self):
        with patch.object(hifive, "hifive_trial") as trial:
            self.assertFalse(any(isinstance(s, (hifive.HiFive, jamendo.Jamendo)) for s in sources.sources()))
            with self.assertRaisesRegex(ValueError, "JAMENDO_CLIENT_ID"):
                sources.search(parse("Jamendo搜歌 《暖暖》"), self.cancel)
            del os.environ["JAMENDO_CLIENT_ID"]
            (self.home / ".env").write_text("JAMENDO_CLIENT_ID=test123\n", encoding="utf-8-sig")
            self.assertIsInstance(sources.sources()[-1], jamendo.Jamendo)
            with patch.object(jamendo.Jamendo, "search", return_value=[]) as query:
                sources.search(parse("jamendo 搜歌 暖暖"), self.cancel)
                query.assert_called_once_with("暖暖", self.cancel)
            trial.assert_not_called()
            trial.return_value.search.return_value = []
            sources.search(parse("音加加搜歌：暖暖"), self.cancel)
            trial.return_value.search.assert_called_once_with("暖暖", self.cancel)

    def test_hifive_accepts_only_pinned_public_trial(self):
        app = "a" * 32
        page = f"免审核测试联调 <b>AppId：</b>{app} ServerCode: {'b'*18} 注册HIFIVE".encode()
        with patch.object(hifive, "_trial", None), patch.object(hifive, "_download", return_value=page) as get:
            with self.assertRaisesRegex(ValueError, "免费测试"):
                hifive.hifive_trial(self.cancel)
            self.assertEqual(get.call_args.args[0].full_url, hifive._INTRO)
            with patch.object(hifive, "_TEST_ID_DIGEST", sha256(app.encode()).hexdigest()):
                instance = hifive.hifive_trial(self.cancel)
                self.assertIs(instance, hifive.hifive_trial(self.cancel))
                self.assertEqual(get.call_count, 2)
                self.cancel.set()
                with self.assertRaises(InterruptedError):
                    hifive.hifive_trial(self.cancel)

    def test_commands_require_a_title_and_do_not_hijack_chat(self):
        for text in ("查曲库", "Jamendo搜歌 sk-secret", "HIFIVE搜歌 https://example.org"):
            with self.assertRaises(ValueError):
                parse(text)
        self.assertIsNone(parse("我的曲库里有很多歌"))
        self.assertEqual(parse("查曲库 温岚 - 夏天的风").artist, "温岚")
        for text in ("Doro，查看曲库", "查曲库 大鱼", "Jamendo搜歌 暖暖", "HIFIVE搜歌 晴天"):
            self.assertTrue(parse(text).search_only)


class LibraryChatTests(TestCase):
    setUpClass = classmethod(ui.CoverUITests.setUpClass.__func__)
    dispose = ui.CoverUITests.dispose
    wait = ui.CoverUITests.wait
    chat = ui.CoverUITests.chat
    lines = ui.CoverUITests.lines
    fake_cloud = ui.CoverUITests.fake_cloud

    def setUp(self):
        ui.CoverUITests.setUp(self)
        self.run_cloud = self.fake_cloud()
        self.pet.show_panel()
        self.enterContext(patch.dict(os.environ, JAMENDO_CLIENT_ID=""))
        self.enterContext(patch.object(self.pet.worker, "request_feedback", return_value=False))

    def test_summary_then_local_only_never_starts_paid_job(self):
        self.chat("我的曲库")
        dialog = self.pet.cover_dialog
        self.wait(lambda: not dialog.summary_task)
        self.assertIn("夏天的风", self.lines()[-1])
        self.assertIn("查曲库", self.lines()[-1])
        self.chat("查曲库 夏天的风")
        self.wait(lambda: not dialog.busy)
        self.assertIn("夏天的风", self.lines()[-1])
        self.run_cloud.assert_not_called()
        self.online.assert_not_called()
        self.player.play.assert_not_called()

    def test_trial_and_missing_id_are_read_only_even_if_an_old_trial_exists(self):
        recording(self.root, "浪人琵琶", trial=True)
        self.chat("Jamendo搜歌 浪人琵琶")
        dialog = self.pet.cover_dialog
        self.wait(lambda: not dialog.busy)
        self.assertIn("JAMENDO_CLIENT_ID", self.lines()[-1])
        with patch.object(hifive, "hifive_trial") as trial:
            trial.return_value.search.return_value = [
                sources.Song(hifive.HiFive, "浪人琵琶", "测试歌手", discovery_only=True)]
            self.chat("HIFIVE搜歌 浪人琵琶")
            self.wait(lambda: not dialog.busy)
            self.assertIn("测试歌手", self.lines()[-1])
            self.assertFalse(dialog.start.isEnabled())
        self.chat("查曲库 浪人琵琶")
        self.wait(lambda: not dialog.busy)
        self.assertEqual(dialog.recordings.count(), 1)
        self.assertIn("测试歌手", self.lines()[-3])
        self.assertTrue(any(isinstance(self.panel.bubbles.itemAt(i).widget(), SongCard)
                            for i in range(self.panel.bubbles.count())))
        self.run_cloud.assert_not_called()
        self.online.assert_not_called()
        self.player.play.assert_not_called()
