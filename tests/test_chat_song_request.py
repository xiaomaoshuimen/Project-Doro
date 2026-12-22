"""聊天里的点歌、选歌和控制只按整句判定，不启动播放器或模型。"""
import unittest

from services import cover


class ChatSongRequestTests(unittest.TestCase):
    def test_natural_orders(self):
        for text in (
            "Doro，给我唱一首《夏天的风》吧～", "给我唱首夏天的风吧",
            "我想听你唱夏天的风", "能不能给我唱首夏天的风？",
            "可以给我唱一首《夏天的风》吗？", "Doro，唱夏天的风",
            "今天想听你唱夏天的风", "唱首夏天的风给我听听吧", "点一首《夏天的风》",
            "今天好想听你唱《夏天的风》", "我想听《夏天的风》", "我今天想听你唱《夏天的风》",
            "点歌 夏天的风", "翻唱 夏天的风", "/cover 夏天的风", "点歌《夏天的风》",
        ):
            with self.subTest(text=text):
                self.assertEqual(cover.song_request(text), "夏天的风")
        self.assertEqual(cover.song_request("Doro，唱 ccMixter #60494"), "ccMixter #60494")
        self.assertEqual(cover.song_request('翻唱 "A & B"'), "A & B")
        self.assertEqual(cover.song_request("唱《不要说话》"), "不要说话")

    def test_missing_title(self):
        for text in ("点歌", "本地翻唱", "打开翻唱", "唱首歌吧", "给我唱一首歌嘛", "想听你唱歌",
                     "Doro，唱首歌吧", "我想听你唱歌", "我想听你唱的歌"):
            with self.subTest(text=text):
                self.assertEqual(cover.song_request(text), "")

    def test_non_orders_stay_in_chat(self):
        for text in (
            "你好呀", "Doro，早上好！", "听歌", "夏天的风", "《夏天的风》",
            "我想听夏天的风吗", "我想听你唱歌的声音", "我想听你唱的歌是什么",
            "我想听《夏天的风》吗", "我想听《夏天的风》的原唱", "我想听《夏天的风》这句话怎么翻译",
            "我想听你唱歌的故事", "你会唱《夏天的风》吗", "你唱歌好听吗",
            "可以教我唱《夏天的风》吗", "点歌 怎么用", "点歌 帮助", "翻唱 怎么收费",
            "Doro，请不要唱《夏天的风》", "Doro，别给我唱歌", "我不想听你唱夏天的风",
            "“唱首夏天的风吧”", "她说要点歌《夏天的风》", "点歌《夏天的风》是什么意思",
            "给我唱《夏天的风》这句话是测试", "给我唱歌的时候", "唱首什么好呢",
            "给我唱一首《夏天的风》\n先别唱", "点歌 歌名\r\n不对", "点歌 《一》《二》",
            "唱《夏天的风", "再见", "算了", "等等", "继续", "继续吧", "接着说", "请继续聊天",
            "先暂停工作", "暂停一下会议", "继续放假", "不要暂停播放", "别继续播放",
            "怎么暂停音乐？", "继续播放是什么意思", "暂时不要恢复播放", "暂停\n继续播放",
        ):
            with self.subTest(text=text):
                self.assertIsNone(cover.song_request(text))
                self.assertIsNone(cover.song_control(text))

    def test_controls_are_standalone(self):
        for action, examples in {
            "cancel": ("取消点歌", "不用唱了", "Doro，取消翻唱吧"),
            "stop": ("停止播放", "关掉音乐", "停歌"),
            "pause": ("暂停", "暂停音乐", "暂停播放", "暂停一下", "Doro，先暂停一下吧～",
                      "请帮我暂停播放！", "能不能帮我把音乐暂停一下？", "可以暂停音乐吗？"),
            "resume": ("继续播放", "接着放", "恢复播放", "继续放", "接着播放这首歌吧",
                       "Doro，帮我继续放音乐呀～", "恢复播放好吗？", "请继续播"),
            "replay": ("再放一遍", "重播这首歌", "请再唱一次！"),
            "status": ("唱好了吗？", "Doro，歌准备好了吗", "翻唱进度"),
        }.items():
            for text in examples:
                with self.subTest(text=text):
                    self.assertEqual(cover.song_control(text), action)
                    self.assertIsNone(cover.song_request(text))
        for text in ("我说再放一遍", "不要停止播放", "取消点歌\n再唱一次", "怎么取消点歌？"):
            self.assertIsNone(cover.song_control(text))

    def test_choice_is_one_based_and_exact(self):
        for text, number in (("第2个", 2), ("第二首", 2), ("选第一个", 1),
                             ("就选 3 号吧", 3), ("1", 1), ("第二个版本", 2)):
            self.assertEqual(cover.song_choice(text), number, text)
        for text in ("第0个", "不要第二首", "1和2", "第一个好听吗", "第一首\n第二首", "我选第二首的原因"):
            self.assertIsNone(cover.song_choice(text), text)
