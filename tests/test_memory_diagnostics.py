"""自动记忆诊断只保留本次运行的上一轮数字与固定原因。"""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from services import config, diagnostics


class MemoryDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def test_last_round_across_threads_and_sessions(self):
        with diagnostics.session(self.root):
            worker = Thread(target=diagnostics.memory_result,
                            kwargs=dict(local=1, model=2, duplicates=1, candidates=1, saved=1))
            worker.start()
            worker.join()
            text = diagnostics.summary(self.root)
            for phrase in ("本地识别 1 条", "模型建议 2 条", "合并重复 1 条", "待确认 1 条", "新增或更新 1 条"):
                self.assertIn(phrase, text)
            self.assertNotIn("上一轮自动记忆", diagnostics.summary(self.root / "other"))
            diagnostics.memory_result(reason="filtered")
            text = diagnostics.summary(self.root)
            self.assertIn("未通过记忆筛选", text)
            self.assertIn("模型建议 0 条", text)
            self.assertNotIn("新增或更新 1 条", text)
        self.assertNotIn("上一轮自动记忆", diagnostics.summary(self.root))
        with diagnostics.session(self.root):
            self.assertNotIn("上一轮自动记忆", diagnostics.summary(self.root))

    def test_no_user_content_and_no_log_write(self):
        secret = "sk-test-private"
        config.update_option(self.root, "diagnostics", "level", "DEBUG")
        with diagnostics.session(self.root):
            log = self.root / "logs" / "doro.log"
            before = log.read_bytes()
            for invalid in (dict(reason=secret), dict(reason=[secret]), dict(local=secret),
                            dict(model=True), dict(candidates=-1), dict(saved=10000000000)):
                diagnostics.memory_result(**invalid)
                text = diagnostics.summary(self.root)
                self.assertNotIn(secret, text)
                self.assertNotIn("上一轮自动记忆", text)
            diagnostics.memory_result(local=1, saved=1)
            self.assertIn("新增或更新 1 条", diagnostics.summary(self.root))
            self.assertEqual(log.read_bytes(), before)

    def test_distinguishes_outcomes_without_enabling_logging(self):
        config.update_option(self.root, "diagnostics", "logging_enabled", False)
        with diagnostics.session(self.root):
            for reason, phrase in (
                    ("disabled", "未开启"), ("filtered", "未通过记忆筛选"),
                    ("no_match", "没有找到可确认的内容"), ("incomplete", "未完成"),
                    ("unavailable", "无法读取长期记忆"), ("unchanged", "无需更新"),
                    ("failed", "保存失败"), ("changed", "跳过写入")):
                diagnostics.memory_result(reason=reason)
                self.assertIn(phrase, diagnostics.summary(self.root))
        self.assertFalse((self.root / "logs").exists())
