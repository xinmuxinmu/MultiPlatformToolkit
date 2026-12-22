"""Synthetic QR replies and offscreen Qt; no login, network, or clients."""
import base64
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
from PySide6.QtCore import QByteArray, QBuffer, QCoreApplication, QEvent, QIODevice
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
from app.desktop import qishui_qr_login as qr

PREFIX = "/douyin-fans/api/qishui-login/qr"
IDENTIFIER = "a" * 32
OTHER = "b" * 32
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc).timestamp()


def png(width=220, height=220):
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(0xffffffff)
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, "PNG"):
        raise AssertionError("synthetic PNG creation failed")
    return "data:image/png;base64," + base64.b64encode(bytes(data)).decode("ascii")


def state(stage="waiting", **extra):
    return {"ok": True, "login_id": IDENTIFIER, "stage": stage,
            "scanner": "qishui", "qr_image": png(),
            "expires_at": datetime.fromtimestamp(NOW + 300, timezone.utc).isoformat(),
            "session_saved": stage == "success", **extra}


class FakeApi:
    def __init__(self, initial=None, hold=False):
        self.initial = state() if initial is None else initial
        self.hold = hold
        self.calls, self.pending = [], []
        self.responses = {}

    def post(self, path, callback=None, *, body=None, quiet=False, done=None, error=None):
        call = {"path": path, "callback": callback, "body": deepcopy(body),
                "quiet": quiet, "done": done, "error": error}
        self.calls.append(call)
        if self.hold:
            self.pending.append(call)
            return
        value = self.responses.get(path)
        if value is None:
            value = state("cancelled", login_id=body["login_id"]) if path.endswith("/cancel") else self.initial
        self.deliver(call, value)

    def deliver(self, call, value=None, *, error=None, duplicate=False, finish=True):
        if error is not None:
            call["error"](error)
        else:
            call["callback"](deepcopy(self.initial if value is None else value))
            if duplicate:
                call["callback"](deepcopy(self.initial if value is None else value))
        if finish:
            call["done"]()
            if duplicate:
                call["done"]()

    def reply(self, value=None, **kwargs):
        call = self.pending.pop(0)
        self.deliver(call, value, **kwargs)
        return call


class QishuiQRLoginDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.widgets = []
        self.saved = Mock()
        clock = patch.object(qr.time, "time", return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)

    def tearDown(self):
        for widget in self.widgets:
            widget.cleanup()
            widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def make(self, initial=None, *, hold=False):
        api = FakeApi(initial, hold)
        widget = qr.QishuiQRLoginWidget(api, on_saved=self.saved)
        self.widgets.append(widget)
        return api, widget

    def paths(self, api):
        return [call["path"].removeprefix(PREFIX) for call in api.calls]

    def test_opening_requests_real_qr_and_starts_two_second_polling(self):
        api, widget = self.make()
        self.assertEqual(self.paths(api), ["/start"])
        self.assertEqual(api.calls[0]["body"], {})
        self.assertTrue(api.calls[0]["quiet"])
        self.assertEqual(widget.timer.interval(), 2000)
        self.assertTrue(widget.timer.isActive())
        self.assertFalse(widget.picture.pixmap().isNull())
        self.assertIn("汽水音乐 App", widget.message.text())
        self.saved.assert_not_called()

    def test_qr_has_one_refresh_action_and_no_cancel_button(self):
        from PySide6.QtWidgets import QPushButton
        _api, widget = self.make()
        self.assertEqual(widget.findChildren(QPushButton), [widget.refresh_button])
        self.assertFalse(hasattr(widget, "cancel_button"))
        self.assertEqual(widget.refresh_button.text(), "刷新二维码")
        widget.cancel()
        self.assertEqual(widget.refresh_button.text(), "重新扫码")

    def test_scanner_name_comes_only_from_whitelisted_backend_field(self):
        _api, widget = self.make(state(scanner="douyin"))
        self.assertIn("抖音 App", widget.message.text())
        self.assertNotIn("汽水音乐 App", widget.message.text())

    def test_missing_or_unknown_scanner_never_displays_qr(self):
        for scanner in (None, "unknown App", {"text": "private"}):
            with self.subTest(scanner=scanner):
                api, widget = self.make(state(scanner=scanner))
                self.assertFalse(widget.timer.isActive())
                self.assertTrue(widget.picture.pixmap().isNull())
                self.assertEqual(self.paths(api), ["/start", "/cancel"])

    def test_invalid_or_oversized_qr_is_not_a_placeholder_and_cancels_login(self):
        for value in (None, "https://remote.invalid/qr.png", "data:image/png;base64,invalid!",
                      "data:image/png;base64," + base64.b64encode(b"not PNG").decode(),
                      "data:image/jpeg;base64,aaa", "data:image/png;base64," + "A" * (256 * 1024),
                      png(1, 1), png(1025, 100)):
            with self.subTest(kind=str(value)[:35]):
                api, widget = self.make(state(qr_image=value))
                self.assertFalse(widget.timer.isActive())
                self.assertTrue(widget.picture.pixmap().isNull())
                self.assertEqual(self.paths(api), ["/start", "/cancel"])

    def test_start_requires_local_random_id_and_aware_bounded_expiry(self):
        variants = ({"login_id": None}, {"login_id": "upstream-token"}, {"login_id": 123},
                    {"expires_at": None}, {"expires_at": "2026-11-30T12:05:00"},
                    {"expires_at": "2026-11-30T13:00:00+00:00"})
        for change in variants:
            with self.subTest(change=change):
                _api, widget = self.make(state(**change))
                self.assertFalse(widget.timer.isActive())
                self.assertTrue(widget.picture.pixmap().isNull())

    def test_already_expired_start_stops_without_polling(self):
        api, widget = self.make(state(expires_at=datetime.fromtimestamp(NOW - 1, timezone.utc).isoformat()))
        self.assertFalse(widget.timer.isActive())
        self.assertIn("过期", widget.message.text())
        self.assertEqual(self.paths(api), ["/start", "/cancel"])

    def test_poll_sends_only_local_handle_and_cannot_overlap(self):
        api, widget = self.make()
        api.hold = True
        widget.poll()
        widget.poll()
        self.assertEqual(self.paths(api), ["/start", "/poll"])
        self.assertEqual(api.calls[-1]["body"], {"login_id": IDENTIFIER})
        self.assertTrue(widget._pending)
        api.reply(state("scanned", qr_image=None))
        self.assertIn("已扫码", widget.message.text())
        self.assertFalse(widget._pending)
        self.assertTrue(widget.timer.isActive())

    def test_confirming_and_verifying_are_not_login_success(self):
        api, widget = self.make()
        for stage in ("confirming", "verifying"):
            api.responses[PREFIX + "/poll"] = state(stage, qr_image=None)
            widget.poll()
            self.assertTrue(widget.timer.isActive())
            self.assertEqual(widget._stage, stage)
        self.saved.assert_not_called()

    def test_success_requires_saved_session_and_notifies_once_without_tasks(self):
        api, widget = self.make()
        api.hold = True
        widget.poll()
        call = api.reply(state("success", qr_image=None), duplicate=True)
        api.deliver(call, state("success"), duplicate=True)
        widget.poll()
        self.saved.assert_called_once_with({"ok": True, "stage": "success", "session_saved": True})
        self.assertFalse(widget.timer.isActive())
        self.assertEqual(self.paths(api), ["/start", "/poll"])
        self.assertFalse(widget.refresh_button.isEnabled())
        widget.cleanup()
        self.assertEqual(self.paths(api), ["/start", "/poll"])

    def test_lost_poll_response_rechecks_same_attempt_and_recovers_saved_success(self):
        api, widget = self.make()
        api.hold = True
        widget.poll()
        lost = api.reply(error="private-transport-error")
        self.assertEqual(widget.message.text(), "结果未确认，正在重新核对")
        self.assertTrue(widget.timer.isActive())
        self.assertFalse(widget.picture.pixmap().isNull())
        self.saved.assert_not_called()
        widget.poll()
        api.reply(state("success"), duplicate=True)
        api.deliver(lost, state("success"), duplicate=True)
        self.assertEqual(self.paths(api), ["/start", "/poll", "/poll"])
        self.assertTrue(all(call["body"] == {"login_id": IDENTIFIER}
                            for call in api.calls[1:]))
        self.saved.assert_called_once_with({"ok": True, "stage": "success", "session_saved": True})
        self.assertEqual(widget._stage, "success")

    def test_continuously_lost_poll_responses_stop_after_two_rechecks(self):
        api, widget = self.make()
        api.hold = True
        for index in range(3):
            widget.poll()
            api.reply(error="private-transport-error")
            if index < 2:
                self.assertTrue(widget.timer.isActive())
                self.assertEqual(widget.message.text(), "结果未确认，正在重新核对")
        self.assertEqual(self.paths(api), ["/start", "/poll", "/poll", "/poll"])
        self.assertEqual(widget._poll_retries, 2)
        self.assertEqual(widget._stage, "error")
        self.assertFalse(widget.timer.isActive())
        self.assertIn("结果仍未确认", widget.message.text())
        self.assertNotIn("登录未能完成", widget.message.text())
        widget.poll()
        self.assertEqual(self.paths(api).count("/poll"), 3)
        self.assertTrue(all(call["body"] == {"login_id": IDENTIFIER}
                            for call in api.calls[1:]))
        self.saved.assert_not_called()

    def test_lost_success_near_expiry_can_recheck_same_saved_attempt(self):
        api, widget = self.make()
        api.hold = True
        with patch.object(qr.time, "time", return_value=NOW + 299):
            widget.poll()
            api.reply(error="transport-error")
        with patch.object(qr.time, "time", return_value=NOW + 301):
            widget.poll()
            api.reply(state("success"))
        self.assertEqual(self.paths(api), ["/start", "/poll", "/poll"])
        self.assertEqual(widget._stage, "success")
        self.assertFalse(widget._recovering_poll)
        self.assertFalse(widget.timer.isActive())
        self.saved.assert_called_once()

    def test_backend_expired_terminates_recheck_beyond_local_expiry(self):
        api, widget = self.make()
        api.hold = True
        with patch.object(qr.time, "time", return_value=NOW + 299):
            widget.poll()
            api.reply(error="transport-error")
        with patch.object(qr.time, "time", return_value=NOW + 301):
            widget.poll()
            api.reply(state("expired"))
            widget.poll()
        self.assertEqual(self.paths(api), ["/start", "/poll", "/poll"])
        self.assertEqual(widget._stage, "expired")
        self.assertFalse(widget._recovering_poll)
        self.assertFalse(widget.timer.isActive())
        self.saved.assert_not_called()

    def test_valid_active_state_ends_expiry_recovery_and_normal_expiry_applies(self):
        api, widget = self.make()
        api.hold = True
        widget.poll()
        api.reply(error="transport-error")
        self.assertTrue(widget._recovering_poll)
        widget.poll()
        api.reply(state("scanned"))
        self.assertFalse(widget._recovering_poll)
        with patch.object(qr.time, "time", return_value=NOW + 301):
            widget.poll()
        self.assertEqual(widget._stage, "expired")
        self.assertEqual(self.paths(api), ["/start", "/poll", "/poll", "/cancel"])
        self.saved.assert_not_called()

    def test_poll_finished_without_response_is_rechecked_but_malformed_data_is_not(self):
        api, widget = self.make()
        api.hold = True
        widget.poll()
        api.pending.pop(0)["done"]()
        self.assertTrue(widget.timer.isActive())
        self.assertEqual(widget.message.text(), "结果未确认，正在重新核对")
        widget.poll()
        api.reply({"ok": True, "stage": "success", "session_saved": True})
        self.assertEqual(widget._stage, "error")
        self.assertFalse(widget.timer.isActive())
        self.saved.assert_not_called()

    def test_recheck_rejects_foreign_saved_handle_and_late_original_reply(self):
        api, widget = self.make()
        api.hold = True
        widget.poll()
        lost = api.reply(error="transport-error")
        widget.poll()
        api.reply(state("success", login_id=OTHER))
        api.deliver(lost, state("success"))
        self.assertEqual(widget._stage, "error")
        self.assertFalse(widget.timer.isActive())
        self.saved.assert_not_called()

    def test_transport_failure_never_retries_start_or_cancel(self):
        api, widget = self.make(hold=True)
        api.reply(error="transport-error")
        self.assertEqual(self.paths(api), ["/start"])
        self.assertFalse(widget.timer.isActive())
        api, widget = self.make()
        api.hold = True
        widget.cancel()
        api.reply(error="transport-error")
        self.assertEqual(self.paths(api), ["/start", "/cancel"])
        self.assertFalse(widget.timer.isActive())
        self.assertEqual(widget._poll_retries, 0)
        self.saved.assert_not_called()

    def test_unverified_success_or_mismatched_id_never_notifies_parent(self):
        for value in (False, 1, None):
            api, widget = self.make()
            api.responses[PREFIX + "/poll"] = state("success", session_saved=value)
            widget.poll()
            self.assertFalse(widget.timer.isActive())
        api, widget = self.make()
        api.responses[PREFIX + "/poll"] = state("success", login_id=OTHER)
        widget.poll()
        self.assertFalse(widget.timer.isActive())
        self.saved.assert_not_called()

    def test_terminal_poll_stages_stop_timer_and_clear_image(self):
        for stage in ("expired", "cancelled", "error"):
            with self.subTest(stage=stage):
                api, widget = self.make()
                api.responses[PREFIX + "/poll"] = state(stage, qr_image=None)
                widget.poll()
                self.assertFalse(widget.timer.isActive())
                self.assertTrue(widget.picture.pixmap().isNull())
                widget.poll()
                self.assertEqual(self.paths(api).count("/poll"), 1)
        self.saved.assert_not_called()

    def test_refresh_cancels_old_login_before_requesting_new_qr(self):
        api, widget = self.make()
        api.responses[PREFIX + "/start"] = state(login_id=OTHER)
        widget.refresh_button.click()
        self.assertEqual(self.paths(api), ["/start", "/cancel", "/start"])
        self.assertEqual(api.calls[1]["body"], {"login_id": IDENTIFIER})
        self.assertEqual(widget._login_id, OTHER)
        self.assertTrue(widget.timer.isActive())

    def test_failed_cancel_does_not_create_a_new_login_and_can_retry(self):
        api, widget = self.make()
        api.responses[PREFIX + "/cancel"] = state("error", ok=False)
        widget.start()
        self.assertEqual(self.paths(api), ["/start", "/cancel"])
        self.assertFalse(widget.timer.isActive())
        self.assertTrue(widget.refresh_button.isEnabled())
        api.responses[PREFIX + "/cancel"] = state("cancelled")
        widget.start()
        self.assertEqual(self.paths(api), ["/start", "/cancel", "/cancel", "/start"])

    def test_cancel_during_poll_invalidates_late_response_and_stops_timer(self):
        api, widget = self.make()
        api.hold = True
        widget.poll()
        widget.cancel()
        self.assertFalse(widget.timer.isActive())
        api.reply(state("scanned"))
        self.assertFalse(widget.timer.isActive())
        api.reply(state("cancelled"))
        self.assertEqual(widget._stage, "cancelled")
        self.assertFalse(widget._pending)
        self.saved.assert_not_called()

    def test_close_cancels_active_qr_and_ignores_late_poll(self):
        api, widget = self.make()
        api.hold = True
        widget.poll()
        widget.cleanup()
        widget.cleanup()
        api.reply(state("success"))
        self.assertEqual(self.paths(api), ["/start", "/poll", "/cancel"])
        self.assertFalse(widget.timer.isActive())
        self.saved.assert_not_called()

    def test_close_before_start_reply_cancels_late_created_login_once(self):
        api, widget = self.make(hold=True)
        widget.cleanup()
        call = api.reply(state(), duplicate=True)
        api.deliver(call, state(), duplicate=True)
        self.assertEqual(self.paths(api), ["/start", "/cancel"])
        self.assertFalse(widget.timer.isActive())
        self.saved.assert_not_called()

    def test_close_between_received_and_done_cancels_created_login(self):
        api, widget = self.make(hold=True)
        call = api.pending.pop(0)
        api.deliver(call, state(), finish=False)
        widget.cleanup()
        call["done"]()
        self.assertEqual(self.paths(api), ["/start", "/cancel"])

    def test_expiry_during_pending_poll_stops_and_ignores_late_waiting(self):
        api, widget = self.make()
        api.hold = True
        widget.poll()
        with patch.object(qr.time, "time", return_value=NOW + 301):
            widget.poll()
        self.assertEqual(widget._stage, "expired")
        self.assertFalse(widget.timer.isActive())
        api.reply(state())
        self.assertFalse(widget.timer.isActive())
        self.saved.assert_not_called()

    def test_raw_server_messages_credentials_and_unknown_stages_are_not_displayed(self):
        raw = "private-token-do-not-show"
        for change in ({"message": raw}, {"stage": {"private": raw}}, {"stage": raw},
                       {"ok": 1}, {"stage": "success", "session_saved": raw}):
            api, widget = self.make(state(**change))
            self.assertNotIn(raw, widget.message.text())
            self.assertNotIn(raw, widget.note.text())
        self.saved.assert_not_called()

    def test_error_channel_accepts_only_safe_failure_contract(self):
        api, widget = self.make(hold=True)
        api.reply(error=json.dumps(state("expired", ok=False, message="private token")))
        self.assertEqual(widget._stage, "expired")
        self.assertNotIn("private token", widget.message.text())
        self.assertFalse(widget.timer.isActive())

    def test_error_channel_never_promotes_serialized_success(self):
        api, widget = self.make(hold=True)
        api.reply(error=json.dumps(state("success")))
        self.assertEqual(widget._stage, "error")
        self.saved.assert_not_called()

    def test_known_error_reasons_show_only_fixed_local_instructions(self):
        for reason, expected in (("verification_required", "官方要求安全验证"),
                                 ("session_unavailable", "会话核验未通过"),
                                 ("invalid_request", "二维码请求无效"),
                                 ("configuration_required", "保存有效的歌手"),
                                 ("busy", "本地保存正在进行"),
                                 ("request_failed", "登录请求未能完成"),
                                 ("invalid_response", "官方登录响应无法确认"),
                                 ("invalid_redirect", "官方登录回调未通过检查"),
                                 ("context_changed", "配置或会话发生变化"),
                                 ("save_failed", "会话未能保存到本机")):
            with self.subTest(reason=reason):
                _api, widget = self.make(state("error", ok=False, reason=reason,
                                              message="private-token", url="private-url"))
                self.assertIn(expected, widget.message.text())
                self.assertNotIn("private-", widget.message.text())
                self.assertFalse(widget.timer.isActive())
        self.saved.assert_not_called()

    def test_phone_confirmed_failure_names_only_the_whitelisted_step(self):
        for step, expected in (("create", "获取二维码"), ("poll", "查询扫码结果"),
                               ("callback", "登录回调"), ("verify", "会话核验"),
                               ("save", "本机保存")):
            with self.subTest(step=step):
                _api, widget = self.make(state("error", ok=False, phone_confirmed=True,
                    failure_step=step, reason="save_failed", message="private-token"))
                self.assertIn("手机已确认登录", widget.message.text())
                self.assertIn(expected + "阶段未完成", widget.message.text())
                self.assertNotIn("private-", widget.message.text())
                self.assertFalse(widget.timer.isActive())
        self.saved.assert_not_called()

    def test_optional_failure_fields_are_strict_and_never_echo_unknown_values(self):
        for fields in ({"phone_confirmed": 1}, {"phone_confirmed": "private-token"},
                       {"failure_step": "private-token"}, {"failure_step": {"private": "cookie"}}):
            with self.subTest(fields=fields):
                _api, widget = self.make(state("error", ok=False, **fields))
                self.assertNotIn("private-", widget.message.text())
                self.assertNotIn("手机已确认", widget.message.text())
                self.assertFalse(widget.timer.isActive())
        self.saved.assert_not_called()

    def test_unknown_error_reason_is_never_displayed(self):
        for reason in ("private-token", {"value": "private-cookie"}):
            _api, widget = self.make(state("error", ok=False, reason=reason))
            self.assertEqual(widget.message.text(), "二维码登录未能完成，请刷新重试。")
        self.saved.assert_not_called()

    def test_login_messages_do_not_claim_task_verification(self):
        api, widget = self.make()
        api.responses[PREFIX + "/poll"] = state("verifying")
        widget.poll()
        self.assertEqual(widget.message.text(), "正在核验扫码登录会话…")
        api.responses[PREFIX + "/poll"] = state("success")
        widget.poll()
        self.assertEqual(widget.message.text(), "电脑账号登录成功，已保存；手机任务会话仍需另行登录。")

    def test_scanner_change_or_foreign_poll_handle_fails_closed(self):
        for change in ({"scanner": "douyin"}, {"login_id": OTHER}):
            api, widget = self.make()
            api.responses[PREFIX + "/poll"] = state("scanned", **change)
            widget.poll()
            self.assertEqual(widget._stage, "error")
            self.assertFalse(widget.timer.isActive())
        self.saved.assert_not_called()

    def test_widget_close_event_calls_cleanup(self):
        api, widget = self.make()
        widget.close()
        self.assertTrue(widget._closed)
        self.assertFalse(widget.timer.isActive())
        self.assertEqual(self.paths(api), ["/start", "/cancel"])

    def test_pause_cancels_and_start_can_resume_without_reusing_old_qr(self):
        api, widget = self.make()
        widget.pause()
        self.assertFalse(widget._closed)
        self.assertFalse(widget.timer.isActive())
        self.assertEqual(widget._stage, "cancelled")
        api.responses[PREFIX + "/start"] = state(login_id=OTHER)
        widget.start()
        self.assertEqual(self.paths(api), ["/start", "/cancel", "/start"])
        self.assertEqual(widget._login_id, OTHER)
        self.assertTrue(widget.timer.isActive())

    def test_resume_waits_for_pending_pause_cancel(self):
        api, widget = self.make()
        api.hold = True
        widget.pause()
        widget.start()
        self.assertEqual(self.paths(api), ["/start", "/cancel"])
        api.reply(state("cancelled"))
        self.assertEqual(self.paths(api), ["/start", "/cancel", "/start"])
        api.reply(state(login_id=OTHER))
        self.assertEqual(widget._login_id, OTHER)
        self.assertTrue(widget.timer.isActive())

    def test_pause_before_start_returns_cancels_late_login_and_can_retry(self):
        api, widget = self.make(hold=True)
        widget.pause()
        self.assertFalse(widget._closed)
        api.reply(state())
        self.assertEqual(self.paths(api), ["/start", "/cancel"])
        widget.start()
        self.assertEqual(self.paths(api), ["/start", "/cancel", "/start"])
        api.reply(state("cancelled"))
        api.reply(state(login_id=OTHER))
        self.assertTrue(widget.timer.isActive())


if __name__ == "__main__":
    unittest.main()
