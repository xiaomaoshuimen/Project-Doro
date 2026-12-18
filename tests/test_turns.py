"""连发、纠正和打断的本地规则。无需桌面、密钥或个人数据。"""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from core.turns import control, corrects, delay_ms, is_local, playback
from time_system.time_chat import local_answer


class TurnRulesTests(unittest.TestCase):
    def test_local_management_is_separate_even_with_missing_arguments(self):
        for text in ("查看人格档案", "情绪详情", "运行诊断", "查看设置", "显示用量", "隐藏用量",
                     "查看价格", "查看费用", "重新连接", "我刚才说了什么", " 再见 ",
                     "对话帮助", "查看聊天记录", "查看所有会话", "新建会话：明天", "切换对话 2",
                     "删除第3条", "删除最近 2 轮", "删除上一轮", "删除消息", "清空全部聊天记录",
                     "确认删除", "确认删除 1", "开启自动记忆", "关闭自动记忆", "暂停记忆",
                     "记住这件事", "Doro，请记住 我想去看海", "doro: 忘记 看海", "忘记1",
                     "查看记忆 蓝色", "修改记忆", "查看兴趣", "查看话题", "兴趣详情 编程",
                     "话题详情：音乐", "清空兴趣和话题", "普通话\n查看记忆", "删除对话 2\n普通话"):
            with self.subTest(text=text):
                self.assertTrue(is_local(text))

    def test_every_kind_of_time_query_stays_local_without_triggering_sync(self):
        session = SimpleNamespace(online=True, wake=Mock(), first_meeting=None, elapsed=lambda: 1,
                                  runtime_before=0, chat_seconds=0, warning="", interrupted=False,
                                  streak=lambda: None, offline_duration=lambda: None)
        for text in ("Doro，你是谁？", "你叫什么名字", "你的生日是几月几号", "我们认识几天了？",
                     "查看相处时长", "上次聊天是什么时候", "你上次离线了多久", "我们聊了多久",
                     "咱们有多久没联系了", "这次运行了多久", "查看时间", "时间来源",
                     "请问现在几点了？", "doro: 今天是几月几日？", "昨天几号", "后天星期几"):
            with self.subTest(text=text):
                self.assertTrue(is_local(text))
                self.assertTrue(local_answer(text, session, {"sessions": []}))
        self.assertTrue(is_local("校准时间"))
        self.assertTrue(is_local("请问同步时间"))
        session.wake.set.assert_not_called()
        local_answer("校准时间", session, {})
        session.wake.set.assert_called_once()

    def test_ordinary_chat_is_not_a_command(self):
        for text in ("你好", "我喜欢苹果", "我叫某某", "忘记带伞了", "我忘记这件事了",
                     "帮我看看时间安排", "请问你喜欢什么", "我今天\n和同学看电影了",
                     "明天再见", "等等，我想起一件事", "我跟他说算了", "他说接着说"):
            with self.subTest(text=text):
                self.assertFalse(is_local(text))

    def test_entire_short_phrase_controls_playback(self):
        for text, expected in (("等等", "pause"), ("Doro，等一下！", "pause"),
                               ("先听我说", "pause"), ("别说了", "drop"), ("算了。", "drop"),
                               ("继续说", "resume"), ("接着说", "resume"), ("继续刚才的话", "resume"),
                               ("刚才你说到哪了？", "resume")):
            with self.subTest(text=text):
                self.assertEqual(control(text), expected)
                self.assertTrue(is_local(text))
        self.assertEqual(control("等等，先帮我找一下东西"), "")

    def test_explicit_corrections_are_still_ordinary_model_input(self):
        for text in ("说错了，是后天", "等一下，我的意思是明天", "我刚才打错了", "不对，应该是周五"):
            with self.subTest(text=text):
                self.assertTrue(corrects(text))
                self.assertFalse(is_local(text))
        for text in ("我说错了吗？", "她说错了", "应该是蓝的", "等一下，我想吃个苹果"):
            self.assertFalse(corrects(text))

    def test_last_bubble_controls_wait_time(self):
        for text in ("我跟你说", "还有", "先听听这个：", "我想说……"):
            self.assertTrue(5000 <= delay_ms(text) <= 8000)
        self.assertTrue(2000 <= delay_ms("我今天好累") <= 4000)
        self.assertTrue(1000 <= delay_ms("你觉得呢？") <= 2000)
        self.assertEqual(delay_ms("我跟你说\n你觉得呢？"), delay_ms("你觉得呢？"))

    def test_interruptions_override_mood_and_topic(self):
        for text in ("别说了", "等等", "我有急事", "等一下,我想说别的", "说错了，是后天"):
            self.assertEqual(playback(text, energy=1, importance=100), "pause")
        self.assertEqual(playback("接着说", energy=-1), "finish")
        self.assertEqual(playback("嗯", energy=-0.8), "pause")
        self.assertEqual(playback("嗯", energy=0.8), "finish")
        self.assertEqual(playback("嗯", importance=90), "finish")
        self.assertEqual(playback("嗯"), "slow")
