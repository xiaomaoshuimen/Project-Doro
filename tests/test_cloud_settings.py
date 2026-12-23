"""离屏验证云端显卡设置，不接触真实凭据、网络或云端任务。"""
from threading import Event
import unittest
from unittest.mock import patch

from tests import test_pet as desktop
from PySide6.QtWidgets import QLineEdit, QPushButton
from services import cloud_cover, compshare
from ui.settings.window import SettingsDialog


class CloudPageTests(unittest.TestCase):
    setUpClass = classmethod(desktop.TestPet.setUpClass.__func__)
    dispose = desktop.TestPet.dispose
    wait = desktop.TestPet.wait

    def setUp(self):
        self.enterContext(patch.object(compshare, "_vault", side_effect=AssertionError("不得读取凭据")))
        self.enterContext(patch.object(compshare, "HTTPSConnection", side_effect=AssertionError("不得联网")))
        self.stored = self.enterContext(patch.object(compshare, "configured", return_value=True))
        self.cards = {"3090": {}, "4090": {}}
        self.enterContext(patch.object(cloud_cover, "bindings", return_value=self.cards))
        self.check = self.enterContext(patch.object(cloud_cover, "check_api", return_value=self.cards))
        self.save = self.enterContext(patch.object(cloud_cover, "save_api"))
        desktop.TestPet.setUp(self)
        self.dialog = SettingsDialog(self.pet)
        self.addCleanup(self.dialog.deleteLater)
        self.addCleanup(self.dialog.reject)
        self.dialog.show()
        self.buttons = {b.accessibleName(): b for b in self.dialog.findChildren(QPushButton, "row")}

    def page(self):
        self.buttons["云端显卡"].click()
        self.app.processEvents()
        return self.dialog.page

    def fill(self, page):
        page.identity.setText(" trial-id ")
        page.secret.setText("trial-secret")

    def test_saved_keys_never_prefilled_and_connection_test_is_read_only(self):
        self.panel.entry.setText("没发的草稿")
        page = self.page()
        self.check.assert_not_called()
        self.assertFalse(self.dialog.apply.isEnabled())
        for field in (page.identity, page.secret):
            self.assertEqual(field.echoMode(), QLineEdit.Password)
            self.assertEqual(field.text(), "")
        page.test.click()
        self.wait(lambda: page.ticket is None)
        self.assertIsNone(self.check.call_args.args[0])
        self.assertIn("连接成功", page.result.text())
        self.assertIn("RTX 4090", page.result.text())
        self.save.assert_not_called()
        self.dialog.back.click()
        self.buttons["聊天背景"].click()
        self.assertTrue(self.dialog.apply.isEnabled())
        self.assertEqual(self.dialog.apply.text(), "保存")
        self.assertEqual(self.panel.entry.text(), "没发的草稿")
        self.model.assert_not_called()

    def test_first_setup_without_instance_validates_and_saves_once(self):
        self.stored.return_value = False
        self.cards.clear()
        page = self.page()
        self.assertIn("尚未绑定", page.bound.text())
        self.assertFalse(page.test.isEnabled())
        page.identity.setText("trial-id")
        self.assertFalse(self.dialog.apply.isEnabled())
        page.secret.setText("trial-secret")
        self.dialog.apply.click()
        self.wait(lambda: not self.dialog.isVisible())
        self.check.assert_called_once()
        self.save.assert_called_once_with(("trial-id", "trial-secret"), {})
        self.assertFalse(page.identity.text() or page.secret.text())

    def test_successful_test_retained_until_credentials_change(self):
        page = self.page()
        self.fill(page)
        page.test.click()
        self.wait(lambda: page.ticket is None)
        self.save.assert_not_called()
        self.assertEqual(self.dialog.apply.text(), "保存密钥")
        page.secret.setText("new-secret")
        self.assertEqual(self.dialog.apply.text(), "验证并保存")
        page.test.click()
        self.wait(lambda: page.ticket is None)
        self.dialog.apply.click()
        self.assertEqual(self.check.call_count, 2)
        self.save.assert_called_once_with(("trial-id", "new-secret"), self.cards)

    def test_failed_or_malformed_credentials_cannot_overwrite(self):
        page = self.page()
        self.fill(page)
        page.secret.setText("bad input")
        self.dialog.apply.click()
        self.check.assert_not_called()
        self.fill(page)
        self.check.side_effect = RuntimeError("trial-secret")
        self.dialog.apply.click()
        self.wait(lambda: page.ticket is None)
        self.assertNotIn("trial-secret", page.result.text())
        self.assertTrue(self.dialog.apply.isEnabled())
        self.assertTrue(self.dialog.isVisible())
        self.save.assert_not_called()

    def test_cancel_during_network_request_drops_late_success(self):
        started, release, done = Event(), Event(), Event()

        def delayed(keys, ticket):
            started.set()
            release.wait(4)
            return self.cards

        self.check.side_effect = delayed
        page = self.page()
        page.checker.finished.connect(lambda *args: done.set())
        self.fill(page)
        self.dialog.apply.click()
        self.wait(started.is_set)
        self.assertFalse(self.dialog.apply.isEnabled())
        self.assertFalse(page.test.isEnabled())
        ticket = page.ticket
        self.dialog.back.click()
        self.assertTrue(ticket.is_set())
        self.assertEqual(page.secret.text(), "")
        release.set()
        self.wait(done.is_set)
        self.assertTrue(self.dialog.home.isVisible())
        self.save.assert_not_called()

    def test_cloud_job_or_pending_shutdown_preserves_previous_keys(self):
        page = self.page()
        self.fill(page)
        with patch.object(self.pet, "cover_dialog") as dialog:
            dialog.cloud_job = Event()
            self.dialog.apply.click()
            self.assertIn("关机", page.result.text())
            self.check.assert_not_called()
        self.save.side_effect = cloud_cover.Problem("未确认关机")
        self.dialog.apply.click()
        self.wait(lambda: page.ticket is None)
        self.assertTrue(self.dialog.isVisible())
        self.assertIn("未确认关机", page.result.text())
        self.assertIsNone(page.verified)
