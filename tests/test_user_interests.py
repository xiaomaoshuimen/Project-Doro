import json
import unittest
from copy import deepcopy
from datetime import datetime, timedelta

from character import user_interests as profile
from time_system.network_clock import BEIJING


class UserInterestTests(unittest.TestCase):
    def setUp(self):
        self.state = {}
        self.now = datetime(2026, 12, 20, 19, tzinfo=BEIJING)

    def observe(self, topic="游戏", activity="娱乐", day=0):
        profile.observe(self.state, topic, activity, self.now + timedelta(days=day))

    def say(self, text, previous="", day=0):
        profile.learn(self.state, text, self.now + timedelta(days=day), previous)

    def score(self, topic="游戏", day=0):
        return profile.scores(self.state, topic, self.now + timedelta(days=day))

    def test_only_one_contribution_per_day_even_after_reload(self):
        self.observe()
        once = deepcopy(self.state)
        self.state = json.loads(json.dumps(self.state))
        for _ in range(100):
            self.observe()
            self.say("打了一会儿游戏")
        self.observe(day=-1)
        self.assertEqual(self.state, once)
        self.assertEqual(self.score()["status"], "尚不确定")
        self.observe(day=1)
        self.assertEqual(self.score(day=1)["status"], "尚不确定")
        self.observe(day=2)
        self.assertEqual(self.score(day=2)["status"], "可能感兴趣")
        self.assertLess(self.score(day=2)["interest"], 100)

    def test_habits_tasks_and_interest_are_independent(self):
        for day in range(10):
            self.observe("编程", "工作", day)
            self.say("今天写了代码", day=day)
            self.say("刚看了几页论文", day=day)
            self.observe("数学", "学习", day)
            self.observe("音乐", "未知", day)
            self.say("又看到好多小猫", day=day)
        for name in ("编程", "数学", "论文"):
            score = self.score(name, 9)
            self.assertEqual(score["status"], "暂时需要")
            self.assertGreater(score["task"], 0)
            self.assertEqual(score["interest"], 0)
        self.assertGreater(self.score("编程", 9)["habit"], 0)
        self.assertEqual(self.score("音乐", 9)["status"], "习惯")
        self.assertEqual(self.score("音乐", 9)["interest"], 0)
        self.assertEqual(self.score("宠物", 9)["status"], "可能感兴趣")
        self.assertEqual(self.score("宠物", 9)["habit"], 0)

    def test_explicit_opinions_override_activity_until_corrected(self):
        self.say("我喜欢玩游戏，但是我对音乐不感兴趣")
        self.assertEqual(self.score()["status"], "喜欢")
        self.assertEqual(self.score("音乐")["status"], "不感兴趣")
        self.say("不再喜欢了", previous="昨晚玩了游戏")
        for day in range(30):
            self.observe(day=day)
            self.say("玩游戏", day=day)
        self.assertEqual(self.score(day=30)["status"], "不感兴趣")
        self.assertEqual(self.score(day=30)["interest"], 0)
        self.say("我现在很喜欢打游戏", day=31)
        self.assertEqual(self.score(day=360)["status"], "喜欢")
        self.assertEqual(self.score(day=360)["interest"], 100)

    def test_temporary_explanation_cancels_guesses(self):
        for day in range(5):
            self.observe("摄影", "娱乐", day)
        self.assertEqual(self.score("摄影", 4)["status"], "可能感兴趣")
        self.say("只是帮朋友查一下", previous="查摄影教程", day=4)
        self.observe("摄影", "娱乐", 5)
        self.assertEqual(self.score("摄影", 5)["status"], "暂时需要")
        self.assertEqual(self.score("摄影", 5)["interest"], 0)
        self.assertEqual(self.score("摄影", 180)["status"], "尚不确定")
        self.say("你猜错了，只是工作需要", previous="最近在查 Python")
        self.assertEqual(self.score("编程")["status"], "暂时需要")
        self.assertNotIn("工作", self.state)
        self.say("查音乐只是帮朋友查的，挺喜欢绘画")
        self.assertEqual(self.score("音乐")["status"], "暂时需要")
        self.assertEqual(self.score("绘画")["status"], "喜欢")

    def test_dislikes_do_not_cross_clauses(self):
        self.say("我不太喜欢音乐和游戏，但很喜欢摄影")
        self.assertEqual(self.score("音乐")["status"], "不感兴趣")
        self.assertEqual(self.score()["status"], "不感兴趣")
        self.assertEqual(self.score("摄影")["status"], "喜欢")
        self.say("钢琴我很喜欢，吉他我没兴趣")
        self.assertEqual(self.score("钢琴")["status"], "喜欢")
        self.assertEqual(self.score("吉他")["status"], "不感兴趣")
        self.say("没兴趣", previous="今天画画和拍照")
        self.assertEqual(self.score("摄影")["status"], "喜欢")
        self.say("我喜欢音乐不喜欢玩游戏")
        self.assertEqual(self.score("音乐")["status"], "喜欢")
        self.assertEqual(self.score()["status"], "不感兴趣")
        self.say("我对编程有兴趣，但对工作一点都没兴趣")
        self.assertEqual(self.score("编程")["status"], "喜欢")
        self.assertEqual(self.score("工作")["status"], "不感兴趣")

    def test_replaying_earlier_chat_keeps_evidence_in_date_order(self):
        self.observe(day=22)
        self.say("玩了游戏", day=20)
        self.say("一起聊游戏", day=21)
        self.assertEqual(self.score(day=22)["status"], "可能感兴趣")
        self.say("当时查游戏只是工作需要", day=1)
        self.assertEqual(self.score(day=22)["status"], "可能感兴趣")
        self.say("查游戏是为了工作", day=21)
        self.assertEqual(self.score(day=22)["status"], "暂时需要")
        self.assertEqual(self.score(day=22)["interest"], 0)
        self.assertTrue(profile.validate(self.state))

    def test_repeated_work_messages_do_not_become_interest(self):
        for day in range(7):
            self.say("今天工作又在写代码", day=day)
            self.say("在写物理论文", day=day)
        for topic in ("编程", "物理"):
            self.assertEqual(self.score(topic, 6)["interest"], 0)
            self.assertEqual(self.score(topic, 6)["status"], "暂时需要")

    def test_no_private_text_others_or_uncertain_attribution(self):
        for text in ("我喜欢游戏，别记住", "我的编程密码", "别保存，我爱画画", "我朋友喜欢音乐",
                     "他讨厌游戏", "小明很喜欢摄影", "你喜欢吉他吗？", "我喜欢编程吗",
                     "我并不是不喜欢写作", "我不讨厌音乐", "他说「我喜欢看书」"):
            self.say(text)
        self.say("我喜欢", previous="我的编程密码")
        self.say("别再提", previous="不要记录我的游戏")
        self.assertEqual(self.state, {})
        self.say("朋友喜欢编程，我喜欢看书")
        self.assertEqual(list(self.state), ["阅读"])
        self.assertEqual(self.score("阅读")["status"], "喜欢")

    def test_block_clears_record_and_stops_both_inputs_until_resumed(self):
        self.say("我喜欢游戏")
        self.say("别聊这个了，聊聊音乐吧", previous="昨天打游戏")
        before = deepcopy(self.state)
        self.observe()
        self.say("我喜欢打游戏")
        self.assertEqual(self.state, before)
        self.assertEqual(self.score(), {"interest": 0, "habit": 0, "task": 0, "status": "不再提起"})
        self.assertNotEqual(self.score("音乐")["status"], "不再提起")
        self.say("现在可以聊游戏了")
        self.assertEqual(self.score()["status"], "尚不确定")

    def test_decay_bounds_and_read_only_scores(self):
        for day in range(500):
            self.observe(day=day)
            self.observe("编程", "工作", day)
        before = deepcopy(self.state)
        for topic in ("游戏", "编程"):
            current = self.score(topic, 499)
            later = self.score(topic, 700)
            self.assertEqual(later["status"], "尚不确定")
            self.assertLess(later["habit"], current["habit"])
            for key in ("interest", "habit", "task"):
                self.assertTrue(0 <= later[key] <= current[key] <= 100)
        self.assertEqual(self.state, before)
        self.assertTrue(profile.validate(self.state))

    def test_strict_schema_never_persists_original_text(self):
        self.assertTrue(profile.validate({}))
        self.observe("测试标题")
        self.observe("游戏", "其他内容")
        self.assertEqual(self.state, {})
        self.say("今天在海边拍照")
        raw = json.dumps(self.state, ensure_ascii=False)
        self.assertNotRegex(raw, "海边|拍照")
        self.assertTrue(profile.validate(json.loads(raw)))
        row = self.state["摄影"]
        for invalid in ([], None, {"标题": row}, {"摄影": None}, {"摄影": {}}):
            self.assertFalse(profile.validate(invalid))
        for field, value in (("raw", "原文"), ("choice", "原文"), ("task", [True]),
                             ("habit", [2, 1]), ("interest", [3, 3]), ("habit", [-1]),
                             ("task", list(range(1, 50))), ("temporary", 1e99)):
            self.assertFalse(profile.validate({"摄影": {**row, field: value}}))
