"""只使用临时目录与模拟模型，验证 Doro 的操作措辞、信息边界和计费。"""
import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from character import personality
from character.feedback import LINES
from core import feedback
from services import billing, storage
from time_system.network_clock import BEIJING


class FeedbackLimitTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / storage.FEEDBACK_STATS
        self.now = datetime(2026, 12, 18, 13, tzinfo=BEIJING)

    def test_spacing_daily_limit_and_rollover_survive_reloading(self):
        for i in range(feedback.DAILY_LIMIT):
            instant = self.now + timedelta(seconds=30*i)
            self.assertTrue(feedback.reserve(self.root, instant))
            self.assertFalse(feedback.reserve(self.root, instant + timedelta(seconds=29)))
        self.assertFalse(feedback.reserve(self.root, self.now + timedelta(hours=2)))
        self.assertFalse(feedback.reserve(self.root, self.now - timedelta(days=1)))
        tomorrow = self.now + timedelta(days=1)
        self.assertTrue(feedback.reserve(self.root, tomorrow))
        self.assertEqual(json.loads(self.path.read_text()), {"at": tomorrow.isoformat(), "count": 1})

    def test_damaged_or_unwritable_counter_keeps_requests_local(self):
        with patch.object(storage, "save_json", side_effect=OSError):
            self.assertFalse(feedback.reserve(self.root, self.now))
        for invalid in ("{", "[]", "{}", '{"at":"2026-12-17","count":1}'):
            self.path.write_text(invalid)
            self.assertFalse(feedback.reserve(self.root, self.now))
            self.assertEqual(invalid, self.path.read_text())


class FeedbackModelTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.allowance = self.enterContext(patch.object(feedback, "reserve", return_value=True))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / "stats.json"))
        self.price = self.enterContext(patch.object(
            feedback, "get_current_price", return_value=({"cache_hit": 1, "cache_miss": 2, "output": 4},
                                                        "高峰", None, "")))
        self.client = Mock()
        self.create = self.client.with_options.return_value.chat.completions.create
        self.answer = SimpleNamespace(content="嘿，好像离你更近了呢～")
        self.choice = SimpleNamespace(message=self.answer, finish_reason="stop")
        self.create.return_value = SimpleNamespace(
            choices=[self.choice], usage=SimpleNamespace(prompt_tokens=20, completion_tokens=5,
                                                        prompt_cache_hit_tokens=0, prompt_cache_miss_tokens=20))

    def ask(self, event="larger", mood=None, recent=(), **kwargs):
        return feedback.generate(self.client, self.root, event, mood, recent, **kwargs)

    def test_one_short_request_with_local_personality_mood_and_only_action_labels(self):
        prior = ("motion_off", "smaller", "smaller", "无关的输入", "appearance", "background")
        mood = {"好奇": 77, "开心": "私密资料", "备注": "窗口标题"}
        self.assertEqual(self.ask("larger", mood, prior), self.answer.content)
        self.client.with_options.assert_called_once_with(max_retries=0, timeout=3)
        self.create.assert_called_once()
        args = self.create.call_args.kwargs
        self.assertEqual(args["max_tokens"], 64)
        self.assertEqual(args["extra_body"], {"thinking": {"type": "disabled"}})
        self.assertEqual(args["model"], self.price.call_args.args[1])
        prompt, facts = args["messages"]
        for part in (personality.DEFAULT_STYLE, personality.CORE, "好奇"):
            self.assertIn(part, prompt["content"])
        self.assertEqual(facts["content"].count(feedback.FACTS["smaller"]), 2)
        self.assertTrue(facts["content"].endswith(feedback.FACTS["larger"] + "。"))
        for private in (feedback.FACTS["motion_off"], "无关的输入", "私密资料", "窗口标题", str(self.root)):
            self.assertNotIn(private, str(args))
        self.assertEqual(billing.load_stats()["cost"], "0.00006")
        self.assertNotIn(self.answer.content, billing.STATS_FILE.read_text(encoding="utf-8"))

    def test_song_sharing_sends_only_the_fixed_fact_and_sanitized_mood(self):
        private = ("smaller", "background", "私聊原文", "夏天的风", "秘密.wav", "https://example.org")
        mood = {"好奇": 77, "开心": "私密资料", "音频": b"audio-data"}
        for event, scope, line in (
            ("song_ready", "一整首", "我想挨着你听完这首歌～"),
            ("clip_ready", "一小段", "这几句我想偷偷唱给你听(〃▽〃)"),
        ):
            with self.subTest(event=event):
                self.answer.content = line
                self.assertEqual(self.ask(event, mood, private), line)
                args = self.create.call_args.kwargs
                prompt, fact = args["messages"]
                for part in (personality.DEFAULT_STYLE, personality.CORE, "好奇", "第一人称", "心里话"):
                    self.assertIn(part, prompt["content"])
                self.assertIn(scope, fact["content"])
                self.assertEqual(fact, {"role": "user", "content": feedback.SONG_FACTS[event] + "。"})
                self.assertEqual(args["messages"], feedback._messages(event, {"好奇": 77}, ()))
                for secret in (*private, feedback.FACTS["background"], "私密资料", "audio-data", str(self.root)):
                    self.assertNotIn(secret, str(args))
                self.assertEqual(args["max_tokens"], feedback.MAX_OUTPUT)
                self.assertEqual(args["model"], self.price.call_args.args[1])
                self.client.with_options.assert_called_with(max_retries=0, timeout=3)
        self.assertEqual(self.allowance.call_count, 2)
        self.assertEqual(self.create.call_count, 2)
        self.assertEqual(billing.load_stats()["rounds"], 2)
        self.assertEqual(billing.load_stats()["cost"], "0.00012")
        _, fact = feedback._messages("larger", {}, ("clip_ready", "song_ready"))
        self.assertEqual(fact["content"], "这次：" + feedback.FACTS["larger"] + "。")

    def test_song_rejects_reports_inventions_and_wrong_scope_but_counts_usage(self):
        line = "唱给你，我好开心呀！"
        self.assertEqual(feedback._checked("song_ready", line), line)
        invalid = [
            ("song_ready", "我想唱给你的选段来啦！"),
            ("song_ready", "我想先学一下，再唱给你呀。"),
            ("clip_ready", "等我一下下，我想陪你听歌。"),
            ("clip_ready", "我想送你一整首歌。"),
            ("song_ready", "我给你准备好啦！"),
            ("clip_ready", "我给你唱歌的任务完成啦！"),
            ("song_ready", "我给你播放这首歌啦。"),
            ("clip_ready", "我想和你一起听《夏天的风》。"),
            ("clip_ready", "我想唱夏天的风给你听。"),
            ("song_ready", "我给你唱完啦！"),
            ("song_ready", "我想和你一起听这段旋律。"),
            ("clip_ready", "我想给你讲讲歌词。"),
            ("song_ready", "我想你听了都感动哭了吧。"),
            ("clip_ready", "我好开心，你笑了呢！"),
            ("song_ready", "我想和你一起听过的那首。"),
            ("clip_ready", "再来一首吗？"),
            ("song_ready", "我想发给你 https://example.org"),
        ]
        for event, line in invalid:
            with self.subTest(event=event, line=line):
                self.answer.content = line
                self.assertEqual(self.ask(event), "")
        self.assertEqual(billing.load_stats()["rounds"], len(invalid))

    def test_song_falls_back_without_retry_when_offline_limited_or_timed_out(self):
        self.assertEqual(feedback.generate(None, self.root, "song_ready", {}, ()), "")
        self.allowance.return_value = False
        self.assertEqual(self.ask("clip_ready"), "")
        self.client.with_options.assert_not_called()
        self.allowance.return_value = True
        self.create.side_effect = TimeoutError
        self.assertEqual(self.ask("song_ready"), "")
        self.create.assert_called_once()
        self.client.with_options.assert_called_once_with(max_retries=0, timeout=3)
        self.assertFalse(billing.STATS_FILE.exists())

    def test_all_supported_results_allow_original_language(self):
        examples = {
            "larger": "我又长高了一点耶！", "smaller": "嘿，我能躲进你口袋啦～",
            "appearance": "我可以照照镜子嘛？", "background": "这个角落看着好舒服呀～",
            "motion_on": "终于又能晃晃啦(≧▽≦)", "motion_off": "我来扮个小雕像！",
            "sync_ok": "滴答，我的小钟对好啦～", "sync_accurate": "嘿嘿，我的小钟原本就很准呢！",
            "sync_disabled": "咦，联网校时还没开呀？", "sync_failed": "唔，时间这次没能对上呢。",
        }
        self.assertEqual(examples.keys(), LINES.keys())
        for event, line in examples.items():
            with self.subTest(event=event):
                self.answer.content = line
                self.assertEqual(self.ask(event), line)

    def test_size_words_must_confirm_the_latest_direction(self):
        for event, line in (("larger", "我又长大了一圈！"), ("smaller", "这次缩小了一点点～"),
                            ("larger", "嘿，离你更近啦！"), ("smaller", "我变成迷你版了！"),
                            ("smaller", "刚才还大大只的，现在变小啦！"),
                            ("larger", "刚才还小小的，这会儿又长高了！")):
            opposite = "smaller" if event == "larger" else "larger"
            self.assertEqual(feedback._checked(event, line), line)
            self.assertEqual(feedback._checked(opposite, line), "")
        for event in ("larger", "smaller"):
            for line in ("我既变大又变小了！", "好像没变小耶", "我没有长大哦", "这样真舒服～",
                         "我想变大一点！", "我的大小没变呀", "小小一只又长高啦！"):
                self.assertEqual(feedback._checked(event, line), "")

    def test_wrong_device_contradiction_and_invented_reason_are_rejected(self):
        invalid = {
            "sync_ok": ["没能同步时间。", "帮你的电脑对好时间啦！", "你的时间对好了。", "我没对好时间。"],
            "sync_accurate": ["我的时间刚调准啦！", "这钟不准的。", "原来我的钟慢了三分钟！"],
            "sync_disabled": ["同步成功啦。", "校时关着呢，已经同步成功。"],
            "sync_failed": ["时间同步成功啦！", "时间没对上，因为断网啦。", "时间同步失败，又对好了。"],
            "larger": ["我变小了。"], "smaller": ["我又长高啦！"],
            "background": ["操作失败"], "appearance": ["没换好呢。"],
            "motion_off": ["我又能动了。"], "motion_on": ["我定住啦～"],
        }
        for event, lines in invalid.items():
            for line in lines:
                with self.subTest(event=event, line=line):
                    self.answer.content = line
                    self.assertEqual(self.ask(event), "")

    def test_no_request_for_local_or_broken_config_invalid_event_or_preemption(self):
        self.assertEqual(feedback.generate(None, self.root, "larger", None, ()), "")
        for event in ("未知", {}, None, "smaller\n私人信息"):
            self.assertEqual(self.ask(event), "")
        self.assertEqual(self.ask(cancelled=lambda: True), "")
        self.allowance.return_value = False
        self.assertEqual(self.ask(), "")
        self.allowance.assert_called_once()
        self.allowance.reset_mock()
        self.price.reset_mock()
        path = self.root / storage.CONFIG
        for text in ('{"thinking":', json.dumps({"thinking": {"mode": "本地"}}),
                     json.dumps({"thinking": {"mode": "暂停"}})):
            path.write_text(text, encoding="utf-8")
            self.assertEqual(self.ask(), "")
        self.client.with_options.assert_not_called()
        self.allowance.assert_not_called()
        self.price.assert_not_called()
        self.assertFalse(billing.STATS_FILE.exists())

    def test_invalid_truncated_and_late_results_bill_exactly_once(self):
        for line in ("", "嗯" * 25, "先聊天\n再同步", "我变大了！还有呢。", "请点击链接", "https://example.org",
                     "我变大了\u202e呢", "{}", None, ["我变大了"]):
            self.answer.content = line
            self.assertEqual(self.ask(), "")
        self.answer.content = "我变高啦！"
        self.choice.finish_reason = "length"
        self.assertEqual(self.ask(), "")
        self.choice.finish_reason = "stop"
        stale = Mock(side_effect=[False, False, True])
        self.assertEqual(self.ask(cancelled=stale), "")
        self.create.return_value.choices = []
        self.assertEqual(self.ask(), "")
        self.assertEqual(billing.load_stats()["rounds"], 13)

    def test_timeout_never_retries_or_invents_usage(self):
        self.create.side_effect = TimeoutError
        self.assertEqual(self.ask(), "")
        self.create.assert_called_once()
        self.assertFalse(billing.STATS_FILE.exists())
