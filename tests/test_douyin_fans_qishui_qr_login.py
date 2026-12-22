"""Synthetic QR login contract tests; never use real accounts or networking."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import core, qishui, qishui_login as login
from modules.douyin_fans import qishui_qr_login as qr

TOKEN = "synthetic-qrcode-poll-secret"
SCAN_TOKEN = "synthetic-scan-secret"
CSRF = "synthetic-csrf-secret"
COOKIE = "synthetic-pc-session-secret"
ROTATED_COOKIE = "synthetic-rotated-pc-session-secret"
UID = "987654321012345678"


def success(data):
    return {"message": "success", "data": data}


def pc_document():
    return {"format": qishui.SESSION_FORMAT, "services": {qishui.PC_API_HOST: {
        "headers": {"accept": "application/json"}, "common_params": {},
        "cookies": [{"domain": ".qishui.com", "path": "/",
                     "name": "sessionid", "value": COOKIE}]}}}


class QishuiQrLoginTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name) / "private-home"
        self.addCleanup(patch.stopall)
        patch.object(core, "HOME", self.home).start()
        patch.object(core, "_BUSY", False).start()
        self.clear_attempts()
        self.addCleanup(self.clear_attempts)
        login._CACHE.clear()
        self.addCleanup(login._CACHE.clear)
        self.config = {**core.DEFAULT_CONFIG, "provider": "qishui",
            "qishui_artist_id": "", "qishui_anchor_uid": "",
            "qishui_execution_enabled": True}
        core._write_json(self.home / "config.json", self.config)
        self.requests = []
        self.create_data = {"error_code": 0, "token": TOKEN,
            "qrcode_index_url": "https://bff-pc.qishui.com/ucenter_web/app/sdk-next?token=" + SCAN_TOKEN,
            "qrcode": "server-image-is-not-trusted-as-the-official-scan-target",
            "is_frontier": False, "expire_time": 1999999999}
        self.poll_data = {"error_code": 0, "status": "new"}
        self.account = success({"error_code": 0, "user_id": int(UID),
                                "name": "synthetic-private-account"})
        self.create_status = 200
        self.poll_status = 200
        self.account_status = 200
        self.account_headers = {}
        self.issue_session = False
        self.allow_no_session = False
        self.on_create = None
        self.on_poll = None
        self.on_account = None
        self.redirect_responses = {}
        self.transport = httpx.MockTransport(self.handler)

    @staticmethod
    def clear_attempts():
        with qr._LOCK:
            for attempt in qr._ATTEMPTS.values():
                attempt.pending = False
                qr._close(attempt)
            qr._ATTEMPTS.clear()

    def handler(self, request):
        self.requests.append(request)
        if request.url.path == qr._CREATE:
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.host, qishui.PC_API_HOST)
            self.assertNotIn("cookie", request.headers)
            self.assertNotIn("x-tt-token", request.headers)
            for key, value in login.PC_PASSPORT_PARAMS.items():
                self.assertEqual(request.url.params[key], value)
            self.assertEqual(request.url.params["next"], qr._NEXT)
            self.assertEqual(request.url.params["need_logo"], "false")
            self.assertNotIn("device_id", request.url.params)
            self.assertNotIn("install_id", request.url.params)
            if self.on_create:
                self.on_create(request)
            return httpx.Response(self.create_status, json=success(self.create_data),
                headers={"set-cookie": "passport_csrf_token=" + CSRF + "; Domain=.qishui.com; Path=/; Secure"})
        if request.url.path == qr._POLL:
            self.assertEqual(request.url.host, qishui.PC_API_HOST)
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.headers["x-tt-passport-csrf-token"], CSRF)
            body = request.read()
            self.assertEqual(request.headers["x-ss-stub"], hashlib.md5(body).hexdigest().upper())
            self.assertEqual(request.headers["content-type"], "application/x-www-form-urlencoded")
            self.assertEqual(parse_qs(body.decode()), {"need_logo": ["false"],
                "need_short_url": ["false"], "is_frontier": [str(self.create_data.get("is_frontier", False)).lower()],
                "token": [TOKEN], "is_new_login": ["1"], "next": [qr._NEXT]})
            if self.on_poll:
                self.on_poll(request)
            headers = ({"set-cookie": "sessionid=" + COOKIE + "; Domain=.qishui.com; Path=/; Secure; HttpOnly"}
                       if self.issue_session else {})
            return httpx.Response(self.poll_status, json=success(self.poll_data), headers=headers)
        if request.url.path == "/passport/account/info/v2/":
            self.assertEqual(request.url.host, qishui.PC_API_HOST)
            self.assertEqual(request.method, "GET")
            if not self.allow_no_session:
                self.assertIn("sessionid=" + COOKIE, request.headers.get("cookie", ""))
            self.assertNotIn("x-tt-token", request.headers)
            self.assertEqual(request.url.params["aid"], "386088")
            self.assertEqual(request.url.params["device_platform"], "PC")
            if self.on_account:
                self.on_account(request)
            return httpx.Response(self.account_status, json=self.account, headers=self.account_headers)
        if request.url.path in self.redirect_responses:
            status, headers = self.redirect_responses[request.url.path]
            return httpx.Response(status, headers=headers, content=b"private callback body must not be displayed")
        self.fail("Unexpected network target: " + request.url.host + request.url.path)

    def start(self):
        result = qr.start({}, transport=self.transport)
        self.assert_safe(result)
        return result

    def confirm(self, attempt=None):
        attempt = attempt or self.start()
        self.poll_data = {"status": "confirmed", "error_code": 0}
        self.issue_session = True
        result = qr.poll({"login_id": attempt["login_id"]})
        self.assert_safe(result)
        return result

    def assert_safe(self, result):
        if result.get("scanner") == "qishui":
            self.assertIs(type(result["phone_confirmed"]), bool)
            self.assertIn(result["failure_step"], {"", "create", "poll", "callback", "verify", "save"})
            if result["stage"] != "error":
                self.assertEqual(result["failure_step"], "")
            if result["stage"] != "success":
                self.assertNotIn("connection", result)
        public = json.dumps(result, ensure_ascii=False)
        for secret in (TOKEN, SCAN_TOKEN, CSRF, COOKIE, ROTATED_COOKIE, UID,
                       "synthetic-private-account", str(self.home),
                       "private callback body"):
            self.assertNotIn(secret, public)
        self.assertNotIn("cookie", result)
        self.assertNotIn("token", result)
        self.assertNotIn("session_file", result)

    def saved_files(self):
        return list((self.home / "qishui_sessions").glob("*.json"))

    def test_start_uses_real_http_shape_and_renders_png(self):
        self.assertEqual(qr._NEXT, "https://api.qishui.com")
        result = self.start()
        self.assertTrue(result["ok"])
        self.assertEqual(result["stage"], "waiting")
        self.assertEqual(result["scanner"], "qishui")
        self.assertRegex(result["login_id"], r"^[0-9a-f]{32}$")
        self.assertTrue(result["qr_image"].startswith("data:image/png;base64,iVBOR"))
        self.assertFalse(result["session_saved"])
        self.assertFalse(result["phone_confirmed"])
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.saved_files(), [])

    def test_poll_form_md5_csrf_and_throttling(self):
        attempt = self.start()
        first = qr.poll({"login_id": attempt["login_id"]})
        second = qr.poll({"login_id": attempt["login_id"]})
        self.assertEqual(first["stage"], "waiting")
        self.assertEqual(second["stage"], "waiting")
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(second["poll_after_ms"], 2000)
        self.assert_safe(first)
        self.assert_safe(second)

    def test_transient_http_error_keeps_challenge_and_later_confirmation_can_succeed(self):
        attempt = self.start()
        self.issue_session = True
        self.poll_data = {"status": "confirmed", "private_body": TOKEN + COOKIE}
        self.poll_status = 503
        with patch.object(qr, "_POLL_SECONDS", 0):
            temporary = qr.poll({"login_id": attempt["login_id"]})
            self.assertEqual(temporary["stage"], "waiting")
            self.assertFalse(temporary["phone_confirmed"])
            self.assertFalse(temporary["session_saved"])
            self.assertEqual(temporary["failure_step"], "")
            self.assertEqual(qr._ATTEMPTS[attempt["login_id"]].transient_poll_failures, 1)
            self.assert_safe(temporary)

            # The transient response body claimed confirmation, but is ignored;
            # only a fresh HTTP 200 business-success response can advance state.
            self.poll_status = 200
            self.poll_data = {"status": "confirmed", "error_code": 0}
            confirmed = qr.poll({"login_id": attempt["login_id"]})
        self.assertEqual(confirmed["stage"], "success")
        self.assertTrue(confirmed["phone_confirmed"])
        self.assertTrue(confirmed["session_saved"])
        self.assertEqual([r.url.path for r in self.requests],
            [qr._CREATE, qr._POLL, qr._POLL, "/passport/account/info/v2/"])
        self.assert_safe(confirmed)

    def test_transient_network_and_http_errors_have_a_strict_failure_budget(self):
        attempt = self.start()
        self.issue_session = True
        self.poll_data = {"status": "confirmed", "private_body": TOKEN + COOKIE}

        with patch.object(qr, "_POLL_SECONDS", 0):
            self.poll_status = 503
            first = qr.poll({"login_id": attempt["login_id"]})
            self.assertEqual(first["stage"], "waiting")

            self.on_poll = lambda request: (_ for _ in ()).throw(
                httpx.ReadTimeout("private transport detail " + TOKEN + COOKIE, request=request))
            second = qr.poll({"login_id": attempt["login_id"]})
            self.assertEqual(second["stage"], "waiting")
            self.assertFalse(second["phone_confirmed"])
            self.assertFalse(second["session_saved"])
            self.assert_safe(second)

            self.on_poll = None
            self.poll_status = 429
            third = qr.poll({"login_id": attempt["login_id"]})

        self.assertEqual(third["stage"], "error")
        self.assertEqual(third["reason"], "request_failed")
        self.assertEqual(third["failure_step"], "poll")
        self.assertTrue(third["phone_confirmed"] is False)
        self.assertFalse(third["session_saved"])
        self.assertEqual(qr._ATTEMPTS[attempt["login_id"]].transient_poll_failures,
                         qr._MAX_TRANSIENT_POLL_FAILURES)
        self.assertEqual(self.saved_files(), [])
        self.assert_safe(third)

    def test_non_transient_http_status_fails_closed_immediately(self):
        attempt = self.start()
        self.poll_status = 401
        self.poll_data = {"status": "confirmed", "private_body": TOKEN + COOKIE}
        with patch.object(qr, "_POLL_SECONDS", 0):
            result = qr.poll({"login_id": attempt["login_id"]})
        self.assertEqual(result["stage"], "error")
        self.assertEqual(result["failure_step"], "poll")
        self.assertFalse(result["phone_confirmed"])
        self.assertFalse(result["session_saved"])
        self.assertEqual(qr._ATTEMPTS[attempt["login_id"]].transient_poll_failures, 0)
        self.assertEqual(self.saved_files(), [])
        self.assert_safe(result)

    def test_server_frontier_value_is_preserved(self):
        self.create_data["is_frontier"] = True
        attempt = self.start()
        self.assertEqual(qr.poll({"login_id": attempt["login_id"]})["stage"], "waiting")

    def test_confirmed_is_independently_verified_and_saves_pc_only_disabled(self):
        result = self.confirm()
        self.assertEqual(result["stage"], "success")
        self.assertTrue(result["session_saved"])
        self.assertTrue(result["phone_confirmed"])
        self.assertEqual(result["connection"]["stage"], "pc_connected")
        self.assertTrue(result["connection"]["connected"])
        self.assertTrue(result["connection"]["api_available"])
        self.assertFalse(result["connection"]["tasks_available"])
        self.assertFalse(result["connection"]["identity_verified"])
        self.assertEqual(len(self.saved_files()), 1)
        config = core.load_config()
        self.assertFalse(config["qishui_execution_enabled"])
        document = json.loads(Path(config["qishui_session_file"]).read_text(encoding="utf-8"))
        self.assertEqual(set(document["services"]), {qishui.PC_API_HOST})
        service = document["services"][qishui.PC_API_HOST]
        self.assertTrue(any(row["name"] == "sessionid" and row["domain"] == ".qishui.com" for row in service["cookies"]))
        self.assertNotIn("x-tt-token", service["headers"])
        self.assertEqual([r.url.path for r in self.requests], [qr._CREATE, qr._POLL, "/passport/account/info/v2/"])
        self.assertEqual(login.status()["stage"], "pc_connected")
        self.assertFalse(login.status()["tasks_available"])
        self.assertTrue(login.status()["native_qr_login_supported"])
        self.assertEqual(qr._ATTEMPTS[result["login_id"]].token, "")
        self.assertTrue(qr._ATTEMPTS[result["login_id"]].closed)
        self.assertEqual({**result["connection"], "session_kind": "pc"}, login.status())

    def test_phone_confirmation_is_visible_during_independent_verification(self):
        observed = []
        attempt = self.start()
        self.on_account = lambda request: observed.append(qr.poll({"login_id": attempt["login_id"]}))
        result = self.confirm(attempt)
        self.assertEqual(result["stage"], "success")
        self.assertEqual(len(observed), 1)
        pending = observed[0]
        self.assertEqual(pending["stage"], "verifying")
        self.assertTrue(pending["phone_confirmed"])
        self.assertFalse(pending["session_saved"])
        self.assertEqual(len(self.requests), 3)
        self.assert_safe(pending)

    def test_success_receipt_can_be_reread_without_repeating_http(self):
        result = self.confirm()
        before = len(self.requests)
        repeated = qr.poll({"login_id": result["login_id"]})
        self.assertEqual(repeated, result)
        self.assertEqual(len(self.requests), before)
        state = qr._ATTEMPTS[result["login_id"]]
        self.assertNotEqual(state.signature, state.saved_signature)
        self.assert_safe(repeated)

    def test_old_success_is_invalidated_after_disconnect_even_when_config_is_restored(self):
        result = self.confirm()
        saved = core.load_config()
        before = len(self.requests)
        self.assertTrue(login.disconnect()["ok"])
        core.save_config(saved)
        self.assertEqual(core.load_config(), saved)
        repeated = qr.poll({"login_id": result["login_id"]})
        self.assertEqual(repeated["stage"], "error")
        self.assertEqual(repeated["reason"], "context_changed")
        self.assertEqual(repeated["failure_step"], "poll")
        self.assertTrue(repeated["phone_confirmed"])
        self.assertFalse(repeated["session_saved"])
        self.assertEqual(len(self.requests), before)
        self.assertEqual(len(self.saved_files()), 1)
        self.assert_safe(repeated)

    def test_old_success_is_invalidated_when_saved_session_file_is_replaced(self):
        result = self.confirm()
        configured = Path(core.load_config()["qishui_session_file"])
        changed = pc_document() | {"synthetic_revision": 2}
        configured.write_text(json.dumps(changed), encoding="utf-8")
        before = len(self.requests)
        repeated = qr.poll({"login_id": result["login_id"]})
        self.assertEqual(repeated["reason"], "context_changed")
        self.assertFalse(repeated["session_saved"])
        self.assertEqual(len(self.requests), before)
        self.assert_safe(repeated)

    def test_success_binding_read_error_cannot_report_saved_login(self):
        result = self.confirm()
        before = len(self.requests)
        with patch.object(login, "_signature", side_effect=OSError("private " + COOKIE)):
            repeated = qr.poll({"login_id": result["login_id"]})
        self.assertEqual(repeated["reason"], "context_changed")
        self.assertEqual(repeated["failure_step"], "poll")
        self.assertFalse(repeated["session_saved"])
        self.assertEqual(len(self.requests), before)
        self.assert_safe(repeated)

    def test_new_success_does_not_make_previous_attempt_current(self):
        first = self.confirm()
        second = self.confirm()
        before = len(self.requests)
        previous = qr.poll({"login_id": first["login_id"]})
        current = qr.poll({"login_id": second["login_id"]})
        self.assertEqual(previous["reason"], "context_changed")
        self.assertFalse(previous["session_saved"])
        self.assertEqual(current["stage"], "success")
        self.assertTrue(current["session_saved"])
        self.assertEqual(len(self.requests), before)
        self.assert_safe(previous)
        self.assert_safe(current)

    def test_connection_receipt_has_only_safe_fields_and_fixed_pc_capabilities(self):
        original = login._check_pc
        def checked(*args, **kwargs):
            result = original(*args, **kwargs)
            result.update(user_id=UID, token=TOKEN, cookie=COOKIE, message=COOKIE,
                          checked_at=COOKIE, tasks_available=True, identity_verified=True)
            return result
        with patch.object(login, "_check_pc", side_effect=checked):
            result = self.confirm()
        receipt = result["connection"]
        self.assertEqual(set(receipt), {"ok", "stage", "connected", "session_configured",
            "api_available", "tasks_available", "checked_at", "message", "identity_verified",
            "credential_connect_supported", "native_qr_login_supported"})
        self.assertIsNone(receipt["checked_at"])
        self.assertFalse(receipt["tasks_available"])
        self.assertFalse(receipt["identity_verified"])
        self.assertEqual({**receipt, "session_kind": "pc"}, login.status())
        self.assert_safe(result)

    def test_truthy_account_connection_is_not_a_verified_pc_receipt(self):
        for connected in (1, "true", [True]):
            with self.subTest(connected=connected):
                with patch.object(login, "_check_pc", return_value={
                        "connected": connected, "stage": "pc_connected"}):
                    result = self.confirm()
                self.assertEqual(result["reason"], "session_unavailable")
                self.assertEqual(result["failure_step"], "verify")
                self.assertTrue(result["phone_confirmed"])
                self.assertFalse(result["session_saved"])
                self.assertEqual(self.saved_files(), [])

    def test_account_verification_rotated_cookie_replaces_preverification_cookie(self):
        self.account_headers = {"set-cookie": "sessionid=" + ROTATED_COOKIE
            + "; Domain=.qishui.com; Path=/; Secure; HttpOnly"}
        result = self.confirm()
        self.assertEqual(result["stage"], "success")
        saved = self.saved_files()
        self.assertEqual(len(saved), 1)
        raw = saved[0].read_text(encoding="utf-8")
        document = json.loads(raw)
        cookies = document["services"][qishui.PC_API_HOST]["cookies"]
        sessions = [row for row in cookies if row["name"] == "sessionid"]
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["value"], ROTATED_COOKIE)
        self.assertEqual(sessions[0]["domain"], ".qishui.com")
        self.assertNotIn(COOKIE, raw)
        self.assertFalse(core.load_config()["qishui_execution_enabled"])
        self.assert_safe(result)

    def test_confirmed_verifies_account_without_requesting_poll_redirect(self):
        for destination, responses in (
                ("https://api.qishui.com/callback-one", {
                    "/callback-one": (302, {"location": "/callback-two"}),
                    "/callback-two": (200, {})}),
                ("https://api.qishui.com/failing-callback", {
                    "/failing-callback": (500, {})}),
                ("https://evil.example/untrusted-callback", {}),
                ("not-a-redirect-url", {})):
            with self.subTest(destination=destination):
                attempt = self.start()
                self.issue_session = True
                self.poll_data = {"status": "confirmed", "redirect_url": destination}
                self.redirect_responses = responses
                before = len(self.requests)
                with patch.object(qr, "_redirects", side_effect=AssertionError("PC success must not redirect")):
                    result = qr.poll({"login_id": attempt["login_id"]})
                self.assertEqual(result["stage"], "success")
                self.assertTrue(result["session_saved"])
                self.assertFalse(result["connection"]["tasks_available"])
                self.assertEqual([r.url.path for r in self.requests[before:]],
                    [qr._POLL, "/passport/account/info/v2/"])
                self.assert_safe(result)

    def test_poll_redirect_cannot_substitute_for_failed_account_verification(self):
        attempt = self.start()
        original = core.load_config()
        self.issue_session = True
        self.poll_data = {"status": "confirmed", "redirect_url": "https://api.qishui.com/callback"}
        self.redirect_responses = {"/callback": (200, {})}
        self.account = {"message": "error", "data": {"error_code": 13}}
        with patch.object(qr, "_redirects", side_effect=AssertionError("PC success must not redirect")):
            result = qr.poll({"login_id": attempt["login_id"]})
        self.assertEqual(result["stage"], "error")
        self.assertEqual(result["failure_step"], "verify")
        self.assertTrue(result["phone_confirmed"])
        self.assertFalse(result["session_saved"])
        self.assertEqual(self.saved_files(), [])
        self.assertEqual(core.load_config(), original)
        self.assertEqual([r.url.path for r in self.requests],
            [qr._CREATE, qr._POLL, "/passport/account/info/v2/"])
        self.assert_safe(result)

    def test_redirect_helper_follows_allowed_redirects_in_same_pc_cookie_jar(self):
        attempt = self.start()
        self.redirect_responses = {"/callback-one": (302, {"location": "/callback-two"}),
                                   "/callback-two": (200, {})}
        state = qr._ATTEMPTS[attempt["login_id"]]
        state.client.cookies.set("sessionid", COOKIE, domain=".qishui.com", path="/")
        qr._redirects(state, "https://api.qishui.com/callback-one")
        self.assertEqual([r.url.path for r in self.requests],
            [qr._CREATE, "/callback-one", "/callback-two"])
        self.assertTrue(all("sessionid=" + COOKIE in r.headers.get("cookie", "")
                            for r in self.requests[1:]))
        self.assertEqual(self.saved_files(), [])

    def test_redirect_helper_rejects_untrusted_domains_and_credentials(self):
        for destination in ("https://evil.example/callback", "http://api.qishui.com/callback",
                "https://api.qishui.com@evil.example/callback",
                "https://api.qishui.com:444/callback", "https://webcast.amemv.com/callback",
                "https://api.qishui.com/callback#fragment", "https://api.qishui.com/callback\n"):
            with self.subTest(destination=destination):
                attempt = self.start()
                before = len(self.requests)
                with self.assertRaises(qr._Failure) as caught:
                    qr._redirects(qr._ATTEMPTS[attempt["login_id"]], destination)
                self.assertEqual(caught.exception.reason, "invalid_redirect")
                self.assertEqual(len(self.requests), before)
                self.assertEqual(self.saved_files(), [])

    def test_redirect_helper_loop_is_bounded(self):
        attempt = self.start()
        self.redirect_responses = {"/loop": (302, {"location": "/loop"})}
        with self.assertRaises(qr._Failure) as caught:
            qr._redirects(qr._ATTEMPTS[attempt["login_id"]], "https://api.qishui.com/loop")
        self.assertEqual(caught.exception.reason, "invalid_redirect")
        self.assertEqual(sum(r.url.path == "/loop" for r in self.requests), 5)
        self.assertEqual(self.saved_files(), [])

    def test_confirmed_without_session_cookie_cannot_succeed(self):
        attempt = self.start()
        self.poll_data = {"status": "confirmed"}
        self.allow_no_session = True
        self.account = {"message": "error", "data": {"error_code": 13}}
        result = qr.poll({"login_id": attempt["login_id"]})
        self.assertEqual(result["stage"], "error")
        self.assertFalse(result["session_saved"])
        self.assertTrue(result["phone_confirmed"])
        self.assertEqual(result["failure_step"], "verify")
        self.assertEqual(self.saved_files(), [])

    def test_scanned_remains_pending_without_saving(self):
        attempt = self.start()
        self.poll_data = {"status": "scanned", "error_code": 0}
        result = qr.poll({"login_id": attempt["login_id"]})
        self.assertEqual(result["stage"], "scanned")
        self.assertFalse(result["phone_confirmed"])
        self.assertFalse(result["session_saved"])
        self.assertEqual(self.saved_files(), [])
        self.assertEqual(len(self.requests), 2)

    def test_poll_rejection_or_verification_is_not_retried_or_saved(self):
        for data in ({"error_code": 2046}, {"need_verify": True, "status": "confirmed"},
                     {"error_code": 7}, {"status": "unexpected-secret-" + TOKEN}):
            with self.subTest(data=data):
                attempt = self.start()
                self.poll_data = data
                before = len(self.requests)
                result = qr.poll({"login_id": attempt["login_id"]})
                self.assertEqual(result["stage"], "error")
                self.assertEqual(len(self.requests), before + 1)
                self.assertFalse(result["session_saved"])
                self.assertFalse(result["phone_confirmed"])
                self.assertEqual(result["failure_step"], "poll")
                self.assertEqual(self.saved_files(), [])
                self.assert_safe(result)

    def test_account_http_200_error_or_missing_identity_does_not_authenticate(self):
        for account in ({"message": "error", "data": {"error_code": 13, "user_id": int(UID)}},
                        {"message": "success", "error_code": 13,
                         "data": {"error_code": 0, "user_id": int(UID)}},
                        success({"error_code": 0, "user_id": 0}), success({"error_code": 0}),
                        success({"error_code": 0, "user_id": int(UID), "is_login": False}),
                        success({"error_code": 0, "user_id": int(UID), "is_login": 1.0}),
                        success({"error_code": 0, "user_id": int(UID), "need_code": True}),
                        {"message": "success", "need_code": True,
                         "data": {"error_code": 0, "user_id": int(UID)}}):
            with self.subTest(account=account):
                self.account = account
                result = self.confirm()
                self.assertEqual(result["stage"], "error")
                self.assertTrue(result["phone_confirmed"])
                self.assertEqual(result["failure_step"], "verify")
                self.assertEqual(self.saved_files(), [])
                self.assert_safe(result)

    def test_expired_state_and_cancel_erase_pending_secrets(self):
        attempt = self.start()
        self.poll_data = {"status": "expired"}
        expired = qr.poll({"login_id": attempt["login_id"]})
        self.assertEqual(expired["stage"], "expired")
        self.assertEqual(qr._ATTEMPTS[attempt["login_id"]].token, "")
        count = len(self.requests)
        self.assertEqual(qr.poll({"login_id": attempt["login_id"]})["stage"], "expired")
        self.assertEqual(len(self.requests), count)
        fresh = self.start()
        cancelled = qr.cancel({"login_id": fresh["login_id"]})
        self.assertEqual(cancelled["stage"], "cancelled")
        self.assertEqual(qr._ATTEMPTS[fresh["login_id"]].token, "")
        self.assertTrue(qr._ATTEMPTS[fresh["login_id"]].closed)

    def test_local_expiry_requires_no_http_request(self):
        attempt = self.start()
        state = qr._ATTEMPTS[attempt["login_id"]]
        with patch.object(qr.time, "monotonic", return_value=state.born + qr._TTL + 1):
            result = qr.poll({"login_id": attempt["login_id"]})
        self.assertEqual(result["stage"], "expired")
        self.assertEqual(len(self.requests), 1)

    def test_refresh_cancels_previous_attempt(self):
        first = self.start()
        second = self.start()
        self.assertNotEqual(first["login_id"], second["login_id"])
        self.assertEqual(qr.poll({"login_id": first["login_id"]})["stage"], "cancelled")
        self.assertTrue(qr._ATTEMPTS[first["login_id"]].closed)

    def test_late_create_response_cannot_revive_refreshed_attempt(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def block(request):
            if not entered.is_set():
                entered.set()
                if not release.wait(5):
                    raise AssertionError("create response was not released")
        self.on_create = block
        results = []
        worker = threading.Thread(target=lambda: results.append(self.start()))
        worker.start()
        self.assertTrue(entered.wait(3))
        replacement = self.start()
        release.set()
        worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["stage"], "cancelled")
        self.assertNotIn("qr_image", results[0])
        self.assertEqual(qr._ATTEMPTS[results[0]["login_id"]].token, "")
        self.assertEqual(replacement["stage"], "waiting")

    def test_late_confirmed_poll_cannot_commit_after_cancel(self):
        attempt = self.start()
        self.issue_session = True
        self.poll_data = {"status": "confirmed"}
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def block(request):
            entered.set()
            if not release.wait(5):
                raise AssertionError("poll response was not released")
        self.on_poll = block
        results = []
        worker = threading.Thread(target=lambda: results.append(qr.poll({"login_id": attempt["login_id"]})))
        worker.start()
        self.assertTrue(entered.wait(3))
        self.assertEqual(qr.cancel({"login_id": attempt["login_id"]})["stage"], "cancelled")
        release.set()
        worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(results[0]["stage"], "cancelled")
        self.assertEqual(self.saved_files(), [])
        self.assertFalse(any(r.url.path == "/passport/account/info/v2/" for r in self.requests))

    def test_context_drift_during_confirmation_cannot_replace_config(self):
        attempt = self.start()
        original = core.load_config()["qishui_session_file"]
        core.save_config({"qishui_artist_id": "123"})
        result = self.confirm(attempt)
        self.assertEqual(result.get("reason"), "context_changed")
        self.assertEqual(core.load_config()["qishui_session_file"], original)
        self.assertEqual(self.saved_files(), [])

    def test_context_drift_during_account_verification_cannot_commit(self):
        attempt = self.start()
        self.on_account = lambda request: core.save_config({"qishui_artist_id": "456"})
        result = self.confirm(attempt)
        self.assertEqual(result.get("reason"), "context_changed")
        self.assertEqual(core.load_config()["qishui_artist_id"], "456")
        self.assertEqual(core.load_config()["qishui_session_file"], "")
        self.assertEqual(self.saved_files(), [])

    def test_disconnect_invalidates_delayed_confirmation_with_identical_config(self):
        core.save_config({"qishui_session_file": "", "qishui_execution_enabled": False})
        attempt = self.start()
        initial = core.load_config()
        self.issue_session = True
        self.poll_data = {"status": "confirmed"}
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def block(request):
            entered.set()
            if not release.wait(5):
                raise AssertionError("poll response was not released")
        self.on_poll = block
        results = []
        worker = threading.Thread(target=lambda: results.append(qr.poll({"login_id": attempt["login_id"]})))
        worker.start()
        self.assertTrue(entered.wait(3))
        disconnected = login.disconnect()
        self.assertTrue(disconnected["ok"])
        self.assertEqual(core.load_config(), initial)
        release.set()
        worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(results), 1)
        self.assertNotEqual(results[0]["stage"], "success")
        self.assertFalse(results[0]["session_saved"])
        self.assertEqual(self.saved_files(), [])
        self.assertEqual(core.load_config()["qishui_session_file"], "")
        self.assert_safe(results[0])

    def test_save_failure_removes_new_credential_file(self):
        attempt = self.start()
        with patch.object(core, "save_config", side_effect=OSError("synthetic private save path " + COOKIE)):
            result = self.confirm(attempt)
        self.assertEqual(result["stage"], "error")
        self.assertEqual(result["reason"], "save_failed")
        self.assertEqual(result["failure_step"], "save")
        self.assertTrue(result["phone_confirmed"])
        self.assertFalse(result["session_saved"])
        self.assertEqual(self.saved_files(), [])
        self.assertEqual(core.load_config()["qishui_session_file"], "")
        self.assert_safe(result)

    def test_serialization_failures_are_save_failures_without_credential_files(self):
        for error in (TypeError, ValueError, UnicodeError, RecursionError, OverflowError):
            with self.subTest(error=error.__name__):
                attempt = self.start()
                with patch.object(qr.json, "dump", side_effect=error("private " + COOKIE)):
                    result = self.confirm(attempt)
                self.assertEqual(result["stage"], "error")
                self.assertEqual(result["reason"], "save_failed")
                self.assertEqual(result["failure_step"], "save")
                self.assertTrue(result["phone_confirmed"])
                self.assertFalse(result["session_saved"])
                self.assertEqual(self.saved_files(), [])
                self.assertEqual(core.load_config()["qishui_session_file"], "")
                self.assert_safe(result)

    def test_session_file_open_failure_is_reported_as_local_save_failure(self):
        attempt = self.start()
        with patch.object(qr.os, "open", side_effect=OSError("private " + COOKIE)):
            result = self.confirm(attempt)
        self.assertEqual(result["reason"], "save_failed")
        self.assertEqual(result["failure_step"], "save")
        self.assertTrue(result["phone_confirmed"])
        self.assertFalse(result["session_saved"])
        self.assertEqual(self.saved_files(), [])
        self.assert_safe(result)

    def test_new_binding_signature_failure_cannot_commit_config_or_keep_file(self):
        attempt = self.start()
        original = login._signature
        def signature(config):
            if config.get("qishui_session_file"):
                raise OSError("private " + COOKIE)
            return original(config)
        with patch.object(login, "_signature", side_effect=signature), \
                patch.object(core, "save_config", wraps=core.save_config) as save:
            result = self.confirm(attempt)
        save.assert_not_called()
        self.assertEqual(result["reason"], "save_failed")
        self.assertEqual(result["failure_step"], "save")
        self.assertTrue(result["phone_confirmed"])
        self.assertFalse(result["session_saved"])
        self.assertEqual(core.load_config()["qishui_session_file"], "")
        self.assertEqual(self.saved_files(), [])
        self.assert_safe(result)

    def test_cleanup_error_does_not_mask_safe_save_failure(self):
        attempt = self.start()
        with patch.object(core, "save_config", side_effect=OSError("private " + COOKIE)), \
                patch.object(Path, "unlink", side_effect=OSError("private cleanup " + TOKEN)):
            result = self.confirm(attempt)
        self.assertEqual(result["reason"], "save_failed")
        self.assertEqual(result["failure_step"], "save")
        self.assertTrue(result["phone_confirmed"])
        self.assertFalse(result["session_saved"])
        self.assertEqual(core.load_config()["qishui_session_file"], "")
        self.assert_safe(result)

    def test_invalid_payloads_never_make_requests(self):
        for payload in (None, [], "", {"extra": True}):
            with self.subTest(payload=payload):
                self.assertEqual(qr.start(payload, transport=self.transport).get("reason"), "invalid_request")
        for payload in (None, {}, [], {"login_id": "bad"}, {"login_id": "f" * 32, "token": TOKEN}):
            with self.subTest(payload=payload):
                self.assertEqual(qr.poll(payload).get("reason"), "invalid_request")
                self.assertEqual(qr.cancel(payload).get("reason"), "invalid_request")
        self.assertEqual(self.requests, [])

    def test_busy_and_wrong_provider_prevent_qr_creation(self):
        with patch.object(core, "_BUSY", True):
            self.assertEqual(self.start().get("reason"), "busy")
        core.save_config({"provider": "douyin"})
        self.assertEqual(self.start().get("reason"), "configuration_required")
        self.assertEqual(self.requests, [])

    def test_busy_before_commit_does_not_save(self):
        attempt = self.start()
        with patch.object(core, "_BUSY", True):
            result = self.confirm(attempt)
        self.assertEqual(result.get("reason"), "busy")
        self.assertEqual(self.saved_files(), [])

    def test_network_error_and_oversize_response_are_safe(self):
        def fail(request):
            raise httpx.ConnectError("do not display " + TOKEN + COOKIE, request=request)
        result = qr.start({}, transport=httpx.MockTransport(fail))
        self.assertEqual(result["stage"], "error")
        self.assertFalse(result["phone_confirmed"])
        self.assertEqual(result["failure_step"], "create")
        self.assert_safe(result)
        self.create_data["oversize"] = "x" * 256
        with patch.object(qr, "_MAX_RESPONSE", 128):
            result = self.start()
        self.assertEqual(result.get("reason"), "invalid_response")
        self.assertEqual(self.saved_files(), [])

    def test_invalid_create_responses_never_produce_qr(self):
        for changes in ({"token": None}, {"token": ""}, {"is_frontier": "false"},
                {"qrcode_index_url": "https://evil.example/?token=secret"},
                {"qrcode_index_url": "https://bff-pc.qishui.com/ucenter_web/app/sdk-next?token=a&token=b"},
                {"error_code": 2046}, {"need_verify": True}):
            with self.subTest(changes=changes):
                previous = deepcopy(self.create_data)
                self.create_data.update(changes)
                result = self.start()
                self.assertEqual(result["stage"], "error")
                self.assertNotIn("qr_image", result)
                self.assertFalse(result["session_saved"])
                self.create_data = previous

    def test_invalid_json_and_business_error_do_not_report_success(self):
        for body in (b"not json", b"[]", b'{"message":"success","data":[]}',
                b'{"message":"error","data":{"error_code":0}}'):
            with self.subTest(body=body):
                result = qr.start({}, transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body)))
                self.assertEqual(result["stage"], "error")
                self.assert_safe(result)

    def test_unknown_poll_and_cancel_are_safe_terminal_states(self):
        payload = {"login_id": "f" * 32}
        self.assertEqual(qr.poll(payload)["stage"], "expired")
        self.assertEqual(qr.cancel(payload)["stage"], "cancelled")
        self.assertEqual(self.requests, [])

    def test_pc_cookie_is_not_relabelled_or_sent_to_task_host(self):
        result = self.confirm()
        self.assertEqual(result["stage"], "success")
        document = json.loads(self.saved_files()[0].read_text(encoding="utf-8"))
        self.assertNotIn(qishui.API_HOST, document["services"])
        self.assertNotIn(qishui.TASK_HOST, document["services"])
        jar = httpx.Cookies()
        for row in document["services"][qishui.PC_API_HOST]["cookies"]:
            jar.set(row["name"], row["value"], domain=row["domain"], path=row["path"])
        with httpx.Client(cookies=jar) as client:
            pc_request = client.build_request("GET", "https://api.qishui.com/passport/account/info/v2/")
            self.assertIn("sessionid=" + COOKIE, pc_request.headers.get("cookie", ""))
            request = client.build_request("GET", "https://webcast.amemv.com/webcast/fansclub/homepage/")
            self.assertNotIn("cookie", request.headers)
        self.assertTrue(all(r.url.host == qishui.PC_API_HOST for r in self.requests))

    def test_pc_only_import_status_and_verify_need_no_task_or_target(self):
        source = Path(self.temp.name) / "synthetic-source.json"
        source.write_text(json.dumps(pc_document()), encoding="utf-8")
        result = login.connect({"session_file": str(source)}, transport=self.transport)
        self.assertTrue(result["connected"])
        self.assertEqual(result["stage"], "pc_connected")
        self.assertFalse(result["tasks_available"])
        self.assertTrue(result["native_qr_login_supported"])
        self.assert_safe(result)
        self.assertFalse(core.load_config()["qishui_execution_enabled"])
        status = login.status()
        self.assertEqual(status["stage"], "pc_connected")
        self.assert_safe(status)
        verified = login.verify(transport=self.transport)
        self.assertTrue(verified["connected"])
        self.assertFalse(verified["tasks_available"])
        self.assert_safe(verified)
        self.assertEqual([r.url.path for r in self.requests], ["/passport/account/info/v2/"] * 2)
        self.assertTrue(all(r.url.host == qishui.PC_API_HOST for r in self.requests))

    def test_pc_only_import_rejects_anonymous_response(self):
        source = Path(self.temp.name) / "synthetic-source.json"
        source.write_text(json.dumps(pc_document()), encoding="utf-8")
        for account in ({"message": "error", "data": {"error_code": 13}},
                        success({"user_id": 0}), success({"name": "anonymous"})):
            with self.subTest(account=account):
                self.account = account
                result = login.connect({"session_file": str(source)}, transport=self.transport)
                self.assertFalse(result["connected"])
                self.assertEqual(result["stage"], "verification_failed")
                self.assertEqual(self.saved_files(), [])
                self.assert_safe(result)


if __name__ == "__main__":
    unittest.main()
