"""单次微信扫码登录与 openid 原子写入离线测试。"""
import base64
import copy
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from Crypto.Cipher import AES  # noqa: E402
from Crypto.Util.Padding import pad, unpad  # noqa: E402
from modules.welfare import core, kugou_wechat as wx, kugou_wechat_login as client  # noqa: E402


class WechatDirectLoginTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="wechat_login_")
        self.home = Path(self.tmp.name)
        self.patchers = [patch.object(core, "HOME", self.home),
                         patch.object(core, "CONFIG_PATH", self.home / "config.json")]
        for item in self.patchers:
            item.start()
        with wx._lock:
            wx._sessions.clear()
        self.initial = {"kugou_withdraw": {"accounts": "甲#original-token#101#original-openid#remark\r\n乙#other-token#202\r\n",
                        "wechat_auth": "202#other-openid#other-nickname\n101#prior-openid#收款人",
                        "levels": "1", "enabled": False}, "unrelated": {"enabled": True}}
        self.write(self.initial)
        (self.home / "kugou_wechat_client.json").write_text(json.dumps({"appid": wx.APPID, "secret": "private-client-secret"}), encoding="utf-8")
        image = base64.b64encode(b"\x89PNG\r\n\x1a\nmock").decode()
        self.responses = {
            "/cgi-bin/token": {"access_token": "private-client-access"},
            "/ticket/getticket": {"errcode": 0, "ticket": "private-ticket"},
            "/sdk/qrconnect": {"errcode": 0, "uuid": "private-uuid", "qrcode": {"qrcodebase64": image}},
            "/l/qrconnect": {"wx_errcode": 405, "wx_code": "private-code"},
            "/sns/oauth2/access_token": {"openid": "private-new-openid", "access_token": "private-user-access"},
        }
        self.network = patch.object(wx, "_request_json", side_effect=self.respond)
        self.http = self.network.start()
        self.identity = {"userid": "101", "token": "private-new-token", "nickname": "登录昵称"}
        self.login_patch = patch.object(client, "login", side_effect=lambda oauth: dict(self.identity))
        self.login = self.login_patch.start()
        self.probe_patch = patch.object(client, "probe", return_value=(True, {"base": {"nickname": "核验昵称"}}))
        self.probe = self.probe_patch.start()

    def tearDown(self):
        self.probe_patch.stop()
        self.login_patch.stop()
        self.network.stop()
        with wx._lock:
            wx._sessions.clear()
        for item in reversed(self.patchers):
            item.stop()
        self.tmp.cleanup()

    def write(self, value):
        core._write_json(core.CONFIG_PATH, value)

    def read(self):
        return core._read_json(core.CONFIG_PATH)

    def respond(self, url, params, **kwargs):
        for suffix, value in self.responses.items():
            if url.endswith(suffix):
                return copy.deepcopy(value)
        raise AssertionError("unexpected endpoint")

    def create(self, userid=""):
        return wx.create(userid, mode="login")

    def assert_clean(self, value):
        payload = json.dumps(value, ensure_ascii=False)
        for value in ("private-client-secret", "private-new-token", "original-token", "private-new-openid",
                      "private-client-access", "private-user-access", "private-code", "private-ticket", "private-uuid"):
            self.assertNotIn(value, payload)

    def test_login_mode_needs_no_saved_account_or_second_scan(self):
        self.write({"unrelated": self.initial["unrelated"]})
        created = self.create()
        self.assertEqual(created["mode"], "login")
        self.assertEqual(created["userid"], "")
        self.assertFalse(self.login.called)
        result = wx.poll(created["key"])
        self.assertEqual(result["stage"], "success")
        self.assertEqual(result["userid"], "101")
        saved = self.read()
        self.assertEqual(saved["kugou_withdraw"]["accounts"], "核验昵称#private-new-token#101")
        self.assertEqual(saved["kugou_withdraw"]["wechat_auth"], "101#private-new-openid")
        self.assertEqual(saved["unrelated"], self.initial["unrelated"])
        self.assertEqual(sum(call.args[0].endswith("/sdk/qrconnect") for call in self.http.call_args_list), 1)
        self.assertEqual(sum(call.args[0].endswith("/sns/oauth2/access_token") for call in self.http.call_args_list), 1)
        self.assert_clean(created)
        self.assert_clean(result)

    def test_existing_valid_account_token_and_all_original_fields_are_preserved(self):
        created = self.create()
        result = wx.poll(created["key"])
        self.assertEqual(result["stage"], "success")
        expected = copy.deepcopy(self.initial)
        expected["kugou_withdraw"]["wechat_auth"] = "202#other-openid#other-nickname\n101#private-new-openid#收款人"
        self.assertEqual(self.read(), expected)
        self.assertEqual(self.probe.call_args_list[0].args, ("private-new-token", "101"))
        self.assertEqual(self.probe.call_args_list[1].args, ("original-token", "101"))
        self.assertEqual(result["who"], "甲")

    def test_existing_expired_token_is_updated_without_changing_other_account_columns(self):
        self.probe.side_effect = lambda token, userid: (token != "original-token", {})
        result = wx.poll(self.create()["key"])
        self.assertEqual(result["stage"], "success")
        expected = copy.deepcopy(self.initial)
        expected["kugou_withdraw"]["accounts"] = expected["kugou_withdraw"]["accounts"].replace("original-token", "private-new-token")
        expected["kugou_withdraw"]["wechat_auth"] = "202#other-openid#other-nickname\n101#private-new-openid#收款人"
        self.assertEqual(self.read(), expected)

    def test_successful_login_is_not_repeated_by_duplicate_poll(self):
        key = self.create()["key"]
        first = wx.poll(key)
        count = self.http.call_count
        self.assertEqual(wx.poll(key), first)
        self.assertEqual(self.http.call_count, count)
        self.assertEqual(self.login.call_count, 1)

    def test_auth_mode_does_not_call_openplat_login(self):
        self.assertEqual(wx.poll(wx.create("101")["key"])["stage"], "success")
        self.assertFalse(self.login.called)
        self.assertFalse(self.probe.called)

    def test_selected_account_must_match_real_wechat_login_identity(self):
        key = self.create("101")["key"]
        self.identity["userid"] = "303"
        with self.assertRaises(core.WelfareError):
            wx.poll(key)
        self.assertFalse(self.probe.called)
        self.assertEqual(self.read(), self.initial)

    def test_failed_withdraw_probe_saves_neither_account_nor_openid(self):
        self.probe.return_value = (False, {})
        key = self.create()["key"]
        with self.assertRaises(core.WelfareError) as caught:
            wx.poll(key)
        self.assert_clean(str(caught.exception))
        self.assertEqual(self.read(), self.initial)
        self.assertEqual(self.probe.call_count, 1)

    def test_cancel_during_oauth_prevents_openplat_login(self):
        key = self.create()["key"]
        original = self.respond
        def response(url, params, **kwargs):
            value = original(url, params, **kwargs)
            if url.endswith("/sns/oauth2/access_token"):
                wx.cancel(key)
            return value
        self.http.side_effect = response
        with self.assertRaises(core.WelfareError):
            wx.poll(key)
        self.assertFalse(self.login.called)
        self.assertEqual(self.read(), self.initial)

    def test_cancel_during_login_prevents_probe_and_save(self):
        key = self.create()["key"]
        def cancelled(oauth):
            wx.cancel(key)
            return dict(self.identity)
        self.login.side_effect = cancelled
        with self.assertRaises(core.WelfareError):
            wx.poll(key)
        self.assertFalse(self.probe.called)
        self.assertEqual(self.read(), self.initial)

    def test_cancel_or_expiry_during_probe_prevents_save(self):
        for expired in (False, True):
            key = self.create()["key"]
            def probe(token, userid):
                if expired:
                    wx._sessions[key].expires = 0
                else:
                    wx.cancel(key)
                return True, {}
            self.probe.side_effect = probe
            if expired:
                self.assertEqual(wx.poll(key)["stage"], "expired")
            else:
                with self.assertRaises(core.WelfareError):
                    wx.poll(key)
            self.assertEqual(self.read(), self.initial)

    def test_account_replacement_or_new_same_user_during_login_is_rejected(self):
        for previously_saved in (True, False):
            original = copy.deepcopy(self.initial)
            if not previously_saved:
                original["kugou_withdraw"]["accounts"] = "乙#other-token#202"
            self.write(original)
            key = self.create()["key"]
            changed = copy.deepcopy(self.initial)
            changed["kugou_withdraw"]["accounts"] = "变更#changed-token#101"
            def changed_login(oauth):
                self.write(changed)
                return dict(self.identity)
            self.login.side_effect = changed_login
            with self.assertRaises(core.WelfareError):
                wx.poll(key)
            self.assertEqual(self.read(), changed)
        self.assertFalse(self.probe.called)

    def test_account_config_changed_during_probe_is_not_overwritten(self):
        key = self.create()["key"]
        changed = copy.deepcopy(self.initial)
        changed["kugou_withdraw"]["accounts"] = "变更#changed-token#101"
        def changed_probe(token, userid):
            self.write(changed)
            return True, {}
        self.probe.side_effect = changed_probe
        with self.assertRaises(core.WelfareError):
            wx.poll(key)
        self.assertEqual(self.read(), changed)

    def test_unrelated_config_edit_during_probe_is_preserved(self):
        key = self.create()["key"]
        changed = copy.deepcopy(self.initial)
        changed["unrelated"]["new"] = "preserve"
        def changed_probe(token, userid):
            self.write(changed)
            return True, {}
        self.probe.side_effect = changed_probe
        self.assertEqual(wx.poll(key)["stage"], "success")
        changed["kugou_withdraw"]["wechat_auth"] = "202#other-openid#other-nickname\n101#private-new-openid#收款人"
        self.assertEqual(self.read(), changed)

    def test_bad_mode_or_unknown_selected_user_stops_before_network(self):
        for mode, userid in (("unsupported", ""), ("login", "999")):
            with self.assertRaises(core.WelfareError):
                wx.create(userid, mode)
        self.assertFalse(self.http.called)

    def test_corrupt_existing_configuration_is_never_overwritten(self):
        for raw in ("not valid json", "[]", '{"kugou_withdraw":"invalid"}'):
            core.CONFIG_PATH.write_text(raw, encoding="utf-8")
            with self.subTest(raw=raw), self.assertRaises(core.WelfareError):
                self.create()
            self.assertEqual(core.CONFIG_PATH.read_text("utf-8"), raw)
        self.assertFalse(self.http.called)

    def test_corrupt_configuration_during_probe_is_preserved(self):
        key = self.create()["key"]
        def corrupt(token, userid):
            core.CONFIG_PATH.write_text("invalid-json", encoding="utf-8")
            return True, {}
        self.probe.side_effect = corrupt
        with self.assertRaises(core.WelfareError):
            wx.poll(key)
        self.assertEqual(core.CONFIG_PATH.read_text("utf-8"), "invalid-json")


