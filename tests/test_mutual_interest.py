"""用临时档案、模拟时钟和假客户端验证兴趣交流的边界。"""
import unittest
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from character import growth, interests, thoughts
from core import initiative
from memory import conversations, long_term, topics
from memory.prompt import Reaction
from services import awareness, billing, config, pricing, storage
from tests.test_memory import response
from time_system.network_clock import BEIJING, clock


NOW = datetime(2028, 1, 10, 12, tzinfo=BEIJING)
INVITE = "我今年打算长期学音乐，想听听你喜欢的点子。"
IDEA = "试着给雨点落在不同地方的声音打拍子"


class MutualInterestTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.profile = growth.load(self.root)
        self.profile["interests"]["音乐"].update(start=75, liking=75)
        self.now = self.enterContext(patch.object(clock, "now", return_value=NOW))
        self.enterContext(patch.object(billing, "STATS_FILE", self.root / storage.USAGE_STATS))
        self.enterContext(patch.object(pricing, "CACHE_FILE", self.root / storage.PRICES_CACHE))
        self.client = Mock()
        self.create = self.client.with_options.return_value.chat.completions.create
        self.create.return_value = response(reply='{"speak":true,"message":"我喜欢跟着雨声打拍子。","shared":true}')

    def chat(self, text, changes, when=NOW):
        growth.learn(self.root, self.profile, [{"role": "user", "content": text}], when,
                     Reaction(changes, False) if changes else None)

    def test_repeated_topic_requires_her_own_positive_feeling(self):
        with patch.object(awareness, "preference", return_value="喜欢") as preference:
            self.chat("我喜欢音乐", {"好奇": 10}, NOW - timedelta(days=1))
            self.chat("继续聊音乐", {})
            self.chat("音乐", {"无聊": 5})
            self.chat("音乐", {"好奇": 5, "无聊": 10})
            self.chat("音乐和游戏", {"期待": 5})
            self.chat("音乐，别记住", {"期待": 20})
            self.chat("音乐密码", {"期待": 20})
            self.chat("音乐回头再聊", {"期待": 20})
            self.chat("以后别提音乐了", {"期待": 20})
            self.chat("音乐", {"期待": 20})
            preference.assert_not_called()
        self.assertTrue(topics.blocked(self.profile["topics"], "音乐"))
        self.assertTrue(interests.validate(self.profile["interests"]))

    def test_strength_caps_and_habits_never_become_likes(self):
        self.chat("我在听音乐", {}, NOW - timedelta(days=1))
        original = deepcopy(self.profile)
        results = {}
        for status in ("", "喜欢", "可能感兴趣", "习惯", "暂时需要", "不感兴趣", "不再提起", "尚不确定"):
            self.profile = deepcopy(original)
            with patch.object(awareness, "preference", return_value=status):
                self.chat("音乐", {"开心": 25})
                item = deepcopy(self.profile["interests"]["音乐"])
                self.profile = growth.load(self.root)
                self.chat("音乐", {"开心": 25})
                self.assertEqual(self.profile["interests"]["音乐"], item)
                results[status] = item
        base = results[""]
        self.assertGreater(results["喜欢"]["liking"], base["liking"])
        self.assertLessEqual(results["喜欢"]["liking"] - base["liking"], 0.5)
        self.assertEqual(results["可能感兴趣"]["liking"], base["liking"])
        self.assertGreater(results["可能感兴趣"]["curiosity"], base["curiosity"])
        for status in ("习惯", "暂时需要", "不感兴趣", "不再提起", "尚不确定"):
            self.assertEqual(results[status], base)

    def test_observations_alone_do_not_create_doro_interests(self):
        awareness.configure(self.root, True)
        for day in reversed(range(4)):
            awareness.observe(self.root, "摄影", "娱乐", NOW - timedelta(days=day))
        self.assertEqual(awareness.preference(self.root, "摄影", NOW), "可能感兴趣")
        self.chat("音乐", {"期待": 10})
        self.assertNotIn("摄影", (self.root / storage.GROWTH).read_text(encoding="utf8"))
        self.assertNotIn("摄影", growth.assess(self.profile, "音乐", NOW).cue)
        with patch.object(growth, "confirm_delete", return_value=True), patch.object(growth, "say"):
            growth.handle_command(self.root, "清空兴趣和话题")
        self.assertEqual(awareness.preferences(self.root, NOW), {})

    def test_clear_requires_confirmation_and_warns_on_partial_reset(self):
        with patch.object(growth, "confirm_delete", side_effect=[False, True]) as confirm, \
                patch.object(awareness, "reset", return_value=False) as reset, patch.object(growth, "say") as say:
            growth.handle_command(self.root, "清空兴趣和话题")
            reset.assert_not_called()
            growth.handle_command(self.root, "清空兴趣和话题")
            reset.assert_called_once_with(self.root)
            self.assertIn("感知", confirm.call_args.args[0])
            self.assertIn("感知记录未能重置", say.call_args.args[0])

    def seed(self, text=INVITE, idea=IDEA):
        config.update_option(self.root, "initiative", "enabled", True)
        when = self.now.return_value - timedelta(hours=4)
        path = self.root / storage.HISTORY
        book = conversations.load_book(path)
        conversations.append_turn(path, book, text, "刚聊过的答复", book["next_pos"],
                                  sent_at=when, replied_at=when)
        topics.update(self.profile["topics"], ["音乐"], when, text)
        growth.save(self.root, self.profile)
        memory = long_term.load_memory(self.root / storage.MEMORIES)
        state = thoughts.load(self.root, book, memory, self.profile, when)
        thoughts.remember(state, {"idea": idea, "importance": 90}, "音乐", -1,
                          thoughts.fingerprint("interest", "音乐"), when)
        thoughts.save(self.root, state)

    def attempt(self):
        return initiative.check(self.client, self.root, lambda: False)

    def test_genuine_favorite_keeps_budget_cooldown_and_no_reply_boundary(self):
        self.seed()
        with patch.object(awareness, "preferences", return_value={"摄影": "可能感兴趣"}):
            draft = self.attempt()
        sent = str(self.create.call_args.kwargs["messages"])
        self.assertIn(initiative.FAVORITE_CUE, sent)
        self.assertIn(IDEA, sent)
        self.assertNotIn("可能感兴趣", sent)
        self.assertNotIn("摄影", sent)
        self.assertNotIn("刚聊过的答复", sent)
        self.assertTrue(thoughts._read(self.root)["items"])
        self.assertIsNotNone(initiative.acknowledge(self.root, draft))
        self.assertFalse(thoughts._read(self.root)["items"])
        path = self.root / initiative.LEDGER
        self.assertNotIn("音乐", path.read_text(encoding="utf8"))
        self.assertNotIn(IDEA, path.read_text(encoding="utf8"))
        self.now.return_value += timedelta(days=1)
        self.assertIsNone(self.attempt())
        self.seed(idea="把旋律的起伏画成线条")
        self.assertIsNone(self.attempt())
        self.create.assert_called_once()
        self.assertEqual(billing.load_stats()["rounds"], 1)
        self.now.return_value = NOW + initiative.RECOMMEND_GAP
        self.seed(idea="找一首歌，听听里面最轻的声音")
        self.assertIsNotNone(self.attempt())
        self.assertEqual(self.create.call_count, 2)

    def test_opt_in_needs_engagement_and_explicit_liking_for_unprompted_recommendation(self):
        self.seed("我今年打算长期学音乐，很有意思！")
        turn = initiative.load_latest_turn(self.root)
        for status in ("", "暂时需要", "习惯", "可能感兴趣", "喜欢"):
            with patch.object(awareness, "preferences", return_value={"音乐": status}):
                focus = initiative.follow_up_focus(self.root, turn, NOW)
                self.assertEqual(focus.favorite, "音乐" if status == "喜欢" else "")

    def test_disabling_awareness_withdraws_uninvited_recommendation_before_delivery(self):
        awareness.configure(self.root, True)
        self.seed("我喜欢音乐，我今年打算长期练习，很有意思。")
        draft = self.attempt()
        self.assertIn(initiative.FAVORITE_CUE, str(self.create.call_args.kwargs["messages"]))
        awareness.configure(self.root, False)
        self.assertIsNone(initiative.acknowledge(self.root, draft))
        self.assertTrue(thoughts._read(self.root)["items"])

    def test_previous_dislike_stays_local_when_off_and_respects_deleted_messages(self):
        self.seed("我不喜欢音乐。")
        self.seed()
        self.assertIsNone(self.attempt())
        self.create.assert_not_called()
        history = self.root / storage.HISTORY
        book = conversations.load_book(history)
        conversations.current(book)["turns"].pop(0)
        storage.save_json(history, book)
        self.assertIsNotNone(self.attempt())
        self.assertNotIn("我不喜欢音乐", str(self.create.call_args.kwargs["messages"]))
        self.assertFalse((self.root / storage.AWARENESS).exists())

    def test_other_peoples_requests_or_user_suggestions_are_not_invitations(self):
        for phrase in ("我推荐一个好点子", "朋友想听你的建议", "她给我推荐了一个好点子"):
            self.seed("我长期学音乐，" + phrase)
            turn = initiative.load_latest_turn(self.root)
            self.assertFalse(initiative.follow_up_focus(self.root, turn, NOW).favorite)

    def test_weak_or_conflicted_affinity_never_recommends(self):
        self.seed()
        self.assertFalse(interests.favorite(self.profile["interests"], "钢琴"))
        for liking, dislike in ((50, 0), (80, 10)):
            self.profile["interests"]["音乐"].update(liking=liking, dislike=dislike)
            growth.save(self.root, self.profile)
            turn = initiative.load_latest_turn(self.root)
            self.assertFalse(initiative.follow_up_focus(self.root, turn, NOW).favorite)

    def test_refusal_blocks_attempt_or_discards_inflight_message(self):
        self.seed()
        for status in ("不感兴趣", "不再提起"):
            with patch.object(awareness, "preferences", return_value={"音乐": status}):
                self.assertIsNone(self.attempt())
        self.create.assert_not_called()
        draft = self.attempt()
        with patch.object(awareness, "preferences", return_value={"音乐": "不再提起"}):
            self.assertIsNone(initiative.acknowledge(self.root, draft))
        self.assertTrue(thoughts._read(self.root)["items"])
        self.create.assert_called_once()

    def test_current_refusal_and_paused_or_private_topics_prevent_request_even_without_awareness(self):
        for text in ("我长期学音乐，我不喜欢音乐。", "我长期练音乐，不要推荐。", "我长期学音乐，别记录。",
                     "我长期学音乐，回头再聊。", "我长期学音乐，先不聊了。"):
            with self.subTest(text=text):
                self.seed(text)
                self.assertIsNone(self.attempt())
        self.create.assert_not_called()

    def test_unrelated_subject_in_idea_is_never_revived(self):
        self.seed(idea="试试把摄影和音乐放在一起")
        self.assertIsNotNone(self.attempt())
        sent = str(self.create.call_args.kwargs["messages"])
        self.assertNotIn("摄影", sent)
        self.assertNotIn(initiative.FAVORITE_CUE, sent)
