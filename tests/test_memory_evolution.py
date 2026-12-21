"""记忆的变化只取决于成功的交流。模型、日期和数据目录均用测试替身。"""
from copy import deepcopy
from contextlib import redirect_stdout
from datetime import date
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from core import chat
from memory import long_term as store
from memory import prompt
from memory.recall import recall, strength
from services import billing, storage
from tests.test_memory import response


DAY = date(2026, 12, 21)


class MemoryEvolutionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / storage.MEMORIES

    def read(self):
        return store.load_memory(self.path, notify=False)

    def save(self, *quotes, text=None, day=DAY.isoformat(), changes=None, start=2):
        store.save_suggestions(self.path, self.read(), text or "，".join(quotes),
                               [dict(text=q, kind="基础") for q in quotes], start,
                               today=day, changes=changes)

    def lookup(self, question):
        return [r["原话"] for r in recall(self.read()["items"], question, today=DAY)]

    def test_new_stage_survives_restart_and_old_one_does_not_resurface_on_delete(self):
        a, b = "我喜欢打篮球", "我现在已经不喜欢打篮球了"
        self.save(a, day="2025-02-01")
        self.save(b, start=8)
        data = self.read()
        self.assertEqual(data["start"], 8)
        self.assertEqual(data["items"][0]["ended"], DAY.isoformat())
        self.assertEqual(self.lookup("我喜欢打篮球吗？"), [b])
        self.assertEqual(self.lookup("以前我喜欢什么运动？"), [a, b])
        data["items"].pop()
        store.save_memory(self.path, data)
        self.assertEqual(self.lookup("我喜欢打篮球吗？"), [])
        self.assertEqual(self.lookup("我以前喜欢打篮球吗？"), [a])

    def test_return_to_an_old_preference_creates_a_fresh_stage(self):
        a, b = "我喜欢猫", "我不喜欢猫了"
        self.save(a)
        self.save(b)
        self.save(a)
        self.assertEqual(self.lookup("我喜欢猫吗？"), [a])
        self.assertEqual(self.lookup("我对猫的喜好有什么变化？"), [a, b, a])
        self.assertEqual(self.read()["items"][-1].get("mentions", 1), 1)

    def test_duplicate_does_not_refresh_from_recall_or_count_twice_per_turn(self):
        self.save("我喜欢看海", "我喜欢看海", day="2026-04-20")
        self.save("我很喜欢看海")
        self.save(text="我喜欢看海")
        item, = self.read()["items"]
        self.assertEqual((item["date"], item["last_seen"], item["mentions"]),
                         ("2026-04-20", DAY.isoformat(), 3))
        before = self.path.read_bytes()
        for q in ("我喜欢看海吗", "我喜欢看海？", "我还记得看海吗？", "不要记录，我喜欢看海"):
            self.save("我喜欢看海", text=q)
            self.lookup(q)
        self.assertEqual(before, self.path.read_bytes())

    def test_local_fact_from_unmarked_reply_and_no_stale_changes_after_edit(self):
        self.save(text="我喜欢摄影")
        self.assertEqual(self.lookup("摄影？"), ["我喜欢摄影"])
        self.save("我喜欢摄影")
        snapshot = self.read()
        self.assertEqual(snapshot["items"][0]["mentions"], 2)
        self.save(text="我不再喜欢摄影了", start=4)
        self.assertEqual(self.lookup("摄影？"), ["我不再喜欢摄影了"])
        store.save_suggestions(self.path, snapshot, "我喜欢摄影", [], 0)
        self.assertEqual(self.lookup("摄影？"), ["我不再喜欢摄影了"])

    def test_order_comes_from_the_message_and_past_does_not_displace_today(self):
        self.save("我不喜欢游泳了", "我喜欢游泳", text="我喜欢游泳，我不喜欢游泳了")
        self.save("我以前喜欢游泳")
        self.assertEqual(self.lookup("我喜欢游泳吗？"), ["我不喜欢游泳了"])
        self.assertEqual(len(self.read()["items"]), 2)

    def test_legacy_conflicts_in_memory_only_and_invalid_metadata_never_overwritten(self):
        old = dict(id=1, kind="基础", source="自动", text="我喜欢摄影", date="2024-12-08")
        data = dict(next_id=3, start=0, mode="自动",
                    items=[old, dict(old, id=2, text="我不喜欢摄影", date="2025-02-02")])
        storage.save_json(self.path, data)
        raw = self.path.read_bytes()
        self.assertEqual(self.lookup("摄影"), ["我不喜欢摄影"])
        self.assertEqual(self.path.read_bytes(), raw)
        for bad in ({"mentions": True}, {"mentions": 0}, {"ended": "昨天"}, {"last_seen": []},
                    {"importance": -1}, {"emotion": "不属于八种情绪"}):
            data["items"][0] = dict(old, **bad)
            storage.save_json(self.path, data)
            before = self.path.read_bytes()
            self.assertIsNone(self.read())
            self.assertEqual(self.path.read_bytes(), before)

    def test_automatic_change_never_overwrites_a_manual_record(self):
        store.save_selected(self.path, "我喜欢打篮球")
        before = self.path.read_bytes()
        self.save("我不喜欢打篮球了")
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(recall(self.read()["items"], "我不喜欢打篮球了"), [])

    def test_manual_edit_does_not_inherit_old_feedback_or_reactivate_history(self):
        self.save("我喜欢跑步", changes={"开心": 9})
        self.save("我喜欢跑步")
        self.save("我不喜欢跑步了")
        data = self.read()
        self.assertTrue(store.remember(data, "我当年喜欢跑步", 4, number=1)[0])
        old = data["items"][0]
        self.assertIn("ended", old)
        self.assertTrue({"emotion", "mentions", "last_seen"}.isdisjoint(old))
        self.assertNotIn("我喜欢跑步", json.dumps(data, ensure_ascii=False))

    def test_aging_changes_recall_not_storage(self):
        self.save("我喜欢登山", day="2024-04-01")
        memory, = self.read()["items"]
        self.assertGreater(strength(dict(memory, mentions=5), DAY), strength(memory, DAY))
        self.assertGreater(strength(dict(memory, importance=98), DAY), strength(memory, DAY))
        self.assertEqual(strength(dict(memory, source="手动"), DAY), 1.0)
        self.assertEqual(self.lookup("我有什么爱好？"), [])
        self.assertEqual(self.lookup("还记得登山吗？"), ["我喜欢登山"])
        self.assertEqual(self.read()["items"], [memory])
        self.save("我喜欢登山")
        self.assertEqual(self.lookup("我有什么爱好？"), ["我喜欢登山"])

    def test_learning_path_focus_and_budget(self):
        stages = ["我还不会编程", "我正在学编程", "我已经会编程了"]
        for q in stages:
            self.save(q)
        self.save("我最喜欢的颜色是蓝色")
        self.save("我最喜欢的颜色是白色")
        self.assertEqual(self.lookup("我的编程有什么变化？"), stages)
        self.assertEqual(self.lookup("我现在最喜欢什么颜色？"), ["我最喜欢的颜色是白色"])
        self.assertEqual(self.lookup("我弹钢琴有什么变化？"), [])
        self.assertEqual(self.lookup("我学编程的过程"), stages)
        self.assertEqual(self.lookup("我现在会编程吗？"), stages[-1:])
        self.assertLessEqual(len(self.lookup("我有什么变化？")), 5)

    def test_growth_can_connect_related_events_without_saving_a_generated_profile(self):
        stages = ["我第一次打开Python", "我写出了自己的第一行代码", "我完成了第一个编程项目"]
        for stage in stages:
            self.save(stage)
        self.save("我看了一场电影")
        before = self.path.read_bytes()
        self.assertEqual(self.lookup("我最近有什么变化？"), stages)
        self.assertEqual(before, self.path.read_bytes())

    def test_emotion_and_history_only_in_relevant_requests(self):
        self.save("我喜欢读书", changes={"好奇": 10, "开心": 3})
        items = self.read()["items"]
        self.assertEqual(items[0]["emotion"], "好奇")
        for query in ("聊聊读书", "还记得天气吗？"):
            self.assertNotIn("当时Doro的感受", str(recall(items, query)))
        self.assertEqual(recall(items, "还记得读书吗？")[0]["当时Doro的感受"], "好奇")
        self.save("我喜欢滑雪", "我喜欢唱歌", changes={"开心": 15})
        self.assertTrue(all("emotion" not in row for row in self.read()["items"][1:]))

    def test_modes_and_partial_response(self):
        self.save("我喜欢编程")
        for mode in ("手动", "暂停"):
            data = dict(self.read(), mode=mode)
            request, extract = prompt.build_request([dict(role="user", content="我有什么爱好？")], data)
            self.assertFalse(extract)
            self.assertEqual("我喜欢编程" in str(request), mode == "手动")
            before = deepcopy(data)
            store.save_suggestions(self.path, data, "我喜欢编程", [], 4)
            self.assertEqual(before, data)
            self.assertNotIn("mentions", self.read()["items"][0])

    def test_full_chat_update_filters_recent_history_and_recalls_timeline(self):
        self.enterContext(patch.object(chat, "HISTORY_FILE", self.root / storage.HISTORY))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / storage.USAGE_STATS))
        self.enterContext(patch.object(chat, "get_current_price", return_value=(None, "", None, "")))
        client = Mock()
        call = client.chat.completions.create
        old, new = "我喜欢打篮球", "我现在已经不喜欢打篮球了"
        partial = response(old)
        partial.choices[0].finish_reason = "length"
        call.side_effect = [response(old, reply='真的吗？\n<DORO_EMOTION>{"好奇":9}'),
                            response(new), response(), response(), partial]
        with redirect_stdout(io.StringIO()), patch("builtins.input", side_effect=[
                old, new, "聊聊篮球", "我以前喜欢打篮球吗？", old, "再见"]):
            chat.chat(client)
        sent = [str(c.kwargs["messages"]) for c in call.call_args_list]
        self.assertEqual(len(sent), 5)
        self.assertNotIn(old, sent[1])
        self.assertNotIn(old, sent[2])
        self.assertIn(new, sent[2])
        self.assertIn(old, sent[3])
        self.assertIn("当时Doro的感受", sent[3])
        self.assertEqual(self.lookup("篮球"), [new])
        self.assertNotIn("当时Doro的感受", str(chat.load_history()))
