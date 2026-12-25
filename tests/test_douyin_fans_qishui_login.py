"""Synthetic native-session connection tests; no real account or network."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import core, qishui, qishui_login as login

TOKEN = "synthetic-native-login-token"
API_COOKIE = "synthetic-api-cookie"
TASK_COOKIE = "synthetic-task-cookie"
SAFE_KEYS = {"ok", "stage", "connected", "session_configured", "api_available",
             "tasks_available", "checked_at", "message", "identity_verified",
             "credential_connect_supported", "native_qr_login_supported"}


def document():
    return {"format": qishui.SESSION_FORMAT, "expires_at": "2099-01-01T00:00:00Z",
        "identity_verified": True, "session_label": "untrusted-private-person",
        "services": {qishui.API_HOST: {
            "headers": {"x-tt-token": TOKEN, "cookie": "sessionid=" + API_COOKIE,
                        "x-argus": "forbidden-native-signature"},
            "cookies": [], "common_params": {"channel": "appstore", "device_id": "private-device"}},
            qishui.TASK_HOST: {"headers": {"x-tt-token": TOKEN,
                "cookie": "sessionid=" + TASK_COOKIE}, "cookies": [], "common_params": {}}}}


class LoginTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name) / "home"
        self.folder = Path(self.temp.name)
        self.addCleanup(patch.stopall)
        patch.object(core, "HOME", self.home).start()
        patch.object(core, "_BUSY", False).start()
        login._CACHE.clear()
        self.addCleanup(login._CACHE.clear)
        self.config = {**core.DEFAULT_CONFIG, "provider": "qishui",
                       "qishui_artist_id": "11", "qishui_anchor_uid": "22",
                       "qishui_room_id": "0", "qishui_execution_enabled": True}
        core._write_json(self.home / "config.json", self.config)
        self.source = self.folder / "source.json"
        self.source.write_text(json.dumps(document()), encoding="utf-8")
        self.capture = self.folder / "capture.zip"
        self.requests = []
        self.settings = {"status_code": 0, "luna_user_settings": {}}
        self.login_header = "1"
        self.beat = {"message": "error", "data": {"error_code": 0}}
        self.beat_headers = {}
        self.artist = {"status_code": 0, "artist_info": {
            "id": "11", "name": "Synthetic artist", "user": {"id": "22"}}}
        self.task_status = 200
        self.task_age = 0
        self.transport = httpx.MockTransport(self.handler)

    def handler(self, request):
        self.requests.append(request)
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.headers["x-tt-token"], TOKEN)
        if request.url.host == qishui.API_HOST:
            self.assertEqual(request.headers["cookie"], "sessionid=" + API_COOKIE)
            if request.url.path == "/luna/user/settings":
                return httpx.Response(200, json=self.settings, headers={"x-tt-agw-login": self.login_header})
            if request.url.path == "/passport/token/beat/v2/":
                return httpx.Response(200, json=self.beat, headers=self.beat_headers)
            self.assertEqual(request.url.path, "/luna/artists/11/info")
            return httpx.Response(200, json=self.artist)
        self.assertEqual(request.url.host, qishui.TASK_HOST)
        self.assertEqual(request.url.path, "/webcast/fansclub/homepage/")
        self.assertEqual(request.headers["cookie"], "sessionid=" + TASK_COOKIE)
        self.assertEqual(request.url.params["source"], "12")
        now = datetime.now(timezone.utc) - timedelta(seconds=self.task_age)
        return httpx.Response(self.task_status, json={"status_code": 0,
            "extra": {"now": int(now.timestamp() * 1000)}, "data": {
                "extra": {"artist_id": "11"}, "club_info": {"anchor_id": "22"},
                "user_task": {"items": []}}})

    def connect(self, payload=None, **kwargs):
        return login.connect({"session_file": str(self.source)} if payload is None else payload,
                             transport=kwargs.get("transport", self.transport))

    def assert_safe(self, result):
        self.assertEqual(set(result) - {"session_kind"}, SAFE_KEYS)
        if "session_kind" in result:
            self.assertIn(result["session_kind"], {"pc", "native", "unknown"})
        self.assertFalse(result["identity_verified"])
        self.assertTrue(result["credential_connect_supported"])
        self.assertTrue(result["native_qr_login_supported"])
        public = json.dumps(result, ensure_ascii=False)
        for secret in (TOKEN, API_COOKIE, TASK_COOKIE, str(self.folder),
                       "forbidden-native-signature", "private-device", "untrusted-private-person"):
            self.assertNotIn(secret, public)

    def configure_source(self):
        core.save_config({"qishui_session_file": str(self.source)})

    def raw_record(self, host, *, token=TOKEN, status=200, query=None, headers=None):
        path = "/luna/user/settings"
        cookie = API_COOKIE
        if host == qishui.TASK_HOST:
            path = "/webcast/fansclub/homepage/"
            cookie = TASK_COOKIE
            if query is None:
                query = "source=12&object_id=11&anchor_id=22&room_id=0"
        req = "GET https://" + host + path + ("?" + query if query else "") + " HTTP/1.1\r\n"
        req += "x-tt-token: " + token + "\r\nCookie: sessionid=" + cookie + "\r\n"
        req += headers or ""
        return (req + "\r\nHTTP/1.1 " + str(status) + " OK\r\nContent-Type: application/json\r\n\r\n"
                + json.dumps({"status_code": 0})).encode("utf-8")

    def write_capture(self, records=None):
        records = records or [self.raw_record(qishui.API_HOST), self.raw_record(qishui.TASK_HOST)]
        with zipfile.ZipFile(self.capture, "w") as archive:
            for index, raw in enumerate(records):
                archive.writestr(str(index) + ".txt", raw)

    def test_status_is_local_and_disconnected_without_credentials(self):
        with patch.object(httpx.Client, "request", side_effect=AssertionError("network")):
            result = login.status()
        self.assert_safe(result)
        self.assertFalse(result["connected"])
        self.assertFalse(result["session_configured"])
        self.assertTrue(result["ok"])

    def test_connect_validates_three_gets_and_saves_sanitized_owned_copy(self):
        result = self.connect()
        self.assert_safe(result)
        self.assertTrue(result["connected"])
        self.assertEqual(len(self.requests), 3)
        config = core.load_config()
        saved = Path(config["qishui_session_file"])
        self.assertEqual(saved.parent, self.home / "qishui_sessions")
        self.assertNotEqual(saved, self.source)
        self.assertFalse(config["qishui_execution_enabled"])
        stored = json.loads(saved.read_text(encoding="utf-8"))
        self.assertEqual(stored["expires_at"], "2099-01-01T00:00:00Z")
        self.assertEqual(set(stored), {"format", "services", "expires_at"})
        self.assertNotIn("forbidden-native-signature", str(stored))
        self.assertNotIn("private-device", str(stored))
        self.assertEqual(login.status(), {**result, "session_kind": "native"})
        self.assertEqual(len(self.requests), 3)

    def test_verify_does_not_change_config_or_source(self):
        self.configure_source()
        before = (self.home / "config.json").read_bytes(), self.source.read_bytes()
        result = login.verify(transport=self.transport)
        self.assert_safe(result)
        self.assertTrue(result["connected"])
        self.assertEqual(before, ((self.home / "config.json").read_bytes(), self.source.read_bytes()))
        self.assertEqual(login.status(), {**result, "session_kind": "native"})

    def test_cache_expires_and_scope_target_changes_invalidate_it(self):
        self.configure_source()
        result = login.verify(transport=self.transport)
        key = login._key(core.load_config())
        login._CACHE[key] = (time.monotonic() - 301, result)
        self.assertFalse(login.status()["connected"])
        login.verify(transport=self.transport)
        self.source.write_text(self.source.read_text(encoding="utf-8") + " ", encoding="utf-8")
        self.assertFalse(login.status()["connected"])
        login.verify(transport=self.transport)
        core.save_config({"qishui_anchor_uid": "99"})
        self.assertFalse(login.status()["connected"])

    def test_invalid_payloads_and_paths_do_not_request_or_change_config(self):
        before = core.load_config()
        for payload in (None, {}, [], {"session_file": str(self.source), "capture_file": str(self.capture)},
                        {"url": "https://invalid.example/"}, {"session_file": True},
                        {"session_file": "relative.json"}, {"session_file": "//host/private"},
                        {"session_file": str(self.folder)}, {"session_file": "a\x00b"}):
            with self.subTest(payload=payload):
                result = login.connect(payload, transport=self.transport)
                self.assert_safe(result)
                self.assertFalse(result["ok"])
        self.assertEqual(self.requests, [])
        self.assertEqual(core.load_config(), before)

    def test_invalid_expired_incomplete_or_oversized_sessions_are_not_connected(self):
        variants = []
        bad = document(); bad["expires_at"] = "2000-01-01T00:00:00Z"; variants.append(json.dumps(bad).encode())
        bad = document(); bad["services"].pop(qishui.TASK_HOST); variants.append(json.dumps(bad).encode())
        variants.extend((b"PKinvalid", b"x" * (qishui.MAX_SESSION_BYTES + 1)))
        before = core.load_config()
        for raw in variants:
            self.source.write_bytes(raw)
            result = self.connect()
            self.assert_safe(result)
            self.assertFalse(result["connected"])
        self.assertEqual(self.requests, [])
        self.assertEqual(core.load_config(), before)

    def test_api_requires_settings_structure_and_explicit_login_header(self):
        before = core.load_config()
        for payload, header in (({}, "1"), ({"luna_user_settings": []}, "1"),
                                ({"status_code": 8, "luna_user_settings": {}}, "1"),
                                ({"status_code": False, "luna_user_settings": {}}, "1"),
                                ({"luna_user_settings": {}}, "0"),
                                ({"luna_user_settings": {}}, "")):
            self.settings, self.login_header = payload, header
            result = self.connect()
            self.assert_safe(result)
            self.assertFalse(result["api_available"])
            self.assertFalse(result["connected"])
        self.assertEqual(core.load_config(), before)
        self.assertFalse((self.home / "qishui_sessions").exists())

    def test_explicit_native_logout_is_diagnosed_once_without_adopting_tokens(self):
        source = document()
        source["services"][qishui.API_HOST]["headers"]["passport-sdk-version"] = "6.4.0"
        self.source.write_text(json.dumps(source), encoding="utf-8")
        self.configure_source()
        before = (self.home / "config.json").read_bytes(), self.source.read_bytes()
        self.login_header = "0"
        self.beat = {"message": "error", "data": {"error_code": 401,
            "error_name": "session_expired", "name": "session_expired",
            "description": TOKEN, "token": "discarded-body-token"}}
        self.beat_headers = {"x-tt-token": "discarded-response-token",
                             "set-cookie": "sessionid=discarded-response-cookie; Path=/"}
        with patch.object(login.httpx, "Client", wraps=httpx.Client) as clients:
            result = login.verify(transport=self.transport)
        clients.assert_called_once()
        self.assert_safe(result)
        self.assertEqual(result["stage"], "session_expired")
        self.assertFalse(result["ok"])
        self.assertFalse(result["connected"])
        self.assertFalse(result["api_available"])
        self.assertFalse(result["tasks_available"])
        self.assertIn("官方已确认汽水原生会话过期", result["message"])
        self.assertEqual([request.url.path for request in self.requests],
            ["/luna/user/settings", "/passport/token/beat/v2/"])
        self.assertEqual(dict(self.requests[-1].url.params), {"channel": "appstore",
            "aid": "8478", "app_name": "luna", "device_platform": "iphone",
            "is_from_ttaccountsdk": "1", "passport-sdk-version": "6.4.0"})
        self.assertEqual(before, ((self.home / "config.json").read_bytes(), self.source.read_bytes()))
        self.assertFalse((self.home / "qishui_sessions").exists())
        self.assertFalse((self.home / "qishui_jobs").exists())
        self.assertEqual(login.status(), {**result, "session_kind": "native"})
        self.assertNotIn("discarded-", json.dumps(result))

    def test_beat_requires_valid_settings_and_an_exact_zero_login_header(self):
        cases = (({}, "0"), ({"luna_user_settings": []}, "0"),
            ({"status_code": 8, "luna_user_settings": {}}, "0"),
            ({"status_code": False, "luna_user_settings": {}}, "0"),
            ({"luna_user_settings": {}}, ""), ({"luna_user_settings": {}}, "0, 0"),
            ({"luna_user_settings": {}}, "false"))
        for payload, header in cases:
            with self.subTest(payload=payload, header=header):
                self.settings, self.login_header = payload, header
                self.requests.clear()
                result = self.connect()
                self.assert_safe(result)
                self.assertEqual(result["stage"], "verification_failed")
                self.assertEqual([request.url.path for request in self.requests], ["/luna/user/settings"])

    def test_unknown_heartbeat_errors_and_success_do_not_restore_native_login(self):
        self.login_header = "0"
        self.beat_headers = {"x-tt-token": "discarded-response-token",
                             "set-cookie": "sessionid=discarded-response-cookie; Path=/"}
        before = core.load_config(), self.source.read_bytes()
        cases = ({"message": "success", "data": {"error_code": 401, "error_name": "session_expired"}},
            {"message": "success", "data": {"error_code": 0, "token": "discarded-body-token"}},
            {"message": "error", "data": {"error_code": "401", "error_name": "session_expired"}},
            {"message": "error", "data": {"error_code": True, "error_name": "session_expired"}},
            {"message": "error", "data": {"error_code": 401, "name": "session_expired"}},
            {"message": "error", "data": {"error_code": 401, "error_name": TOKEN}},
            {"message": "error", "data": []},
            {"status_code": 8, "message": "error",
             "data": {"error_code": 401, "error_name": "session_expired"}})
        for payload in cases:
            with self.subTest(payload=payload):
                self.beat = payload
                self.requests.clear()
                result = self.connect()
                self.assert_safe(result)
                self.assertEqual(result["stage"], "verification_failed")
                self.assertFalse(result["connected"])
                self.assertEqual(len(self.requests), 2)
                self.assertTrue(all(request.url.host == qishui.API_HOST for request in self.requests))
                self.assertEqual(before, (core.load_config(), self.source.read_bytes()))
                self.assertFalse((self.home / "qishui_sessions").exists())
                self.assertNotIn("discarded-", json.dumps(result))

    def test_beat_query_uses_only_a_valid_current_sdk_version(self):
        self.login_header = "0"
        for sdk, expected in ((None, None), ("6.4.0", "6.4.0"), ("", None),
                              ("非ASCII", None), ("6.4.0\r\nX-Test: invalid", None), ("x" * 129, None)):
            with self.subTest(sdk=sdk):
                source = document()
                if sdk is not None:
                    source["services"][qishui.API_HOST]["headers"]["passport-sdk-version"] = sdk
                self.source.write_text(json.dumps(source), encoding="utf-8")
                self.requests.clear()
                self.assertFalse(self.connect()["connected"])
                self.assertEqual(len(self.requests), 2)
                query = dict(self.requests[-1].url.params)
                self.assertEqual(query.pop("passport-sdk-version", None), expected)
                self.assertEqual(query, {"channel": "appstore", "aid": "8478",
                    "app_name": "luna", "device_platform": "iphone", "is_from_ttaccountsdk": "1"})

    def test_beat_transport_failures_do_not_retry_or_expose_raw_responses(self):
        self.login_header = "0"
        for mode in ("redirect", "http_error", "invalid_json", "oversize", "timeout"):
            with self.subTest(mode=mode):
                self.requests.clear()
                def handler(request):
                    if request.url.path != "/passport/token/beat/v2/":
                        return self.handler(request)
                    self.requests.append(request)
                    if mode == "timeout":
                        raise httpx.ReadTimeout(TOKEN, request=request)
                    if mode == "redirect":
                        return httpx.Response(302, headers={"location": "https://invalid.example/" + TOKEN})
                    if mode == "http_error":
                        return httpx.Response(401, json={"message": "error",
                            "data": {"error_code": 401, "error_name": "session_expired"}})
                    return httpx.Response(200, content=(b"x" * (login._MAX_RESPONSE + 1)
                        if mode == "oversize" else TOKEN.encode()))
                result = self.connect(transport=httpx.MockTransport(handler))
                self.assert_safe(result)
                self.assertEqual(result["stage"], "verification_failed")
                self.assertFalse(result["connected"])
                self.assertEqual(len(self.requests), 2)
                self.assertTrue(all(request.method == "GET" for request in self.requests))
                self.assertFalse((self.home / "qishui_sessions").exists())

    def test_empty_artist_recovers_without_repeating_account_or_task_check(self):
        self.configure_source()
        seen = []
        def handler(request):
            seen.append(request.url.path)
            if len(seen) == 2:
                return httpx.Response(200, content=b"")
            return self.handler(request)

        with patch.object(qishui.time, "sleep") as wait:
            result = login.verify(transport=httpx.MockTransport(handler))
        self.assert_safe(result)
        self.assertTrue(result["connected"])
        wait.assert_called_once_with(1)
        self.assertEqual(seen, ["/luna/user/settings", "/luna/artists/11/info",
                                "/luna/artists/11/info", "/webcast/fansclub/homepage/"])

    def test_unavailable_artist_is_not_logout_or_authorization_to_continue(self):
        before = core.load_config()
        for status, body, expected in ((200, b"", 3), (403, b"", 1), (200, b"bad", 1),
                                       (200, b'{"status_code":1}', 1), (200, b"x" * (login._MAX_RESPONSE + 1), 1)):
            with self.subTest(status=status, size=len(body)), patch.object(qishui.time, "sleep") as wait:
                seen = []
                def handler(request):
                    if request.url.path == "/luna/user/settings":
                        return self.handler(request)
                    seen.append(request.url.path)
                    return httpx.Response(status, content=body)
                result = self.connect(transport=httpx.MockTransport(handler))
                self.assert_safe(result)
                self.assertEqual(seen, ["/luna/artists/11/info"] * expected)
                self.assertEqual(wait.call_count, expected - 1)
                self.assertEqual(result["stage"], "artist_unavailable")
                self.assertFalse(result["connected"] or result["api_available"] or result["tasks_available"])
                self.assertNotIn("重新登录", result["message"])
                self.assertEqual(core.load_config(), before)

    def test_wrong_artist_or_anchor_does_not_contact_task_host(self):
        for field, value in (("id", "99"), ("user", {"id": "99"})):
            self.artist["artist_info"][field] = value
            self.requests.clear()
            result = self.connect()
            self.assertFalse(result["connected"])
            self.assertEqual(result["stage"], "artist_mismatch")
            self.assertEqual(len(self.requests), 2)
            self.assertTrue(all(r.url.host == qishui.API_HOST for r in self.requests))
            self.artist["artist_info"] = {"id": "11", "name": "Artist", "user": {"id": "22"}}

    def test_stale_or_failed_official_task_check_never_replaces_old_session(self):
        self.configure_source()
        before = core.load_config()
        for age, status in ((301, 200), (86400, 200), (-120, 200), (0, 401)):
            self.task_age, self.task_status = age, status
            result = self.connect()
            self.assert_safe(result)
            self.assertTrue(result["api_available"])
            self.assertFalse(result["tasks_available"])
            self.assertFalse(result["connected"])
            self.assertEqual(core.load_config(), before)

    def test_redirect_network_and_oversized_body_are_safe_failures(self):
        seen = []
        def redirect(request):
            seen.append(request)
            return httpx.Response(302, headers={"location": "https://invalid.example/" + TOKEN})
        result = self.connect(transport=httpx.MockTransport(redirect))
        self.assert_safe(result)
        self.assertEqual(len(seen), 1)
        self.assertFalse(result["connected"])
        def failed(request):
            raise httpx.ReadTimeout(TOKEN + str(request.url))
        self.assert_safe(self.connect(transport=httpx.MockTransport(failed)))
        def oversized(request):
            return httpx.Response(200, content=b"x" * (login._MAX_RESPONSE + 1))
        self.assertFalse(self.connect(transport=httpx.MockTransport(oversized))["connected"])

    def test_busy_connection_and_disconnect_keep_original_config(self):
        self.configure_source()
        before = core.load_config()
        with patch.object(core, "_BUSY", True):
            self.assertEqual(self.connect()["stage"], "busy")
            self.assertFalse(login.disconnect()["ok"])
        self.assertEqual(self.requests, [])
        self.assertEqual(core.load_config(), before)

    def test_configuration_drift_during_network_does_not_commit_or_leave_new_file(self):
        real_handler = self.handler
        def changed(request):
            response = real_handler(request)
            if len(self.requests) == 1:
                core.save_config({"qishui_anchor_uid": "99"})
            return response
        result = self.connect(transport=httpx.MockTransport(changed))
        self.assertEqual(result["stage"], "context_changed")
        self.assertEqual(core.load_config()["qishui_session_file"], "")
        self.assertEqual(list((self.home / "qishui_sessions").glob("*.json")), [])

    def test_failed_config_save_removes_only_new_owned_copy(self):
        with patch.object(core, "save_config", side_effect=OSError(TOKEN)):
            result = self.connect()
        self.assert_safe(result)
        self.assertFalse(result["connected"])
        self.assertTrue(self.source.exists())
        self.assertEqual(list((self.home / "qishui_sessions").glob("*.json")), [])

    def test_disconnect_disables_execution_without_deleting_credentials(self):
        self.assertTrue(self.connect()["connected"])
        old = Path(core.load_config()["qishui_session_file"])
        result = login.disconnect()
        self.assert_safe(result)
        self.assertTrue(result["ok"])
        self.assertFalse(result["connected"])
        self.assertFalse(core.load_config()["qishui_execution_enabled"])
        self.assertEqual(core.load_config()["qishui_session_file"], "")
        self.assertTrue(old.exists())
        self.assertEqual(login._CACHE, {})

    def test_explicit_capture_connection_rechecks_live_and_stores_host_scoped_session(self):
        self.write_capture()
        result = self.connect({"capture_file": str(self.capture)})
        self.assert_safe(result)
        self.assertTrue(result["connected"])
        self.assertEqual(len(self.requests), 3)
        config = core.load_config()
        self.assertEqual(config["qishui_capture_file"], str(self.capture))
        saved = qishui.load_session(config["qishui_session_file"])
        self.assertEqual(set(saved["services"]), {qishui.API_HOST, qishui.TASK_HOST})
        self.assertEqual(saved["services"][qishui.API_HOST]["headers"]["cookie"], "sessionid=" + API_COOKIE)
        self.assertEqual(saved["services"][qishui.TASK_HOST]["headers"]["cookie"], "sessionid=" + TASK_COOKIE)

    def test_capture_token_context_conflicts_and_wrong_target_are_rejected_offline(self):
        cases = [
            [self.raw_record(qishui.API_HOST), self.raw_record(qishui.TASK_HOST, token="other-private-token")],
            [self.raw_record(qishui.API_HOST), self.raw_record(qishui.TASK_HOST, query="source=2&object_id=11&anchor_id=22&room_id=0")],
            [self.raw_record(qishui.API_HOST), self.raw_record(qishui.TASK_HOST, query="source=12&object_id=99&anchor_id=22&room_id=0")],
            [self.raw_record(qishui.API_HOST), self.raw_record(qishui.TASK_HOST, status=401)],
            [self.raw_record(qishui.API_HOST), self.raw_record(qishui.API_HOST, headers="Cookie: duplicate=bad\r\n"),
             self.raw_record(qishui.TASK_HOST, token="other-private-token")],
            [self.raw_record("api3-lq.qishui.com.invalid.example"), self.raw_record(qishui.TASK_HOST)],
        ]
        for rows in cases:
            self.write_capture(rows)
            result = self.connect({"capture_file": str(self.capture)})
            self.assert_safe(result)
            self.assertFalse(result["connected"])
        self.assertEqual(self.requests, [])

    def test_capture_same_token_conflicting_context_is_not_merged(self):
        self.write_capture([self.raw_record(qishui.API_HOST, headers="User-Agent: one-client\r\n"),
                            self.raw_record(qishui.API_HOST, headers="User-Agent: other-client\r\n"),
                            self.raw_record(qishui.TASK_HOST)])
        result = self.connect({"capture_file": str(self.capture)})
        self.assertEqual(result["stage"], "capture_ambiguous")
        self.assertEqual(self.requests, [])

    def test_api_optional_cookie_rotation_omits_every_version_before_live_check(self):
        self.write_capture([
            self.raw_record(qishui.API_HOST, headers="x-ss-cookie: optional-old\r\n"),
            self.raw_record(qishui.API_HOST, headers="x-ss-cookie: optional-new\r\n"),
            self.raw_record(qishui.API_HOST, headers="x-ss-cookie: optional-old\r\n"),
            self.raw_record(qishui.TASK_HOST),
        ])
        result = self.connect({"capture_file": str(self.capture)})
        self.assert_safe(result)
        self.assertTrue(result["connected"])
        self.assertEqual(len(self.requests), 3)
        for request in self.requests:
            self.assertNotIn("x-ss-cookie", request.headers)
        saved = qishui.load_session(core.load_config()["qishui_session_file"])
        self.assertNotIn("x-ss-cookie", saved["services"][qishui.API_HOST]["headers"])

    def test_optional_cookie_rotation_does_not_allow_other_context_conflicts(self):
        cases = [
            [self.raw_record(qishui.API_HOST, headers="x-ss-cookie: optional-old\r\n"),
             self.raw_record(qishui.API_HOST, headers="x-ss-cookie: optional-new\r\n").replace(
                 API_COOKIE.encode(), b"synthetic-different-api-cookie")],
            [self.raw_record(qishui.API_HOST, query="channel=one",
                             headers="x-ss-cookie: optional-old\r\n"),
             self.raw_record(qishui.API_HOST, query="channel=two",
                             headers="x-ss-cookie: optional-new\r\n")],
            [self.raw_record(qishui.API_HOST),
             self.raw_record(qishui.TASK_HOST, headers="x-ss-cookie: optional-old\r\n"),
             self.raw_record(qishui.TASK_HOST, headers="x-ss-cookie: optional-new\r\n")],
        ]
        for rows in cases:
            self.write_capture(rows + [self.raw_record(qishui.TASK_HOST)])
            result = self.connect({"capture_file": str(self.capture)})
            self.assertEqual(result["stage"], "capture_ambiguous")
        self.assertEqual(self.requests, [])

    def test_capture_limits_and_invalid_zip_never_extract_members(self):
        self.capture.write_bytes(b"not a zip with " + TOKEN.encode())
        self.assertFalse(self.connect({"capture_file": str(self.capture)})["connected"])
        self.write_capture()
        with patch.object(qishui_capture := login.qishui_capture, "MAX_MEMBERS", 1):
            self.assertFalse(self.connect({"capture_file": str(self.capture)})["connected"])
        with patch.object(qishui_capture, "MAX_RECORD_BYTES", 10):
            self.assertFalse(self.connect({"capture_file": str(self.capture)})["connected"])
        with patch.object(qishui_capture, "MAX_TOTAL_BYTES", 10):
            self.assertFalse(self.connect({"capture_file": str(self.capture)})["connected"])
        self.assertEqual(self.requests, [])
        self.assertFalse((self.folder / "0.txt").exists())

    def test_invalid_or_missing_saved_session_verification_is_safe(self):
        self.assertFalse(login.verify(transport=self.transport)["connected"])
        self.configure_source()
        self.source.write_text("{invalid", encoding="utf-8")
        self.assert_safe(login.status())
        self.assert_safe(login.verify(transport=self.transport))
        self.assertEqual(self.requests, [])


if __name__ == "__main__":
    unittest.main()
