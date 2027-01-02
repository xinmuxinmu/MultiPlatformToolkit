"""快手扫码离线回归：官方接口替身、临时配置、禁止外部网络与设备控制。"""
import base64
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.welfare import core, kuaishou as ks, kuaishou_login as qr


class KuaishouQrTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="kuaishou_qr_")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        for guard in (
            patch.object(core, "HOME", self.home),
            patch.object(core, "CONFIG_PATH", self.home / "config.json"),
            patch("socket.socket.connect", side_effect=AssertionError("external network forbidden")),
            patch("webbrowser.open", side_effect=AssertionError("device control forbidden")),
            patch("subprocess.Popen", side_effect=AssertionError("external process forbidden")),
        ):
            guard.start()
            self.addCleanup(guard.stop)
        qr._sessions.clear()
        self.addCleanup(self.cleanup_sessions)
        self.initial = {"rainyun": {"accounts": "keep-existing-account"}, "kuaishou": {"custom": 7}}
        core._write_json(core.CONFIG_PATH, self.initial)
        self.calls = []
        self.image = base64.b64encode(b"\x89PNG\r\n\x1a\nimage-fixture").decode()
        self.sid = "official.startup.sid"
        self.expire_time = 180000
        self.scan_wait = False
        self.accept_wait = False
        self.failures = {}
        self.callback_uid = "12345"
        self.profile_uid = "12345"
        self.on_path = None
        self.transport = httpx.MockTransport(self.respond)

    def cleanup_sessions(self):
        for key in list(qr._sessions):
            qr.cancel(key)

    def read(self):
        return core._read_json(core.CONFIG_PATH)

    def respond(self, request):
        self.calls.append(request)
        path = request.url.path
        if self.on_path:
            self.on_path(path)
        if path in self.failures:
            value = self.failures[path]
            if isinstance(value, Exception):
                raise value
            if isinstance(value, httpx.Response):
                return value
            return httpx.Response(200, json=value)
        if path == "/rest/v/system/startup":
            # 真实官网初始化响应为根对象，sid 与 result 同层；非通用 SSR rows。
            return httpx.Response(200, json={
                "loginBannerV2": "https://p23-plat.wskwai.com/login-banner.png",
                "linkTarget": True, "sid": self.sid, "result": 1,
                "loginTitleConfig": {"DEFAULT": "登录后看更多喜欢的视频"},
                "navCustomConfig": {"sid": "unrelated.config.sid"},
            })
        if path.endswith("/qr/start"):
            return httpx.Response(200, json={"result": 1, "expireTime": self.expire_time,
                "qrLoginToken": "private-login-token", "qrLoginSignature": "private-login-signature",
                "imageData": self.image, "sid": self.sid})
        if path.endswith("/qr/scanResult"):
            if self.scan_wait:
                raise httpx.ReadTimeout("private-login-token", request=request)
            return httpx.Response(200, json={"result": 1, "user": {"userId": self.callback_uid}})
        if path.endswith("/qr/acceptResult"):
            if self.accept_wait:
                raise httpx.ReadTimeout("private-login-signature", request=request)
            return httpx.Response(200, json={"result": 1, "qrToken": "private-accepted-token"})
        if path.endswith("/login/qr/callback"):
            return httpx.Response(200, headers={"set-cookie": "passToken=private-pass-cookie; Domain=.kuaishou.com; Path=/; Secure"},
                                  json={"result": 1, "userId": self.callback_uid})
        if path.endswith("/login/passToken"):
            return httpx.Response(302, headers={"location": request.url.params["callback"]})
        if path == "/rest/infra/sts":
            return httpx.Response(302, headers={"location": request.url.params["followUrl"],
                "set-cookie": "kuaishou.server.webday7_st=private-service-cookie; Domain=.kuaishou.com; Path=/; Secure"})
        if path == "/rest/v/profile/get":
            return httpx.Response(200, json={"result": 1, "userId": self.profile_uid, "userName": "扫码账号"})
        raise AssertionError("unexpected endpoint " + path)

    def create(self):
        return qr.create(transport=self.transport)

    def next_poll(self, key):
        qr._sessions[key].last_poll = -1e9
        return qr.poll(key)

    def connect(self):
        created = self.create()
        self.assertEqual(self.next_poll(created["key"])["stage"], "confirm")
        return created, self.next_poll(created["key"])

    def assert_no_secrets(self, result):
        value = json.dumps(result, ensure_ascii=False)
        for secret in ("private-login-token", "private-login-signature", "private-accepted-token",
                       "private-pass-cookie", "private-service-cookie", "keep-existing-account"):
            self.assertNotIn(secret, value)

    def test_create_uses_official_startup_sid_and_only_returns_opaque_key_and_image(self):
        result = self.create()
        self.assertEqual(result["stage"], "waiting")
        self.assertEqual(result["expires_in"], 180)
        self.assertTrue(result["img"].startswith("data:image/png;base64,"))
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(str(self.calls[0].url), qr.STARTUP)
        self.assertEqual(self.calls[0].method, "POST")
        self.assertEqual(self.calls[0].headers["accept"], "application/json")
        self.assertEqual(self.calls[0].headers["content-type"], "application/json")
        self.assertEqual(self.calls[0].headers["kpn"], "KUAISHOU_VISION")
        self.assertEqual(self.calls[0].headers["kpf"], "PC_WEB")
        self.assertEqual(str(self.calls[1].url), qr.START)
        self.assertTrue(self.calls[1].headers["content-type"].startswith("application/x-www-form-urlencoded"))
        form = parse_qs(self.calls[1].content.decode())
        self.assertEqual(form, {"sid": [self.sid], "isWebSig4": ["true"]})
        self.assertEqual(self.read(), self.initial)
        self.assert_no_secrets(result)

    def test_missing_startup_sid_never_adopts_nested_rows(self):
        for value in ({"result": 1}, {"result": 1, "data": {"result": 1, "sid": self.sid}},
                      {"result": 1, "a": {"sid": "a", "result": 1}, "b": {"sid": "b", "result": 1}},
                      {"result": 1, "sid": 123}):
            self.failures["/rest/v/system/startup"] = value
            with self.subTest(value=value), self.assertRaises(ks.KuaishouError) as error:
                self.create()
            self.assertEqual(str(error.exception), "快手官网未返回有效登录配置，请稍后重新获取二维码")
        self.assertTrue(all(request.url.path == "/rest/v/system/startup" for request in self.calls))

    def test_live_homepage_json_shape_is_not_reported_as_ambiguous_sid(self):
        # 实测首页当前可能返回此 JSON，而非 window.INIT_STATE HTML。
        self.failures["/"] = {"result": 2, "error_msg": None, "request_id": "public-fixture-id"}
        result = self.create()
        self.assertEqual(result["stage"], "waiting")
        self.assertFalse(any(request.url.path == "/" for request in self.calls))

    def test_startup_business_failure_retains_only_http_and_business_code(self):
        self.failures["/rest/v/system/startup"] = {
            "result": 2, "error_msg": "private-login-token", "request_id": "private-login-signature"}
        with self.assertRaises(ks.KuaishouError) as error:
            self.create()
        self.assertIn("HTTP 200，业务码 2", str(error.exception))
        self.assert_no_secrets(str(error.exception))
        self.assertEqual(len(self.calls), 1)

    def test_security_challenge_stops_once_with_http_business_code(self):
        self.failures["/rest/c/infra/ks/qr/start"] = {"result": 400100, "url": "private-login-token", "error_msg": "private-login-signature"}
        with self.assertRaises(ks.KuaishouError) as error:
            self.create()
        self.assertIn("HTTP 200，业务码 400100", str(error.exception))
        self.assertIn("安全验证", str(error.exception))
        self.assertEqual(len(self.calls), 2)
        self.assertFalse(qr._sessions)
        self.assert_no_secrets(str(error.exception))

    def test_invalid_image_and_expiry_never_leave_a_pending_session(self):
        for expiry, image in ((180000, base64.b64encode(b"not-image").decode()), (0, self.image)):
            self.expire_time, self.image = expiry, image
            with self.subTest(expiry=expiry), self.assertRaises(ks.KuaishouError):
                self.create()
            self.assertFalse(qr._sessions)

    def test_scan_and_confirmation_longpoll_timeouts_keep_waiting_without_writes(self):
        key = self.create()["key"]
        self.scan_wait = True
        self.assertEqual(self.next_poll(key)["stage"], "waiting")
        self.scan_wait = False
        self.assertEqual(self.next_poll(key)["stage"], "confirm")
        self.accept_wait = True
        self.assertEqual(self.next_poll(key)["stage"], "confirm")
        self.assertFalse(any("callback" in request.url.path for request in self.calls))
        self.assertEqual(self.read(), self.initial)

    def test_success_requires_callback_sts_and_fresh_profile_then_saves(self):
        created, result = self.connect()
        self.assertEqual(result["stage"], "success")
        self.assertEqual(result["who"], "扫码账号")
        self.assert_no_secrets(result)
        saved = self.read()
        self.assertEqual(saved["rainyun"], self.initial["rainyun"])
        self.assertEqual(saved["kuaishou"]["custom"], 7)
        accounts = ks.parse_accounts(saved["kuaishou"]["accounts"])
        self.assertEqual(len(accounts), 1)
        self.assertEqual(accounts[0]["user_id"], "12345")
        self.assertTrue(any(c["value"] == "private-service-cookie" for c in accounts[0]["cookies"]))
        paths = [request.url.path for request in self.calls]
        self.assertEqual(paths[-4:], ["/pass/kuaishou/login/qr/callback", "/pass/kuaishou/login/passToken", "/rest/infra/sts", "/rest/v/profile/get"])
        session = qr._sessions[created["key"]]
        self.assertTrue(session.closed)
        self.assertEqual(session.token, "")
        count = len(self.calls)
        self.assertEqual(qr.poll(created["key"])["stage"], "success")
        self.assertEqual(len(self.calls), count)

    def test_same_user_is_updated_and_other_accounts_and_fields_survive(self):
        rows = [{"user_id": "999", "name": "other", "cookies": []},
                {"user_id": "12345", "name": "old", "cookies": [], "keep": "extra"}]
        data = self.read()
        data["kuaishou"]["accounts"] = json.dumps(rows)
        core._write_json(core.CONFIG_PATH, data)
        self.connect()
        result = ks.parse_accounts(self.read()["kuaishou"]["accounts"])
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0], rows[0])
        self.assertEqual(result[1]["keep"], "extra")
        self.assertEqual(result[1]["name"], "扫码账号")

    def test_cancel_after_success_preserves_saved_account_and_success_receipt(self):
        created, success = self.connect()
        saved = copy.deepcopy(self.read())
        count = len(self.calls)
        cancelled = qr.cancel(created["key"])
        self.assertEqual(cancelled, success)
        self.assertEqual(cancelled["stage"], "success")
        self.assertTrue(cancelled["session_saved"])
        self.assertEqual(qr.poll(created["key"]), success)
        self.assertFalse(qr._sessions[created["key"]].cancelled)
        self.assertEqual(self.read(), saved)
        self.assertEqual(len(self.calls), count)
        self.assert_no_secrets(cancelled)

    def test_callback_and_profile_identity_must_match(self):
        self.profile_uid = "67890"
        _created, result = self.connect()
        self.assertEqual(result["stage"], "error")
        self.assertIn("身份不一致", result["msg"])
        self.assertEqual(self.read(), self.initial)

    def test_profile_failure_cannot_adopt_callback_success(self):
        self.failures["/rest/v/profile/get"] = {"result": 1}
        _created, result = self.connect()
        self.assertEqual(result["stage"], "error")
        self.assertEqual(self.read(), self.initial)

    def test_redirect_host_or_path_is_rejected_before_request(self):
        for location in ("https://evil.example/private-login-token", "https://www.kuaishou.com/unrelated", "http://www.kuaishou.com/rest/infra/sts"):
            self.failures["/pass/kuaishou/login/passToken"] = httpx.Response(302, headers={"location": location})
            with self.subTest(location=location):
                _created, result = self.connect()
                self.assertEqual(result["stage"], "error")
                self.assert_no_secrets(result)
        self.assertTrue(all(request.url.host in {"id.kuaishou.com", "www.kuaishou.com"} for request in self.calls))
        self.assertEqual(self.read(), self.initial)

    def test_cancellation_during_confirm_drops_late_response_without_saving(self):
        key = self.create()["key"]
        self.next_poll(key)
        self.on_path = lambda path: qr.cancel(key) if path.endswith("/qr/acceptResult") else None
        result = self.next_poll(key)
        self.assertEqual(result["stage"], "cancelled")
        self.assertFalse(any("callback" in request.url.path for request in self.calls))
        self.assertEqual(self.read(), self.initial)

    def test_cancellation_during_identity_read_never_saves(self):
        key = self.create()["key"]
        self.next_poll(key)
        self.on_path = lambda path: qr.cancel(key) if path == "/rest/v/profile/get" else None
        result = self.next_poll(key)
        self.assertEqual(result["stage"], "cancelled")
        self.assertEqual(self.read(), self.initial)

    def test_account_configuration_change_during_scan_is_preserved(self):
        key = self.create()["key"]
        self.next_poll(key)
        data = copy.deepcopy(self.initial)
        data["kuaishou"]["accounts"] = json.dumps([{"user_id": "999", "cookies": []}])
        core._write_json(core.CONFIG_PATH, data)
        result = self.next_poll(key)
        self.assertEqual(result["stage"], "error")
        self.assertIn("配置已变化", result["msg"])
        self.assertEqual(self.read(), data)

    def test_expired_or_refreshed_session_cannot_poll(self):
        key = self.create()["key"]
        qr._sessions[key].expires = -1
        count = len(self.calls)
        self.assertEqual(qr.poll(key)["stage"], "expired")
        self.assertEqual(len(self.calls), count)
        new = self.create()
        self.assertEqual(qr.poll(key)["stage"], "expired")
        self.assertEqual(qr.poll(new["key"])["stage"], "confirm")

    def test_callback_timeout_and_security_rejection_are_not_retried(self):
        for failure in (httpx.ReadTimeout("private-login-token"), {"result": 100110013, "error_msg": "private-pass-cookie"}):
            self.failures["/pass/kuaishou/login/qr/callback"] = failure
            _created, result = self.connect()
            self.assertEqual(result["stage"], "error")
            self.assert_no_secrets(result)
        callbacks = [request for request in self.calls if request.url.path.endswith("/qr/callback")]
        self.assertEqual(len(callbacks), 2)
        self.assertEqual(self.read(), self.initial)

    def test_status_and_run_only_read_profile_and_reject_wrong_user(self):
        _created, _result = self.connect()
        config = {"accounts": self.read()["kuaishou"]["accounts"]}
        real_client = httpx.Client
        def client(**kwargs):
            return real_client(transport=self.transport, **kwargs)
        self.calls.clear()
        for action in (ks.run, ks.status):
            with self.subTest(action=action.__name__), patch.object(ks.httpx, "Client", side_effect=client):
                result = action(config, lambda _m: None)
            self.assertIn("账号与余额查询 1/1", result["summary"])
            self.assertIn("奖励任务尚未接入", result["summary"])
            for item in (result, result["accounts"][0]):
                self.assertFalse(item["ok"], "identity checks must not complete welfare tasks")
                self.assertTrue(item["query_ok"])
                self.assertTrue(item["identity_verified"])
                self.assertTrue(item["read_only"])
                self.assertTrue(item["partial"])
                self.assertEqual(item["tasks_completed"], 0)
                self.assertFalse(item["reward_verified"])
                self.assertTrue(item["pending"])
        self.assertTrue(all(request.method == "GET" and request.url.path == "/rest/v/profile/get" for request in self.calls))
        self.profile_uid = "999"
        with patch.object(ks.httpx, "Client", side_effect=client):
            result = ks.status(config, lambda _m: None)
        self.assertFalse(result["ok"])
        self.assertFalse(result["query_ok"])
        self.assertFalse(result["identity_verified"])
        self.assertFalse(result["partial"])
        self.assertIn("账号与余额查询 0/1", result["summary"])
        self.assert_no_secrets(result)

    def test_missing_credentials_keep_readonly_and_incomplete_task_semantics(self):
        for config in ({}, {"accounts": "malformed JSON"}):
            with self.subTest(config=config):
                result = ks.run(config, lambda _m: None)
                self.assertFalse(result["ok"])
                self.assertFalse(result["query_ok"])
                self.assertTrue(result["read_only"])
                self.assertEqual(result["tasks_completed"], 0)
                self.assertFalse(result["reward_verified"])
                self.assertTrue(result["pending"])
        self.assertFalse(self.calls)


if __name__ == "__main__":
    unittest.main()
