"""同一轮聊天的表达提示和可选话题。全部用模拟响应，不连接模型。"""
import json
import unittest
from itertools import permutations
from types import SimpleNamespace
from unittest.mock import Mock

from character.personality import CHAT_LENGTH, GUESS_TURN
from core.model import generate_reply
from memory.prompt import IDEA_MARKER, parse_idea, unpack_notes
from services.config import DEFAULTS

IDEA = {"idea": "聊聊吉他弦的余音", "importance": 65}
NOTE = IDEA_MARKER + json.dumps(IDEA, ensure_ascii=False)
SHARED = IDEA_MARKER + '{"shared":true}'


class ThoughtProtocolTests(unittest.TestCase):
    def ask(self, raw, *, text="我最近在练吉他", mode="自动", finish="stop", **kwargs):
        history = [{"role": "user", "content": text}]
        memory = {"mode": mode, "items": []} if mode else None
        client = Mock()
        create = client.chat.completions.create
        choice = SimpleNamespace(message=SimpleNamespace(content=raw), finish_reason=finish)
        create.return_value = SimpleNamespace(choices=[choice], usage=7)
        result = generate_reply(client, history, memory, settings=DEFAULTS, **kwargs)
        create.assert_called_once()
        self.assertEqual(history, [{"role": "user", "content": text}])
        system, current = create.call_args.kwargs["messages"]
        return result, system["content"], current["content"]

    def test_only_an_eligible_turn_may_propose_an_idea(self):
        result, system, _ = self.ask("好呀" + NOTE, thought=True, expression="这次有很多想聊的")
        self.assertEqual(result, ("好呀", 7, [], None, None, IDEA))
        self.assertIn(IDEA_MARKER, system)
        self.assertTrue(system.endswith("这次有很多想聊的"))
        self.assertNotIn(CHAT_LENGTH, system)
        self.assertEqual(len(self.ask("好呀" + SHARED, thought=True)[0]), 4)
        result, system, _ = self.ask("好呀" + NOTE)
        self.assertEqual(result, ("好呀", 7, [], None))
        self.assertNotIn(IDEA_MARKER, system)
        self.assertTrue(system.endswith(CHAT_LENGTH))

    def test_share_is_a_separate_acknowledgment(self):
        result, system, current = self.ask("余音也好听" + SHARED, pending=IDEA["idea"])
        self.assertEqual(result, ("余音也好听", 7, [], None, None, {"shared": True}))
        self.assertNotIn(IDEA["idea"], system)
        self.assertIn(IDEA["idea"], current)
        self.assertTrue(current.endswith("我最近在练吉他"))
        for note in (NOTE, IDEA_MARKER + '{"shared":1}', SHARED + SHARED):
            result, _, _ = self.ask("好呀" + note, pending=IDEA["idea"], thought=True)
            self.assertEqual(result, ("好呀", 7, [], None))

    def test_disabled_hints_are_stripped_not_applied(self):
        for text, mode in (("猜猜我去哪了！", "自动"), ("你好", "自动"), ("别再提吉他", "自动"),
                           ("先不聊了", "自动"), ("不要记这件事", "自动"), ("我的密码", "自动"),
                           ("喜欢音乐", "暂停"), ("喜欢音乐", "手动"), ("喜欢音乐", None)):
            for note, pending in ((NOTE, ""), (SHARED, IDEA["idea"])):
                result, system, current = self.ask("嗯" + note, text=text, mode=mode, pending=pending,
                                                  thought=True, expression="可以多说两句")
                self.assertEqual(result, ("嗯", 7, [], None))
                self.assertNotIn(IDEA_MARKER, system)
                self.assertNotIn(IDEA["idea"], current)
                if text.startswith("猜"):
                    self.assertTrue(system.endswith(GUESS_TURN))

    def test_other_notes_survive_in_any_order(self):
        emotion = '<DORO_EMOTION>{"好奇":5}'
        memory = '<DORO_MEMORY>[{"kind":"事件","text":"我最近在练吉他"}]'
        topic = '<DORO_TOPIC>{"state":"跟进"}'
        for notes in permutations((NOTE, emotion, memory, topic)):
            reply, items, event, state, idea = unpack_notes("嗯" + "".join(notes), True, "propose")
            self.assertEqual((reply, event.changes, state, idea), ("嗯", {"好奇": 5}, "跟进", IDEA))
            self.assertEqual(items[0]["text"], "我最近在练吉他")
        result, _, _ = self.ask("好" + NOTE + '<DORO_TOPIC>{"state":"结束"}', thought=True)
        self.assertEqual(result, ("好", 7, [], None, "结束"))

    def test_invalid_or_truncated_idea_cannot_leak_or_create_state(self):
        for marker in (NOTE + NOTE, "<DORO_ID", "<DORO_IDEA{", IDEA_MARKER + '{"idea":"没写完',
                       IDEA_MARKER + '{"idea":"弹琴","importance":5,"importance":6}'):
            self.assertEqual(self.ask("好呀" + marker, thought=True)[0], ("好呀", 7, [], None))
        self.assertEqual(self.ask(NOTE, thought=True)[0], (None, 7, [], None))
        self.assertEqual(self.ask('"好呀"' + NOTE, thought=True)[0][0], '"好呀"')
        self.assertEqual(self.ask(IDEA["idea"] + NOTE, thought=True)[0], (IDEA["idea"], 7, [], None))
        self.assertEqual(self.ask("好呀" + NOTE, thought=True, finish="length")[0], ("好呀", 7, None, None))
        for invalid in ([], {"shared": True}, dict(IDEA, extra=True), dict(IDEA, importance=True),
                        dict(IDEA, importance=110), dict(IDEA, importance=-1)):
            self.assertIsNone(parse_idea(invalid))
        for text in ("", 1, "猫" * 81, "猫\n猫", "手机号码", "<DORO_TOPIC>", "你还没告诉我答案"):
            self.assertIsNone(parse_idea(dict(IDEA, idea=text)))
