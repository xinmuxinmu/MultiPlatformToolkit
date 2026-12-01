"""Offscreen QR feedback through real local routes and synthetic upstream HTTP."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QPushButton

from app.desktop.qishui_login import QishuiLoginDialog
from modules.douyin_fans import core, qishui, qishui_login, qishui_qr_login, routes

PREFIX = "/douyin-fans/api/qishui-login"


class RouterApi:
    """Use the desktop API's safe-result error channel without real sockets."""
    def __init__(self, client):
        self.client = client
        self.calls = []
        self.drop_poll = False
        self.drop_status = False

    def get(self, path, callback=None, **kwargs):
        self._request("GET", path, callback, **kwargs)

    def post(self, path, callback=None, **kwargs):
        self._request("POST", path, callback, **kwargs)

    def _request(self, method, path, callback, *, body=None, error=None, done=None, **_):
        self.calls.append((method, path))
        response = self.client.request(method, path, **({"json": body} if body is not None else {}))
        value = response.json()
        if self.drop_status and path.endswith("/status"):
            self.drop_status = False
            if error:
                error("synthetic transport interruption")
        elif self.drop_poll and path.endswith("/qr/poll"):
            self.drop_poll = False
            if error:
                error("synthetic transport interruption")
        elif value.get("ok") is False:
            if error:
                error(json.dumps(value))
        elif callback:
            callback(deepcopy(value))
        if done:
            done()


class QishuiQrFeedbackIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name) / "private"
        self.addCleanup(patch.stopall)
        patch.object(core, "HOME", self.home).start()
        patch.object(core, "_BUSY", False).start()
        self.dispatch = patch.object(core, "start").start()
        self._clear_attempts()
        self.addCleanup(self._clear_attempts)
        qishui_login._CACHE.clear()
        self.addCleanup(qishui_login._CACHE.clear)
        core._write_json(self.home / "config.json", {**core.DEFAULT_CONFIG,
            "provider": "qishui", "qishui_execution_enabled": True})
        self.upstream = []
        self.account_ok = True
        transport = httpx.MockTransport(self._upstream)
        original_start = qishui_qr_login.start
        patch.object(qishui_qr_login, "start",
            side_effect=lambda body: original_start(body, transport=transport)).start()
        original_verify = qishui_login.verify
        patch.object(qishui_login, "verify",
            side_effect=lambda: original_verify(transport=transport)).start()
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.api = RouterApi(self.client)
        self.saved = Mock()
        self.dialog = QishuiLoginDialog(self.api, on_saved=self.saved)
        self.dialog.tabs.setCurrentWidget(self.dialog.qr_login_widget)
        self.addCleanup(self._close_dialog)

    @staticmethod
    def _clear_attempts():
        with qishui_qr_login._LOCK:
            for attempt in qishui_qr_login._ATTEMPTS.values():
                attempt.pending = False
                qishui_qr_login._close(attempt)
            qishui_qr_login._ATTEMPTS.clear()

    def _close_dialog(self):
        self.dialog.reject()
        self.dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.application.processEvents()

    def _upstream(self, request):
        self.upstream.append((request.method, request.url.path))
        self.assertEqual(request.url.host, qishui.PC_API_HOST)
        if request.url.path == qishui_qr_login._CREATE:
            return httpx.Response(200, json={"message": "success", "data": {
                "token": "synthetic-poll-token",
                "qrcode_index_url": "https://bff-pc.qishui.com/ucenter_web/app/sdk-next?token=synthetic-scan-token"}})
        if request.url.path == qishui_qr_login._POLL:
            return httpx.Response(200, json={"message": "success", "data": {
                "status": "confirmed"}}, headers={
                "set-cookie": "sessionid=synthetic-session; Domain=.qishui.com; Path=/; Secure; HttpOnly"})
        if request.url.path == "/passport/account/info/v2/":
            return httpx.Response(200, json={"message": "success" if self.account_ok else "error",
                "data": {"error_code": 0, "user_id": "987654321012345678" if self.account_ok else "0"}})
        self.fail("Unexpected synthetic upstream path")

    def test_confirmed_login_remains_visible_with_separate_task_status(self):
        self.dialog.qr_login_widget.poll()
        self.assertFalse(self.dialog._closed)
        self.assertTrue(self.dialog._qr_saved)
        self.assertIn("已", self.dialog.qr_login_widget.message.text())
        self.assertEqual(self.dialog._state["stage"], "pc_connected")
        self.assertTrue(self.dialog._state["connected"])
        self.assertFalse(self.dialog._state["tasks_available"])
        self.assertEqual(self.dialog.task_status.text(), "未接通")
        self.assertIn("尚未接通原生任务登录", self.dialog.message.text())
        self.assertFalse(self.dialog.qr_login_widget.picture.isVisibleTo(self.dialog))
        self.assertFalse(self.dialog.qr_login_widget.refresh_button.isVisibleTo(self.dialog))
        self.assertTrue(self.dialog.isAncestorOf(self.dialog.login_status))
        self.assertFalse(self.dialog.session_tab.isAncestorOf(self.dialog.login_status))
        self.assertIs(self.dialog.tabs.currentWidget(), self.dialog.qr_login_widget)
        self.assertFalse(core.load_config()["qishui_execution_enabled"])
        self.saved.assert_called_once()
        self.dispatch.assert_not_called()

    def test_saved_login_is_checked_automatically_without_a_debug_button(self):
        self.dialog.qr_login_widget.poll()
        self.dialog.reject()
        self.dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qishui_login._CACHE.clear()
        before = Path(core.load_config()["qishui_session_file"]).read_bytes()
        self.api = RouterApi(self.client)
        self.saved.reset_mock()
        self.dialog = QishuiLoginDialog(self.api, on_saved=self.saved)
        self.assertEqual(self.api.calls.count(("POST", PREFIX + "/verify")), 1)
        self.assertEqual(self.dialog._state["stage"], "pc_connected")
        self.assertFalse(self.dialog._state["tasks_available"])
        self.assertIn("已登录", self.dialog.login_status.text())
        self.assertEqual(Path(core.load_config()["qishui_session_file"]).read_bytes(), before)
        self.saved.assert_not_called()
        self.dispatch.assert_not_called()

    def test_saved_qr_with_lost_status_has_a_contextual_read_only_retry(self):
        self.api.drop_status = True
        self.dialog.qr_login_widget.poll()
        self.assertTrue(self.dialog._qr_saved)
        self.assertEqual(self.dialog.qr_login_widget._stage, "success")
        self.assertFalse(self.dialog.qr_login_widget.refresh_button.isVisibleTo(self.dialog))
        self.assertTrue(self.dialog.status_retry_button.isVisibleTo(self.dialog))
        self.assertEqual(self.dialog.login_status.text(), "尚未确认")
        self.assertIn("未能确认", self.dialog.message.text())
        before = len(self.upstream)
        self.dialog.status_retry_button.click()
        self.assertEqual(self.dialog.login_status.text(), "已登录")
        self.assertEqual(self.dialog.task_status.text(), "未接通")
        self.assertTrue(self.dialog.status_retry_button.isHidden())
        self.assertFalse(self.dialog.exit_button.isHidden())
        self.assertEqual(len(self.upstream), before)
        self.saved.assert_called_once()
        self.dispatch.assert_not_called()

    def test_login_tabs_have_one_primary_path_and_no_diagnostic_buttons(self):
        self.assertEqual([self.dialog.tabs.tabText(i) for i in range(self.dialog.tabs.count())],
                         ["手机号登录", "电脑扫码", "客户端登录", "导入会话"])
        button_texts = {button.text() for button in self.dialog.findChildren(QPushButton)}
        self.assertTrue(button_texts.isdisjoint({"刷新本机状态", "只读在线检查", "取消登录",
                                               "选择 JSON", "选择 ZIP", "从抓包连接"}))
        visible_buttons = [button for button in self.dialog.findChildren(QPushButton)
                           if button.isVisibleTo(self.dialog)]
        self.assertLessEqual(len(visible_buttons), 3)
        self.assertEqual(self.dispatch.call_count, 0)

    def test_expired_or_invalid_login_has_a_direct_status_label(self):
        for stage, label in (("session_expired", "已过期"), ("session_invalid", "已失效")):
            with self.subTest(stage=stage):
                self.dialog._apply_state({"ok": False, "stage": stage, "connected": False,
                    "session_configured": True, "api_available": False,
                    "tasks_available": False, "message": "请重新登录。"})
                self.assertEqual(self.dialog.login_status.text(), label)
                self.assertEqual(self.dialog.task_status.text(), "未确认")
        self.dispatch.assert_not_called()

    def test_lost_success_response_recovers_same_attempt_without_new_login(self):
        self.api.drop_poll = True
        identifier = self.dialog.qr_login_widget._login_id
        self.dialog.qr_login_widget.poll()
        self.assertFalse(self.dialog._qr_saved)
        self.assertTrue(self.dialog.qr_login_widget.timer.isActive())
        self.dialog.qr_login_widget.poll()
        self.assertEqual(self.dialog.qr_login_widget._login_id, identifier)
        self.assertTrue(self.dialog._qr_saved)
        self.assertFalse(self.dialog._closed)
        self.assertEqual(self.upstream, [("GET", qishui_qr_login._CREATE),
            ("POST", qishui_qr_login._POLL), ("GET", "/passport/account/info/v2/")])
        self.saved.assert_called_once()
        self.dispatch.assert_not_called()

    def test_phone_confirmation_without_account_verification_reports_failure(self):
        self.account_ok = False
        self.dialog.qr_login_widget.poll()
        self.assertFalse(self.dialog._qr_saved)
        self.assertFalse(self.dialog._closed)
        self.assertIn("手机", self.dialog.qr_login_widget.message.text())
        self.assertIn("核验", self.dialog.qr_login_widget.message.text())
        self.assertEqual(core.load_config()["qishui_session_file"], "")
        self.assertFalse(list((self.home / "qishui_sessions").glob("*.json")))
        self.saved.assert_not_called()
        self.dispatch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