class OpenplatProtocolTests(unittest.TestCase):
    def setUp(self):
        self.oauth = {"openid": "test-openid", "access_token": "test-private-access"}
        self.seed = "abcdefghijklmnop"

    def encrypted(self, value):
        key = hashlib.md5(self.seed.encode()).hexdigest().encode()
        raw = json.dumps(value, separators=(",", ":")).encode()
        return AES.new(key, AES.MODE_CBC, key[-16:]).encrypt(pad(raw, 16)).hex()

    def test_known_protocol_encrypts_oauth_and_decrypts_server_credentials(self):
        captured = {}
        def response(params, body):
            captured.update({"params": params, "body": json.loads(body)})
            return {"status": 1, "data": {"userid": 101, "nickname": "用户",
                    "secu_params": self.encrypted({"token": "server-token"})}}
        with patch.object(client.secrets, "token_hex", return_value=self.seed), patch.object(client, "_request", side_effect=response):
            result = client.login(self.oauth)
        self.assertEqual(result, {"userid": "101", "token": "server-token", "nickname": "用户"})
        params, body = captured["params"], captured["body"]
        self.assertEqual((params["appid"], params["clientver"]), (3116, 11440))
        self.assertEqual(body["partnerid"], 36)
        self.assertEqual(body["openid"], "test-openid")
        self.assertNotIn("test-private-access", json.dumps(body))
        self.assertEqual(len(body["pk"]), 256)
        key = hashlib.md5(self.seed.encode()).hexdigest().encode()
        raw = AES.new(key, AES.MODE_CBC, key[-16:]).decrypt(bytes.fromhex(body["params"]))
        self.assertEqual(json.loads(unpad(raw, 16)), {"access_token": "test-private-access"})

    def test_raw_token_response_is_supported_without_exposing_authorization(self):
        response = {"status": 1, "data": {"userid": "101", "secu_params": self.encrypted("server-token")}}
        with patch.object(client.secrets, "token_hex", return_value=self.seed), patch.object(client, "_request", return_value=response):
            self.assertEqual(client.login(self.oauth)["token"], "server-token")

    def test_risk_failure_and_malformed_credentials_are_clean_errors(self):
        cases = [
            {"status": 0, "error_code": 20006, "error_msg": "test-private-access"},
            {"status": 1, "data": {"need_verify": 1}},
            {"status": 1, "data": {"userid": "101", "secu_params": "bad"}},
            {"status": 1, "data": {"userid": "101", "secu_params": self.encrypted({"userid": "202", "token": "server-token"})}},
            {"status": 1, "data": {"userid": "101", "secu_params": self.encrypted({"token": "bad#token"})}},
            {"status": 1, "data": {"userid": "101", "secu_params": self.encrypted({"token": "-"})}},
            {"status": 1, "data": {"userid": "0", "secu_params": self.encrypted({"token": "server-token"})}},
        ]
        for response in cases:
            with self.subTest(response=response), patch.object(client.secrets, "token_hex", return_value=self.seed), patch.object(client, "_request", return_value=response):
                with self.assertRaises(core.WelfareError) as caught:
                    client.login(self.oauth)
                self.assertNotIn("test-private-access", str(caught.exception))
                self.assertNotIn("server-token", str(caught.exception))

    def test_http_uses_only_openplat_endpoint_and_treats_ssa_as_client_verification(self):
        class Response:
            headers = {"ssa-code": "private-ssa"}
            def __enter__(self):return self
            def __exit__(self, *args):pass
            def read(self, limit):return b'{"status":1,"data":{}}'
        params = {"mid": "test-mid", "clienttime": 1}
        with patch.object(client.urllib.request, "urlopen", return_value=Response()) as request:
            with self.assertRaises(core.WelfareError) as caught:
                client._request(params, '{}')
        sent = request.call_args.args[0]
        self.assertTrue(sent.full_url.startswith("https://gateway.kugou.com/v6/login_by_openplat?"))
        self.assertEqual(sent.get_header("X-router"), "login.user.kugou.com")
        self.assertIn("额外安全验证", str(caught.exception))
        self.assertNotIn("private-ssa", str(caught.exception))

    def test_transport_and_probe_raw_errors_cannot_leak(self):
        with patch.object(client.urllib.request, "urlopen", side_effect=OSError("test-private-access secret-url")):
            with self.assertRaises(core.WelfareError) as caught:
                client._request({"mid": "1", "clienttime": 1}, '{}')
        self.assertNotIn("test-private-access", str(caught.exception))
        with patch.object(client.kugou_withdraw, "probe_token", side_effect=OSError("secret-token")):
            self.assertEqual(client.probe("secret-token", "101"), (False, {}))


if __name__ == "__main__":
    unittest.main()
