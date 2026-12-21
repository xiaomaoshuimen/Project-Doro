import unittest

from memory.facts import fact_state, past_statement


class FactRulesTests(unittest.TestCase):
    def test_like_and_dislike_have_the_same_subject(self):
        for text in ("我喜欢打篮球", "我很喜欢打篮球！", "我现在特别喜欢打篮球。"):
            self.assertEqual(fact_state(text), ("喜好:打篮球", "喜欢"))
        for text in ("我不喜欢打篮球", "我现在已经不喜欢打篮球了", "我不再喜欢打篮球了"):
            self.assertEqual(fact_state(text), ("喜好:打篮球", "不喜欢"))
        self.assertNotEqual(fact_state("我喜欢篮球")[0], fact_state("我喜欢打篮球")[0])
        self.assertNotEqual(fact_state("我会编程")[0], fact_state("我喜欢编程")[0])

    def test_favorite_color_only(self):
        self.assertEqual(fact_state("我最喜欢的颜色是蓝色"), ("颜色", "蓝色"))
        self.assertEqual(fact_state("我现在最喜欢的颜色是白色"), ("颜色", "白色"))
        self.assertEqual(fact_state("我喜欢白色"), ("喜好:白色", "喜欢"))
        self.assertIsNone(fact_state("我最喜欢的颜色是蓝色和白色"))

    def test_learning_stages(self):
        self.assertEqual(fact_state("我还不会编程"), ("学习:编程", "不会"))
        self.assertEqual(fact_state("我正在学编程"), ("学习:编程", "在学"))
        self.assertEqual(fact_state("我已经会编程了"), ("学习:编程", "会"))
        self.assertEqual(fact_state("我学会了编程"), ("学习:编程", "会"))
        self.assertEqual(fact_state("我在学习 Python。"), ("学习:python", "在学"))
        self.assertEqual(fact_state("我已经学会了C++"), ("学习:c++", "会"))

    def test_past_is_not_current(self):
        for text in ("我以前喜欢打篮球", "我曾经不会编程", "小时候我喜欢画画。"):
            self.assertTrue(past_statement(text))
            self.assertIsNone(fact_state(text))
        for text in ("我现在喜欢打篮球", "我以前喜欢打篮球吗", "我以前和现在都喜欢猫", "我以前可能会"):
            self.assertFalse(past_statement(text))

    def test_skip_ambiguous_or_unrelated_claims(self):
        for text in (
            "我喜欢打篮球吗", "我不喜欢打篮球？", "我喜欢篮球，偶尔也打网球",
            "我不喜欢篮球和羽毛球", "我喜欢猫或者狗", "我喜欢猫也喜欢狗",
            "我不是不喜欢猫", "我不喜欢不打篮球", "我不喜欢编程才怪", "我暂时不会编程",
            "我可能不喜欢打篮球", "我今天不喜欢写代码", "我喜欢编程的时候", "我不会再学编程",
            "我会不会编程", "我会去学编程", "我会一直喜欢编程", "我很喜欢打篮球的话",
            "我喜欢篮球\n我不喜欢篮球", "我现在喜欢猫还是狗", "如果我学会了编程",
            "他说我喜欢篮球", "“我不喜欢打篮球”", "我叫小明", "我生日是五月一日",
        ):
            with self.subTest(text=text):
                self.assertIsNone(fact_state(text))
