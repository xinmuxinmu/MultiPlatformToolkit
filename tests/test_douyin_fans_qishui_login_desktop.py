"""Offline Qt checks for the secondary existing-session connection tab."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QLabel

from app.desktop.qishui_login import QishuiLoginDialog, open_qishui_login

PREFIX = "/douyin-fans/api/qishui-login"


def state(*, connected=False, configured=False, stage=None, ok=True, **extra):
    return {
        "ok": ok, "stage": stage or ("connected" if connected else "configured" if configured else "disconnected"),
        "connected": connected, "session_configured": configured or connected,
        "api_available": connected, "tasks_available": connected,
        "checked_at": "2026-11-30T10:00:00+08:00" if connected else None,
        "message": "仅在后端生成的安全说明", "credential_connect_supported": True,
        "native_qr_login_supported": True, **extra,
    }


class FakeApi:
    def __init__(self, value=None):
        self.value = state() if value is None else deepcopy(value)
        self.responses = {}
        self.calls = []
        self.pending = []
        self.hold = False
        self.error_text = None
        self.raise_error = False

    def get(self, path, callback=None, **kwargs):
        self._call("GET", path, callback, **kwargs)

    def post(self, path, callback=None, **kwargs):
        self._call("POST", path, callback, **kwargs)

    def _call(self, method, path, callback, *, body=None, quiet=False, done=None, error=None):
        self.calls.append((method, path, deepcopy(body), quiet))
        if "/qr/" in path:
            callback({"ok": False, "stage": "error"})
            done()
            return
        if self.raise_error:
            raise RuntimeError("private-token-runtime-error")
        request = (path, callback, done, error)
        if self.hold:
            self.pending.append(request)
        else:
            self._reply(request, self.responses.get(path, self.value), self.error_text)

    def _reply(self, request, value, error_text=None, repeat=False):
        path, callback, done, error = request
        if error_text is not None:
            error(error_text)
        else:
            if path.endswith("/connect") and isinstance(value, dict) and value.get("connected") is True:
                self.value = deepcopy(value)
            if path.endswith("/disconnect") and isinstance(value, dict) and value.get("ok") is True:
                self.value = deepcopy(value)
            callback(deepcopy(value))
            if repeat:
                callback(deepcopy(value))
        done()
        if repeat:
            done()
            callback(deepcopy(value))

    def reply(self, value=None, *, error_text=None, repeat=False):
        request = self.pending.pop(0)
        self._reply(request, self.value if value is None else value, error_text, repeat)


class QishuiLoginDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.dialogs = []
        self.saved = Mock()

    def tearDown(self):
        for dialog in self.dialogs:
            dialog.close()
            dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.application.processEvents()

    def make(self, value=None, *, hold=False, verify_result=None):
        api = FakeApi(value)
        api.hold = hold
        if verify_result is not None:
            api.responses[PREFIX + "/verify"] = verify_result
        dialog = QishuiLoginDialog(api, on_saved=self.saved)
        self.dialogs.append(dialog)
        return api, dialog

    def posts(self, api, suffix=None):
        return [call for call in api.calls if call[0] == "POST" and "/qr/" not in call[1]
                and (suffix is None or call[1] == PREFIX + suffix)]

    def visible_text(self, dialog):
        return "\n".join(label.text() for label in dialog.findChildren(QLabel))

    def test_dialog_has_only_product_controls_and_one_file_input(self):
        from PySide6.QtWidgets import QLineEdit, QPushButton
        api, dialog = self.make()
        self.assertEqual([dialog.tabs.tabText(i) for i in range(4)],
                         ["手机号登录", "电脑扫码", "客户端登录", "导入会话"])
        self.assertEqual(dialog.tabs.currentIndex(), 0)
        self.assertEqual(len(dialog.findChildren(QLineEdit)), 3)
        self.assertTrue(dialog.session_tab.isAncestorOf(dialog.connection_file))
        labels = self.visible_text(dialog)
        for text in ("登录状态", "任务状态"):
            self.assertIn(text, labels)
        for text in ("汽水 API", "本机会话", "最近检查", "今日粉丝任务"):
            self.assertNotIn(text, labels)
        buttons = [button.text() for button in dialog.findChildren(QPushButton)]
        self.assertCountEqual(buttons, ["重新扫码", "获取验证码", "登录", "扫描设备",
                                        "导入客户端登录态", "选择文件", "连接", "退出登录", "关闭", "重试"])
        self.assertTrue(dialog.status_retry_button.isHidden())
        for name in ("refresh_button", "verify_button", "disconnect_button", "session_file",
                     "capture_file", "api_status", "checked_at", "session_status"):
            self.assertFalse(hasattr(dialog, name))
        self.assertFalse(hasattr(dialog.qr_login_widget, "cancel_button"))
        self.assertTrue(dialog.exit_button.isHidden())
        self.assertEqual(dialog.login_status.text(), "未登录")
        self.assertEqual(dialog.task_status.text(), "未确认")
        self.assertEqual(self.posts(api), [])
        self.saved.assert_not_called()

    def test_verified_login_shows_only_two_plain_status_rows(self):
        _api, dialog = self.make(state(connected=True))
        self.assertEqual(dialog.login_status.text(), "已登录")
        self.assertEqual(dialog.task_status.text(), "可用")
        self.assertEqual(dialog.close_button.text(), "完成")
        self.assertFalse(dialog.exit_button.isHidden())
        for label in (dialog.intro, dialog.login_status, dialog.task_status, dialog.message):
            self.assertEqual(label.textFormat(), Qt.TextFormat.PlainText)
        self.assertNotIn("2026-11-30", self.visible_text(dialog))

    def test_pc_login_does_not_claim_tasks_are_available(self):
        api, dialog = self.make(state(connected=True, stage="pc_connected", tasks_available=False))
        self.assertTrue(dialog._state["connected"])
        self.assertEqual(dialog.login_status.text(), "已登录")
        self.assertEqual(dialog.task_status.text(), "未接通")
        self.assertEqual(dialog.message.text(), "汽水账号已登录；当前PC扫码会话尚未接通原生任务登录。")
        self.assertEqual(self.posts(api), [])

    def test_configured_saved_login_is_verified_once_without_looping(self):
        api, dialog = self.make(state(configured=True), verify_result=state(connected=True))
        self.assertEqual(self.posts(api), [("POST", PREFIX + "/verify", {}, True)])
        self.assertEqual(dialog.login_status.text(), "已登录")
        api.value = state(configured=True)
        dialog.refresh_status()
        dialog.refresh_status()
        self.assertEqual(len(self.posts(api, "/verify")), 1)
        self.assertEqual(dialog.login_status.text(), "尚未确认")
        self.assertNotIn("正在确认", dialog.message.text())
        self.saved.assert_not_called()

    def test_unknown_or_unconfigured_status_never_starts_verification(self):
        for value in (state(stage="private-stage"), state(stage="configured"),
                      state(ok=False, configured=True, stage="verification_failed")):
            api, dialog = self.make(value)
            self.assertEqual(self.posts(api, "/verify"), [])
            self.assertNotIn("private-", self.visible_text(dialog))

    def test_artist_read_failure_does_not_prompt_for_login_or_echo_response(self):
        for stage in ("artist_unavailable", "artist_mismatch"):
            api, dialog = self.make(state(ok=False, configured=True, stage=stage,
                                          message="private-response-token"))
            self.assertIn("歌手资料", dialog.message.text())
            self.assertNotIn("重新登录", dialog.message.text())
            self.assertNotIn("private-", self.visible_text(dialog))
            self.assertEqual(dialog.task_status.text(), "未确认")
            self.assertEqual(self.posts(api, "/verify"), [])

    def test_expired_native_session_is_safe_and_not_logged_in(self):
        _api, dialog = self.make(state(connected=True, stage="session_expired",
            message="private-response-token", raw={"token": "private-cookie"}))
        self.assertEqual(dialog._state["stage"], "session_expired")
        self.assertFalse(dialog._state["connected"])
        self.assertFalse(dialog._state["ok"])
        self.assertEqual(dialog.task_status.text(), "未确认")
        self.assertIn("登录已过期", dialog.message.text())
        self.assertNotIn("private-", self.visible_text(dialog))
        self.saved.assert_not_called()

    def test_contradictory_pc_status_never_claims_login(self):
        for fields in ({"api_available": False, "tasks_available": False},
                       {"tasks_available": True}, {"ok": False, "tasks_available": False}):
            _api, dialog = self.make(state(connected=True, stage="pc_connected", **fields))
            self.assertFalse(dialog._state["connected"])
            self.assertEqual(dialog.login_status.text(), "尚未确认")
            self.assertEqual(dialog.task_status.text(), "未确认")

    def test_one_file_input_selects_json_or_zip_contract(self):
        for filename, key in (("  C:/offline/session.json  ", "session_file"),
                              ("D:/offline/本人抓包.ZIP", "capture_file")):
            with self.subTest(key=key):
                api, dialog = self.make()
                api.responses[PREFIX + "/connect"] = state(connected=True)
                dialog.connection_file.setText(filename)
                dialog.connect_button.click()
                self.assertEqual(self.posts(api), [("POST", PREFIX + "/connect",
                    {key: filename.strip()}, True)])
                self.assertEqual(api.calls[-1], ("GET", PREFIX + "/status", None, True))
                self.assertTrue(dialog._state["connected"])
        self.assertEqual(self.saved.call_count, 2)

    def test_file_input_rejects_relative_remote_control_and_wrong_types(self):
        api, dialog = self.make()
        for value in ("", "session.json", "https://example.invalid/s.json", "//server/share/a.zip",
                      r"\\server\share\session.json", "C:/offline/private\tfile.json", "C:/offline/a.exe"):
            dialog.connection_file.setText(value)
            dialog.connect_file()
            self.assertEqual(self.posts(api), [])
            self.assertIn("JSON 或 ZIP", dialog.message.text())
        self.saved.assert_not_called()

    def test_file_selector_has_one_combined_filter_and_does_not_connect(self):
        api, dialog = self.make()
        with patch("app.desktop.qishui_login.QFileDialog.getOpenFileName", side_effect=[
            ("C:/offline/session.json", ""), ("D:/offline/capture.zip", ""), ("", "")]) as choose:
            dialog.browse_button.click()
            dialog.browse_button.click()
            dialog.browse_button.click()
        self.assertEqual(dialog.connection_file.text(), "D:/offline/capture.zip")
        self.assertEqual(choose.call_args.args[-1], "登录文件 (*.json *.zip)")
        self.assertEqual(self.posts(api), [])

    def test_busy_state_disables_only_file_and_exit_actions_and_can_close(self):
        api, dialog = self.make(hold=True)
        dialog.connection_file.setText("C:/offline/session.json")
        for widget in (dialog.connection_file, dialog.browse_button, dialog.connect_button, dialog.exit_button):
            self.assertFalse(widget.isEnabled())
        self.assertTrue(dialog.close_button.isEnabled())
        self.assertTrue(dialog.tabs.isTabEnabled(0))
        with patch("app.desktop.qishui_login.QFileDialog.getOpenFileName") as choose:
            dialog.choose_file()
        dialog.connect_file()
        dialog.verify()
        dialog.disconnect()
        dialog.refresh_status()
        self.assertEqual(len(api.pending), 1)
        choose.assert_not_called()
        api.reply()
        self.assertFalse(dialog._busy)

    def test_busy_connect_is_not_duplicated_and_parent_is_notified_once(self):
        api, dialog = self.make()
        api.hold = True
        dialog.connection_file.setText("C:/offline/session.json")
        dialog.connect_file()
        dialog.connect_file()
        dialog.verify()
        dialog.disconnect()
        self.assertEqual(len(self.posts(api, "/connect")), 1)
        api.reply(state(connected=True), repeat=True)
        self.saved.assert_called_once()
        self.assertTrue(dialog._busy)
        api.reply(repeat=True)
        self.assertFalse(dialog._busy)
        self.saved.assert_called_once()

    def test_exit_login_hides_itself_and_notifies_parent(self):
        api, dialog = self.make(state(connected=True))
        api.responses[PREFIX + "/disconnect"] = state()
        dialog.exit_button.click()
        self.assertEqual(self.posts(api), [("POST", PREFIX + "/disconnect", {}, True)])
        self.assertEqual(dialog.login_status.text(), "未登录")
        self.assertEqual(dialog.close_button.text(), "关闭")
        self.assertTrue(dialog.exit_button.isHidden())
        self.assertEqual(dialog.message.text(), "已退出登录。")
        self.saved.assert_called_once()

    def test_failed_connect_never_notifies_or_claims_login(self):
        api, dialog = self.make()
        api.responses[PREFIX + "/connect"] = state(ok=False, stage="verification_failed")
        dialog.connection_file.setText("C:/offline/session.json")
        dialog.connect_file()
        self.assertIn("未能确认", dialog.message.text())
        self.assertFalse(dialog._busy)
        self.saved.assert_not_called()

    def test_error_channel_never_echoes_raw_data(self):
        api, dialog = self.make(state(connected=True))
        api.error_text = '{"cookie":"private-cookie","message":"private-token"}'
        dialog.verify()
        self.assertIn("未能确认", dialog.message.text())
        self.assertNotIn("private-", self.visible_text(dialog))
        self.assertFalse(dialog._busy)
        self.saved.assert_not_called()

    def test_error_json_preserves_only_known_failed_status(self):
        api, dialog = self.make(state(connected=True))
        api.error_text = json.dumps(state(ok=False, configured=True, stage="capture_ambiguous",
            message="private-token", raw="private-cookie", checked_at="private-device"))
        dialog.verify()
        self.assertIn("多个登录信息", dialog.message.text())
        self.assertNotIn("private-", self.visible_text(dialog))
        self.assertFalse(dialog._busy)
        self.assertTrue(dialog.status_retry_button.isHidden())
        self.saved.assert_not_called()

    def test_verification_transport_failure_has_one_explicit_read_only_retry(self):
        api, dialog = self.make(state(configured=True), hold=True)
        api.reply()
        self.assertEqual(len(self.posts(api, "/verify")), 1)
        api.reply(error_text="synthetic transport interruption")
        self.assertFalse(dialog.status_retry_button.isHidden())
        self.assertTrue(dialog._auto_verify_attempted)
        dialog.status_retry_button.click()
        self.assertEqual(len(self.posts(api, "/verify")), 2)
        self.assertTrue(dialog.status_retry_button.isHidden())
        calls = len(api.calls)
        dialog._retry_status()
        self.assertEqual(len(api.calls), calls)
        api.reply(state(connected=True))
        self.assertEqual(dialog.login_status.text(), "已登录")
        self.assertTrue(dialog.status_retry_button.isHidden())
        dialog.reject()
        dialog._retry_status()
        self.assertEqual(len(api.calls), calls)
        self.saved.assert_not_called()

    def test_error_channel_never_promotes_success_unknown_or_oversized_json(self):
        api, dialog = self.make()
        dialog.connection_file.setText("C:/offline/session.json")
        for value in (state(connected=True), state(ok=False, stage="private-token"),
                      state(ok=False, stage="session_invalid", message="private-token" * 1000)):
            api.error_text = json.dumps(value)
            dialog.connect_file()
            self.assertIn("未能确认", dialog.message.text())
            self.assertNotIn("private-", self.visible_text(dialog))
        self.saved.assert_not_called()

    def test_malformed_status_and_runtime_error_are_safe(self):
        api, dialog = self.make()
        for value in (None, [], {}, "private-token", {"ok": "yes"}):
            api.responses[PREFIX + "/status"] = value
            dialog.refresh_status()
            self.assertFalse(dialog._busy)
            self.assertIn("未能确认", dialog.message.text())
            self.assertNotIn("private-", self.visible_text(dialog))
        api.raise_error = True
        dialog.refresh_status()
        self.assertFalse(dialog._busy)
        self.assertNotIn("private-", self.visible_text(dialog))
        self.saved.assert_not_called()

    def test_callback_contains_only_safe_contract_and_parent_error_keeps_readback(self):
        api, dialog = self.make()
        api.responses[PREFIX + "/connect"] = state(connected=True,
            message="private-cookie", account_id="private-account", token="private-token")
        self.saved.side_effect = RuntimeError("private-parent-error")
        dialog.connection_file.setText("C:/offline/session.json")
        dialog.connect_file()
        saved = self.saved.call_args.args[0]
        self.assertNotIn("private-", str(saved))
        self.assertNotIn("token", saved)
        self.assertNotIn("account_id", saved)
        self.assertEqual(api.calls[-1][1], PREFIX + "/status")
        self.assertFalse(dialog._busy)

    def test_late_connect_after_close_has_no_effect(self):
        api, dialog = self.make()
        api.hold = True
        dialog.connection_file.setText("C:/offline/session.json")
        dialog.connect_file()
        previous = dialog.message.text()
        dialog.reject()
        api.reply(state(connected=True), repeat=True)
        self.saved.assert_not_called()
        self.assertEqual(dialog.message.text(), previous)

    def test_helper_holds_dialog_through_modal_execution(self):
        api, parent, saved = object(), object(), Mock()
        with patch("app.desktop.qishui_login.QishuiLoginDialog") as constructor:
            constructor.return_value.exec.return_value = 0
            result = open_qishui_login(api, parent, saved)
        constructor.assert_called_once_with(api, parent, saved)
        constructor.return_value.exec.assert_called_once_with()
        self.assertEqual(result, 0)


if __name__ == "__main__":
    unittest.main()
