"""合成经历。训练分界和标签只能来自较早的第一句，核对不能偷看本轮后半句。"""
from datetime import date, datetime, timedelta
import unittest
from unittest.mock import patch

from character import intuition as model
from core.turns import delay_ms
from memory.conversations import current, from_old_history, new_session
from time_system.network_clock import BEIJING

NOW = datetime(2028, 3, 15, 21, tzinfo=BEIJING)
AUTO = {"mode": "自动", "start": 0}


def row(number, message, day=0):
    sent = NOW - timedelta(days=day, minutes=1)
    return dict(pos=number * 2, user=message, assistant="本句从不参与特征发现",
                topic=dict(state="活跃", kind="闲聊", root=number * 2),
                sent_at=sent.isoformat(), replied_at=sent.isoformat(),
                rhythm_ms=delay_ms(message.split("\n")[0]))


def history(*turns):
    book = from_old_history([])
    current(book)["turns"] = list(turns)
    book["next_pos"] = 2 * len(turns)
    return book


def synthetic(rule, days=9, size=4):
    return tuple(model.Sample(date(2028, 3, d), 2600, size if short else size + 10,
                              "以「。」结尾" if stop else "以「！」结尾",
                              False, False, "下午", rule(short, stop, d))
                 for d in range(1, days + 1) for short in (True, False) for stop in (True, False))


class DiscoveryTests(unittest.TestCase):
    def test_learned_length_and_redundant_combinations(self):
        for size in (4, 11):
            rows = synthetic(lambda short, stop, d: short, size=size)
            findings = model.discover(rows)
            self.assertEqual(len(findings), 1)
            self.assertEqual(findings[0].labels, (f"首句不超过 {size} 个字符",))
            self.assertEqual(findings[0].before, model.Contrast(12, 12, 12, 0))
            self.assertEqual(findings[0].after, model.Contrast(6, 6, 6, 0))

    def test_two_weak_features_together_can_predict(self):
        rows = synthetic(lambda short, stop, d: short != stop)
        pair, = model.discover(rows)
        self.assertEqual(len(pair.labels), 2)
        self.assertGreater(pair.gain, .02)
        self.assertEqual(pair.after.count, 3)
        self.assertIn("组合观察", model._card(pair)["title"])

    def test_reversal_in_later_days_and_few_days_cannot_validate(self):
        self.assertFalse(model.discover(synthetic(lambda a, b, d: a if d <= 6 else not a)))
        self.assertFalse(model.discover(synthetic(lambda a, b, d: True)))
        self.assertFalse(model.discover(synthetic(lambda a, b, d: b, days=3) * 5))
        self.assertFalse(model.discover(synthetic(lambda a, b, d: a and b, days=2)))
        changed = model.discover(synthetic(lambda a, b, d: (a and b) if d <= 6 else a))
        self.assertFalse(any(len(f.labels) == 2 for f in changed))

    def test_short_minority_survives_even_when_the_median_is_the_maximum(self):
        rows = tuple(model.Sample(date(2028, 3, d), 2600, size, "以「。」结尾",
                                  False, False, "下午", size == 3)
                     for d in range(1, 10) for size in (3, 15, 15, 15))
        finding, = model.discover(rows)
        self.assertEqual(finding.labels, ("首句不超过 3 个字符",))

    def test_recent_vote_conflict_and_no_label_leak(self):
        def item(d, answer, wait=2600):
            return model.Sample(date(2028, 3, d), wait, 8, "末尾没有常用标点",
                                False, False, "上午", answer)
        first = (item(1, True), item(2, False), item(3, False), item(4, True))
        self.assertEqual(model.neighbors(first + (item(5, True),)), model.Vote(4, 2, None))
        early = (item(1, True),) * 10 + (item(2, False, 1400), item(3, True))
        self.assertEqual(model.neighbors(early + (item(4, False),)), model.Vote(2, 2, None))
        many = tuple(item(d, True) for d in range(1, 10))
        for answer in (True, False):
            self.assertEqual(model.neighbors(many + (item(10, answer),)), model.Vote(7, 7, True))

    def test_separate_wait_groups_even_when_their_outcomes_differ(self):
        rows = tuple(model.Sample(s.day, 1400 if s.more else 2600, s.size, s.ending,
                                  s.pauses, s.repeat, s.period, s.more)
                     for s in synthetic(lambda a, b, d: b))
        findings, _ = model._study(rows)
        self.assertEqual(findings, ())

    def test_full_local_report_after_new_days_and_forgetting(self):
        turns = []
        for day in range(9):
            for short in (True, False):
                for stop in (True, False):
                    text = ("小松鼠" if short else "小松鼠藏在窗边的树上") + ("。" if stop else "！")
                    turns.append(row(len(turns), text + ("\n还在看我" if short and stop else ""), 9 - day))
        book = history(*turns)
        with patch.object(model, "beijing_now", return_value=NOW):
            page = model.snapshot(book, AUTO)
            self.assertIn("36 轮", page["summary"])
            self.assertIn("组合观察", str(page))
            self.assertIn("早期", str(page))
            self.assertNotIn("小松鼠", str(page))
            self.assertNotIn("还在看我", str(page))
            self.assertNotIn("本句从不参与", str(page))
            self.assertNotIn("组合观察", str(model.snapshot(book, dict(AUTO, start=60))))
            new_session(book)
            self.assertEqual(model.snapshot(book, AUTO)["items"], [])


