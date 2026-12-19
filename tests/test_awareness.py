"""合成窗口、临时数据和离线聊天。测试期间不读取实际桌面。"""
import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from tests import test_pet as desktop
from character import growth
from core.availability import Availability
from memory.conversations import append_turn, commit, current, load_book, new_session
from services import awareness, config, foreground, storage
from services.foreground import Sample, classify
from time_system.network_clock import BEIJING, beijing_now
from ui.settings.window import SettingsDialog, MODULES


WORK = classify("pycharm64.exe", "模拟项目")
VIDEO = classify("chrome.exe", "游戏实况 - 哔哩哔哩")


class ActivityTest(unittest.TestCase):
    def setUp(self):
        self.a = Availability()

    def test_school_work_switches_and_uncertainty(self):
        a = self.a
        a.feed(WORK, 10)
        self.assertEqual(a.status(10)[0], "工作")
        a.feed(classify("chrome.exe", "新标签页"), 25)
        self.assertEqual(a.status(25)[0], "可能在查资料")
        a.feed(classify("msedge.exe", "Python 教程 - 哔哩哔哩"), 40)
        self.assertEqual(a.status(40)[0], "学习")
        a.feed(WORK, 55)
        a.feed(VIDEO, 70)
        self.assertEqual(a.status(70)[0], "忙碌")
        for tick in (85, 100, 115, 130):
            a.feed(VIDEO, tick)
        self.assertEqual(a.status(130)[0], "休息")
        self.assertEqual(a.status(180)[0], "尚不确定")
        a.feed(classify("msedge.exe", "随便看看 - 哔哩哔哩"), 195)
        self.assertEqual(a.status(195)[0], "尚不确定")

    def test_override_is_temporary_and_has_hard_limits(self):
        a = self.a
        a.feed(WORK, 10)
        for text in ("我在休息吗？", "他说我在休息", "如果我在休息", "我不在休息"):
            a.tell(text, 10)
            self.assertEqual(a.status(10)[0], "工作")
        a.tell("Doro，我在休息啦！", 12)
        self.assertEqual(a.status(13)[0], "休息")
        for tick, signal, label in [(20, Sample(fullscreen=True), "全屏中"),
                                    (30, Sample(idle_seconds=300), "已离开"),
                                    (40, None, "暂不可用")]:
            a.feed(signal, tick)
            self.assertEqual(a.status(tick)[0], label)
        a.feed(WORK, 1813)
        self.assertEqual(a.status(1813)[0], "工作")
        a.tell("我在忙", 1814)
        self.assertEqual(a.status(1815)[0], "忙碌")
        a.tell("忙完了", 1816)
        self.assertEqual(a.status(1816)[0], "休息")

    def test_short_visits_rechecks_and_sleep_do_not_teach_interests(self):
        a = self.a
        for tick in [0, 1, 2, 3, 15, 30, 45, 60, 75]:
            self.assertIsNone(a.feed(VIDEO, tick))
        self.assertEqual(a.feed(VIDEO, 90), ("游戏", "娱乐"))
        self.assertIsNone(a.feed(VIDEO, 105))
        a.feed(WORK, 120)
        self.assertIsNone(a.feed(WORK, 6000))
        self.assertIsNone(a.feed(WORK, 0))
        for tick in range(15, 136, 15):
            paused = Sample("开发", "工作", "编程", idle_seconds=tick, confidence=.9)
            self.assertIsNone(a.feed(paused, tick))


class ProfileTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / storage.AWARENESS
        self.history = self.root / storage.HISTORY
        self.now = datetime(2026, 12, 19, 12, tzinfo=BEIJING)
        self.book = load_book(self.history)

    def append(self, text, reply="收到", **kwargs):
        self.assertTrue(append_turn(self.history, self.book, text, reply, self.book["next_pos"],
                                    sent_at=self.now, replied_at=self.now, **kwargs))

    def test_opt_in_no_retroactive_inference_and_no_private_copy(self):
        self.append("我喜欢小说")
        awareness.observe(self.root, "游戏", "娱乐", self.now)
        self.assertFalse(self.path.exists())
        awareness.configure(self.root, True)
        self.append("我喜欢音乐，今天遇到了甲乙丙丁", "我喜欢钢琴")
        self.append("别记我喜欢足球")
        self.append("我喜欢电影，这只是一个测试")
        self.append("我喜欢游泳", topic={"root": 8, "state": "暂停", "kind": "闲聊"})
        self.assertEqual(awareness.preferences(self.root, self.now), {"音乐": "喜欢"})
        self.assertEqual(json.loads(self.path.read_text("utf8"))["observations"], {})
        self.assertNotIn("甲乙丙丁", self.path.read_text("utf8"))
        self.assertFalse((self.root / storage.GROWTH).exists())
        self.assertFalse((self.root / storage.MEMORIES).exists())

    def test_deleting_a_turn_switching_and_forgetting_remove_chat_evidence(self):
        from copy import deepcopy
        awareness.configure(self.root, True)
        self.append("我喜欢画画")
        self.append("我喜欢听歌")
        updated = deepcopy(self.book)
        current(updated)["turns"].pop()
        self.assertTrue(commit(self.history, self.book, updated))
        self.assertEqual(awareness.preferences(self.root, self.now), {"绘画": "喜欢"})
        storage.save_json(self.root / storage.MEMORIES, {"mode": "自动", "start": self.book["next_pos"],
                                                        "items": [], "next_id": 1})
        self.assertEqual(awareness.preferences(self.root, self.now), {})
        self.append("我不喜欢音乐")
        self.assertEqual(awareness.preference(self.root, "音乐", self.now), "不感兴趣")
        updated = deepcopy(self.book)
        new_session(updated)
        self.assertTrue(commit(self.history, self.book, updated))
        self.assertEqual(awareness.preferences(self.root, self.now), {})

    def test_only_stable_aggregates_survive_restart_and_correction_wins(self):
        awareness.configure(self.root, True)
        for days in range(3, -1, -1):
            now = self.now - timedelta(days=days)
            awareness.observe(self.root, "游戏", "娱乐", now)
            awareness.observe(self.root, "编程", "工作", now)
        self.assertEqual(awareness.preferences(self.root, self.now),
                         {"游戏": "可能感兴趣", "编程": "暂时需要"})
        with patch.object(storage, "save_json") as save:
            awareness.observe(self.root, "游戏", "娱乐", self.now)
            awareness.observe(self.root, "私有程序.exe", "学习", self.now)
            save.assert_not_called()
        self.append("我在看游戏攻略")
        self.append("只是帮朋友查一下")
        self.assertEqual(awareness.preference(self.root, "游戏", self.now), "暂时需要")
        self.append("我其实很喜欢编程")
        self.assertEqual(awareness.preference(self.root, "编程", self.now), "喜欢")
        self.assertTrue(awareness.reset(self.root))
        self.assertEqual(awareness.report(self.root, self.now), {})
        self.assertTrue(awareness.available(self.root))
        awareness.configure(self.root, False)
        self.assertFalse(self.path.exists())
        self.assertFalse(config.load_config(self.root)["awareness"]["enabled"])
        self.assertTrue(self.history.exists())

    def test_missing_or_corrupt_consent_and_settings_fail_closed(self):
        config.update_option(self.root, "awareness", "enabled", True)
        self.assertFalse(awareness.available(self.root))
        self.path.write_text("{broken", encoding="utf8")
        self.assertFalse(awareness.available(self.root))
        awareness.observe(self.root, "音乐", "娱乐", self.now)
        self.assertEqual(self.path.read_text("utf8"), "{broken")
        self.assertFalse(config.validate_config({"awareness": {"enabled": 1}})["awareness"]["enabled"])

    def test_failed_config_write_cannot_grant_or_keep_permission(self):
        with patch.object(config, "update_option", side_effect=OSError):
            with self.assertRaises(OSError):
                awareness.configure(self.root, True)
        self.assertFalse(awareness.available(self.root))
        self.assertFalse(self.path.exists())
        awareness.configure(self.root, True)
        with patch.object(config, "update_option", side_effect=OSError):
            with self.assertRaises(OSError):
                awareness.configure(self.root, False)
        self.assertFalse(awareness.available(self.root))
        self.assertFalse(self.path.exists())

    def test_blocked_topics_and_paused_memory_do_not_accumulate(self):
        awareness.configure(self.root, True)
        awareness.observe(self.root, "音乐", "娱乐", self.now)
        profile = growth.load(self.root)
        growth.learn(self.root, profile, [{"role": "user", "content": "别再聊音乐了"}], self.now, None)
        growth.learn(self.root, profile, [{"role": "user", "content": "别再聊游戏了"}], self.now, None)
        awareness.observe(self.root, "游戏", "娱乐", self.now)
        self.assertEqual(awareness.report(self.root, self.now), {})
        for mode in ("暂停", "手动"):
            storage.save_json(self.root / storage.MEMORIES, {"mode": mode, "start": 0, "items": [], "next_id": 1})
            self.assertFalse(awareness.available(self.root))
            awareness.observe(self.root, "编程", "工作", self.now)
        self.assertEqual(set(json.loads(self.path.read_text("utf8"))["observations"]), {"音乐"})


