"""本地规则、语义分流和桌宠之间的交接。所有外部服务、播放器和翻唱均使用替身。"""
from types import SimpleNamespace
from threading import Event
import unittest
from unittest.mock import patch

from PySide6.QtTest import QTest

from core import song_context, song_intent
from services import song_recommend
from services.song_clips import Clip
from tests import test_cover_ui, test_song_recommend


class NaturalPhrases(unittest.TestCase):
    def test_only_whole_affirmative_replies(self):
        for text in ("好", "好呀！", "好哒～", "好呀好呀", "嗯嗯", "嗯呐", "行吧", "可以的", "没问题",
                     "Doro，当然可以", "是的", "嗯，唱吧", "那就这首吧", "对，就是这首！", "好啊，来吧",
                     "唱吧", "确认翻唱", "ＯＫ", "OK👌", "👍", "就它吧", "你唱吧", "听你的", "我同意",
                     "我觉得可以", "肯定呀", "嗯嗯好", "没错就是这首"):
            self.assertTrue(song_context.affirmative(text), text)
        for text in ("好听", "好听吗", "可以吗？", "好？", "好的？!", "不要", "不是", "不可以", "我还没说好",
                     "好，算了", "好啊但先别唱", "好，换首歌吧", "可以，等我回家再唱", "嗯……", "还行",
                     "好\n唱吧", "他说好", "好累", "好贵", "1", "随便", "不好", "是吗", "嗯？", "确认翻唱？"):
            self.assertFalse(song_context.affirmative(text), text)

    def test_suggestions(self):
        for line, mood in [
            ("今天心情不太好，唱首歌哄哄我嘛。", "comfort"),
            ("给我唱个歌哄我睡觉吧", "comfort"),
            ("我想听一首欢快的歌", "happy"),
            ("听首轻快的歌吧", "happy"),
            ("唱首温柔一点的歌", "calm"),
            ("唱首你喜欢的歌", "any"),
            ("你自己挑一首吧", "any"),
        ]:
            self.assertEqual(song_context.local(line), song_intent.Intent("pick", mood=mood), line)
        self.assertEqual(song_context.local("换一首欢快点的").action, "change")

    def test_do_not_invent_a_context(self):
        for phrase in ("换成副歌吧", "刚才那首再唱一遍", "换一首", "唱整首", "你挑吧"):
            self.assertIsNone(song_context.local(phrase))
        for line in ("我不想听歌", "你", "今天好累", "她说唱首歌哄哄我", "你唱歌好听吗",
                     "我想听你说说想法", "帮我选一个手机", "别再唱了", "说说《换一首》的歌词"):
            self.assertIsNone(song_context.local(line, previous=True), line)

    def test_scoped_follow_ups(self):
        for line in ("刚刚那首再唱一遍", "再放一遍上一首", "我想再听一次刚刚那首", "刚才那首再放一次吧",
                     "你能再唱一次刚才那首吗", "再来一遍刚刚那首"):
            self.assertEqual(song_context.local(line, previous=True).action, "replay", line)
        for line, scope in (("换成副歌吧", Clip("chorus")), ("改成最后一段副歌", Clip("chorus", occurrence=-1)),
                            ("只听副歌", Clip("chorus")), ("刚才那首换成整首", None),
                            ("先听个副歌吧", Clip("chorus")), ("副歌就行", Clip("chorus")),
                            ("把刚刚那首换成副歌吧", Clip("chorus"))):
            self.assertEqual(song_context.local(line, previous=True), song_intent.Intent("repeat", clip=scope), line)