class BoundariesTests(unittest.TestCase):
    def test_only_first_line_is_observable_and_repeats_count_once_per_day(self):
        first = row(0, "苏打水很好喝!")
        again = row(1, "苏打水很好喝！\n还有冰块")
        second = row(2, "苏打水很好喝!\n后半句，哈哈哈哈", 1)
        earlier, later = model.samples(history(first, again, second), AUTO, NOW)
        self.assertTrue(earlier.more)
        self.assertFalse(later.more)
        self.assertFalse(earlier.pauses or earlier.repeat)
        self.assertEqual(earlier.size, later.size)
        self.assertEqual(earlier.ending, later.ending)
        self.assertNotIn("苏打水", str(earlier))

    def test_mode_time_and_partial_boundaries(self):
        old = row(0, "以前的记录")
        del old["rhythm_ms"]
        partial = row(1, "已经删除回复")
        del partial["assistant"]
        inactive = row(2, "之前有件事")
        closed = row(3, "已经说完了")
        closed["topic"].update(root=4, state="封存")
        damaged = row(4, "时间损坏")
        damaged["sent_at"] = "bad"
        bad_note = row(5, "标记损坏")
        bad_note["topic"]["root"] = []
        turns = (old, partial, inactive, closed, damaged, bad_note,
                 row(6, "将来的记录", -1), row(7, "旧日记录", 61), row(8, "刚刚吃到蛋糕啦"))
        book = history(*turns)
        self.assertEqual(len(model.samples(book, AUTO, NOW)), 1)
        self.assertFalse(model.samples(book, dict(AUTO, start=17), NOW))
        self.assertIsNone(model.snapshot(book, None))
        self.assertIsNone(model.snapshot(None, AUTO))
        for mode in ("暂停", "手动"):
            self.assertFalse(model.samples(book, dict(AUTO, mode=mode), NOW))
            self.assertEqual(model.snapshot(book, dict(AUTO, mode=mode))["items"], [])

    def test_recheck_private_sensitive_and_quoted_text_even_if_marked(self):
        for text in ("我跟你说\n后来吃了饭", "我跟你说", "小猫咪\n不要记住这件事", "我吃了面\n我说错了",
                     "我忘了密码", "测试消息", " ","很长" * 101, "一条\n\n三条"):
            with self.subTest(text=text[:5]):
                self.assertFalse(model.samples(history(row(0, text)), AUTO, NOW))
