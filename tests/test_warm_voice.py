"""离线检查 Doro 的语气提示，不要求模型逐字说出任何示例。"""
import unittest
from unittest.mock import patch

from character import personality as voice


class WarmVoiceTests(unittest.TestCase):
    def tone(self, text, recent=(), hour=16):
        with patch.object(voice.random, "random", return_value=0):
            return voice.reply_tone(text, recent, hour)

    def test_chat_and_proactive_share_voice_without_making_up_experiences(self):
        chat = voice.personality_prompt()
        proactive = voice.personality_prompt(proactive=True)
        for text in (chat, proactive):
            self.assertIn(voice.VOICE, text)
            self.assertIn(voice.CORE, text)
            self.assertIn("猜想就说是猜的", text)
            self.assertIn("不编造共同经历", text)
        self.assertIn("小调皮", voice.profile_text())
        self.assertIn("一句纯文字", proactive)
        self.assertNotIn(voice.TONE_EXAMPLE, proactive)
        self.assertNotIn(voice.WELCOME, proactive)

    def test_lighthearted_reactions_adapt_without_repeating(self):
        self.assertIn(voice.WELCOME, self.tone("我回来啦～"))
        self.assertNotIn(voice.WELCOME, self.tone("回来啦", ["给你挪个位置！"]))
        self.assertIn(voice.CHEER, self.tone("没想到，今天终于跑通了！"))
        self.assertNotIn(voice.CHEER, self.tone("这次成功了！", ["来击掌～"]))
        for message in ("我没有成功了", "如果成功了呢？", "我回来啦，帮我看看这个问题"):
            self.assertNotIn(voice.CHEER, self.tone(message))
            self.assertNotIn(voice.WELCOME, self.tone(message))

    def test_tired_friend_gets_comfort_without_repeating_it(self):
        self.assertIn("过来抱抱", self.tone("我好累啊"))
        self.assertIn("今晚", self.tone("我很累", hour=22))
        self.assertNotIn("过来抱抱", self.tone("还是累坏了", ["抱抱你"]))
        self.assertNotIn("过来抱抱", self.tone("我不累了"))
        self.assertNotIn("过来抱抱", self.tone("我累了，怎么办？"))

    def test_gentle_comfort_is_last_even_when_kaomoji_are_disabled(self):
        for msg in ("今天好累啊", "我今天有点累", "今天累爆了", "今天挺累的，不用帮我分析"):
            with self.subTest(msg=msg):
                cue = self.tone(msg, ["嗯 (≧▽≦)"], hour=22)
                self.assertIn(voice.PLAIN, cue)
                self.assertIn("不问问题", cue)
                self.assertTrue(cue.endswith("辛苦啦，过来抱抱。\n今晚就别为难自己了嘛。」"))
        self.assertIn("先歇会儿", self.tone("我今天累坏了", hour=9))
        self.assertIn("往我这边靠靠", self.tone("今天有点累，想在你这儿待一会儿"))
        self.assertNotIn("往我这边靠靠", self.tone("想在你这儿待一会儿", ["我陪你待会儿。"]))

    def test_comfort_preserves_choice_and_questions(self):
        for msg in ("我今天有点累，怎么缓解？", "我很累，可以给我点建议吗", "我累了，帮我分析一下方案"):
            self.assertIn(voice.DISCUSSION_TONE, self.tone(msg))
            self.assertNotIn(voice.REST, self.tone(msg))
        for msg in ("她今天好累啊", "你累了就去睡吧", "我已经不累了", "好累，别抱我", "累了，想静静"):
            self.assertNotIn("过来抱抱", self.tone(msg))

    def test_small_greetings_have_their_own_voice(self):
        self.assertIn("在呀在呀", self.tone("在吗？"))
        self.assertIn("甜甜的梦", self.tone("晚安啦～"))
        self.assertNotIn("在呀在呀", self.tone("你好，帮我写一份报告"))
        self.assertNotIn("甜甜的梦", self.tone("同学跟我说晚安是什么意思？"))

    def test_distress_boundaries_and_deliverables_take_priority(self):
        for message in ("我好难过，颜文字都不想看", "我不开心", "别逗我，我好累",
                        "今天别撒娇", "帮我写代码", "只输出正式文稿"):
            with self.subTest(text=message):
                cue = self.tone(message)
                self.assertIn(voice.PLAIN, cue)
                self.assertNotIn(voice.KAOMOJI, cue)
                self.assertNotIn(voice.CHEER, cue)
                self.assertNotIn("过来抱抱", cue)

    def test_serious_discussion_can_be_playful_but_faces_have_a_cooldown(self):
        cue = self.tone("认真聊聊，你觉得这个计划怎么样？")
        self.assertIn(voice.DISCUSSION_TONE, cue)
        self.assertIn(voice.KAOMOJI, cue)
        for previous in ("耶！(≧▽≦)", "(づ･ω･)づ", "嘿嘿 (｡･ω･｡)ﾉ"):
            self.assertIn(voice.PLAIN, self.tone("成功了！", [previous, "嗯嗯", "呀"]))
