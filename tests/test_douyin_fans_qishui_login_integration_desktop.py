"""Offscreen dialog integration with synthetic QR/login responses only."""
import base64
from copy import deepcopy
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtCore import QByteArray, QBuffer, QCoreApplication, QEvent, QIODevice
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QDialog
from app.desktop.qishui_login import QishuiLoginDialog
from app.desktop import qishui_qr_login as qr

PREFIX = "/douyin-fans/api/qishui-login"
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc).timestamp()


def qr_state(stage="waiting", **extra):
    image = QImage(220, 220, QImage.Format.Format_RGB32)
    image.fill(0xffffffff)
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, "PNG"):
        raise AssertionError("synthetic PNG creation failed")
    return {"ok": True, "stage": stage, "login_id": "a" * 32,
            "scanner": "qishui", "session_saved": stage == "success",
            "expires_at": datetime.fromtimestamp(NOW + 300, timezone.utc).isoformat(),
            "qr_image": "data:image/png;base64," + base64.b64encode(bytes(data)).decode("ascii"),
            **extra}


def local_state(**extra):
    return {"ok": True, "stage": "disconnected", "connected": False,
            "session_configured": False, "api_available": False,
            "tasks_available": False, "checked_at": None,
            "native_qr_login_supported": True, **extra}


def sms_state(stage="code_sent", **extra):
    return {"ok": True, "stage": stage, "login_id": "c" * 32,
            "session_saved": stage == "success", "retry_after_seconds": 60,
            "expires_at": datetime.fromtimestamp(NOW + 300, timezone.utc).isoformat(), **extra}


class FakeApi:
    def __init__(self):
        self.calls, self.pending = [], []
        self.responses = {}
        self.hold = set()

    def get(self, path, callback=None, **kwargs):
        self._call("GET", path, callback, **kwargs)

    def post(self, path, callback=None, **kwargs):
        self._call("POST", path, callback, **kwargs)

    def _call(self, method, path, callback, *, body=None, quiet=False, done=None, error=None):
        self.calls.append((method, path, deepcopy(body), quiet))
        request = (path, callback, done, error)
        if path in self.hold:
            self.pending.append(request)
            return
        value = self.responses.get(path)
        if value is None:
            value = (local_state() if path.endswith("/status") else
                     qr_state("cancelled", login_id=body["login_id"])
                     if path.endswith("/cancel") else qr_state())
        self.deliver(request, value)

    @staticmethod
    def deliver(request, value, repeat=False, error_text=None):
        _path, callback, done, error = request
        if error_text is not None:
            error(error_text)
        else:
            callback(deepcopy(value))
            if repeat:
                callback(deepcopy(value))
        done()
        if repeat:
            done()
            if error_text is None:
                callback(deepcopy(value))

    def reply(self, value=None, repeat=False, error_text=None):
        self.deliver(self.pending.pop(0), value, repeat, error_text)


class QishuiLoginIntegrationDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.dialogs = []
        self.saved = Mock()
        clock = patch.object(qr.time, "time", return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)

    def tearDown(self):
        for dialog in self.dialogs:
            dialog.reject()
            dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.application.processEvents()

    def make(self, api=None, *, start_qr=True):
        api = api or FakeApi()
        dialog = QishuiLoginDialog(api, on_saved=self.saved)
        self.dialogs.append(dialog)
        if start_qr:
            dialog.tabs.setCurrentWidget(dialog.qr_login_widget)
        return api, dialog

    @staticmethod
    def paths(api):
        return [row[1].removeprefix(PREFIX) for row in api.calls]

    def test_default_phone_tab_never_sends_sms_or_requests_pc_qr(self):
        api, dialog = self.make(start_qr=False)
        self.assertEqual(dialog.windowTitle(), "汽水音乐登录")
        self.assertIs(dialog.tabs.currentWidget(), dialog.sms_login_widget)
        self.assertIs(dialog.tabs.currentWidget(), dialog.sms_login_widget)
        self.assertEqual([dialog.tabs.tabText(i) for i in range(dialog.tabs.count())],
                         ["手机号登录", "电脑扫码", "客户端登录", "导入会话"])
        self.assertTrue(dialog.session_tab.isAncestorOf(dialog.connection_file))
        self.assertEqual(self.paths(api), ["/status"])
        self.assertTrue(dialog.qr_login_widget.picture.pixmap().isNull())
        self.assertEqual(dialog.sms_login_widget.phone.text(), "")
        self.saved.assert_not_called()

    def test_default_qr_page_shares_visible_local_state_and_read_only_controls(self):
        _api, dialog = self.make()
        for widget in (dialog.login_status, dialog.task_status, dialog.message, dialog.close_button):
            self.assertFalse(dialog.session_tab.isAncestorOf(widget))
            self.assertFalse(dialog.qr_login_widget.isAncestorOf(widget))
            self.assertTrue(widget.isVisibleTo(dialog))
        self.assertEqual(dialog.login_status.text(), "未登录")
        self.assertTrue(dialog.close_button.isEnabled())
        self.assertIs(dialog.tabs.currentWidget(), dialog.qr_login_widget)

    def test_pending_initial_status_keeps_qr_page_and_attempt_active(self):
        api = FakeApi()
        api.hold.add(PREFIX + "/status")
        api, dialog = self.make(api)
        self.assertEqual(self.paths(api), ["/status", "/qr/start"])
        self.assertIs(dialog.tabs.currentWidget(), dialog.qr_login_widget)
        self.assertTrue(dialog.tabs.isTabEnabled(0))
        self.assertTrue(dialog.qr_login_widget.timer.isActive())
        self.assertNotIn("/qr/cancel", self.paths(api))
        api.reply(local_state())
        self.assertFalse(dialog._busy)
        self.assertIs(dialog.tabs.currentWidget(), dialog.qr_login_widget)
        self.assertTrue(dialog.qr_login_widget.timer.isActive())
        self.saved.assert_not_called()

    def test_configured_login_auto_verify_keeps_default_scan_active(self):
        api = FakeApi()
        api.responses[PREFIX + "/status"] = local_state(stage="configured", session_configured=True)
        api.hold.add(PREFIX + "/verify")
        api, dialog = self.make(api)
        self.assertEqual(self.paths(api), ["/status", "/verify", "/qr/start"])
        self.assertIs(dialog.tabs.currentWidget(), dialog.qr_login_widget)
        self.assertTrue(dialog.tabs.isTabEnabled(0))
        self.assertTrue(dialog.qr_login_widget.timer.isActive())
        self.assertNotIn("/qr/cancel", self.paths(api))
        api.reply(local_state(stage="pc_connected", connected=True,
            session_configured=True, api_available=True, tasks_available=False))
        self.assertEqual(dialog.login_status.text(), "已登录")
        self.assertEqual(dialog.task_status.text(), "未接通")
        self.assertIn("尚未接通原生任务登录", dialog.message.text())
        self.assertTrue(dialog.qr_login_widget.timer.isActive())
        dialog.refresh_status()
        self.assertEqual(self.paths(api).count("/verify"), 1)
        self.assertFalse(dialog._busy)
        self.saved.assert_not_called()

    def test_old_auto_verify_cannot_override_new_scan_success(self):
        api = FakeApi()
        api.responses[PREFIX + "/status"] = local_state(stage="configured", session_configured=True)
        api.hold.add(PREFIX + "/verify")
        api, dialog = self.make(api)
        api.responses[PREFIX + "/qr/poll"] = qr_state("success")
        api.responses[PREFIX + "/status"] = local_state(stage="pc_connected", connected=True,
            session_configured=True, api_available=True, tasks_available=False)
        dialog.qr_login_widget.poll()
        self.saved.assert_called_once()
        self.assertTrue(dialog._refresh_after_qr)
        api.reply(local_state(ok=False, stage="session_expired", session_configured=True))
        self.assertEqual(self.paths(api).count("/status"), 2)
        self.assertEqual(self.paths(api).count("/verify"), 1)
        self.assertNotIn("/qr/cancel", self.paths(api))
        self.assertEqual(dialog.login_status.text(), "已登录")
        self.assertEqual(dialog.qr_login_widget._stage, "success")
        self.assertTrue(dialog._qr_saved)
        self.assertFalse(dialog._busy)
        self.saved.assert_called_once()

    def test_close_during_auto_verify_ignores_late_status(self):
        api = FakeApi()
        api.responses[PREFIX + "/status"] = local_state(stage="configured", session_configured=True)
        api.hold.add(PREFIX + "/verify")
        api, dialog = self.make(api)
        before = dialog.message.text()
        dialog.reject()
        api.reply(local_state(stage="connected", connected=True, session_configured=True,
                              api_available=True, tasks_available=True), repeat=True)
        self.assertEqual(dialog.message.text(), before)
        self.assertEqual(self.paths(api).count("/qr/cancel"), 1)
        self.saved.assert_not_called()

    def test_connect_file_pauses_scan_before_changing_login(self):
        api, dialog = self.make()
        api.hold.add(PREFIX + "/connect")
        dialog.connection_file.setText("C:/offline/session.json")
        dialog.connect_file()
        self.assertFalse(dialog.qr_login_widget.timer.isActive())
        self.assertEqual(self.paths(api).count("/qr/cancel"), 1)
        self.assertFalse(dialog.tabs.isTabEnabled(0))
        self.assertFalse(dialog.connect_button.isEnabled())
        api.reply(local_state(stage="pc_connected", connected=True, session_configured=True,
                              api_available=True, tasks_available=False))
        self.assertTrue(dialog.tabs.isTabEnabled(0))
        self.saved.assert_called_once()

    def test_switching_tabs_cancels_qr_then_reads_status_and_can_resume(self):
        api, dialog = self.make()
        dialog.tabs.setCurrentWidget(dialog.session_tab)
        self.assertEqual(self.paths(api), ["/status", "/qr/start", "/qr/cancel", "/status"])
        self.assertFalse(dialog.qr_login_widget.timer.isActive())
        self.assertEqual(dialog.login_status.text(), "未登录")
        dialog.tabs.setCurrentWidget(dialog.qr_login_widget)
        self.assertEqual(self.paths(api)[-1], "/qr/start")
        self.assertTrue(dialog.qr_login_widget.timer.isActive())
        self.assertNotIn("/connect", self.paths(api))
        self.saved.assert_not_called()

    def test_hiding_during_start_cancels_late_created_attempt(self):
        api = FakeApi()
        api.hold.add(PREFIX + "/qr/start")
        api, dialog = self.make(api)
        dialog.tabs.setCurrentWidget(dialog.session_tab)
        api.reply(qr_state())
        self.assertEqual(self.paths(api), ["/status", "/qr/start", "/status", "/qr/cancel"])
        self.assertFalse(dialog.qr_login_widget.timer.isActive())
        self.saved.assert_not_called()

    def test_success_notifies_once_refreshes_state_and_stays_open(self):
        api, dialog = self.make()
        accepted, finished = Mock(), Mock()
        dialog.accepted.connect(accepted)
        dialog.finished.connect(finished)
        api.responses[PREFIX + "/status"] = local_state(stage="pc_connected", connected=True,
            session_configured=True, api_available=True, tasks_available=False)
        api.hold.add(PREFIX + "/qr/poll")
        dialog.qr_login_widget.poll()
        api.reply(qr_state("success", token="private-token"), repeat=True)
        dialog._qr_connected({"ok": True, "stage": "success", "session_saved": True})
        self.saved.assert_called_once_with({"ok": True, "stage": "success", "session_saved": True})
        accepted.assert_not_called()
        finished.assert_not_called()
        self.assertFalse(dialog._closed)
        self.assertFalse(dialog.qr_login_widget._closed)
        self.assertFalse(dialog.qr_login_widget.timer.isActive())
        self.assertEqual(dialog.login_status.text(), "已登录")
        self.assertEqual(dialog.task_status.text(), "未接通")
        self.assertIn("尚未接通原生任务登录", dialog.message.text())
        self.assertEqual(dialog.qr_login_widget.message.text(), "电脑账号登录成功，已保存；手机任务会话仍需另行登录。")
        self.assertEqual(self.paths(api), ["/status", "/qr/start", "/qr/poll", "/status"])

    def test_parent_refresh_failure_still_reads_back_and_shows_verified_login(self):
        api, dialog = self.make()
        self.saved.side_effect = RuntimeError("private-error")
        api.responses[PREFIX + "/status"] = local_state(stage="pc_connected", connected=True,
            session_configured=True, api_available=True, tasks_available=False)
        accepted = Mock()
        dialog.accepted.connect(accepted)
        api.responses[PREFIX + "/qr/poll"] = qr_state("success")
        dialog.qr_login_widget.poll()
        self.saved.assert_called_once()
        accepted.assert_not_called()
        self.assertFalse(dialog._closed)
        self.assertEqual(self.paths(api)[-1], "/status")
        self.assertIn("登录成功，已保存", dialog.qr_login_widget.message.text())
        self.assertNotIn("private-", dialog.qr_login_widget.message.text())

    def test_success_then_disconnect_allows_new_scan_and_notifies_once_for_new_handle(self):
        api, dialog = self.make()
        connected = local_state(stage="pc_connected", connected=True,
            session_configured=True, api_available=True, tasks_available=False)
        api.responses[PREFIX + "/status"] = connected
        api.responses[PREFIX + "/qr/poll"] = qr_state("success")
        dialog.qr_login_widget.poll()
        self.saved.assert_called_once()
        self.assertTrue(dialog._qr_saved)
        api.responses[PREFIX + "/disconnect"] = local_state()
        dialog.exit_button.click()
        self.assertFalse(dialog._qr_saved)
        self.assertEqual(dialog.login_status.text(), "未登录")
        self.assertIn("已退出登录", dialog.qr_login_widget.message.text())
        self.assertTrue(dialog.qr_login_widget.refresh_button.isEnabled())
        self.assertFalse(dialog.qr_login_widget._login_id)
        self.assertEqual(self.paths(api).count("/qr/start"), 1)
        self.saved.reset_mock()
        api.responses[PREFIX + "/qr/start"] = qr_state(login_id="b" * 32)
        api.hold.add(PREFIX + "/qr/poll")
        dialog.tabs.setCurrentWidget(dialog.qr_login_widget)
        self.assertEqual(dialog.qr_login_widget._login_id, "b" * 32)
        self.assertEqual(self.paths(api).count("/qr/start"), 2)
        dialog.qr_login_widget.poll()
        api.reply(qr_state("success", login_id="b" * 32), repeat=True)
        self.saved.assert_called_once_with({"ok": True, "stage": "success", "session_saved": True})
        self.assertTrue(dialog._qr_saved)
        self.assertEqual(dialog.qr_login_widget._stage, "success")
        self.assertFalse(dialog._closed)

    def test_current_status_or_verify_failure_invalidates_saved_scan_without_new_qr(self):
        for suffix, result in (("/status", local_state(stage="configured", session_configured=True)),
                               ("/verify", local_state(ok=False, stage="session_invalid",
                                                         session_configured=True))):
            with self.subTest(suffix=suffix):
                api, dialog = self.make()
                api.responses[PREFIX + "/status"] = local_state(stage="pc_connected", connected=True,
                    session_configured=True, api_available=True, tasks_available=False)
                api.responses[PREFIX + "/qr/poll"] = qr_state("success")
                dialog.qr_login_widget.poll()
                api.responses[PREFIX + suffix] = result
                if suffix == "/status":
                    dialog.refresh_status()
                else:
                    dialog.verify()
                self.assertFalse(dialog._qr_saved)
                self.assertIn("此前登录已保存，当前状态未确认", dialog.qr_login_widget.message.text())
                self.assertTrue(dialog.qr_login_widget.refresh_button.isEnabled())
                self.assertEqual(self.paths(api).count("/qr/start"), 1)

    def test_success_during_initial_status_defers_one_fresh_status_read(self):
        api = FakeApi()
        api.hold.add(PREFIX + "/status")
        api, dialog = self.make(api)
        api.responses[PREFIX + "/qr/poll"] = qr_state("success")
        dialog.qr_login_widget.poll()
        self.saved.assert_called_once()
        self.assertEqual(self.paths(api).count("/status"), 1)
        api.reply(local_state())
        self.assertEqual(self.paths(api).count("/status"), 2)
        api.reply(local_state(stage="pc_connected", connected=True,
            session_configured=True, api_available=True, tasks_available=False))
        self.assertFalse(dialog._busy)
        self.assertEqual(dialog.login_status.text(), "已登录")
        self.assertIn("登录成功，已保存", dialog.qr_login_widget.message.text())
        self.assertFalse(dialog._closed)
        self.saved.assert_called_once()

    def test_old_saved_state_and_foreign_handle_never_confirm_current_scan(self):
        api = FakeApi()
        api.responses[PREFIX + "/status"] = local_state(stage="pc_connected", connected=True,
            session_configured=True, api_available=True, tasks_available=False)
        api, dialog = self.make(api)
        self.assertTrue(dialog._state["connected"])
        self.assertEqual(dialog.qr_login_widget._stage, "waiting")
        api.hold.add(PREFIX + "/qr/poll")
        dialog.qr_login_widget.poll()
        api.reply(error_text="private-transport-error")
        dialog.refresh_status()
        self.assertEqual(dialog.qr_login_widget.message.text(), "结果未确认，正在重新核对")
        self.assertFalse(dialog._qr_saved)
        dialog.qr_login_widget.poll()
        api.reply(qr_state("success", login_id="b" * 32))
        self.assertEqual(dialog.qr_login_widget._stage, "error")
        self.assertFalse(dialog._qr_saved)
        self.saved.assert_not_called()

    def test_scanned_or_unsaved_state_cannot_close_dialog(self):
        api, dialog = self.make()
        accepted = Mock()
        dialog.accepted.connect(accepted)
        api.responses[PREFIX + "/qr/poll"] = qr_state("scanned")
        dialog.qr_login_widget.poll()
        for result in ({"ok": True, "stage": "verifying", "session_saved": False},
                       {"ok": True, "stage": "success", "session_saved": False},
                       {"ok": False, "stage": "success", "session_saved": True}):
            dialog._qr_connected(result)
        accepted.assert_not_called()
        self.saved.assert_not_called()
        self.assertFalse(dialog._closed)

    def test_dialog_close_cancels_once_and_late_poll_cannot_notify(self):
        api, dialog = self.make()
        api.hold.add(PREFIX + "/qr/poll")
        dialog.qr_login_widget.poll()
        dialog.reject()
        dialog.close()
        api.reply(qr_state("success"), repeat=True)
        self.assertEqual(self.paths(api).count("/qr/cancel"), 1)
        self.assertTrue(dialog.qr_login_widget._closed)
        self.assertFalse(dialog.qr_login_widget.timer.isActive())
        self.saved.assert_not_called()

    def test_status_read_keeps_qr_tab_enabled_until_request_finishes(self):
        api, dialog = self.make()
        dialog.tabs.setCurrentWidget(dialog.session_tab)
        api.hold.add(PREFIX + "/status")
        dialog.refresh_status()
        self.assertTrue(dialog.tabs.isTabEnabled(0))
        api.reply(local_state())
        self.assertTrue(dialog.tabs.isTabEnabled(0))
        self.assertEqual(self.paths(api).count("/qr/start"), 1)

    def test_qr_failure_keeps_import_available_without_claiming_login(self):
        api = FakeApi()
        api.responses[PREFIX + "/qr/start"] = {"ok": False, "stage": "error",
                                                   "message": "private-cookie"}
        api, dialog = self.make(api)
        self.assertNotIn("private-cookie", dialog.qr_login_widget.message.text())
        dialog.tabs.setCurrentWidget(dialog.session_tab)
        self.assertEqual(dialog.login_status.text(), "未登录")
        self.assertTrue(dialog.connection_file.isEnabled())
        self.saved.assert_not_called()

    def test_phone_login_success_updates_shared_status_without_pc_qr(self):
        api, dialog = self.make(start_qr=False)
        native = local_state(stage="connected", connected=True, session_configured=True,
                             api_available=True, tasks_available=True)
        api.responses[PREFIX + "/sms/send"] = sms_state()
        api.responses[PREFIX + "/sms/confirm"] = sms_state("success", connection=native)
        widget = dialog.sms_login_widget
        widget.phone.setText("13800000000")
        widget.send_button.click()
        self.assertEqual(widget._stage, "code_sent")
        widget.code.setText("123456")
        api.responses[PREFIX + "/status"] = native
        widget.confirm_button.click()
        self.assertTrue(dialog._sms_saved)
        self.assertEqual(dialog.login_status.text(), "已登录")
        self.assertEqual(dialog.task_status.text(), "可用")
        self.assertEqual(widget.code.text(), "")
        self.assertNotIn("/qr/start", self.paths(api))
        self.saved.assert_called_once()

    def test_logout_after_phone_success_allows_another_login(self):
        api, dialog = self.make(start_qr=False)
        native = local_state(stage="connected", connected=True, session_configured=True,
                             api_available=True, tasks_available=True)
        api.responses[PREFIX + "/sms/send"] = sms_state()
        api.responses[PREFIX + "/sms/confirm"] = sms_state("success", connection=native)
        api.responses[PREFIX + "/status"] = native
        widget = dialog.sms_login_widget
        widget.phone.setText("13800000000")
        widget.send()
        widget.code.setText("123456")
        widget.confirm()
        self.assertTrue(dialog._sms_saved)
        api.responses[PREFIX + "/disconnect"] = local_state()
        dialog.disconnect()
        self.assertFalse(dialog._sms_saved)
        self.assertEqual(widget._stage, "idle")
        self.assertEqual(widget._login_id, "")
        widget._retry_at = 0
        widget.send()
        self.assertEqual(self.paths(api).count("/sms/send"), 2)
        self.assertEqual(widget._stage, "code_sent")

    def test_switching_from_pending_phone_send_cancels_late_challenge(self):
        api, dialog = self.make(start_qr=False)
        api.hold.add(PREFIX + "/sms/send")
        widget = dialog.sms_login_widget
        widget.phone.setText("13800000000")
        widget.send()
        dialog.tabs.setCurrentWidget(dialog.qr_login_widget)
        api.responses[PREFIX + "/sms/cancel"] = sms_state("cancelled", session_saved=False)
        api.reply(sms_state(), repeat=True)
        self.assertEqual(self.paths(api).count("/sms/cancel"), 1)
        self.assertEqual(widget._login_id, "")
        self.assertEqual(widget.code.text(), "")
        self.assertTrue(dialog.qr_login_widget.timer.isActive())
        self.saved.assert_not_called()

    def test_late_old_status_cannot_override_phone_success(self):
        api = FakeApi()
        api.hold.add(PREFIX + "/status")
        api, dialog = self.make(api, start_qr=False)
        native = local_state(stage="connected", connected=True, session_configured=True,
                             api_available=True, tasks_available=True)
        api.responses[PREFIX + "/sms/send"] = sms_state()
        api.responses[PREFIX + "/sms/confirm"] = sms_state("success", connection=native)
        widget = dialog.sms_login_widget
        widget.phone.setText("13800000000")
        widget.send()
        widget.code.setText("123456")
        widget.confirm()
        self.assertTrue(dialog._refresh_after_qr)
        api.reply(local_state(ok=False, stage="session_expired", session_configured=True))
        self.assertEqual(self.paths(api).count("/status"), 2)
        api.reply(native)
        self.assertTrue(dialog._sms_saved)
        self.assertEqual(dialog.task_status.text(), "可用")
        self.saved.assert_called_once()


if __name__ == "__main__":
    unittest.main()