class NaturalSongUI(unittest.TestCase):
    setUpClass = classmethod(test_cover_ui.CoverUITests.setUpClass.__func__)
    dispose = test_cover_ui.CoverUITests.dispose
    wait = test_cover_ui.CoverUITests.wait
    lines = test_cover_ui.CoverUITests.lines
    chat = test_cover_ui.CoverUITests.chat
    fake_cloud = test_cover_ui.CoverUITests.fake_cloud
    track_file = test_song_recommend.RecommendTests.track

    def setUp(self):
        test_cover_ui.CoverUITests.setUp(self)
        self.cloud = self.fake_cloud()
        self.pet.show_panel()
        self.pet.worker.song_anchor = (1, 3, 0)
        self.controller = self.panel.dialogue.song_chat
        self.natural = self.controller.natural
        self.dialog = self.pet.cover_controls()
        self.folder = self.root / "songs"
        self.track_file("浪人琵琶")
        self.infer = self.enterContext(patch.object(song_intent, "infer", return_value=None))

    def online_intent(self, result):
        worker = self.pet.worker
        worker.client = object()
        worker.link = SimpleNamespace(client=worker.client, online=True)
        self.infer.return_value = result

    def test_casual_title_and_clip_wait_for_confirmation(self):
        self.chat("浪人琵琶来一段呗")
        self.wait(lambda: self.controller.choice_until)
        self.assertEqual(self.dialog.request.clip, Clip("excerpt"))
        self.assertIn("好不好呀", self.lines()[-1])
        self.assertIn("计费", self.lines()[-1])
        self.online.assert_not_called()
        self.cloud.assert_not_called()
        self.infer.assert_not_called()
        self.chat("换成副歌吧")
        self.assertEqual(self.dialog.request.clip, Clip("chorus"))
        self.assertIn("副歌", self.controller.card.detail)
        with patch.object(self.dialog, "_sing") as sing:
            self.chat("确认翻唱")
            sing.assert_called_once()
            self.assertEqual(self.dialog.song.clip, Clip("chorus"))

    def test_yes_applies_to_new_scope_only_once(self):
        self.chat("我想听浪人琵琶")
        self.wait(lambda: self.controller.choice_until)
        self.chat("副歌就行")
        with patch.object(self.dialog, "_lookup") as lookup:
            self.chat("嗯嗯～")
            self.controller.handle("好呀")
            lookup.assert_called_once()
            self.assertEqual(self.dialog.song.clip, Clip("chorus"))
        self.infer.assert_not_called()

    def test_yes_does_not_answer_an_earlier_offer(self):
        self.chat("唱首歌哄哄我嘛")
        self.wait(lambda: self.natural.offer)
        self.panel.add_bubble("今天有点冷，要聊聊吗？")
        with patch.object(self.dialog, "_sing") as sing:
            self.assertFalse(self.controller.handle("好呀"))
            sing.assert_not_called()
        self.assertIsNone(self.natural.offer)

    def test_yes_without_a_current_proposal_is_normal_chat(self):
        self.assertFalse(self.controller.handle("好的"))
        for case in ("expired", "session", "new_bubble", "negative"):
            self.chat("我想听浪人琵琶")
            self.wait(lambda: self.controller.choice_until)
            if case == "expired":
                self.controller.choice_until = 1
            elif case == "session":
                self.pet.worker.song_anchor = (5, 1, 0)
            elif case == "new_bubble":
                self.panel.add_bubble("聊聊别的？")
            with patch.object(self.dialog, "_sing") as sing:
                self.assertFalse(self.controller.handle("好呀，不过先别唱" if case == "negative" else "嗯嗯"), case)
                self.assertFalse(self.controller.handle("好"))
                sing.assert_not_called()

    def test_affirming_a_list_still_needs_a_version(self):
        self.track.with_suffix(".wav").touch()
        self.chat("我想听夏天的风")
        self.wait(lambda: self.controller.choice_until)
        self.assertEqual(self.controller.listed, 2)
        self.chat("行呀")
        self.cloud.assert_not_called()
        self.assertIn("哪一版", self.lines()[-1])
        with patch.object(self.dialog, "_sing") as sing:
            self.chat("第二首")
            sing.assert_called_once()

    def test_recommendation_uses_one_ordinary_yes(self):
        self.chat("唱首歌哄哄我嘛")
        self.wait(lambda: self.natural.offer)
        self.assertNotIn("确认翻唱", self.lines()[-1])
        self.chat("好哒")
        self.wait(lambda: self.player.play.called)
        self.cloud.assert_called_once()
        self.assertFalse(self.controller.handle("好哒"))
        self.infer.assert_not_called()

    def test_question_or_number_alone_is_not_consent(self):
        with patch.object(self.dialog, "_sing") as sing:
            self.chat("你唱《浪人琵琶》吗？")
            self.wait(lambda: self.controller.choice_until)
            self.chat("1")
            self.chat("一")
            self.assertTrue(self.controller.choice_until)
            self.chat("第一首副歌吗？")
            self.assertFalse(self.controller.choice_until)
            sing.assert_not_called()
        self.cloud.assert_not_called()

    def test_change_topic_cancels_late_search(self):
        with patch("ui.cover_ui._lookup") as lookup:
            self.chat("我想听浪人琵琶")
            self.wait(lambda: lookup.called)
            ticket = self.dialog.pending
            self.assertIsNotNone(ticket)
            self.chat("今天天气真好")
            self.assertTrue(ticket.is_set())
        self.assertFalse(self.dialog.busy)
        self.cloud.assert_not_called()

    def test_recommend_change_confirm_and_replay(self):
        self.track_file("星空", upbeat=True)
        self.chat("今天心情不太好，唱首歌哄哄我嘛。")
        self.wait(lambda: self.natural.offer)
        first = self.natural.offer.song.title
        self.assertIn("抱抱", self.lines()[-1])
        self.chat("换一首欢快点的")
        self.wait(lambda: self.natural.offer)
        self.assertNotEqual(self.natural.offer.song.title, first)
        self.assertEqual(self.natural.offer.mood, "happy")
        self.cloud.assert_not_called()
        self.chat("就这首")
        self.wait(lambda: self.player.play.called)
        self.assertEqual(self.cloud.call_count, 1)
        self.chat("刚刚那首再唱一遍")
        self.assertEqual(self.player.play.call_count, 2)
        self.assertEqual(self.cloud.call_count, 1)
        self.chat("换成副歌吧")
        self.assertEqual(self.natural.offer.song.clip, Clip("chorus"))
        self.chat("取消点歌")
        self.assertIsNone(self.natural.offer)
        self.assertEqual(self.cloud.call_count, 1)
        self.infer.assert_not_called()
        self.online.assert_not_called()

    def test_remote_recording_can_replay_but_never_becomes_input(self):
        from services.song_sources import Song, LocalLibrary
        self.dialog.chat = self.controller
        self.controller.attached = True
        self.controller.prepare("夏天的风", None)
        self.dialog.song = Song(LocalLibrary(), "夏天的风")
        self.dialog.output = self.cloud.return_value
        self.controller.ready(self.dialog.song, self.dialog.output)
        self.chat("刚刚那首再唱一遍")
        self.player.play.assert_called_once()
        self.chat("换成副歌吧")
        self.assertIn("只能重听", self.lines()[-1])
        self.assertIsNone(self.natural.offer)
        self.cloud.assert_not_called()

    def test_change_of_cloud_mode_or_session_voids_consent(self):
        self.chat("唱首歌吧")
        self.chat("你挑吧")
        self.wait(lambda: self.natural.offer)
        self.dialog.cloud.setChecked(False)
        self.chat("确认翻唱")
        self.assertIn("本机显卡", self.lines()[-1])
        self.pet.worker.song_anchor = (2, 1, 0)
        self.controller.handle("确认翻唱")
        self.assertIsNone(self.natural.offer)
        self.command.assert_not_called()
        self.cloud.assert_not_called()

    def test_model_suggests_only_and_local_commands_skip_inference(self):
        self.online_intent(song_intent.Intent("sing", title="浪人琵琶", clip=Clip("excerpt")))
        line = "能为我哼一小段《浪人琵琶》吗"
        self.chat(line)
        self.wait(lambda: self.controller.choice_until)
        self.assertEqual(self.lines().count(line), 1)
        self.assertEqual(self.infer.call_args.args[0], line)
        self.assertFalse(self.infer.call_args.kwargs["has_previous"])
        self.assertIs(self.infer.call_args.kwargs["client"], self.pet.worker.client)
        self.chat("取消点歌")
        self.infer.assert_called_once()
        self.online.assert_not_called()
        self.cloud.assert_not_called()

    def test_no_intent_returns_to_chat_without_duplicate_bubble(self):
        self.online_intent(None)
        line = "能为我用歌声驱散今天的坏心情吗"
        self.chat(line)
        self.wait(lambda: self.infer.called and not self.natural.job)
        self.assertEqual(self.lines().count(line), 1)
        self.assertEqual(self.panel.dialogue.lines, [line])
        self.cloud.assert_not_called()

    def test_second_sentence_preserves_unclassified_chat_and_invalidates_late_result(self):
        self.online_intent(None)
        entered, release, done = Event(), Event(), Event()

        def delay(*args, **kwargs):
            entered.set()
            release.wait(3)
            done.set()
            return song_intent.Intent("sing", "浪人琵琶")

        self.infer.side_effect = delay
        line = "能为我哼一小段《浪人琵琶》吗"
        more = "我只是想知道你会不会"
        self.chat(line)
        self.wait(entered.is_set)
        self.chat(more)
        release.set()
        self.wait(done.is_set)
        QTest.qWait(20)
        self.assertEqual(self.lines().count(line), 1)
        self.assertEqual(self.panel.dialogue.lines, [line, more])
        self.assertFalse(self.controller.choice_until)
        self.cloud.assert_not_called()

    def test_late_recommendation_not_delivered_after_cancel(self):
        entered, release, done = Event(), Event(), Event()

        def delay(*args, **kwargs):
            entered.set()
            release.wait(3)
            done.set()

        with patch.object(song_recommend, "choose", side_effect=delay):
            self.chat("唱首歌哄哄我嘛")
            self.wait(entered.is_set)
            self.chat("取消点歌")
            release.set()
            self.wait(done.is_set)
            QTest.qWait(20)
        self.assertIsNone(self.natural.offer)
        self.assertIn("先不唱", self.lines()[-1])
        self.cloud.assert_not_called()

    def test_uncertain_mood_can_be_understood_without_a_title(self):
        self.online_intent(song_intent.Intent("pick", mood="comfort"))
        self.chat("能为我用歌声驱散今天的坏心情吗")
        self.wait(lambda: self.natural.offer)
        self.assertEqual(self.natural.offer.song.title, "浪人琵琶")
        self.infer.assert_called_once()
        self.cloud.assert_not_called()
        self.chat("跟我说说今天的天气吧")
        self.assertIsNone(self.natural.offer)
        self.controller.handle("确认翻唱")
        self.cloud.assert_not_called()
