import unittest

from memory.facts import age_value, fact_state, fact_states, past_statement, preference_states


class FactRulesTests(unittest.TestCase):
    def test_comparison_keys_for_recall_and_correction(self):
        self.assertEqual(fact_states("我今年23岁"), {"年龄": "23"})
        self.assertEqual(fact_states("我正在学编程"), {"学习:编程": "在学"})
        self.assertEqual(fact_states("我现在不爱吃火锅了"), {"喜好:吃火锅": "不喜欢"})
        self.assertEqual(fact_states("我喜欢猫和狗"), {"喜好:猫": "喜欢", "喜好:狗": "喜欢"})
        self.assertEqual(fact_states("我喜欢和你聊天"), {})

    def test_only_explicit_current_adult_age(self):
        for text in ("我今年23岁", "我23岁了", "今年23岁", "今年我23岁呀！", "我现在 23 岁"):
            with self.subTest(text=text):
                self.assertEqual(age_value(text), 23)
        self.assertEqual(age_value("我刚满18岁了"), 18)
        for text in ("我17岁", "我今年121岁", "23岁", "我今年23岁吗", "今年23岁？",
                     "假如我23岁", "我以前23岁", "我明年23岁", "我可能23岁",
                     "我朋友今年23岁", "她说我23岁", "我出生于2000年", "我有23岁了吧"):
            with self.subTest(text=text):
                self.assertIsNone(age_value(text))

    def test_spoken_preferences_use_the_same_comparison_key(self):
        for action in ("吃火锅", "喝茶", "听音乐", "看电影", "打篮球"):
            with self.subTest(action=action):
                state = fact_state("我喜欢" + action)
                self.assertEqual(fact_state("我爱" + action), state)
                self.assertEqual(preference_states("我很爱" + action), (state,))
                self.assertEqual(fact_state("我现在不爱" + action + "了"), (state[0], "不喜欢"))
        self.assertEqual(preference_states("我最喜欢蓝色"), (("颜色", "蓝色"),))
        self.assertEqual(preference_states("我正在学编程"), ())

    def test_coordinated_objects_keep_the_same_attitude(self):
        for text, subjects, attitude in (
            ("我喜欢蓝色和绿色", ("蓝色", "绿色"), "喜欢"),
            ("我喜欢猫、狗和鸟", ("猫", "狗", "鸟"), "喜欢"),
            ("我喜欢猫、狗、猫", ("猫", "狗"), "喜欢"),
            ("我现在不喜欢猫和狗了", ("猫", "狗"), "不喜欢"),
            ("我喜欢下雨天和晴天", ("雨天", "晴天"), "喜欢"),
            ("我喜欢唱歌和弹吉他", ("唱歌", "弹吉他"), "喜欢"),
        ):
            with self.subTest(text=text):
                self.assertIsNone(fact_state(text))
                self.assertEqual(preference_states(text), tuple(("喜好:" + s, attitude) for s in subjects))

    def test_do_not_split_ambiguous_sentences(self):
        for text in (
            "我爱人喜欢猫", "我爱你", "我爱吃", "我以前爱吃火锅", "我今天爱喝茶",
            "我喜欢和你聊天", "我喜欢猫和你聊天", "我喜欢猫和朋友家的狗",
            "我喜欢猫和狗一起玩", "我喜欢猫和他喜欢狗", "我爱喝茶和妈妈爱喝咖啡",
            "我喜欢唱歌和小明弹吉他", "我喜欢小明和小红打球",
            "我喜欢猫但讨厌狗", "我喜欢猫和讨厌狗", "我喜欢猫、不喜欢狗",
            "我喜欢猫或者狗", "我以前喜欢猫和狗", "我喜欢猫和狗吗", "他喜欢猫和狗",
        ):
            with self.subTest(text=text):
                self.assertIsNone(fact_state(text))
                self.assertEqual(preference_states(text), ())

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