class DesktopTest(unittest.TestCase):
    setUpClass = classmethod(desktop.TestPet.setUpClass.__func__)
    dispose = desktop.TestPet.dispose
    wait = desktop.TestPet.wait
    start = desktop.TestPet.start
    send = desktop.TestPet.send

    def setUp(self):
        self.sample = self.enterContext(patch.object(foreground, "sample", return_value=WORK))
        desktop.TestPet.setUp(self)
        self.enterContext(patch("ui.desktop.quiet", return_value=False))
        self.start()
        self.control = self.pet.awareness

    def settings(self):
        dialog = SettingsDialog(self.pet)
        self.addCleanup(dialog.deleteLater)
        title, _, _, factory = MODULES[-1]
        dialog.open_page(title, factory)
        dialog.show()
        self.app.processEvents()
        return dialog

    def test_permission_cancel_save_hide_and_revoke(self):
        self.control.poll()
        self.assertFalse(self.control.timer.isActive())
        self.panel.entry.setText("保留草稿")
        dialog = self.settings()
        dialog.page.switch.click()
        dialog.reject()
        self.control.poll()
        self.sample.assert_not_called()
        dialog = self.settings()
        dialog.page.switch.click()
        dialog.save()
        self.assertTrue(self.control.timer.isActive())
        self.assertFalse(self.pet.proactive)
        self.pet.hide()
        self.control.poll()
        self.sample.assert_not_called()
        self.pet.show()
        self.control.poll()
        self.sample.assert_called_once()
        self.assertEqual(awareness.report(self.root, beijing_now()), {})
        dialog = self.settings()
        dialog.page.switch.click()
        with patch.object(self.panel, "confirm_delete", side_effect=[False, True]):
            dialog.save()
            self.assertTrue(self.control.enabled)
            dialog.save()
            self.assertFalse(self.control.timer.isActive())
        self.control.poll()
        self.sample.assert_called_once()
        self.assertEqual(self.panel.entry.text(), "保留草稿")
        self.model.assert_not_called()

    def test_greeting_checks_again_after_request_even_with_manual_rest(self):
        self.control.configure(True)
        self.pet.proactive = True
        with patch.object(self.worker, "request_greeting") as send:
            self.pet.check_greeting()
            send.assert_not_called()
            self.control.tell("我在休息")
            self.pet.check_greeting()
            send.assert_called_once()
        self.worker.check_job = Event()
        self.sample.return_value = Sample(fullscreen=True)
        with patch("ui.desktop.acknowledge") as ack:
            self.pet.receive_greeting(("模拟草稿",))
            ack.assert_not_called()
        self.sample.return_value = None
        self.assertFalse(self.pet.can_greet())
        self.model.assert_not_called()

    def test_work_never_prevents_user_chat_or_enters_model_context(self):
        self.control.configure(True)
        self.pet.proactive = True
        original = "本机独有的测试标题 - Python 教程"
        self.sample.return_value = classify("chrome.exe", original)
        self.assertFalse(self.pet.can_greet())
        self.send("你好呀")
        self.model.assert_called_once()
        self.assertNotIn(original, str(self.model.call_args))
        self.assertNotIn("编程", str(self.model.call_args.kwargs.get("focus")))
        self.send("暂停记忆")
        self.sample.reset_mock()
        self.control.poll()
        self.assertFalse(self.pet.can_greet())
        self.sample.assert_not_called()

    def test_manual_mode_does_not_learn_retroactively_or_poll(self):
        self.control.configure(True)
        self.send("关闭自动记忆")
        self.send("我喜欢编程")
        self.control.poll()
        self.sample.assert_not_called()
        self.send("开启自动记忆")
        self.assertEqual(awareness.report(self.root, beijing_now()), {})
        self.send("我喜欢音乐")
        self.assertEqual(awareness.preference(self.root, "音乐", beijing_now()), "喜欢")

    def test_delayed_samples_form_one_observation_without_uploading_titles(self):
        self.control.configure(True)
        title = "演示甲乙丙 - Python 教程"
        self.sample.return_value = classify("chrome.exe", title)
        with patch("ui.settings.awareness.time.monotonic", side_effect=range(0, 120, 15)):
            for _ in range(8):
                self.control.poll()
        statistics = (self.root / storage.AWARENESS).read_text(encoding="utf8")
        self.assertNotIn("演示甲乙丙", statistics)
        self.assertNotIn("chrome", statistics)
        self.assertEqual(awareness.preference(self.root, "编程", beijing_now()), "暂时需要")
        self.model.assert_not_called()

    def test_corrupt_desktop_statistics_do_not_block_automatic_memory(self):
        from memory.long_term import load_memory
        self.control.configure(True)
        self.send("关闭自动记忆")
        self.send("我喜欢吉他")
        (self.root / storage.AWARENESS).write_text("{bad", encoding="utf8")
        self.send("开启自动记忆")
        memory = load_memory(self.root / storage.MEMORIES)
        self.assertEqual(memory["mode"], "自动")
        self.assertEqual(memory["start"], 2)
        self.control.poll()
        self.sample.assert_not_called()


if __name__ == "__main__":
    unittest.main()
