"""一次离线聊天请求同时返回正文与可选的话题判断。"""
import json
import unittest
from itertools import permutations
from types import SimpleNamespace
from unittest.mock import Mock

from core.model import generate_reply
from memory.prompt import TOPIC_MARKER, unpack_reply, unpack_with_topic
from services.config import DEFAULTS

END = TOPIC_MARKER + '{"state":"结束"}'
EVENT = '<DORO_EMOTION>{"好奇":5}'
NOTE = '<DORO_MEMORY>[{"kind":"基础","text":"我在学琴"}]'


class TopicNoteTests(unittest.TestCase):
    def request(self, raw, *, text="今天终于弄懂了", mode="自动", finish="stop"):
        history = [{"role": "user", "content": text}]
        data = {"mode": mode, "items": []} if mode else None
        client = Mock()
        create = client.chat.completions.create
        choice = SimpleNamespace(message=SimpleNamespace(content=raw), finish_reason=finish)
        create.return_value = SimpleNamespace(choices=[choice], usage=3)
        result = generate_reply(client, history, data, settings=DEFAULTS)
        create.assert_called_once()
        return result, create.call_args.kwargs["messages"][0]["content"]

    def test_valid_states_only_add_one_field_to_the_same_call(self):
        for state in ("结束", "暂停", "跟进"):
            marker = TOPIC_MARKER + json.dumps({"state": state})
            result, prompt = self.request("那就好。\n" + marker)
            self.assertIn(TOPIC_MARKER, prompt)
            self.assertEqual(result, ("那就好。", 3, [], None, state))
        result, _ = self.request("那就好。")
        self.assertEqual(result, ("那就好。", 3, [], None))

    def test_order_or_missing_line_breaks_does_not_affect_valid_notes(self):
        for order in permutations((END, EVENT, NOTE)):
            for sep in ("", "\n"):
                original = "好呀" + sep + sep.join(order)
                reply, items, reaction, state = unpack_with_topic(original, True)
                self.assertEqual((reply, state), ("好呀", "结束"))
                self.assertEqual(items[0]["text"], "我在学琴")
                self.assertEqual(reaction.changes, {"好奇": 5})
                self.assertEqual(unpack_reply(original, True), (reply, items, reaction))

    def test_bad_topic_is_hidden_without_discarding_other_notes(self):
        for data in ("", "{", "结束", "[]", '{"state":true}', '{"state":["结束"]}',
                     '{"state":"不确定"}', '{"state":"结束","more":"无关文字"}',
                     '{"state":"跟进","state":"结束"}', '{"state":"结束"}' + END):
            raw = "好呀" + TOPIC_MARKER + data + "\n" + NOTE + EVENT
            reply, items, reaction, state = unpack_with_topic(raw, True)
            self.assertEqual((reply, state), ("好呀", None))
            self.assertEqual(items[0]["text"], "我在学琴")
            self.assertEqual(reaction.changes, {"好奇": 5})

    def test_empty_or_truncated_reply_does_not_change_state(self):
        self.assertEqual(self.request(END)[0], (None, 3, [], None))
        for tail in (END, '<DORO_TOP', '<DORO_TOPIC>{"state":'):
            result, _ = self.request("好呀。" + tail, finish="length")
            self.assertEqual(result, ("好呀。", 3, None, None))

    def test_skip_unrequested_hints(self):
        for text, mode in (("你好呀", "自动"), ("猜猜我去哪了！", "自动"),
                           ("猜猜我去哪了！\n快点呀", "手动"), ("来个笑话", "自动"),
                           ("明天考试", "暂停"), ("明天考试", None)):
            result, prompt = self.request("好呀" + END, text=text, mode=mode)
            self.assertNotIn(TOPIC_MARKER, prompt)
            self.assertEqual(result, ("好呀", 3, [], None))

    def test_quoted_tag_is_not_a_control_message(self):
        for example in ("示例\n```text\n" + END + "\n```", "标签 `" + END + "`", "「" + END + "」"):
            self.assertEqual(unpack_with_topic(example, True), (example, [], None, None))
        text = "我在研究 " + END
        raw = "懂了。\n<DORO_MEMORY>" + json.dumps([{"kind": "基础", "text": text}]) + END
        reply, items, _, state = unpack_with_topic(raw, True)
        self.assertEqual((reply, items[0]["text"], state), ("懂了。", text, "结束"))
