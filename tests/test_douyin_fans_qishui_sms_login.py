"""Synthetic native SMS authentication; no real message, account or network."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import core, qishui, qishui_login as login
from modules.douyin_fans import qishui_sms_login as sms

PHONE = "13800000000"
CODE = "987654"
TOKEN = "synthetic-new-native-login-token"
OLD_TOKEN = "synthetic-preserved-native-token"
SUPPLEMENT = "synthetic-new-native-token-supplement"
COOKIE = "synthetic-new-native-cookie"
CSRF = "synthetic-sms-csrf"


def success(data=None):
    return {"message": "success", "data": {"error_code": 0, **(data or {})}}


class QishuiSMSLoginTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(patch.stopall)
        self.home = Path(self.temp.name) / "home"
        patch.object(core, "HOME", self.home).start()
        patch.object(core, "_BUSY", False).start()
        patch.object(login, "_AUTH_GENERATION", 0).start()
        self.clear_attempts()
        self.addCleanup(self.clear_attempts)
        login._CACHE.clear()
        self.addCleanup(login._CACHE.clear)
        self.old = self.home / "old-native-session.json"
        self.old.parent.mkdir(parents=True, exist_ok=True)
        self.device = {"device_id": "7312345678901234567", "iid": "7312345678901234568",
                       "device_platform": "iphone", "device_type": "iPhone13,3",
                       "os_version": "18.2.1", "version_code": "100218010",
                       "version_name": "21.8.0", "channel": "appstore",
                       "cdid": "synthetic-install-cdid"}
        self.old.write_text(json.dumps({"format": qishui.SESSION_FORMAT, "services": {
            host: {"headers": {"x-tt-token": OLD_TOKEN, **(
                    {"x-common-params-v2": urlencode(self.device)}
                    if host == qishui.API_HOST else {})},
                   "cookies": [], "common_params": {}}
            for host in (qishui.API_HOST, qishui.TASK_HOST)}}), encoding="utf-8")
        self.config = {**core.DEFAULT_CONFIG, "provider": "qishui",
            "qishui_artist_id": "11", "qishui_anchor_uid": "22", "qishui_room_id": "0",
            "qishui_session_file": str(self.old), "qishui_execution_enabled": True}
        core._write_json(self.home / "config.json", self.config)
        self.journal = self.home / "qishui_jobs" / "old-comment.json"
        self.journal.parent.mkdir(parents=True, exist_ok=True)
        self.journal.write_bytes(b'{"status":"comment_ambiguous","intent":"preserved"}')
        self.reservation = self.journal.parent / "reserved.intent"
        self.reservation.write_bytes(b"permanent-same-song-same-text-reservation")
        self.protected = {path: path.read_bytes() for path in (self.old, self.journal, self.reservation)}
        self.requests = []
        self.send_status = 200
        self.send_body = success()
        self.send_headers = {"set-cookie": "passport_csrf_token=" + CSRF + "; Domain=.qishui.com; Path=/; Secure"}
        self.confirm_status = 200
        self.confirm_body = success({"user_id": "synthetic-private-account"})
        self.confirm_headers = {"x-tt-token": TOKEN, "x-tt-token-supplement": SUPPLEMENT,
            "set-cookie": "sessionid=" + COOKIE + "; Domain=.qishui.com; Path=/; Secure; HttpOnly"}
        self.settings = {"status_code": 0, "luna_user_settings": {}}
        self.agw_login = "1"
        self.artist = {"status_code": 0, "artist_info": {"id": "11",
            "name": "Synthetic artist", "user": {"id": "22"}}}
        self.task_status = 200
        self.task_error = None
        self.task_age = 0
        self.on_send = self.on_confirm = self.on_settings = self.on_task = None
        self.transport = httpx.MockTransport(self.handler)

    @staticmethod
    def clear_attempts():
        with sms._LOCK:
            for attempt in sms._ATTEMPTS.values():
                attempt.pending = False
                sms._close(attempt)
            sms._ATTEMPTS.clear()
            sms._NEXT_SEND_AT = 0.0

    def handler(self, request):
        self.requests.append(request)
        if request.url.path in (sms._SEND, sms._CONFIRM):
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.url.host, qishui.API_HOST)
            self.assertEqual(dict(request.url.params), {**sms._PARAMS, **self.device})
            self.assertEqual(request.url.params["aid"], "8478")
            self.assertEqual(request.url.params["app_name"], "luna")
            # The pinned client's own device context is reused, never invented.
            self.assertEqual(request.url.params["device_id"], self.device["device_id"])
            self.assertEqual(request.url.params["device_platform"],
                             self.device["device_platform"])
            self.assertNotIn("x-tt-token", request.headers)
            self.assertNotIn(OLD_TOKEN, str(request.headers))
            raw = request.read()
            self.assertEqual(request.headers["content-type"], "application/x-www-form-urlencoded")
            self.assertEqual(request.headers["x-ss-stub"], hashlib.md5(raw).hexdigest().upper())
            form = parse_qs(raw.decode("ascii"))
            if request.url.path == sms._SEND:
                self.assertNotIn("cookie", request.headers)
                self.assertEqual(form, {"mobile": ["+86" + PHONE], "type": [sms._mix("24")],
                    "mix_mode": ["1"], "auto_read": ["0"], "unbind_exist": ["35"],
                    "is_from_iesaccountsaas": ["1"], "account_sdk_source": ["app"]})
                if self.on_send:
                    self.on_send(request)
                return httpx.Response(self.send_status, json=self.send_body, headers=self.send_headers)
            self.assertEqual(request.headers["x-tt-passport-csrf-token"], CSRF)
            self.assertEqual(form, {"mobile": [sms._mix("+86" + PHONE)], "code": [sms._mix(CODE)],
                "mix_mode": ["1"], "user_api_need_combine": ["0"], "is_vcd_multi_account": ["0"],
                "is_from_iesaccountsaas": ["1"], "account_sdk_source": ["app"]})
            if self.on_confirm:
                self.on_confirm(request)
            return httpx.Response(self.confirm_status, json=self.confirm_body, headers=self.confirm_headers)
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.headers["x-tt-token"], TOKEN)
        self.assertEqual(request.headers["x-tt-token-supplement"], SUPPLEMENT)
        if request.url.host == qishui.API_HOST:
            self.assertIn("sessionid=" + COOKIE, request.headers.get("cookie", ""))
            if request.url.path == "/luna/user/settings":
                if self.on_settings:
                    self.on_settings(request)
                return httpx.Response(200, json=self.settings, headers={"x-tt-agw-login": self.agw_login})
            if request.url.path == "/passport/token/beat/v2/":
                return httpx.Response(200, json={"message": "error", "data": {
                    "error_code": 401, "error_name": "session_expired"}})
            self.assertEqual(request.url.path, "/luna/artists/11/info")
            return httpx.Response(200, json=self.artist)
        self.assertEqual(request.url.host, qishui.TASK_HOST)
        self.assertEqual(request.url.path, "/webcast/fansclub/homepage/")
        self.assertNotIn("cookie", request.headers)
        self.assertEqual(request.url.params["source"], "12")
        self.assertEqual(request.url.params["object_id"], "11")
        self.assertEqual(request.url.params["anchor_id"], "22")
        if self.on_task:
            self.on_task(request)
        now = datetime.now(timezone.utc) - timedelta(seconds=self.task_age)
        body = self.task_error or {"status_code": 0, "extra": {"now": int(now.timestamp() * 1000)},
            "data": {"extra": {"artist_id": "11"}, "club_info": {"anchor_id": "22"},
                "user_task": {"items": []}}}
        return httpx.Response(self.task_status, json=body)

    def send(self):
        result = sms.send({"phone": PHONE}, transport=self.transport)
        self.assert_safe(result)
        return result

    def confirm(self, attempt):
        result = sms.confirm({"login_id": attempt["login_id"], "code": CODE}, transport=self.transport)
        self.assert_safe(result)
        return result

    def saved_files(self):
        return list((self.home / "qishui_sessions").glob("*.json"))

    def assert_safe(self, result):
        self.assertIs(type(result["ok"]), bool)
        self.assertIs(type(result["session_saved"]), bool)
        self.assertIs(type(result["retry_after_seconds"]), int)
        public = json.dumps(result, ensure_ascii=False)
        for secret in (PHONE, "+86" + PHONE, CODE, TOKEN, OLD_TOKEN, SUPPLEMENT, COOKIE, CSRF,
                       sms._mix(CODE), sms._mix("+86" + PHONE), str(self.home), "synthetic-private-account"):
            self.assertNotIn(secret, public)
        self.assertNotIn("phone", result)
        self.assertNotIn("code", result)
        self.assertNotIn("token", result)
        self.assertNotIn("session_file", result)
        if "failure_step" in result:
            self.assertIn(result["failure_step"], {"", "send", "confirm", "verify", "save"})
        if "http_status" in result:
            self.assertIs(type(result["http_status"]), int)
            self.assertTrue(100 <= result["http_status"] <= 599)
        if "business_code" in result:
            self.assertIs(type(result["business_code"]), int)
            self.assertTrue(-(2**31) <= result["business_code"] < 2**31)

    def assert_protected(self):
        self.assertEqual({path: path.read_bytes() for path in self.protected}, self.protected)

    def assert_not_saved(self):
        self.assertEqual(self.saved_files(), [])
        self.assertEqual(core.load_config()["qishui_session_file"], str(self.old))
        self.assert_protected()

    def test_mix_matches_official_xor5_hex_encoding(self):
        self.assertEqual(sms._mix("24"), "3731")
        self.assertEqual(sms._mix("123456"), "343736313033")
        self.assertEqual(sms._mix("+86"), "2e3d33")

    def test_invalid_send_payloads_never_open_client_or_send(self):
        for body in (None, [], {}, {"phone": 13800000000}, {"phone": ""},
                     {"phone": "+86" + PHONE}, {"phone": PHONE + "1"},
                     {"phone": "12800000000"}, {"phone": PHONE, "code": CODE}):
            with self.subTest(body=body), patch.object(sms.httpx, "Client") as client:
                result = sms.send(body, transport=self.transport)
                self.assertEqual(result["reason"], "invalid_request")
                self.assert_safe(result)
                client.assert_not_called()
        self.assertEqual(self.requests, [])
        self.assert_not_saved()

    def test_send_uses_isolated_native_shape_and_does_not_save_or_dispatch(self):
        with patch.object(core, "start") as start:
            result = self.send()
        self.assertEqual(result["stage"], "code_sent")
        self.assertTrue(result["ok"])
        self.assertFalse(result["session_saved"])
        self.assertRegex(result["login_id"], r"^[a-f0-9]{32}$")
        self.assertGreater(result["retry_after_seconds"], 0)
        self.assertLessEqual(result["retry_after_seconds"], sms._SEND_INTERVAL)
        self.assertEqual([request.url.path for request in self.requests], [sms._SEND])
        start.assert_not_called()
        self.assert_not_saved()

    def test_second_send_is_rate_limited_without_network(self):
        self.send()
        result = self.send()
        self.assertEqual(result["reason"], "rate_limited")
        self.assertFalse(result["ok"])
        self.assertEqual(len(self.requests), 1)
        self.assert_not_saved()

    def test_explicit_new_send_after_cooldown_cancels_previous_challenge(self):
        first = self.send()
        sms._NEXT_SEND_AT = 0.0
        second = self.send()
        self.assertNotEqual(first["login_id"], second["login_id"])
        self.assertEqual(sms._ATTEMPTS[first["login_id"]].stage, "cancelled")
        count = len(self.requests)
        self.assertEqual(self.confirm(first)["stage"], "cancelled")
        self.assertEqual(len(self.requests), count)
        self.assert_not_saved()

    def test_send_http_failure_has_no_retry_and_still_enforces_cooldown(self):
        for status in (429, 500):
            with self.subTest(status=status):
                self.clear_attempts()
                self.requests.clear()
                self.send_status = status
                result = self.send()
                self.assertFalse(result["ok"])
                self.assertEqual(result["stage"], "error")
                self.assertEqual(result["reason"], "rate_limited" if status == 429 else "request_failed")
                self.assertEqual(len(self.requests), 1)
                self.assertEqual(self.send()["reason"], "rate_limited")
                self.assertEqual(len(self.requests), 1)
                self.assert_not_saved()

    def test_send_transport_failure_is_not_retried(self):
        calls = []
        def fail(request):
            calls.append(request)
            raise httpx.ReadTimeout("private transport " + PHONE + TOKEN, request=request)
        result = sms.send({"phone": PHONE}, transport=httpx.MockTransport(fail))
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["reason"], "request_failed")
        self.assert_safe(result)
        self.assert_not_saved()

    def test_numeric_failure_diagnostics_do_not_persist_response_secrets(self):
        private = PHONE + "/" + CODE + "/" + TOKEN + "/" + str(self.home)
        for action in ("send", "confirm"):
            for status, business in ((200, 16), (503, None)):
                with self.subTest(action=action, status=status):
                    self.clear_attempts()
                    self.send_status, self.send_body = 200, success()
                    self.confirm_status, self.confirm_body = 200, success()
                    body = {"message": "error", "data": {"error_code": business or 0,
                        "description": private, "token": TOKEN, "phone": PHONE, "code": CODE}}
                    if action == "send":
                        self.send_status, self.send_body = status, body
                        result = self.send()
                    else:
                        attempt = self.send()
                        self.confirm_status, self.confirm_body = status, body
                        result = self.confirm(attempt)
                    self.assertEqual(result["stage"], "error")
                    self.assertEqual(result["failure_step"], action)
                    self.assertEqual(result["http_status"], status)
                    if business is not None:
                        self.assertEqual(result["business_code"], business)
                    else:
                        self.assertNotIn("business_code", result)
                    path = self.home / "qishui-sms-last-failure.local.json"
                    record = json.loads(path.read_text(encoding="utf-8"))
                    self.assertEqual(set(record), {"reason", "failure_step", "http_status",
                        "observed_at"} | ({"business_code"} if business is not None else set()))
                    self.assertEqual(record["http_status"], status)
                    self.assertEqual(record["failure_step"], action)
                    self.assertEqual(record["reason"], "request_failed")
                    self.assertIsNotNone(datetime.fromisoformat(record["observed_at"]).tzinfo)
                    for secret in (PHONE, CODE, TOKEN, private, str(self.home), sms._mix(CODE)):
                        self.assertNotIn(secret, path.read_text(encoding="utf-8"))
                    self.assert_not_saved()

    def test_diagnostic_codes_are_strictly_bounded_integers(self):
        for http_status, business in ((True, True), ("503", PHONE), (999, 2**40), (99, -(2**40))):
            failure = sms._Failure(http_status=http_status, business_code=business, failure_step=TOKEN)
            self.assertIsNone(failure.http_status)
            self.assertIsNone(failure.business_code)
            self.assertEqual(failure.failure_step, "")

    def test_send_business_errors_and_verification_do_not_save(self):
        for body, reason in (({"message": "error", "data": {"error_code": 7, "description": PHONE}}, "request_failed"),
                (success({"need_verify": True}), "verification_required"),
                (success({"error_code": 2046}), "verification_required"),
                (success({"error_code": False}), "request_failed"),
                ({"message": "success", "data": []}, "invalid_response")):
            with self.subTest(reason=reason):
                self.clear_attempts()
                self.send_body = body
                result = self.send()
                self.assertEqual(result["reason"], reason)
                self.assert_not_saved()

    def test_busy_or_missing_target_never_sends(self):
        with patch.object(core, "_BUSY", True):
            self.assertEqual(self.send()["reason"], "busy")
        core.save_config({"provider": "douyin"})
        self.assertEqual(self.send()["reason"], "configuration_required")
        self.assertEqual(self.requests, [])
        self.assert_not_saved()

    def test_official_did_empty_is_specific_and_does_not_retry_or_save(self):
        for code, reason in ((2156, "device_context_required"), ("2156", "request_failed")):
            with self.subTest(code_type=type(code).__name__):
                self.clear_attempts()
                self.requests.clear()
                self.send_body = {"message": "error", "data": {"error_code": code,
                    "description": PHONE + CODE + TOKEN}}
                result = self.send()
                self.assertEqual(result["reason"], reason)
                self.assertEqual(result["stage"], "error")
                self.assertEqual(len(self.requests), 1)
                self.assertEqual(sms._ATTEMPTS[result["login_id"]].mobile, "")
                self.assert_not_saved()

    def test_confirm_verifies_native_api_artist_and_current_task_before_save(self):
        attempt = self.send()
        with patch.object(core, "start") as start:
            result = self.confirm(attempt)
        self.assertEqual(result["stage"], "success")
        self.assertTrue(result["session_saved"])
        self.assertTrue(result["connection"]["connected"])
        self.assertTrue(result["connection"]["api_available"])
        self.assertTrue(result["connection"]["tasks_available"])
        self.assertFalse(result["connection"]["identity_verified"])
        self.assertEqual([request.url.path for request in self.requests], [sms._SEND, sms._CONFIRM,
            "/luna/user/settings", "/luna/artists/11/info", "/webcast/fansclub/homepage/"])
        stored = self.saved_files()
        self.assertEqual(len(stored), 1)
        saved = json.loads(stored[0].read_text(encoding="utf-8"))
        self.assertEqual(set(saved["services"]), {qishui.API_HOST, qishui.TASK_HOST})
        self.assertEqual(saved["services"][qishui.API_HOST]["headers"]["x-tt-token"], TOKEN)
        self.assertEqual(saved["services"][qishui.TASK_HOST]["headers"]["x-tt-token"], TOKEN)
        self.assertEqual(saved["services"][qishui.TASK_HOST]["cookies"], [])
        self.assertNotIn(OLD_TOKEN, stored[0].read_text(encoding="utf-8"))
        config = core.load_config()
        self.assertEqual(config["qishui_session_file"], str(stored[0].resolve()))
        self.assertFalse(config["qishui_execution_enabled"])
        self.assertEqual(login.status()["stage"], "connected")
        self.assertEqual(login.status()["session_kind"], "native")
        self.assertTrue(sms._ATTEMPTS[attempt["login_id"]].closed)
        self.assertEqual(sms._ATTEMPTS[attempt["login_id"]].mobile, "")
        self.assert_protected()
        start.assert_not_called()

    def test_successful_confirmation_is_idempotent_and_does_not_resend(self):
        attempt = self.send()
        first = self.confirm(attempt)
        count = len(self.requests)
        second = self.confirm(attempt)
        self.assertEqual(second, first)
        self.assertEqual(len(self.requests), count)
        self.assertEqual(len(self.saved_files()), 1)

    def test_saved_success_is_not_current_after_configuration_changes(self):
        attempt = self.send()
        self.assertEqual(self.confirm(attempt)["stage"], "success")
        core.save_config({"qishui_artist_id": "99"})
        count = len(self.requests)
        result = self.confirm(attempt)
        self.assertEqual(result["reason"], "context_changed")
        self.assertFalse(result["session_saved"])
        self.assertEqual(len(self.requests), count)
        self.assert_protected()

    def test_invalid_confirm_payloads_never_request_or_use_a_code(self):
        attempt = self.send()
        before = len(self.requests)
        for body in (None, [], {}, {"login_id": attempt["login_id"]},
                {"login_id": "bad", "code": CODE}, {"login_id": attempt["login_id"], "code": 987654},
                {"login_id": attempt["login_id"], "code": "abc123"},
                {"login_id": attempt["login_id"], "code": "123"},
                {"login_id": attempt["login_id"], "code": CODE, "phone": PHONE}):
            with self.subTest(body=body):
                result = sms.confirm(body, transport=self.transport)
                self.assertEqual(result["reason"], "invalid_request")
                self.assert_safe(result)
        self.assertEqual(len(self.requests), before)
        self.assert_not_saved()

    def test_confirmation_needs_fresh_native_response_header_not_body_or_pc_cookie(self):
        variants = ({}, {"x-tt-token-supplement": SUPPLEMENT},
                    {"x-tt-token": CODE}, {"x-tt-token": "+86" + PHONE},
                    {"x-tt-token": sms._mix(CODE)}, {"x-tt-token": sms._mix("+86" + PHONE)})
        for headers in variants:
            with self.subTest(headers=list(headers)):
                self.clear_attempts()
                self.requests.clear()
                attempt = self.send()
                self.confirm_body = success({"token": TOKEN, "my_info": {"id": "private"}})
                self.confirm_headers = {**headers, "set-cookie": "sessionid=pc-cookie; Domain=.qishui.com; Path=/"}
                result = self.confirm(attempt)
                self.assertEqual(result["reason"], "session_unavailable")
                self.assertEqual([request.url.path for request in self.requests], [sms._SEND, sms._CONFIRM])
                self.assert_not_saved()

    def test_confirmation_http_and_business_failure_do_not_adopt_token_or_retry(self):
        cases = ((500, success(), "request_failed"),
                 (200, success({"error_code": 7}), "request_failed"),
                 (200, success({"error_code": 2046}), "verification_required"),
                 (200, success({"captcha": {"detail": TOKEN}}), "verification_required"),
                 (200, {"message": "success", "data": []}, "invalid_response"))
        for status, body, reason in cases:
            with self.subTest(status=status, reason=reason):
                self.clear_attempts()
                self.requests.clear()
                attempt = self.send()
                self.confirm_status, self.confirm_body = status, body
                result = self.confirm(attempt)
                self.assertEqual(result["reason"], reason)
                before = len(self.requests)
                repeated = self.confirm(attempt)
                self.assertFalse(repeated["session_saved"])
                self.assertEqual(len(self.requests), before)
                self.assert_not_saved()

    def test_official_settings_login_flag_is_required(self):
        attempt = self.send()
        self.agw_login = "0"
        result = self.confirm(attempt)
        self.assertEqual(result["reason"], "session_unavailable")
        self.assertNotIn("/webcast/fansclub/homepage/", [request.url.path for request in self.requests])
        self.assert_not_saved()

    def test_target_artist_mismatch_cannot_save(self):
        attempt = self.send()
        self.artist["artist_info"]["user"]["id"] = "99"
        result = self.confirm(attempt)
        self.assertEqual(result["reason"], "session_unavailable")
        self.assertNotIn("/webcast/fansclub/homepage/", [request.url.path for request in self.requests])
        self.assert_not_saved()

    def test_task_unlogged_or_stale_receipt_cannot_save(self):
        for error, age in (({"status_code": 20003, "data": {"message": "User doesn't login",
                "prompts": "请登录后进入直播间"}}, 0), (None, 901)):
            with self.subTest(unlogged=error is not None):
                self.clear_attempts()
                attempt = self.send()
                self.task_error, self.task_age = error, age
                result = self.confirm(attempt)
                self.assertEqual(result["reason"], "session_unavailable")
                self.assert_not_saved()

    def test_pc_only_or_truthy_verification_receipts_cannot_save(self):
        variants = [login._result(stage="pc_connected", configured=True, api=True, tasks=False, connected=True),
                    {"stage": "connected", "ok": 1, "connected": True,
                        "api_available": True, "tasks_available": True}]
        for checked in variants:
            with self.subTest(stage=checked["stage"]):
                self.clear_attempts()
                attempt = self.send()
                with patch.object(login, "_check", return_value=checked):
                    result = self.confirm(attempt)
                self.assertEqual(result["reason"], "session_unavailable")
                self.assert_not_saved()

    def test_cancel_clears_phone_jar_and_prevents_confirmation(self):
        attempt = self.send()
        result = sms.cancel({"login_id": attempt["login_id"]})
        self.assertEqual(result["stage"], "cancelled")
        self.assert_safe(result)
        state = sms._ATTEMPTS[attempt["login_id"]]
        self.assertEqual(state.mobile, "")
        self.assertTrue(state.closed)
        self.assertEqual(list(state.client.cookies.jar), [])
        count = len(self.requests)
        self.assertEqual(self.confirm(attempt)["stage"], "cancelled")
        self.assertEqual(len(self.requests), count)
        self.assert_not_saved()

    def test_expired_code_is_never_submitted(self):
        attempt = self.send()
        sms._ATTEMPTS[attempt["login_id"]].born -= sms._TTL + 1
        before = len(self.requests)
        result = self.confirm(attempt)
        self.assertEqual(result["stage"], "expired")
        self.assertEqual(len(self.requests), before)
        self.assert_not_saved()

    def test_context_change_before_confirm_prevents_network(self):
        attempt = self.send()
        core.save_config({"qishui_artist_id": "99"})
        before = len(self.requests)
        self.assertEqual(self.confirm(attempt)["reason"], "context_changed")
        self.assertEqual(len(self.requests), before)
        self.assert_not_saved()

    def test_context_change_during_send_discards_delayed_code_receipt(self):
        self.on_send = lambda request: core.save_config({"qishui_artist_id": "99"})
        result = self.send()
        self.assertEqual(result["reason"], "context_changed")
        self.assertTrue(sms._ATTEMPTS[result["login_id"]].closed)
        self.assert_not_saved()

    def test_context_change_during_confirm_prevents_native_verification(self):
        attempt = self.send()
        self.on_confirm = lambda request: core.save_config({"qishui_artist_id": "99"})
        self.assertEqual(self.confirm(attempt)["reason"], "context_changed")
        self.assertEqual([request.url.path for request in self.requests], [sms._SEND, sms._CONFIRM])
        self.assert_not_saved()

    def test_context_change_during_independent_check_cannot_commit(self):
        attempt = self.send()
        self.on_task = lambda request: core.save_config({"qishui_artist_id": "99"})
        self.assertEqual(self.confirm(attempt)["reason"], "context_changed")
        self.assert_not_saved()

    def test_busy_at_save_does_not_replace_connection(self):
        attempt = self.send()
        self.on_task = lambda request: setattr(core, "_BUSY", True)
        result = self.confirm(attempt)
        self.assertEqual(result["reason"], "busy")
        self.assert_not_saved()

    def test_repeated_confirm_while_first_is_pending_never_posts_again(self):
        attempt = self.send()
        observed = []
        self.on_confirm = lambda request: observed.append(self.confirm(attempt))
        result = self.confirm(attempt)
        self.assertEqual(result["stage"], "success")
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0]["reason"], "busy")
        self.assertEqual(sum(request.url.path == sms._CONFIRM for request in self.requests), 1)

    def test_cancel_during_delayed_send_discards_late_response(self):
        observed = []
        def cancel_send(request):
            identifier = next(iter(sms._ATTEMPTS))
            observed.append(sms.cancel({"login_id": identifier}))
        self.on_send = cancel_send
        result = self.send()
        self.assertEqual(result["stage"], "cancelled")
        self.assertEqual(observed[0]["stage"], "cancelled")
        self.assertTrue(sms._ATTEMPTS[result["login_id"]].closed)
        self.assert_not_saved()

    def test_expiry_during_delayed_send_discards_late_response(self):
        def expire(request):
            sms._ATTEMPTS[next(iter(sms._ATTEMPTS))].born -= sms._TTL + 1
        self.on_send = expire
        result = self.send()
        self.assertEqual(result["stage"], "expired")
        self.assertFalse(result["session_saved"])
        self.assert_not_saved()

    def test_cancel_during_delayed_confirm_discards_late_credentials(self):
        attempt = self.send()
        self.on_confirm = lambda request: sms.cancel({"login_id": attempt["login_id"]})
        result = self.confirm(attempt)
        self.assertEqual(result["stage"], "cancelled")
        self.assertEqual([request.url.path for request in self.requests], [sms._SEND, sms._CONFIRM])
        self.assert_not_saved()

    def test_expiry_during_delayed_confirm_discards_late_credentials(self):
        attempt = self.send()
        def expire(request):
            sms._ATTEMPTS[attempt["login_id"]].born -= sms._TTL + 1
        self.on_confirm = expire
        result = self.confirm(attempt)
        self.assertEqual(result["stage"], "expired")
        self.assertEqual([request.url.path for request in self.requests], [sms._SEND, sms._CONFIRM])
        self.assert_not_saved()

    def test_local_save_failure_removes_new_file_and_preserves_old_state(self):
        attempt = self.send()
        with patch.object(core, "save_config", side_effect=OSError("private " + TOKEN + str(self.home))):
            result = self.confirm(attempt)
        self.assertEqual(result["reason"], "save_failed")
        self.assert_not_saved()


if __name__ == "__main__":
    unittest.main()
