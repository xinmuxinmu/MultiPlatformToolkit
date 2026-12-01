"""Exercise native Xingchi login with queued responses and no browser or network."""
from copy import deepcopy
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QCheckBox, QLineEdit, QPushButton

from app.desktop.task_page import TaskPage


PREFIX = "/ai-checkin"
LOGIN = PREFIX + "/api/xingchi-login"
STATUS = LOGIN + "/status"
CANCEL = LOGIN + "/cancel"
IMPORT = PREFIX + "/api/xingchi-import"
ACCESS, REFRESH = "private-xingchi-access", "private-xingchi-refresh"


class FakeApi:
    def __init__(self):
        self.calls, self.plans, self.pending = [], [], []
        self.login = {"stage": "idle", "msg": ""}
        self.state = {
            "config": {"platforms": {"xingchi": True, "qoder": False},
                       "schedule": {"enabled": True, "time": "10:20"},
                       "keepalive": True, "qoder_token": "", "xingchi_token": "", "xingchi_refresh_token": ""},
            "platforms": [{"id": "xingchi", "name": "星驰API公益站", "desc": "每日签到"}],
            "state": {"results": {}}, "running": False,
            "xingchi_accounts": [],
        }

    def plan(self, path, data=None, *, defer=False, error=False):
        self.plans.append((path, deepcopy(data), defer, error))

    def get(self, path, callback=None, **kwargs):
        self._call("GET", path, callback, **kwargs)

    def post(self, path, callback=None, **kwargs):
        self._call("POST", path, callback, **kwargs)

    def call(self, method, path, callback=None, **kwargs):
        self._call(method, path, callback, **kwargs)

    def _call(self, method, path, callback, *, body=None, done=None, **kwargs):
        self.calls.append((method, path, deepcopy(body)))
        if self.plans and self.plans[0][0] == path:
            _, data, defer, error = self.plans.pop(0)
        elif path == PREFIX + "/api/state":
            data, defer, error = {**deepcopy(self.state), "xingchi_login": deepcopy(self.login)}, False, False
        elif path == PREFIX + "/api/logs":
            data, defer, error = {"logs": [], "seq": 0, "running": False, "done": True, "summary": {}}, False, False
        elif path == STATUS:
            data, defer, error = deepcopy(self.login), False, False
        else:
            raise AssertionError("Unexpected request: " + path)
        request = (callback, data, done, error)
        if defer:
            self.pending.append(request)
        else:
            self.complete(request)

    def complete(self, request=None):
        callback, data, done, error = request or self.pending.pop(0)
        if not error and callback:
            callback(deepcopy(data))
        if done:
            done()


class XingchiDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = FakeApi()
        self.page = TaskPage(self.api, PREFIX, "AI 自动签到")
        self.page.refresh()

    def tearDown(self):
        self.page.close()
        self.page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.application.processEvents()

    def begin(self):
        self.api.login = {"stage": "waiting", "msg": "请在星驰官方页面完成登录和验证。"}
        self.api.plan(LOGIN, {"ok": True, **self.api.login})
        self.page.xingchi_login_button.click()

    def test_login_starts_without_saving_drafts_and_blocks_run_while_waiting(self):
        self.assertTrue(self.page.xingchi_login_button.isEnabled())
        self.assertFalse(self.page.xingchi_cancel_button.isEnabled())
        self.begin()
        self.assertIn(("POST", LOGIN, {}), self.api.calls)
        self.assertFalse(any(call[1].endswith("/api/save") for call in self.api.calls))
        self.assertTrue(self.page._login_pending)
        self.assertFalse(self.page.run_button.isEnabled())
        self.assertFalse(self.page.xingchi_login_button.isEnabled())
        self.assertTrue(self.page.xingchi_cancel_button.isEnabled())
        self.assertFalse(self.page.xingchi_browser_button.isEnabled())
        self.assertFalse(self.page.xingchi_import_button.isEnabled())
        calls = len(self.api.calls)
        self.page.run()
        self.page.xingchi_login()
        self.assertEqual(len(self.api.calls), calls)

    def test_normal_browser_login_uses_only_the_official_url(self):
        calls = len(self.api.calls)
        self.assertEqual(self.page.xingchi_login_button.text(), "独立窗口登录")
        with patch("app.desktop.task_page.QDesktopServices.openUrl", return_value=True) as opened:
            self.page.xingchi_browser_button.click()
        opened.assert_called_once()
        self.assertEqual(opened.call_args.args[0].toString(),
                         "https://api.xingchiapi.com/login?redirect=/dashboard")
        self.assertEqual(len(self.api.calls), calls)
        self.assertFalse(self.page._login_pending)
        self.assertIn("导入登录账号", self.page.status.text())

    def test_import_form_masks_clears_and_imports_account_without_saving_drafts(self):
        time = self.page.settings.findChild(QLineEdit, "config_schedule_time")
        manual = self.page.settings.findChild(QLineEdit, "config_xingchi_token")
        time.setText("08:45")
        manual.setText("manual-token-draft")
        self.page.xingchi_import_button.click()
        dialog = self.page._xingchi_import_dialog
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.auth_token.echoMode(), QLineEdit.EchoMode.Password)
        self.assertEqual(dialog.refresh_token.echoMode(), QLineEdit.EchoMode.Password)
        for instruction in ("F12", "应用/Application", "本地存储/Local Storage",
                            "https://api.xingchiapi.com", "只在本机输入"):
            self.assertIn(instruction, dialog.instructions.text())
        calls = len(self.api.calls)
        dialog.submit_button.click()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(len(self.api.calls), calls)
        self.assertIn("请填写 auth_token", dialog.message.text())

        dialog.auth_token.setText("  " + ACCESS + "  ")
        dialog.refresh_token.setText("  " + REFRESH + "  ")
        self.api.login = {"stage": "verifying", "msg": "正在验证登录态…"}
        self.api.plan(IMPORT, {"ok": True, **self.api.login}, defer=True)
        dialog.submit_button.click()
        self.assertFalse(dialog.isVisible())
        self.assertEqual(dialog.auth_token.text(), "")
        self.assertEqual(dialog.refresh_token.text(), "")
        self.assertEqual(self.api.calls[-1], ("POST", IMPORT, {"auth_token": ACCESS, "refresh_token": REFRESH}))
        self.assertTrue(self.page._xingchi_login_request)
        self.assertFalse(self.page.xingchi_browser_button.isEnabled())
        self.assertFalse(self.page.xingchi_import_button.isEnabled())
        with patch("app.desktop.task_page.QDesktopServices.openUrl") as opened:
            self.page.xingchi_open_browser()
            self.page.xingchi_import()
        opened.assert_not_called()
        self.api.complete()
        self.assertTrue(self.page._login_pending)
        self.api.state["xingchi_accounts"] = [{"id": "imported", "name": "导入账号", "enabled": True}]
        self.api.login = {"stage": "success", "msg": "星驰账号已添加。"}
        self.page.poll()
        self.assertFalse(self.page._login_pending)
        self.assertEqual(self.page._xingchi_accounts, self.api.state["xingchi_accounts"])
        self.assertEqual(self.page.current_config()["schedule"]["time"], "08:45")
        self.assertEqual(self.page.current_config()["xingchi_token"], "manual-token-draft")
        self.assertTrue(self.page._dirty)
        self.assertFalse(any(call[1].endswith("/api/save") for call in self.api.calls))
        self.assertTrue(self.page.xingchi_import_button.isEnabled())
        for text in (self.page.status.text(), self.page.account_detail.text(), self.page.log.toPlainText(),
                     repr(self.page.state)):
            self.assertNotIn(ACCESS, text)
            self.assertNotIn(REFRESH, text)

    def test_import_with_optional_refresh_failure_and_cancel_clears_temporary_fields(self):
        self.page.xingchi_import()
        dialog = self.page._xingchi_import_dialog
        dialog.auth_token.setText(ACCESS)
        self.api.plan(IMPORT, error=True)
        dialog.submit_button.click()
        self.assertEqual(self.api.calls[-1], ("POST", IMPORT, {"auth_token": ACCESS, "refresh_token": ""}))
        self.assertEqual(dialog.auth_token.text(), "")
        self.assertFalse(dialog.isVisible())
        self.assertFalse(self.page._login_pending)
        self.assertTrue(self.page.xingchi_import_button.isEnabled())
        self.assertIn("导入未启动", self.page.status.text())
        self.assertNotIn(ACCESS, self.page.status.text())
        self.page.xingchi_import()
        dialog = self.page._xingchi_import_dialog
        dialog.auth_token.setText(ACCESS)
        dialog.refresh_token.setText(REFRESH)
        calls = len(self.api.calls)
        dialog.reject()
        self.assertEqual(dialog.auth_token.text(), "")
        self.assertEqual(dialog.refresh_token.text(), "")
        self.assertEqual(len(self.api.calls), calls)

    def test_success_refreshes_account_list_while_preserving_unsaved_settings_and_manual_tokens(self):
        time = self.page.settings.findChild(QLineEdit, "config_schedule_time")
        qoder = self.page.settings.findChild(QCheckBox, "config_platforms_qoder")
        qoder_token = self.page.settings.findChild(QLineEdit, "config_qoder_token")
        access = self.page.settings.findChild(QLineEdit, "config_xingchi_token")
        refresh = self.page.settings.findChild(QLineEdit, "config_xingchi_refresh_token")
        time.setText("07:35")
        qoder.setChecked(True)
        qoder_token.setText("unrelated-qoder-draft")
        access.setText(ACCESS)
        refresh.setText(REFRESH)
        self.assertTrue(self.page._dirty)
        self.begin()
        self.api.state["xingchi_accounts"] = [{"id": "new-account", "name": "星驰账号一", "enabled": True}]
        self.api.login = {"stage": "success", "msg": "星驰登录成功，登录态已保存。"}
        self.page.poll()
        config = self.page.current_config()
        self.assertEqual(config["schedule"]["time"], "07:35")
        self.assertTrue(config["platforms"]["qoder"])
        self.assertEqual(config["qoder_token"], "unrelated-qoder-draft")
        self.assertEqual(config["xingchi_token"], ACCESS)
        self.assertEqual(config["xingchi_refresh_token"], REFRESH)
        self.assertEqual(self.page._xingchi_accounts, self.api.state["xingchi_accounts"])
        self.assertIn("1/1 启用", self.page.metrics.text())
        self.assertTrue(self.page._dirty)
        self.assertFalse(self.page._login_pending)
        self.assertTrue(self.page.run_button.isEnabled())
        self.assertFalse(self.page.xingchi_cancel_button.isEnabled())
        for key in ("xingchi_token", "xingchi_refresh_token"):
            field = self.page.settings.findChild(QLineEdit, "config_" + key)
            self.assertEqual(field.echoMode(), QLineEdit.EchoMode.Password)
        for text in (self.page.status.text(), self.page.account_detail.text(), self.page.log.toPlainText()):
            self.assertNotIn(ACCESS, text)
            self.assertNotIn(REFRESH, text)

    def test_stale_completed_task_does_not_replace_active_login_message(self):
        self.begin()
        message = self.page.status.text()
        self.page.logs_loaded({"seq": 0, "logs": [], "running": False, "done": True, "summary": {"ok": 1}})
        self.assertEqual(self.page.status.text(), message)
        self.assertFalse(self.page.run_button.isEnabled())
        self.page.poll()
        self.assertIn(("GET", STATUS, None), self.api.calls)
        self.assertEqual(self.page.status.text(), message)

    def test_state_snapshot_resumes_login_polling_after_reactivation(self):
        self.api.login = {"stage": "verifying", "msg": "正在验证星驰登录态…"}
        self.page.on_activate()
        self.assertTrue(self.page._login_pending)
        self.assertFalse(self.page.run_button.isEnabled())
        self.assertTrue(self.page.xingchi_cancel_button.isEnabled())
        self.page.poll()
        self.assertIn(("GET", STATUS, None), self.api.calls)

    def test_cancel_ignores_a_late_success_from_previous_status_poll(self):
        self.begin()
        self.api.plan(STATUS, {"stage": "success", "msg": "old success"}, defer=True)
        self.page.poll()
        self.api.login = {"stage": "cancelled", "msg": "已取消星驰登录。"}
        self.api.plan(CANCEL, self.api.login)
        self.page.xingchi_cancel_button.click()
        self.assertIn(("POST", CANCEL, {}), self.api.calls)
        self.api.complete()
        self.assertEqual(self.page.status.text(), "已取消星驰登录。")
        self.assertFalse(self.page._login_pending)
        self.assertTrue(self.page.run_button.isEnabled())

    def test_error_and_expired_end_polling_and_allow_retry(self):
        for stage in ("error", "expired"):
            with self.subTest(stage=stage):
                self.begin()
                self.api.login = {"stage": stage, "msg": "请重新打开星驰登录。"}
                self.page.poll()
                self.assertFalse(self.page._login_pending)
                self.assertTrue(self.page.xingchi_login_button.isEnabled())
                self.assertTrue(self.page.run_button.isEnabled())

    def test_cancel_waits_until_the_browser_worker_finishes_cleanup(self):
        self.begin()
        self.api.login = {"stage": "verifying", "msg": "正在关闭登录窗口，请稍候…"}
        self.api.plan(CANCEL, self.api.login)
        self.page.xingchi_cancel_button.click()
        self.assertTrue(self.page._login_pending)
        self.assertFalse(self.page.xingchi_login_button.isEnabled())
        self.assertFalse(self.page.run_button.isEnabled())
        self.api.login = {"stage": "cancelled", "msg": "已取消星驰登录。"}
        self.page.poll()
        self.assertEqual(self.api.calls[-1][1], STATUS)
        self.assertFalse(self.page._login_pending)
        self.assertTrue(self.page.xingchi_login_button.isEnabled())

    def test_save_omits_unchanged_fallback_tokens_after_background_rotation(self):
        self.api.state["config"].update(xingchi_token=ACCESS, xingchi_refresh_token=REFRESH)
        self.page.refresh()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        time = self.page.settings.findChild(QLineEdit, "config_schedule_time")
        time.setText("08:35")
        self.api.state["config"].update(xingchi_token="rotated-access", xingchi_refresh_token="rotated-refresh")
        self.page.refresh()
        self.api.plan(PREFIX + "/api/save", {"ok": True})
        saved = []
        self.page.save(after=saved.append)
        body = self.api.calls[-1][2]
        self.assertEqual(body["schedule"]["time"], "08:35")
        self.assertNotIn("xingchi_token", body)
        self.assertNotIn("xingchi_refresh_token", body)
        self.assertEqual(saved[0]["xingchi_token"], ACCESS)
        self.assertEqual(self.page.current_config()["xingchi_refresh_token"], REFRESH)

        access = self.page.settings.findChild(QLineEdit, "config_xingchi_token")
        access.setText("edited-access")
        self.api.plan(PREFIX + "/api/save", {"ok": True})
        self.page.save()
        self.assertEqual(self.api.calls[-1][2]["xingchi_token"], "edited-access")
        self.assertNotIn("xingchi_refresh_token", self.api.calls[-1][2])
        self.api.plan(PREFIX + "/api/save", {"ok": True})
        self.page.save()
        self.assertNotIn("xingchi_token", self.api.calls[-1][2])

    def test_start_failure_restores_controls_and_never_sends_signup_credentials(self):
        self.api.plan(LOGIN, error=True)
        self.page.xingchi_login_button.click()
        self.assertFalse(self.page._login_pending)
        self.assertTrue(self.page.xingchi_login_button.isEnabled())
        self.assertTrue(self.page.run_button.isEnabled())
        self.assertIn("未启动", self.page.status.text())
        self.assertEqual(self.api.calls[-1], ("POST", LOGIN, {}))

    def test_existing_task_running_prevents_login(self):
        self.api.state["running"] = True
        self.page.refresh()
        self.assertFalse(self.page.xingchi_login_button.isEnabled())
        self.assertFalse(self.page.xingchi_browser_button.isEnabled())
        self.assertFalse(self.page.xingchi_import_button.isEnabled())
        count = len(self.api.calls)
        self.page.xingchi_login()
        self.page.xingchi_import()
        self.page.xingchi_import_credentials(ACCESS, REFRESH)
        with patch("app.desktop.task_page.QDesktopServices.openUrl") as opened:
            self.page.xingchi_open_browser()
        opened.assert_not_called()
        self.assertEqual(len(self.api.calls), count)

    def test_multiple_accounts_can_be_disabled_and_deleted_without_saving_config_drafts(self):
        accounts = [{"id": "first", "name": "账号一", "enabled": True},
                    {"id": "second", "name": "账号二", "enabled": True}]
        self.api.state["xingchi_accounts"] = accounts
        self.page.refresh()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        time = self.page.settings.findChild(QLineEdit, "config_schedule_time")
        time.setText("08:45")
        disabled = [{**account, "enabled": False} if account["id"] == "first" else account for account in accounts]
        self.api.plan(PREFIX + "/api/xingchi-accounts/first", {"ok": True, "xingchi_accounts": disabled})
        enabled = self.page.findChild(QCheckBox, "xingchi_account_enabled_first")
        enabled.click()
        self.assertIn(("POST", PREFIX + "/api/xingchi-accounts/first", {"enabled": False}), self.api.calls)
        self.assertEqual(self.page._xingchi_accounts, disabled)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.api.plan(PREFIX + "/api/xingchi-accounts/second", {"ok": True, "xingchi_accounts": disabled[:1]})
        delete = self.page.findChild(QPushButton, "xingchi_account_delete_second")
        delete.click()
        self.assertIn(("DELETE", PREFIX + "/api/xingchi-accounts/second", None), self.api.calls)
        self.assertEqual(self.page._xingchi_accounts, disabled[:1])
        self.assertEqual(self.page.current_config()["schedule"]["time"], "08:45")
        self.assertTrue(self.page._dirty)
        self.assertFalse(any(call[1].endswith("/api/save") for call in self.api.calls))

    def test_account_rows_strip_extra_fields_and_failed_toggle_restores_saved_state(self):
        self.api.state["xingchi_accounts"] = [{"id": "first", "name": "账号一", "enabled": True,
                                              "token": ACCESS, "refresh_token": REFRESH}]
        self.page.refresh()
        self.assertEqual(set(self.page._xingchi_accounts[0]), {"id", "name", "enabled"})
        self.api.plan(PREFIX + "/api/xingchi-accounts/first", error=True)
        self.page.findChild(QCheckBox, "xingchi_account_enabled_first").click()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        enabled = self.page.findChild(QCheckBox, "xingchi_account_enabled_first")
        self.assertTrue(enabled.isChecked())
        self.assertTrue(enabled.isEnabled())
        self.assertIn("更新失败", self.page.status.text())
        self.assertNotIn(ACCESS, repr(self.page._xingchi_accounts))

    def test_login_waiting_disables_account_mutations(self):
        self.api.state["xingchi_accounts"] = [{"id": "first", "name": "账号一", "enabled": True}]
        self.page.refresh()
        self.begin()
        for _, control in self.page._xingchi_account_controls:
            self.assertFalse(control.isEnabled())
        count = len(self.api.calls)
        self.page.xingchi_account_delete("first")
        self.page.xingchi_account_enabled("first", False)
        self.assertEqual(len(self.api.calls), count)


if __name__ == "__main__":
    unittest.main()
