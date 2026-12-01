"""Explicit phone login UI, synthetic responses and offscreen Qt only."""
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QLabel
from app.desktop import qishui_sms_login as sms

PREFIX = sms.QishuiSMSLoginWidget.PREFIX
IDENTIFIER = "a" * 32
NOW = 1806552000.0
PHONE = "13800000000"
CODE = "123456"


def state(stage="code_sent", **extra):
    return {"ok": True, "stage": stage, "login_id": IDENTIFIER,
        "session_saved": stage == "success", "retry_after_seconds": 60,
        "expires_at": datetime.fromtimestamp(NOW + 300, timezone.utc).isoformat(),
        **extra}


def connection(**extra):
    return {"ok": True, "stage": "connected", "connected": True,
        "session_configured": True, "api_available": True, "tasks_available": True, **extra}


class FakeApi:
    def __init__(self):
        self.calls, self.pending = [], []
        self.hold = set()
        self.responses = {}

    def post(self, path, callback=None, *, body=None, quiet=False, error=None, done=None):
        call = dict(path=path, body=deepcopy(body), callback=callback, error=error, done=done)
        self.calls.append(call)
        if path in self.hold:
            self.pending.append(call)
            return
        value = self.responses.get(path, state("cancelled", session_saved=False) if path.endswith("/cancel") else state())
        self.deliver(call, value)

    @staticmethod
    def deliver(call, value=None, error=None, repeat=False):
        if error is None:
            call["callback"](deepcopy(value))
            if repeat:
                call["callback"](deepcopy(value))
        else:
            call["error"](error)
        call["done"]()
        if repeat:
            call["done"]()

    def reply(self, value, **kwargs):
        self.deliver(self.pending.pop(0), value, **kwargs)


class QishuiSMSLoginDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.widgets = []
        self.saved = Mock()
        patcher = patch.object(sms.time, "time", return_value=NOW)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(sms.time, "monotonic", return_value=100.0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        for widget in self.widgets:
            widget.cleanup()
            widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def make(self):
        api = FakeApi()
        widget = sms.QishuiSMSLoginWidget(api, on_saved=self.saved)
        self.widgets.append(widget)
        return api, widget

    def sent(self):
        api, widget = self.make()
        widget.phone.setText(PHONE)
        widget.send_button.click()
        return api, widget

    def test_opening_has_empty_fields_and_never_sends(self):
        api, widget = self.make()
        self.assertEqual(api.calls, [])
        self.assertEqual(widget.phone.text(), "")
        self.assertEqual(widget.code.text(), "")
        self.assertFalse(widget.send_button.isEnabled())
        self.assertFalse(widget.confirm_button.isEnabled())
        self.assertFalse(widget.timer.isActive())

    def test_send_requires_valid_phone_and_explicit_click(self):
        api, widget = self.make()
        for phone in ("", "12345", "01234567890", "138００００００００"):
            widget.phone.setText(phone)
            widget.send()
        self.assertEqual(api.calls, [])
        widget.phone.setText(PHONE)
        self.assertEqual(api.calls, [])
        widget.send_button.click()
        self.assertEqual([(c["path"], c["body"]) for c in api.calls], [(PREFIX + "/send", {"phone": PHONE})])
        self.assertEqual(widget._stage, "code_sent")
        self.assertFalse(widget.phone.isEnabled())
        self.assertTrue(widget.timer.isActive())

    def test_send_is_not_duplicated_during_request_or_cooldown(self):
        api, widget = self.make()
        api.hold.add(PREFIX + "/send")
        widget.phone.setText(PHONE)
        widget.send()
        widget.send()
        self.assertEqual(len(api.calls), 1)
        api.reply(state())
        widget.send()
        for _ in range(70):
            widget._tick()
        self.assertEqual(len(api.calls), 1)
        self.assertIn("60 秒", widget.send_button.text())

    def test_countdown_never_sends_automatically(self):
        api, widget = self.sent()
        with patch.object(sms.time, "monotonic", return_value=161.0):
            widget._tick()
            self.assertTrue(widget.send_button.isEnabled())
            self.assertEqual(len(api.calls), 1)

    def test_confirm_is_explicit_and_code_clears_before_reply(self):
        api, widget = self.sent()
        api.hold.add(PREFIX + "/confirm")
        widget.code.setText(CODE)
        self.assertEqual(len(api.calls), 1)
        widget.confirm_button.click()
        self.assertEqual(api.calls[-1]["body"], {"login_id": IDENTIFIER, "code": CODE})
        self.assertEqual(widget.code.text(), "")
        widget.confirm()
        self.assertEqual(len(api.calls), 2)
        self.saved.assert_not_called()

    def test_success_requires_native_api_and_today_tasks(self):
        for receipt in (None, connection(tasks_available=False), connection(stage="pc_connected"), connection(connected=1)):
            api, widget = self.sent()
            api.responses[PREFIX + "/confirm"] = state("success", connection=receipt)
            widget.code.setText(CODE)
            widget.confirm()
            self.assertNotEqual(widget._stage, "success")
        self.saved.assert_not_called()

    def test_confirmed_success_notifies_once_with_only_safe_fields(self):
        api, widget = self.sent()
        api.hold.add(PREFIX + "/confirm")
        widget.code.setText(CODE)
        widget.confirm()
        api.reply(state("success", connection=connection(cookie="private-cookie"), token="private-token"), repeat=True)
        self.assertEqual(widget._stage, "success")
        self.saved.assert_called_once()
        self.assertNotIn("private", json.dumps(self.saved.call_args.args))
        self.assertFalse(widget.timer.isActive())
        self.assertFalse(widget.confirm_button.isEnabled())

    def test_foreign_result_does_not_confirm_current_attempt(self):
        api, widget = self.sent()
        api.responses[PREFIX + "/confirm"] = state("success", login_id="b" * 32, connection=connection())
        widget.code.setText(CODE)
        widget.confirm()
        self.saved.assert_not_called()
        self.assertEqual(widget._stage, "error")

    def test_backend_protocol_unavailable_is_truthful_and_never_claims_sent(self):
        api, widget = self.make()
        api.responses[PREFIX + "/send"] = state("error", ok=False, login_id=None, session_saved=False,
            reason="protocol_unavailable", message="private-response")
        widget.phone.setText(PHONE)
        widget.send()
        self.assertIn("接口尚未接通", widget.message.text())
        self.assertNotIn("已发送", widget.message.text())
        self.assertNotIn("private", widget.message.text())
        self.saved.assert_not_called()

    def test_safe_error_channel_and_raw_errors_never_echo(self):
        for value in ("private-cookie", json.dumps(state("error", ok=False, session_saved=False, login_id=None,
                reason="verification_required", message="private-response"))):
            api, widget = self.make()
            api.hold.add(PREFIX + "/send")
            widget.phone.setText(PHONE)
            widget.send()
            api.reply(None, error=value)
            self.assertNotIn("private", widget.message.text())
            self.assertNotEqual(widget._stage, "code_sent")

    def test_code_error_is_terminal_and_clears_code(self):
        api, widget = self.sent()
        api.responses[PREFIX + "/confirm"] = state("error", ok=False, session_saved=False, reason="code_invalid")
        widget.code.setText(CODE)
        widget.confirm()
        self.assertEqual(widget.code.text(), "")
        self.assertEqual(widget._stage, "error")
        self.assertFalse(widget.confirm_button.isEnabled())
        self.saved.assert_not_called()

    def test_pause_cancels_challenge_once_and_clears_code(self):
        api, widget = self.sent()
        widget.code.setText(CODE)
        widget.pause()
        widget.pause()
        self.assertEqual(widget.code.text(), "")
        self.assertEqual([c["path"] for c in api.calls], [PREFIX + "/send", PREFIX + "/cancel"])
        self.assertEqual(widget._login_id, "")

    def test_late_send_after_close_cancels_without_notifying(self):
        api, widget = self.make()
        api.hold.add(PREFIX + "/send")
        widget.phone.setText(PHONE)
        widget.send()
        widget.cleanup()
        api.reply(state(), repeat=True)
        self.assertEqual([c["path"] for c in api.calls], [PREFIX + "/send", PREFIX + "/cancel"])
        self.assertEqual(widget.phone.text(), "")
        self.saved.assert_not_called()

    def test_late_confirm_after_close_cannot_notify(self):
        api, widget = self.sent()
        api.hold.add(PREFIX + "/confirm")
        widget.code.setText(CODE)
        widget.confirm()
        widget.cleanup()
        api.reply(state("success", connection=connection()))
        self.saved.assert_not_called()

    def test_expiry_cancels_without_automatic_resend(self):
        api, widget = self.sent()
        with patch.object(sms.time, "time", return_value=NOW + 301):
            widget._tick()
        self.assertIn("过期", widget.message.text())
        self.assertEqual([c["path"] for c in api.calls], [PREFIX + "/send", PREFIX + "/cancel"])

    def test_malformed_results_fail_safely(self):
        for response in (None, [], {}, state(stage={}), state(reason={}), state(retry_after_seconds=True),
                state(expires_at="without timezone"), state(login_id="raw-token")):
            api, widget = self.make()
            api.responses[PREFIX + "/send"] = response
            widget.phone.setText(PHONE)
            widget.send()
            self.assertNotEqual(widget._stage, "success")
        self.saved.assert_not_called()

    def test_malformed_send_with_safe_identifier_is_cancelled(self):
        api, widget = self.make()
        api.responses[PREFIX + "/send"] = {"login_id": IDENTIFIER, "stage": "private-value"}
        widget.phone.setText(PHONE)
        widget.send()
        self.assertEqual([c["path"] for c in api.calls], [PREFIX + "/send", PREFIX + "/cancel"])
        self.assertEqual(widget._login_id, "")
        self.assertNotIn("private", widget.message.text())

    def test_only_safe_numeric_diagnostics_are_displayed(self):
        api, widget = self.make()
        api.responses[PREFIX + "/send"] = state("error", ok=False, session_saved=False, login_id=None,
            reason="request_failed", failure_step="send", http_status=200, business_code=16,
            error_name="private-error", message="private-response")
        widget.phone.setText(PHONE)
        widget.send()
        self.assertIn("发送验证码失败", widget.message.text())
        self.assertIn("HTTP 200，业务码 16", widget.message.text())
        self.assertNotIn("private", widget.message.text())
        safe = sms._safe_state(state("error", ok=False, session_saved=False,
            http_status=True, business_code=2 ** 32, failure_step="private-step"))
        self.assertNotIn("http_status", safe)
        self.assertNotIn("business_code", safe)
        self.assertNotIn("failure_step", safe)

    def test_rejected_send_cooldown_does_not_claim_sent_or_promised_recovery(self):
        api, widget = self.make()
        api.responses[PREFIX + "/send"] = state("error", ok=False, session_saved=False, login_id=None,
            reason="request_failed", failure_step="send", http_status=200, business_code=2156)
        widget.phone.setText(PHONE)
        widget.send()
        self.assertEqual(widget._stage, "error")
        self.assertIn("60 秒后可再请求", widget.send_button.text())
        self.assertNotIn("重发", widget.send_button.text())
        self.assertIn("尚未确认验证码发送成功", widget.message.text())
        self.assertIn("HTTP 200，业务码 2156", widget.message.text())
        self.assertNotIn("稍后重试", widget.message.text())
        self.assertNotIn("手机号不正确", widget.message.text())
        self.assertFalse(widget.code.isEnabled())
        self.assertFalse(widget.confirm_button.isEnabled())
        self.assertIn("尚在联调", widget.intro.text())
        self.saved.assert_not_called()

    def test_rejected_send_message_requires_precise_business_rejection_evidence(self):
        for changes in ({"failure_step": "confirm"}, {"http_status": 503},
                        {"business_code": 0}, {"business_code": True},
                        {"business_code": "2156"}):
            raw = state("error", ok=False, session_saved=False, reason="request_failed",
                        failure_step="send", http_status=200, business_code=2156)
            raw.update(changes)
            message = sms._failure_message(sms._safe_state(raw))
            self.assertNotIn("官方未接受", message)
        negative = sms._safe_state(state("error", ok=False, session_saved=False,
            failure_step="send", http_status=200, business_code=-1))
        self.assertIn("官方未接受", sms._failure_message(negative))

    def test_only_confirmed_code_sent_uses_resend_label(self):
        api, widget = self.sent()
        self.assertEqual(widget.send_button.text(), "60 秒后重发")
        self.assertIn("验证码已发送", widget.message.text())
        widget.pause()
        self.assertEqual(widget.send_button.text(), "60 秒后可再请求")

    def test_known_did_and_security_errors_keep_specific_explanation(self):
        for reason, code, text in (("device_context_required", 2156, "原生设备 DID"),
                                  ("verification_required", 2046, "安全验证")):
            with self.subTest(reason=reason):
                api, widget = self.make()
                api.responses[PREFIX + "/send"] = state("error", ok=False, session_saved=False,
                    reason=reason, failure_step="send", http_status=200, business_code=code)
                widget.phone.setText(PHONE)
                widget.send()
                self.assertIn(text, widget.message.text())
                self.assertNotIn("稍后重试", widget.message.text())
                self.assertNotIn("尚未确认验证码发送成功", widget.message.text())
                self.assertFalse(widget.code.isEnabled())
                self.assertFalse(widget.confirm_button.isEnabled())
                self.saved.assert_not_called()

    def test_invalidating_saved_login_clears_success_intro_without_sending(self):
        api, widget = self.sent()
        api.responses[PREFIX + "/confirm"] = state("success", connection=connection())
        widget.code.setText(CODE)
        widget.confirm()
        self.assertIn("登录信息已保存", widget.intro.text())
        calls = len(api.calls)
        widget.invalidate_saved()
        self.assertEqual(len(api.calls), calls)
        self.assertEqual(widget._stage, "idle")
        self.assertEqual(widget._login_id, "")
        self.assertIn("尚在联调", widget.intro.text())
        self.assertNotIn("已保存", widget.intro.text())
        self.assertIn("可以重新登录", widget.message.text())
