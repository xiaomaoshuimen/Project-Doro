"""本地计算的边界条件。不使用真实时钟或聊天文件。"""
import unittest
from datetime import datetime, timedelta

from memory import lifecycle as life
from time_system.network_clock import BEIJING


NOW = datetime(2028, 1, 3, 10, tzinfo=BEIJING)


def turn(text, pos=0, age=0, reply="嗯嗯"):
    return {"pos": pos, "user": text, "assistant": reply,
            "sent_at": (NOW - timedelta(minutes=age)).isoformat(), "replied_at": NOW.isoformat()}


class LifecycleTests(unittest.TestCase):
    def test_ages_and_halfway_fade_from_last_user_message(self):
        for text, kind, minutes in (("猜猜我去哪", "玩笑", 10), ("外面下雨了", "闲聊", 60),
                                    ("今天好难过", "倾诉", 720), ("我要去面试", "待办", 4320),
                                    ("我的长期目标是学跳舞", "目标", 43200)):
            with self.subTest(text=text):
                topic = life.read_turn(turn(text))
                self.assertEqual(topic.kind, kind)
                self.assertEqual(topic.status(NOW), "活跃")
                self.assertEqual(life.read_turn(turn(text, age=minutes / 2)).status(NOW), "淡化")
                self.assertEqual(life.read_turn(turn(text, age=minutes)).status(NOW), "结束")

    def test_only_independent_mentions_extend_lifetime(self):
        topic = life.read_turn(turn("最近在学编程", age=70))
        graph = {"编程": {"count": 100, "own": 0}}
        self.assertEqual(topic.status(NOW, {"topics": graph}), "结束")
        graph["编程"]["own"] = 3
        self.assertEqual(topic.status(NOW, {"topics": graph}), "淡化")
        graph["编程"]["blocked"] = True
        self.assertEqual(topic.status(NOW, {"topics": graph}), "封存")
        important = life.read_turn(turn("我很在乎这场考试", age=4 * 1440))
        self.assertEqual(important.status(NOW), "淡化")

    def test_pause_is_not_permanent_refusal(self):
        rows = [turn("今天想聊聊旅行", age=5), turn("这个晚点再聊", pos=2, age=1)]
        self.assertEqual(life.reviewed(rows)[-1][1].status(NOW), "暂停")
        self.assertEqual(life.select(rows, "吃饭啦", NOW), [])
        self.assertEqual(life.select(rows, "继续聊旅行", NOW), [rows[0]])
        self.assertFalse(life.can_follow(rows[-1], NOW))

    def test_archive_requires_intent_to_resume(self):
        rows = [turn("想聊聊游戏"), turn("以后不要再提游戏了", pos=2)]
        self.assertEqual(life.select(rows, "还记得我喜欢的颜色吗", NOW), [])
        self.assertEqual(life.select(rows, "继续聊游戏", NOW), [rows[0]])
        self.assertFalse(life.can_follow(rows[1], NOW))

    def test_no_automatic_resurrection_from_old_assistant_reply(self):
        rows = [turn("猜猜我去哪了", age=18, reply="再给个提示呢？")]
        self.assertEqual(life.select(rows, "不对", NOW), [])
        self.assertEqual(life.select(rows, "继续猜", NOW), rows)
        self.assertFalse(life.can_follow(rows[0], NOW))

    def test_continuation_takes_only_most_recent_game(self):
        rows = [turn("猜猜我吃了什么", age=20), turn("猜猜我去哪了", pos=2, age=6)]
        self.assertEqual(life.select(rows, "再猜猜", NOW), rows[-1:])
        self.assertEqual(life.select(rows, "不对", NOW), rows[-1:])

    def test_local_boundaries_win_even_if_model_suggests_more(self):
        for text in ("不猜了", "先不聊这个了", "这只是一个测试", "这件事已经解决了", "算了"):
            self.assertEqual(life.classify(text, 0, NOW, hint="跟进").state, "结束", text)
        self.assertEqual(life.classify("不想再聊游戏了", 0, NOW, hint="跟进").state, "封存")
        self.assertEqual(life.classify("晚点再聊", 0, NOW, hint="跟进").state, "暂停")
        for text in ("已经解决了吗？", "我猜对了吗？", "这是测试报告", "测试失败了"):
            self.assertEqual(life.signal(text), "活跃", text)

    def test_malformed_metadata_falls_back_to_text_not_model_instructions(self):
        row = turn("猜猜我去哪了", age=30)
        row["topic"] = {"root": 10, "kind": [], "state": "继续追问"}
        self.assertEqual(life.read_turn(row).status(NOW), "结束")
        self.assertEqual(life.select([row], "你好呀", NOW), [])
        self.assertFalse(life.can_follow(row, NOW))

    def test_greeting_guard_preserves_friendly_reply(self):
        nag = "那猜你去哪儿的事还继续不？到底是哪儿呀？"
        self.assertEqual(life.clean_greeting("嗨！\n" + nag, "你好呀"), "嗨！")
        self.assertEqual(life.clean_greeting(nag, "你好呀"), "嘿，来啦！")
        self.assertEqual(life.clean_greeting("好久不见！", "哈喽"), "好久不见！")
        self.assertEqual(life.clean_greeting(nag, "我上次说过什么"), nag)

    def test_memory_is_only_filtered_in_the_request(self):
        items = [{"text": name} for name in ("我叫小明", "我喜欢编程", "猜猜我去哪了！", "我喜欢游戏")]
        data = {"mode": "自动", "items": items}
        profile = {"topics": {"游戏": {"blocked": True}}}
        self.assertEqual(life.relevant_memory(data, "你好呀", profile)["items"], items[:1])
        self.assertEqual(life.relevant_memory(data, "我喜欢什么", profile)["items"], items[:2])
        self.assertEqual(life.relevant_memory(data, "可以再聊游戏了", profile)["items"][-1], items[-1])
        self.assertEqual(len(data["items"]), 4)
