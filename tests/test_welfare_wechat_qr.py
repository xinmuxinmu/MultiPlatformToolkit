"""微信授权 HTTP 流程离线回归；不使用真实账号或网络。"""
import base64
import copy
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.welfare import core, kugou_wechat as wx  # noqa: E402


class WechatQrTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="welfare_wechat_")
        self.home = Path(self.tmp.name)
        self.patches = [patch.object(core, "HOME", self.home),
                        patch.object(core, "CONFIG_PATH", self.home / "config.json")]
        for item in self.patches:
            item.start()
        with wx._lock:
            wx._sessions.clear()
        self.initial = {
            "kugou_withdraw": {
                "accounts": "甲#saved-token-one#101#original-openid#old-nickname\n乙#saved-token-two#202",
                "wechat_auth": "202#other-openid#other-name\n101#old-openid#old-name",
                "enabled": False, "levels": "1", "custom": {"keep": [1, 2]},
            },
            "unrelated": {"value": "untouched"},
        }
        self.write(self.initial)
        (self.home / "kugou_wechat_client.json").write_text(
            json.dumps({"appid": wx.APPID, "secret": "local-client-secret"}), encoding="utf-8")
        self.image = base64.b64encode(b"\x89PNG\r\n\x1a\nmock-image").decode()
        self.calls = []
        self.poll_reply = {"wx_errcode": 408}
        self.oauth_reply = {"openid": "new-wechat-openid", "access_token": "private-user-access",
                            "refresh_token": "private-refresh"}
        self.network = patch.object(wx, "_request_json", side_effect=self.respond)
        self.http = self.network.start()

    def tearDown(self):
        self.network.stop()
        with wx._lock:
            wx._sessions.clear()
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    def write(self, value):
        core._write_json(core.CONFIG_PATH, value)

    def read(self):
        return core._read_json(core.CONFIG_PATH)

    def respond(self, url, params, timeout=12, method="GET"):
        self.calls.append((url, dict(params), timeout, method))
        if url.endswith("/cgi-bin/token"):
            return {"access_token": "private-client-token"}
        if url.endswith("/ticket/getticket"):
            return {"errcode": 0, "ticket": "private-sdk-ticket"}
        if url.endswith("/sdk/qrconnect"):
            return {"errcode": 0, "uuid": "private-qr-uuid",
                    "qrcode": {"qrcodebase64": self.image}}
        if "long.open.weixin.qq.com" in url:
            return dict(self.poll_reply)
        if url.endswith("/sns/oauth2/access_token"):
            return dict(self.oauth_reply)
        raise AssertionError("Unexpected HTTP endpoint")

    def create(self, userid="101"):
        return wx.create(userid)

    def approve(self):
        self.poll_reply = {"wx_errcode": 405, "wx_code": "private-oauth-code"}

    def assert_clean(self, value):
        text = json.dumps(value, ensure_ascii=False)
        for secret in ("saved-token-one", "saved-token-two", "local-client-secret",
                       "private-client-token", "private-sdk-ticket", "private-qr-uuid",
                       "private-oauth-code", "new-wechat-openid", "private-user-access", "private-refresh"):
            self.assertNotIn(secret, text)

    def test_account_list_has_only_identity_and_selection_requires_saved_account(self):
        self.assertEqual(wx.accounts(), [{"userid": "101", "name": "甲"}, {"userid": "202", "name": "乙"}])
        self.assert_clean(wx.accounts())
        for selected in ("", "999"):
            with self.subTest(selected=selected), self.assertRaises(core.WelfareError):
                wx.create(selected)
        self.assertEqual(self.http.call_count, 0)

    def test_single_account_auto_selection_and_no_global_account_parser(self):
        data = self.read()
        data["kugou_withdraw"]["accounts"] = "仅一个#saved-token-one#101#extra#trailing"
        self.write(data)
        with patch("modules.welfare.kugou_withdraw.parse_accounts", side_effect=AssertionError("global parser")):
            result = wx.create()
        self.assertEqual(result["userid"], "101")
        self.assertEqual(result["who"], "仅一个")

    def test_missing_account_or_ambiguous_duplicate_does_not_request_qr(self):
        for raw in ("", "甲#token-a#101\n乙#token-b#101"):
            data = self.read()
            data["kugou_withdraw"]["accounts"] = raw
            self.write(data)
            with self.subTest(raw=raw), self.assertRaises(core.WelfareError):
                self.create()
        self.assertFalse(self.http.called)

    def test_blank_and_comment_account_lines_cannot_be_selected(self):
        data = self.read()
        data["kugou_withdraw"]["accounts"] = "  \n #comment-token#303\n甲#saved-token-one#101"
        self.write(data)
        self.assertEqual(wx.accounts(), [{"userid": "101", "name": "甲"}])
        self.assertEqual(wx.create()["userid"], "101")
        with self.assertRaises(core.WelfareError):
            wx.create("303")

    def test_create_uses_concept_appid_and_returns_only_opaque_session_and_image(self):
        result = self.create()
        self.assertEqual(result["stage"], "waiting")
        self.assertEqual(result["expires_in"], 300)
        self.assertTrue(result["img"].startswith("data:image/png;base64,"))
        self.assertNotEqual(result["key"], "private-qr-uuid")
        self.assert_clean(result)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.calls[0][1]["appid"], wx.APPID)
        self.assertEqual(self.calls[2][1]["scope"], "snsapi_userinfo")
        self.assertEqual(len(self.calls[2][1]["signature"]), 40)
        self.assertEqual(self.read(), self.initial)

    def test_invalid_client_config_does_not_request_or_expose_credentials(self):
        for text in ("not json", json.dumps({"appid": "wrong-app", "secret": "private-secret"}), "{}"):
            (self.home / "kugou_wechat_client.json").write_text(text, encoding="utf-8")
            with self.subTest(text=text), self.assertRaises(core.WelfareError) as caught:
                self.create()
            self.assertNotIn("private-secret", str(caught.exception))
        self.assertFalse(self.http.called)

    def test_create_failure_stages_never_return_server_error_text(self):
        original = self.respond
        for ending in ("/cgi-bin/token", "/ticket/getticket", "/sdk/qrconnect"):
            def response(url, params, timeout=12, method="GET"):
                if url.endswith(ending):
                    return {"errcode": 40013, "errmsg": "private-client-token local-client-secret"}
                return original(url, params, timeout, method)
            self.http.side_effect = response
            with self.subTest(ending=ending), self.assertRaises(core.WelfareError) as caught:
                self.create()
            self.assert_clean(str(caught.exception))
            self.assertIn("40013", str(caught.exception))
        self.assertFalse(wx._sessions)

    def test_invalid_qr_image_is_rejected(self):
        self.image = base64.b64encode(b"not-an-image").decode()
        with self.assertRaises(core.WelfareError):
            self.create()
        self.assertFalse(wx._sessions)

    def test_transport_exception_hides_url_params_and_raw_error(self):
        self.network.stop()
        try:
            with patch.object(wx.urllib.request, "urlopen", side_effect=OSError("secret-url local-client-secret private-oauth-code")):
                with self.assertRaises(core.WelfareError) as caught:
                    wx._request_json("https://api.weixin.qq.com/cgi-bin/token", {"secret": "local-client-secret"})
            self.assert_clean(str(caught.exception))
            self.assertNotIn("secret-url", str(caught.exception))
        finally:
            self.network.start()

    def test_only_longpoll_timeout_is_treated_as_no_update(self):
        self.network.stop()
        try:
            for error in (TimeoutError("private-oauth-code"),
                          wx.socket.timeout("private-oauth-code"),
                          wx.urllib.error.URLError(TimeoutError("private-oauth-code"))):
                with self.subTest(error=type(error).__name__):
                    with patch.object(wx.urllib.request, "urlopen", side_effect=error):
                        result = wx._request_json("https://long.open.weixin.qq.com/connect/l/qrconnect", {})
                        self.assertEqual(result, {"_poll_timeout": True})
                        with self.assertRaises(core.WelfareError) as caught:
                            wx._request_json("https://api.weixin.qq.com/sns/oauth2/access_token", {})
                        self.assert_clean(str(caught.exception))
        finally:
            self.network.start()

    def test_longpoll_no_update_keeps_current_waiting_or_confirm_state(self):
        for current in ("waiting", "confirm"):
            key = self.create()["key"]
            if current == "confirm":
                self.poll_reply = {"wx_errcode": 404}
                wx.poll(key)
            self.poll_reply = {"_poll_timeout": True}
            self.assertEqual(wx.poll(key)["stage"], current)
            self.poll_reply = {"wx_errcode": 404}
            self.assertEqual(wx.poll(key)["stage"], "confirm")

    def test_poll_waiting_confirm_rejected_and_expired_states(self):
        for status, expected in ((408, "waiting"), (404, "confirm"), (403, "error"), (402, "expired"), (777, "error")):
            created = self.create()
            self.poll_reply = {"wx_errcode": status, "errmsg": "private-oauth-code"}
            result = wx.poll(created["key"])
            self.assertEqual(result["stage"], expected)
            self.assert_clean(result)
        self.assertEqual(self.read(), self.initial)
        self.assertFalse(any("/sns/" in call[0] for call in self.calls))

    def test_poll_last_tracks_confirm_with_short_timeout(self):
        key = self.create()["key"]
        self.poll_reply = {"wx_errcode": 404}
        wx.poll(key)
        self.poll_reply = {"wx_errcode": 408}
        wx.poll(key)
        self.assertEqual(self.calls[-1][1]["last"], 404)
        self.assertEqual(self.calls[-1][2], 6)

    def test_success_saves_selected_openid_preserves_auth_nickname_and_accounts(self):
        key = self.create()["key"]
        self.approve()
        result = wx.poll(key)
        self.assertEqual(result["stage"], "success")
        self.assertTrue(result["has_openid"])
        self.assert_clean(result)
        expected = copy.deepcopy(self.initial)
        expected["kugou_withdraw"]["wechat_auth"] = "202#other-openid#other-name\n101#new-wechat-openid#old-name"
        self.assertEqual(self.read(), expected)
        self.assertEqual(self.calls[-1][3], "POST")
        self.assertEqual(self.calls[-1][1]["grant_type"], "authorization_code")
        for path in self.home.iterdir():
            payload = path.read_text(encoding="utf-8")
            self.assertNotIn("private-user-access", payload)
            self.assertNotIn("private-client-token", payload)
            self.assertNotIn("private-oauth-code", payload)

    def test_oauth_exchange_is_not_repeated_after_success_or_failure(self):
        for success in (True, False):
            key = self.create()["key"]
            self.approve()
            if not success:
                self.oauth_reply = {"errcode": 40163, "errmsg": "private-oauth-code new-wechat-openid"}
            first = wx.poll(key)
            count = len(self.calls)
            self.assertEqual(wx.poll(key), first)
            self.assertEqual(len(self.calls), count)
            self.assertEqual(first["stage"], "success" if success else "error")
            self.assert_clean(first)
            if not success:
                self.assertIn("40163", first["msg"])

    def test_missing_code_never_attempts_exchange(self):
        key = self.create()["key"]
        self.poll_reply = {"wx_errcode": 405}
        self.assertEqual(wx.poll(key)["stage"], "error")
        self.assertFalse(any("/sns/" in call[0] for call in self.calls))

    def test_openid_placeholders_and_non_scalar_values_never_save(self):
        for value in ("-", "0", "openid", "undefined", "null", 123, {"openid": "nested"}, "bad#delimiter"):
            key = self.create()["key"]
            self.approve()
            self.oauth_reply = {"openid": value, "access_token": "private-user-access"}
            with self.subTest(value=value):
                self.assertEqual(wx.poll(key)["stage"], "error")
                self.assertEqual(self.read(), self.initial)

    def test_exchange_network_failure_consumes_code_and_does_not_retry(self):
        key = self.create()["key"]
        self.approve()
        original = self.respond
        def failed(url, params, timeout=12, method="GET"):
            if "/sns/oauth2/" in url:
                raise core.WelfareError("微信授权网络请求未能完成，请稍后重试")
            return original(url, params, timeout, method)
        self.http.side_effect = failed
        with self.assertRaises(core.WelfareError):
            wx.poll(key)
        count = self.http.call_count
        self.assertEqual(wx.poll(key)["stage"], "error")
        self.assertEqual(self.http.call_count, count)
        self.assertEqual(self.read(), self.initial)

    def test_random_and_cancelled_keys_never_request_network(self):
        with self.assertRaises(core.WelfareError):
            wx.poll("not-a-session")
        key = self.create()["key"]
        wx.cancel(key)
        wx.cancel(key)
        count = len(self.calls)
        with self.assertRaises(core.WelfareError):
            wx.poll(key)
        self.assertEqual(len(self.calls), count)
        self.assertEqual(self.read(), self.initial)

    def test_rebuilding_same_account_invalidates_old_code(self):
        old = self.create()["key"]
        new = self.create()["key"]
        self.assertNotEqual(old, new)
        self.assertEqual(len(wx._sessions), 1)
        self.approve()
        with self.assertRaises(core.WelfareError):
            wx.poll(old)
        self.assertEqual(wx.poll(new)["stage"], "success")

    def test_session_cache_is_bounded(self):
        data = self.read()
        data["kugou_withdraw"]["accounts"] = "\n".join(f"账号{uid}#token-{uid}#{uid}" for uid in range(100, 165))
        self.write(data)
        first = self.create("100")["key"]
        for uid in range(101, 165):
            self.create(str(uid))
        self.assertEqual(len(wx._sessions), 64)
        self.assertNotIn(first, wx._sessions)

    def test_local_expiry_prevents_network_or_save(self):
        key = self.create()["key"]
        wx._sessions[key].expires = 0
        count = len(self.calls)
        self.assertEqual(wx.poll(key)["stage"], "expired")
        self.assertEqual(len(self.calls), count)
        self.assertEqual(self.read(), self.initial)

    def test_cancel_or_expiry_during_long_poll_cannot_exchange(self):
        original = self.respond
        for expired in (False, True):
            key = self.create()["key"]
            self.approve()
            def delayed(url, params, timeout=12, method="GET"):
                result = original(url, params, timeout, method)
                if "long.open.weixin.qq.com" in url:
                    if expired:
                        wx._sessions[key].expires = 0
                    else:
                        wx.cancel(key)
                return result
            self.http.side_effect = delayed
            if expired:
                self.assertEqual(wx.poll(key)["stage"], "expired")
            else:
                with self.assertRaises(core.WelfareError):
                    wx.poll(key)
            self.http.side_effect = original
        self.assertEqual(self.read(), self.initial)
        self.assertFalse(any("/sns/" in call[0] for call in self.calls))

    def test_cancel_or_expiry_during_exchange_cannot_save(self):
        original = self.respond
        for expired in (False, True):
            key = self.create()["key"]
            self.approve()
            def delayed(url, params, timeout=12, method="GET"):
                result = original(url, params, timeout, method)
                if "/sns/oauth2/" in url:
                    if expired:
                        wx._sessions[key].expires = 0
                    else:
                        wx.cancel(key)
                return result
            self.http.side_effect = delayed
            if expired:
                self.assertEqual(wx.poll(key)["stage"], "expired")
            else:
                with self.assertRaises(core.WelfareError):
                    wx.poll(key)
            self.http.side_effect = original
        self.assertEqual(self.read(), self.initial)

    def test_changed_or_removed_target_during_exchange_is_not_overwritten(self):
        original = self.respond
        for removed in (False, True):
            self.write(self.initial)
            key = self.create()["key"]
            self.approve()
            changed = copy.deepcopy(self.initial)
            changed["kugou_withdraw"]["accounts"] = ("乙#saved-token-two#202" if removed else "甲#replaced-token#101")
            def delayed(url, params, timeout=12, method="GET"):
                result = original(url, params, timeout, method)
                if "/sns/oauth2/" in url:
                    self.write(changed)
                return result
            self.http.side_effect = delayed
            with self.assertRaises(core.WelfareError):
                wx.poll(key)
            self.assertEqual(self.read(), changed)
            count = len(self.calls)
            self.assertEqual(wx.poll(key)["stage"], "error")
            self.assertEqual(len(self.calls), count)
            self.http.side_effect = original

    def test_unrelated_configuration_changes_are_preserved_by_final_reread(self):
        key = self.create()["key"]
        self.approve()
        changed = copy.deepcopy(self.initial)
        changed["unrelated"]["value"] = "newer-data"
        changed["kugou_withdraw"]["levels"] = "5"
        self.write(changed)
        self.assertEqual(wx.poll(key)["stage"], "success")
        changed["kugou_withdraw"]["wechat_auth"] = "202#other-openid#other-name\n101#new-wechat-openid#old-name"
        self.assertEqual(self.read(), changed)

    def test_concurrent_poll_exchanges_code_only_once(self):
        key = self.create()["key"]
        self.approve()
        entered, release = threading.Event(), threading.Event()
        original = self.respond
        def delayed(url, params, timeout=12, method="GET"):
            if "/sns/oauth2/" in url:
                entered.set()
                self.assertTrue(release.wait(3))
            return original(url, params, timeout, method)
        self.http.side_effect = delayed
        results, failures = [], []
        def work():
            try:
                results.append(wx.poll(key))
            except Exception as error:
                failures.append(error)
        first, second = threading.Thread(target=work), threading.Thread(target=work)
        first.start()
        self.assertTrue(entered.wait(3))
        second.start()
        release.set()
        first.join(3)
        second.join(3)
        self.assertFalse(first.is_alive() or second.is_alive())
        self.assertFalse(failures)
        self.assertEqual([item["stage"] for item in results], ["success", "success"])
        self.assertEqual(sum("/sns/oauth2/" in call[0] for call in self.calls), 1)


if __name__ == "__main__":
    unittest.main()
