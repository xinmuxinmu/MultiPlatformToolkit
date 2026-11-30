"""Synthetic native QR contract tests; no real account or network."""
import base64
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import core, qishui, qishui_login as login
from modules.douyin_fans import qishui_native_qr_login as qr

QR_TOKEN = "synthetic-native-qr-challenge-secret"
AUTH_TOKEN = "synthetic-fresh-native-auth-secret"
SUPPLEMENT = "synthetic-native-token-supplement-secret"
OLD_TOKEN = "synthetic-old-auth-secret"
CSRF = "synthetic-anonymous-csrf-secret"
PRIVATE_KEY = "synthetic-private-session-key"


def success(data):
    return {"message": "success", "data": data}


def png_image(size=(512, 512), format="PNG"):
    output = io.BytesIO()
    Image.new("RGB", size, color="white").save(output, format=format)
    return base64.b64encode(output.getvalue()).decode("ascii")


class NativeQrPrototypeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name) / "private-home"
        self.addCleanup(patch.stopall)
        patch.object(core, "HOME", self.home).start()
        patch.object(core, "_BUSY", False).start()
        self.clear_attempts()
        self.addCleanup(self.clear_attempts)
        config = {**core.DEFAULT_CONFIG, "provider": "qishui",
                  "qishui_execution_enabled": True}
        core._write_json(self.home / "config.json", config)
        self.before = (self.home / "config.json").read_bytes()
        self.requests = []
        self.create_data = {"error_code": 0, "token": QR_TOKEN,
            "qrcode_index_url": "https://aweme.snssdk.com/passport/web/scan_index/?token=" + QR_TOKEN,
            "qrcode": png_image(), "expire_time": 180, "is_frontier": False}
        self.poll_data = {"error_code": 0, "status": "new"}
        self.create_headers = {"set-cookie": "passport_csrf_token=" + CSRF +
            "; Domain=.qishui.com; Path=/; Secure"}
        self.poll_headers = {}
        self.status = 200
        self.on_create = None
        self.on_poll = None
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
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.url.host, qishui.API_HOST)
        self.assertEqual(request.headers["accept"], "application/json")
        self.assertNotIn("x-tt-token", request.headers)
        self.assertNotIn(OLD_TOKEN, str(request.headers))
        for name, value in qr.NATIVE_PASSPORT_PARAMS.items():
            self.assertEqual(request.url.params[name], value)
        for name in ("device_id", "iid", "install_id", "device_platform",
                     "device_type", "next", "need_logo", "x-bogus"):
            self.assertNotIn(name, request.url.params)
        self.assertEqual(request.content, b"")
        if request.url.path == qr._CREATE:
            self.assertNotIn("cookie", request.headers)
            self.assertNotIn("token", request.url.params)
            if self.on_create:
                self.on_create(request)
            return httpx.Response(self.status, json=success(self.create_data),
                                  headers=self.create_headers)
        self.assertEqual(request.url.path, qr._POLL)
        self.assertEqual(request.url.params["token"], QR_TOKEN)
        if self.on_poll:
            self.on_poll(request)
        return httpx.Response(self.status, json=success(self.poll_data), headers=self.poll_headers)

    def assert_safe(self, value):
        self.assertFalse(value["session_saved"])
        self.assertIs(type(value["phone_confirmed"]), bool)
        self.assertNotIn("connection", value)
        self.assertNotIn("token", value)
        self.assertNotIn("native_headers", value)
        public = json.dumps(value, ensure_ascii=False)
        for secret in (QR_TOKEN, AUTH_TOKEN, SUPPLEMENT, OLD_TOKEN, CSRF,
                       PRIVATE_KEY, str(self.home)):
            self.assertNotIn(secret, public)

    def start(self):
        result = qr.start({}, transport=self.transport)
        self.assert_safe(result)
        return result

    def poll(self, attempt):
        result = qr.poll({"login_id": attempt["login_id"]})
        self.assert_safe(result)
        return result

    def confirm(self):
        attempt = self.start()
        self.poll_data.update(status="confirmed")
        self.poll_headers = {"x-tt-token": AUTH_TOKEN, "x-tt-token-supplement": SUPPLEMENT}
        return attempt, self.poll(attempt)

    def test_start_uses_public_native_get_and_validated_official_png(self):
        result = self.start()
        self.assertTrue(result["ok"])
        self.assertEqual(result["stage"], "waiting")
        self.assertRegex(result["login_id"], r"^[a-f0-9]{32}$")
        self.assertTrue(result["qr_image"].startswith("data:image/png;base64,iVBOR"))
        self.assertEqual(result["qr_image"], "data:image/png;base64," + self.create_data["qrcode"])
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(qr._ATTEMPTS[result["login_id"]].qr_token, QR_TOKEN)
        self.assertEqual((self.home / "config.json").read_bytes(), self.before)
        self.assertFalse((self.home / "qishui_sessions").exists())

    def test_no_old_session_or_capture_is_loaded(self):
        core.save_config({"qishui_session_file": "Z:/must-not-read/private.json",
                          "qishui_capture_file": "Z:/must-not-read/private.zip"})
        with patch.object(qishui, "load_session", side_effect=AssertionError("read old auth")):
            self.assertEqual(self.start()["stage"], "waiting")

    def test_poll_is_get_query_and_throttled(self):
        attempt = self.start()
        first = self.poll(attempt)
        second = self.poll(attempt)
        self.assertEqual(first["stage"], "waiting")
        self.assertEqual(second["stage"], "waiting")
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(second["poll_after_ms"], 2000)

    def test_scanned_is_observed_without_authentication(self):
        attempt = self.start()
        self.poll_data["status"] = "scanned"
        result = self.poll(attempt)
        self.assertEqual(result["stage"], "scanned")
        self.assertFalse(result["phone_confirmed"])
        self.assertEqual(qr._ATTEMPTS[attempt["login_id"]].native_headers, {})

    def test_confirmed_stays_verifying_and_never_saves(self):
        attempt, result = self.confirm()
        self.assertEqual(result["stage"], "verifying")
        self.assertTrue(result["phone_confirmed"])
        pending = qr._ATTEMPTS[attempt["login_id"]]
        self.assertEqual(pending.qr_token, QR_TOKEN)
        self.assertEqual(pending.native_headers, {"x-tt-token": AUTH_TOKEN,
                                                "x-tt-token-supplement": SUPPLEMENT})
        self.assertEqual((self.home / "config.json").read_bytes(), self.before)
        self.assertFalse((self.home / "qishui_sessions").exists())
        self.assertEqual(self.poll(attempt), result)
        self.assertEqual(len(self.requests), 2)

    def test_create_auth_headers_are_not_treated_as_login(self):
        self.create_headers["x-tt-token"] = AUTH_TOKEN
        attempt = self.start()
        self.assertEqual(qr._ATTEMPTS[attempt["login_id"]].native_headers, {})

    def test_non_confirmed_auth_headers_are_not_treated_as_login(self):
        attempt = self.start()
        self.poll_headers["x-tt-token"] = AUTH_TOKEN
        self.poll(attempt)
        self.assertEqual(qr._ATTEMPTS[attempt["login_id"]].native_headers, {})

    def test_qr_token_cannot_become_native_login_header(self):
        attempt = self.start()
        self.poll_data.update(status="confirmed")
        self.poll_headers.update({"x-tt-token": QR_TOKEN, "x-tt-token-supplement": SUPPLEMENT})
        self.assertEqual(self.poll(attempt)["stage"], "verifying")
        self.assertEqual(qr._ATTEMPTS[attempt["login_id"]].native_headers, {})

    def test_session_key_or_data_token_is_not_guessed_as_native_header(self):
        attempt = self.start()
        self.poll_data.update(status="confirmed", session_key=PRIVATE_KEY, token=AUTH_TOKEN)
        self.assertEqual(self.poll(attempt)["stage"], "verifying")
        self.assertEqual(qr._ATTEMPTS[attempt["login_id"]].native_headers, {})

    def test_cancel_discards_challenge_auth_and_cookies(self):
        attempt, _ = self.confirm()
        result = qr.cancel({"login_id": attempt["login_id"]})
        self.assert_safe(result)
        self.assertEqual(result["stage"], "cancelled")
        pending = qr._ATTEMPTS[attempt["login_id"]]
        self.assertEqual(pending.qr_token, "")
        self.assertEqual(pending.native_headers, {})
        self.assertTrue(pending.closed)
        self.assertEqual(list(pending.client.cookies.jar), [])

    def test_cancel_during_poll_does_not_capture_credential(self):
        attempt = self.start()
        self.poll_data["status"] = "confirmed"
        self.poll_headers["x-tt-token"] = AUTH_TOKEN
        self.on_poll = lambda _: qr.cancel({"login_id": attempt["login_id"]})
        result = self.poll(attempt)
        self.assertEqual(result["stage"], "cancelled")
        self.assertFalse(result["phone_confirmed"])
        pending = qr._ATTEMPTS[attempt["login_id"]]
        self.assertTrue(pending.closed)
        self.assertEqual(pending.native_headers, {})

    def test_cancel_pending_create_closes_when_http_returns(self):
        observed = []
        def cancel_pending(_):
            pending = next(reversed(qr._ATTEMPTS.values()))
            observed.append((pending.pending, pending.closed))
            cancelled = qr.cancel({"login_id": pending.login_id})
            self.assertEqual(cancelled["stage"], "cancelled")
            self.assertEqual(pending.qr_token, "")
            self.assertEqual(pending.native_headers, {})
            self.assertFalse(pending.closed)
        self.on_create = cancel_pending
        result = self.start()
        self.assertEqual(result["stage"], "cancelled")
        self.assertNotIn("qr_image", result)
        self.assertEqual(observed, [(True, False)])
        pending = qr._ATTEMPTS[result["login_id"]]
        self.assertTrue(pending.closed)
        self.assertFalse(pending.pending)
        self.assertEqual(pending.qr_token, "")
        self.assertEqual(list(pending.client.cookies.jar), [])

    def test_expired_server_state_closes_and_clears_attempt(self):
        attempt = self.start()
        self.poll_data["status"] = "expired"
        self.assertEqual(self.poll(attempt)["stage"], "expired")
        self.assertEqual(qr._ATTEMPTS[attempt["login_id"]].qr_token, "")
        self.assertTrue(qr._ATTEMPTS[attempt["login_id"]].closed)

    def test_local_ttl_expires_without_another_request(self):
        attempt, _ = self.confirm()
        pending = qr._ATTEMPTS[attempt["login_id"]]
        pending.born -= qr._TTL + 1
        self.assertEqual(self.poll(attempt)["stage"], "expired")
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(pending.native_headers, {})

    def test_config_change_invalidates_before_poll(self):
        attempt = self.start()
        core.save_config({"qishui_anchor_uid": "99"})
        result = self.poll(attempt)
        self.assertEqual(result["stage"], "error")
        self.assertEqual(result["reason"], "context_changed")
        self.assertEqual(len(self.requests), 1)
        self.assertTrue(qr._ATTEMPTS[attempt["login_id"]].closed)

    def test_config_change_during_create_discards_returning_challenge(self):
        self.on_create = lambda _: core.save_config({"qishui_anchor_uid": "99"})
        result = self.start()
        self.assertEqual(result["reason"], "context_changed")
        self.assertNotIn("qr_image", result)
        pending = qr._ATTEMPTS[result["login_id"]]
        self.assertEqual(pending.qr_token, "")
        self.assertTrue(pending.closed)

    def test_config_change_during_poll_discards_returning_native_header(self):
        attempt = self.start()
        self.poll_data["status"] = "confirmed"
        self.poll_headers["x-tt-token"] = AUTH_TOKEN
        self.on_poll = lambda _: core.save_config({"qishui_anchor_uid": "99"})
        result = self.poll(attempt)
        self.assertEqual(result["reason"], "context_changed")
        self.assertFalse(result["phone_confirmed"])
        self.assertEqual(qr._ATTEMPTS[attempt["login_id"]].native_headers, {})

    def test_disconnect_invalidates_even_when_config_is_restored(self):
        attempt = self.start()
        original = core.load_config()
        login.disconnect()
        core.save_config(original)
        result = self.poll(attempt)
        self.assertEqual(result["reason"], "context_changed")
        self.assertEqual(len(self.requests), 1)

    def test_refresh_cancels_old_native_attempt(self):
        first = self.start()
        second = self.start()
        self.assertNotEqual(first["login_id"], second["login_id"])
        self.assertEqual(self.poll(first)["stage"], "cancelled")
        self.assertEqual(qr._ATTEMPTS[first["login_id"]].qr_token, "")

    def test_busy_or_bad_target_does_not_request(self):
        with patch.object(core, "_BUSY", True):
            self.assertEqual(self.start()["reason"], "busy")
        core.save_config({"qishui_artist_id": ""})
        self.assertEqual(self.start()["reason"], "configuration_required")
        self.assertEqual(self.requests, [])

    def test_invalid_payloads_do_not_request(self):
        for payload in (None, [], {"source": "private"}, {"login_id": True}):
            result = qr.start(payload, transport=self.transport)
            self.assert_safe(result)
            self.assertEqual(result["reason"], "invalid_request")
        for payload in (None, {}, {"login_id": "not-an-id"},
                        {"login_id": "a" * 32, "token": QR_TOKEN}):
            result = qr.poll(payload)
            self.assert_safe(result)
            self.assertEqual(result["reason"], "invalid_request")
        self.assertEqual(self.requests, [])

    def test_unknown_attempt_is_expired_without_network(self):
        self.assertEqual(qr.poll({"login_id": "a" * 32})["stage"], "expired")
        self.assertEqual(self.requests, [])

    def test_unrecognized_status_fails_without_echoing_body(self):
        attempt = self.start()
        self.poll_data.update(status=PRIVATE_KEY, session_key=AUTH_TOKEN)
        result = self.poll(attempt)
        self.assertEqual(result["reason"], "invalid_response")
        self.assertTrue(qr._ATTEMPTS[attempt["login_id"]].closed)

    def test_verification_challenge_is_not_bypassed(self):
        self.create_data.update(error_code=2046, description=PRIVATE_KEY)
        result = self.start()
        self.assertEqual(result["stage"], "error")
        self.assertEqual(result["reason"], "verification_required")
        self.assertEqual(result["failure_step"], "create")

    def test_http_exception_url_and_body_are_not_returned(self):
        def fail(_):
            raise httpx.ConnectError("https://example.test/?token=" + AUTH_TOKEN)
        result = qr.start({}, transport=httpx.MockTransport(fail))
        self.assert_safe(result)
        self.assertEqual(result["reason"], "request_failed")
        self.assertEqual(result["failure_step"], "create")
        self.assertNotIn("example.test", json.dumps(result))

    def test_truthy_captcha_is_not_treated_as_success(self):
        self.create_data["captcha"] = {"private": PRIVATE_KEY}
        self.assertEqual(self.start()["reason"], "verification_required")

    def test_nonzero_or_noninteger_business_codes_fail(self):
        for code in (3, True, "0", None):
            self.create_data["error_code"] = code
            self.assertEqual(self.start()["stage"], "error")

    def test_invalid_qr_images_are_not_rendered_or_fetched(self):
        for encoded in (None, "", "not-base64", "https://example.test/private",
                        base64.b64encode(b"not-a-png").decode(), png_image(format="JPEG"),
                        png_image(size=(12, 12)), png_image(size=(100, 200)),
                        png_image(size=(2049, 2049)), "a" * 240001):
            self.create_data["qrcode"] = encoded
            result = self.start()
            self.assertEqual(result["stage"], "error")
            self.assertNotIn("qr_image", result)
        self.assertTrue(all(request.url.path == qr._CREATE for request in self.requests))

    def test_qr_image_data_uri_is_canonicalized(self):
        self.create_data["qrcode"] = "data:image/png;base64," + self.create_data["qrcode"]
        self.assertEqual(self.start()["qr_image"], self.create_data["qrcode"])

    def test_index_url_is_not_used_as_an_image_fallback(self):
        self.create_data.pop("qrcode")
        self.assertEqual(self.start()["reason"], "invalid_response")
        self.assertEqual(len(self.requests), 1)

    def test_poll_code_16_is_failure_without_status_or_save(self):
        attempt = self.start()
        self.poll_data = {"error_code": 16, "description": PRIVATE_KEY}
        result = self.poll(attempt)
        self.assertEqual(result["stage"], "error")
        self.assertEqual(result["reason"], "request_failed")
        self.assertEqual(result["failure_step"], "poll")
        self.assertFalse(result["phone_confirmed"])
        self.assertEqual(qr._ATTEMPTS[attempt["login_id"]].native_headers, {})
        self.assertFalse((self.home / "qishui_sessions").exists())

    def test_no_pc_adapter_or_persistence_is_called(self):
        with patch.object(login, "_check_pc", side_effect=AssertionError("pc check")), \
             patch.object(core, "save_config", side_effect=AssertionError("unexpected save")):
            self.confirm()


if __name__ == "__main__":
    unittest.main()
