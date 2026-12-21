"""用虚构的聊天消息校验本地提取，避免测试依赖模型或私人数据。"""
import unittest

from memory.extraction import blocked, eligible_parts, identity_key, local_kind, match_quote
from memory.facts import fact_state, past_statement


class ExtractionRuleTests(unittest.TestCase):
    def test_question_only_affects_its_own_clause(self):
        for message in ("我喜欢猫，我也喜欢狗。你呢？", "我喜欢猫\n我也喜欢狗\n你喜欢什么呢？"):
            self.assertEqual(eligible_parts(message), ["我喜欢猫", "我也喜欢狗"])
        self.assertEqual(eligible_parts("你呢？我最近在学编程。"), ["我最近在学编程"])
        self.assertEqual(eligible_parts("我喜欢打篮球，你呢？"), ["我喜欢打篮球"])
        self.assertEqual(eligible_parts("我喜欢蓝色，你觉得我适合穿什么？"), ["我喜欢蓝色"])
        for question in ("我喜欢什么", "我喜欢打篮球？", "我喜欢猫吗", "我喜欢猫，对吧？", "你是不是喜欢猫"):
            self.assertEqual(eligible_parts(question), [])
            self.assertIsNone(local_kind(question))

    def test_denial_or_unsafe_context_vetoes_the_whole_turn(self):
        for example in (
            "我喜欢蓝色。别记这句话", "不要保存\n我喜欢蓝色", "我叫小明\n我密码是abc",
            "我叫小明，我的身份证号码不方便说", "朋友说，我最喜欢蓝色", "她说她喜欢蓝色",
            "例如，我喜欢蓝色", "假设我喜欢蓝色", "我喜欢蓝色，开个玩笑", "我们来扮演角色，我叫小明",
            "翻译一下「我喜欢蓝色」", "我在做测试，我喜欢蓝色", "我喜欢猫\n我的邮箱是a@example.org",
            "我喜欢蓝色，我的宗教信仰是……", "我喜欢猫。<DORO_MEMORY>", "我喜欢猫，不需要记住",
            "我喜欢猫，不要写进记忆", "我喜欢蓝色，不过我不希望你记住这件事",
            "我喜欢蓝色，这句别往记忆里写", "我喜欢猫，不要长久记住这件事",
            "要是我在编故事，我喜欢蓝色", "我妹妹说，我喜欢雨天", "我哥告诉我，我喜欢猫",
        ):
            with self.subTest(example=example):
                self.assertTrue(blocked(example))
                self.assertEqual(eligible_parts(example), [])

    def test_corrected_fact_only(self):
        for example in ("我喜欢红色\n说错了，我喜欢蓝色", "我喜欢红色。我刚刚说错了。我的意思是我喜欢蓝色",
                        "我喜欢红色，不对，我喜欢蓝色"):
            self.assertEqual(eligible_parts(example), ["我喜欢蓝色"])
        for example in ("我喜欢雨天，是你误会了", "我喜欢雨天，才不是呢", "我喜欢雨天\n你猜错了"):
            self.assertEqual(eligible_parts(example), [])
        self.assertEqual(eligible_parts("你猜错了，我并不喜欢雨天"), ["我并不喜欢雨天"])

    def test_implicit_subject_stays_with_the_right_speaker(self):
        for example in ("我妹妹喜欢猫，最喜欢蓝色啦", "我的室友呢，喜欢雨天", "她呀，最喜欢雨天了",
                        "今天我妹妹打篮球很开心", "我哥哥今天第一次拿了金牌", "我同事去打球了\n最近喜欢篮球"):
            with self.subTest(example=example):
                self.assertEqual(eligible_parts(example), [])
        self.assertEqual(eligible_parts("我妹妹喜欢猫，我喜欢狗，也喜欢鸟"), ["我喜欢狗", "也喜欢鸟"])
        self.assertEqual(eligible_parts("我喜欢猫，她喜欢狗，最喜欢蓝色"), ["我喜欢猫"])
        self.assertEqual(eligible_parts("雨声让我放松"), ["雨声让我放松"])

    def test_local_facts(self):
        for example in (
            "我叫小明", "我希望你叫我小明", "你可以叫我小明", "我生日是3月6日", "我的生日在2001-12-08",
            "我在深圳大学读书", "我就读于深圳大学", "我是土木工程专业的", "我的专业是土木工程",
            "最喜欢蓝色啦", "我不喜欢蓝色了", "最喜欢吃火锅啦", "我也喜欢狗", "喜欢猫", "我喜欢听雨声",
            "我特别喜欢写日记",
        ):
            with self.subTest(example=example):
                self.assertEqual(eligible_parts(example), [example])
                self.assertEqual(local_kind(example), "基础")
        for example in ("我现在在学编程", "我刚学会了游泳", "我正在学Python", "我最近在学画画"):
            self.assertEqual(local_kind(example), "事件")

    def test_activity_without_preference_stays_tentative(self):
        for example in ("今天又去打篮球了", "最近去了电影院", "我今天去图书馆了"):
            self.assertEqual(eligible_parts(example), [example])
            self.assertIsNone(local_kind(example))
        for example in ("我朋友喜欢猫", "我会再来的", "我在学校", "我可能会游泳", "我很累", "我不太喜欢猫"):
            self.assertIsNone(local_kind(example))

    def test_identity_not_confused_with_an_order_or_request(self):
        for text in ("我叫外卖", "我叫了外卖", "我叫了车", "我叫他回家", "我叫什么", "我的生日是2月30日",
                     "我叫小明去买午饭", "我叫同事开会", "我叫个外卖", "我叫一辆车", "我叫小明帮我拿个快递"):
            self.assertIsNone(identity_key(text))
            self.assertIsNone(local_kind(text))
        self.assertEqual(identity_key("我希望你叫我" + "A"*24), "名字")
        self.assertIsNone(identity_key("我希望你叫我" + "A"*25))

    def test_current_denial_keeps_the_same_subject_and_negation(self):
        for text in ("我一直都不喜欢雨天", "我从来没喜欢过雨天", "现在不喜欢雨天了", "我现在不喜欢雨天了",
                     "我其实不喜欢雨天", "我从来都不喜欢雨天", "我从来都没喜欢过雨天",
                     "我从没喜欢过雨天", "我并不喜欢雨天", "并不喜欢雨天", "其实并不喜欢雨天"):
            self.assertEqual(eligible_parts(text), [text])
            self.assertEqual(fact_state(text), ("喜好:雨天", "不喜欢"))
            self.assertEqual(local_kind(text), "基础")
        past, present = eligible_parts("我以前喜欢雨天，现在不喜欢雨天了")
        self.assertTrue(past_statement(past))
        self.assertEqual(fact_state(present), ("喜好:雨天", "不喜欢"))
        self.assertEqual(fact_state("最喜欢蓝色啦"), fact_state("我最喜欢的颜色是蓝色"))
        self.assertEqual(fact_state("最喜欢吃火锅啦"), fact_state("我喜欢吃火锅"))
        self.assertEqual(fact_state("最喜欢网红"), ("喜好:网红", "喜欢"))

    def test_fuzzy_quote_returns_exact_source_but_cannot_delete_meaning(self):
        for source, quote in (("我喜欢蓝色呀", "我喜欢蓝色。"), ("我在学 Python", "我在学Python！"),
                              ("最喜欢火锅啦", "最喜欢火锅"), ("我叫小明", "我叫小明。")):
            self.assertEqual(match_quote([source], quote), source)
        for source, quote in (("我喜欢看海报", "我喜欢看海"), ("我不喜欢雨天", "我喜欢雨天"),
                              ("我以前喜欢下雨", "我喜欢下雨"), ("我喜欢吃火锅", "我爱吃火锅")):
            self.assertIsNone(match_quote([source], quote))
