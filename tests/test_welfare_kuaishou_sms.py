"""快手短信登录仅离线核验；禁止真实网络、短信或设备操作。"""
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
from modules.welfare import core, kuaishou as ks, kuaishou_sms as sms


class KuaishouSmsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="kuaishou_sms_")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        for guard in (
            patch.object(core, "HOME", self.home),
            patch.object(core, "CONFIG_PATH", self.home / "config.json"),
            patch("socket.socket.connect", side_effect=AssertionError("real network forbidden")),
            patch("webbrowser.open", side_effect=AssertionError("device control forbidden")),
            patch("subprocess.Popen", side_effect=AssertionError("process forbidden")),
        ):
            guard.start()
            self.addCleanup(guard.stop)
        sms._sessions.clear()
        sms._cooldowns.clear()
        self.addCleanup(self.cleanup_sessions)
        self.initial = {"rainyun": {"accounts": "keep-account-secret"}, "kuaishou": {"custom": 7}}
        core._write_json(core.CONFIG_PATH, self.initial)
        self.calls, self.failures = [], {}
        self.on_path = None
        self.login_uid, self.profile_uid = "12345", "12345"
        self.transport = httpx.MockTransport(self.respond)
        self.phone, self.code = "13800000000", "654321"

    def cleanup_sessions(self):
        for key in list(sms._sessions):
            sms.cancel(key)
        sms._sessions.clear()
        sms._cooldowns.clear()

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
            return httpx.Response(200, json={"result": 1, "sid": "official.startup.sid"})
        if path.endswith("/sms/requestMobileCode"):
            return httpx.Response(200, json={"result": 1, "error_msg": self.phone})
        if path.endswith("/login/mobileCode"):
            return httpx.Response(200, json={"result": 1, "userId": self.login_uid},
                    headers={"set-cookie": "passToken=private-pass-cookie; Domain=.kuaishou.com; Path=/; Secure"})
        if path.endswith("/login/passToken"):
            return httpx.Response(302, headers={"location": request.url.params["callback"]})
        if path == "/rest/infra/sts":
            return httpx.Response(302, headers={"location": request.url.params["followUrl"],
                    "set-cookie": "kuaishou.server.webday7_st=private-service-cookie; Domain=.kuaishou.com; Path=/; Secure"})
        if path == "/rest/v/profile/get":
            return httpx.Response(200, json={"result": 1, "userId": self.profile_uid, "userName": "短信账号"})
        raise AssertionError("unexpected endpoint " + path)

    def send(self):
        return sms.send(self.phone, transport=self.transport)

    def connect(self):
        sent = self.send()
        self.assertEqual(sent["stage"], "code_sent")
        return sent, sms.confirm(sent["key"], self.code)

    def assert_no_secrets(self, value):
        raw = json.dumps(value, ensure_ascii=False)
        for secret in (self.phone, self.code, "private-pass-cookie", "private-service-cookie", "keep-account-secret"):
            self.assertNotIn(secret, raw)

    def test_official_send_params_and_local_lifetime_are_explicit(self):
        sent = self.send()
        self.assertEqual(sent["stage"], "code_sent")
        self.assertTrue(sent["key"])
        self.assertEqual(sent["masked_phone"], "138****0000")
        self.assertGreater(sent["expires_in"], 0)
        self.assertGreater(sent["retry_after"], 0)
        self.assertEqual(sent["expiry_scope"], "local_session")
        self.assertEqual(sent["retry_scope"], "local_minimum")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(str(self.calls[-1].url), sms.SEND)
        self.assertEqual(parse_qs(self.calls[-1].content.decode()),
                         {"sid": ["official.startup.sid"], "type": ["53"], "phone": [self.phone],
                          "countryCode": ["+86"], "isWebSig4": ["true"]})
        self.assertEqual(self.read(), self.initial)
        self.assert_no_secrets(sent)

    def test_verified_success_saves_only_after_sms_exchange_and_fresh_identity(self):
        sent, result = self.connect()
        self.assertEqual(result["stage"], "success")
        self.assertTrue(result["session_saved"])
        self.assertEqual(result["who"], "短信账号")
        login = next(r for r in self.calls if str(r.url) == sms.CONFIRM)
        form = parse_qs(login.content.decode())
        self.assertEqual(form, {"countryCode": ["+86"], "phone": [self.phone],
                     "sid": ["official.startup.sid"], "createId": ["false"],
                     "smsCode": [self.code], "setCookie": ["true"], "isWebSig4": ["true"]})
        self.assertEqual([r.url.path for r in self.calls][-4:],
            ["/pass/kuaishou/login/mobileCode", "/pass/kuaishou/login/passToken", "/rest/infra/sts", "/rest/v/profile/get"])
        saved = self.read()
        self.assertEqual(saved["rainyun"], self.initial["rainyun"])
        self.assertEqual(saved["kuaishou"]["custom"], 7)
        accounts = ks.parse_accounts(saved["kuaishou"]["accounts"])
        self.assertEqual(accounts[0]["user_id"], "12345")
        self.assertTrue(accounts[0]["cookies"])
        self.assertTrue(sms._sessions[sent["key"]].closed)
        self.assertFalse(sms._sessions[sent["key"]].phone)
        self.assert_no_secrets(result)

    def test_existing_same_uid_and_other_accounts_preserved(self):
        original = copy.deepcopy(self.initial)
        rows = [{"user_id": "9", "name": "other", "cookies": []},
                {"user_id": "12345", "name": "old", "extra": 7, "cookies": []}]
        original["kuaishou"]["accounts"] = json.dumps(rows)
        core._write_json(core.CONFIG_PATH, original)
        self.connect()
        accounts = ks.parse_accounts(self.read()["kuaishou"]["accounts"])
        self.assertEqual(len(accounts), 2)
        self.assertEqual(accounts[0], rows[0])
        self.assertEqual(accounts[1]["extra"], 7)
        self.assertEqual(accounts[1]["name"], "短信账号")

    def test_input_validation_and_invalid_config_send_no_request(self):
        for value in (None, 13800000000, "abc", "123", "1380000000x"):
            self.assertEqual(sms.send(value, transport=self.transport)["stage"], "error")
        self.assertEqual(sms.send(self.phone, "+1", transport=self.transport)["stage"], "error")
        core._write_json(core.CONFIG_PATH, {"kuaishou": {"accounts": "bad json"}})
        self.assertEqual(self.send()["stage"], "error")
        self.assertFalse(self.calls)

    def test_send_cooldown_prevents_duplicate_and_cancel_does_not_reset_it(self):
        sent = self.send()
        count = len(self.calls)
        sms.cancel(sent["key"])
        result = self.send()
        self.assertEqual(result["stage"], "error")
        self.assertGreater(result["retry_after"], 0)
        self.assertEqual(len(self.calls), count)

    def test_send_unknown_keeps_cancel_key_and_never_retries_or_accepts_otp(self):
        for failure in (httpx.ReadTimeout(self.phone + self.code),
                        httpx.Response(502, text=self.phone), httpx.Response(200, text=self.code),
                        {"result": True}, {"unexpected": self.phone}):
            self.cleanup_sessions()
            self.failures["/pass/kuaishou/sms/requestMobileCode"] = failure
            with self.subTest(failure=type(failure).__name__):
                result = self.send()
                self.assertEqual(result["stage"], "unknown")
                self.assertTrue(result["key"])
                self.assertTrue(sms._sessions[result["key"]].closed)
                count = len(self.calls)
                self.assertEqual(sms.confirm(result["key"], self.code)["stage"], "unknown")
                self.assertEqual(self.send()["stage"], "error")
                self.assertEqual(len(self.calls), count)
                self.assert_no_secrets(result)
                sms.cancel(result["key"])

    def test_send_challenge_and_business_rejections_stop_without_protection_calls(self):
        for code in (400001, 410999, 100110013, 101100128, 12345):
            self.cleanup_sessions()
            self.failures["/pass/kuaishou/sms/requestMobileCode"] = {"result": code,
                    "error_msg": self.phone, "url": "https://evil.example/" + self.code}
            with self.subTest(code=code):
                before = len(self.calls)
                result = self.send()
                self.assertEqual(result["stage"], "error")
                self.assertIn(str(code), result["msg"])
                self.assertEqual(len(self.calls) - before, 2)
                self.assert_no_secrets(result)
        self.assertTrue(all(r.url.host in {"www.kuaishou.com", "id.kuaishou.com"} for r in self.calls))

    def test_send_cancellation_drops_late_acceptance(self):
        def cancel_current(path):
            if path.endswith("/sms/requestMobileCode"):
                sms.cancel(next(iter(sms._sessions)))
        self.on_path = cancel_current
        result = self.send()
        self.assertEqual(result["stage"], "cancelled")
        self.assertEqual(self.read(), self.initial)

    def test_confirm_timeout_and_malformed_response_are_terminal_without_replay(self):
        for failure in (httpx.ReadTimeout(self.phone + self.code), httpx.Response(200, text=self.code)):
            self.cleanup_sessions()
            self.failures["/pass/kuaishou/login/mobileCode"] = failure
            sent, result = self.connect()
            self.assertEqual(result["stage"], "unknown")
            count = len(self.calls)
            self.assertEqual(sms.confirm(sent["key"], self.code)["stage"], "unknown")
            self.assertEqual(len(self.calls), count)
            self.assert_no_secrets(result)
        self.assertEqual(self.read(), self.initial)

    def test_confirm_challenge_and_multi_user_never_pick_or_save(self):
        for code in (100110013, 400100, 100110031):
            self.cleanup_sessions()
            self.failures["/pass/kuaishou/login/mobileCode"] = {"result": code,
                    "phone": self.phone, "multiUserToken": self.code, "userInfos": [{"userId": "12345"}]}
            sent, result = self.connect()
            self.assertEqual(result["stage"], "error")
            self.assertIn(str(code), result["msg"])
            self.assertEqual(self.calls[-1].url.path, "/pass/kuaishou/login/mobileCode")
            self.assertEqual(self.read(), self.initial)
            self.assert_no_secrets(result)

    def test_independent_profile_mismatch_failure_and_new_user_never_save(self):
        for failure in ("mismatch", "missing_uid", "profile_failure", "new_user"):
            self.cleanup_sessions()
            self.failures.clear()
            self.profile_uid = "999" if failure == "mismatch" else "12345"
            if failure == "missing_uid":
                self.failures["/pass/kuaishou/login/mobileCode"] = {"result": 1}
            if failure == "new_user":
                self.failures["/pass/kuaishou/login/mobileCode"] = {"result": 1, "userId": "12345", "isNewUser": True}
            if failure == "profile_failure":
                self.failures["/rest/v/profile/get"] = {"result": 1}
            sent, result = self.connect()
            self.assertEqual(result["stage"], "error")
            self.assertEqual(self.read(), self.initial)

    def test_real_profile_rejection_reports_incomplete_chain_without_replay_or_save(self):
        self.failures["/rest/v/profile/get"] = {"result": 50, "error_msg": self.code}
        sent, result = self.connect()
        self.assertEqual(result["stage"], "error")
        self.assertIn("业务码 50", result["msg"])
        self.assertIn("登录链路未完成", result["msg"])
        self.assertFalse(result.get("session_saved"))
        self.assertEqual(self.read(), self.initial)
        count = len(self.calls)
        self.assertEqual(sms.confirm(sent["key"], self.code)["stage"], "error")
        self.assertEqual(len(self.calls), count)
        self.assert_no_secrets(result)

    def test_cancel_during_login_or_identity_prevents_late_save(self):
        for target in ("/pass/kuaishou/login/mobileCode", "/rest/v/profile/get"):
            self.cleanup_sessions()
            sent = self.send()
            self.on_path = lambda path: sms.cancel(sent["key"]) if path == target else None
            result = sms.confirm(sent["key"], self.code)
            self.assertEqual(result["stage"], "cancelled")
            self.assertEqual(self.read(), self.initial)
            self.on_path = None

    def test_config_change_and_expiry_block_save(self):
        sent = self.send()
        changed = copy.deepcopy(self.initial)
        changed["kuaishou"]["accounts"] = json.dumps([{"user_id": "9", "cookies": []}])
        core._write_json(core.CONFIG_PATH, changed)
        result = sms.confirm(sent["key"], self.code)
        self.assertEqual(result["stage"], "error")
        self.assertIn("配置已变化", result["msg"])
        self.assertEqual(self.read(), changed)
        self.cleanup_sessions()
        sent = self.send()
        sms._sessions[sent["key"]].expires = -1
        count = len(self.calls)
        self.assertEqual(sms.confirm(sent["key"], self.code)["stage"], "expired")
        self.assertEqual(len(self.calls), count)

    def test_late_cancel_and_duplicate_confirm_preserve_success_without_network(self):
        sent, result = self.connect()
        saved = copy.deepcopy(self.read())
        count = len(self.calls)
        cancelled = sms.cancel(sent["key"])
        repeated = sms.confirm(sent["key"], self.code)
        for receipt in (cancelled, repeated):
            self.assertEqual(receipt["stage"], "success")
            self.assertTrue(receipt["session_saved"])
        self.assertEqual(self.read(), saved)
        self.assertEqual(len(self.calls), count)

    def test_expiry_at_final_commit_guard_prevents_write(self):
        sent = self.send()
        real_mkdir = Path.mkdir
        def expire_before_commit(path, *args, **kwargs):
            result = real_mkdir(path, *args, **kwargs)
            sms._sessions[sent["key"]].expires = -1
            return result
        with patch.object(Path, "mkdir", expire_before_commit):
            result = sms.confirm(sent["key"], self.code)
        self.assertEqual(result["stage"], "expired")
        self.assertEqual(self.read(), self.initial)

    def test_send_while_same_phone_is_busy_never_replays_even_after_cooldown(self):
        nested = []
        def duplicate(path):
            if path.endswith("/sms/requestMobileCode"):
                sms._cooldowns.clear()
                nested.append(self.send())
        self.on_path = duplicate
        sent = self.send()
        self.assertEqual(sent["stage"], "code_sent")
        self.assertEqual(nested[0]["stage"], "error")
        self.assertEqual(nested[0]["key"], sent["key"])
        self.assertEqual(sum(str(r.url) == sms.SEND for r in self.calls), 1)

    def test_duplicate_confirm_while_busy_sends_only_once(self):
        sent = self.send()
        nested = []
        def duplicate(path):
            if path == "/pass/kuaishou/login/mobileCode":
                nested.append(sms.confirm(sent["key"], self.code))
        self.on_path = duplicate
        result = sms.confirm(sent["key"], self.code)
        self.assertEqual(result["stage"], "success")
        self.assertEqual(nested[0]["stage"], "verifying")
        self.assertEqual(sum(r.url.path == "/pass/kuaishou/login/mobileCode" for r in self.calls), 1)

    def test_invalid_code_does_not_submit_or_destroy_session(self):
        sent = self.send()
        count = len(self.calls)
        for code in (None, 654321, "abc", "123", "123456789"):
            self.assertEqual(sms.confirm(sent["key"], code)["stage"], "error")
        self.assertEqual(len(self.calls), count)
        self.assertEqual(sms._sessions[sent["key"]].stage, "code_sent")
        self.assertEqual(sms.confirm(sent["key"], self.code)["stage"], "success")


if __name__ == "__main__":
    unittest.main()
