"""快手 App 余额仅离线核验；不发送登录、任务或奖励请求。"""
import copy
import json
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.welfare import core, kuaishou as ks, kuaishou_activity as activity


class KuaishouActivityTests(unittest.TestCase):
    ORDINARY = "https://encourage.kuaishou.com/rest/wd/encourage/account/basicInfo"
    NEBULA = "https://nebula.kuaishou.com/rest/n/nebula/activity/earn/overview/basicInfo"
    SECRET = "private-app-session-token"
    RAW_SECRET = "private-upstream-body-never-display"
    SALT = "private-legacy-salt"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="kuaishou_activity_")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        for guard in (
            patch.object(core, "HOME", self.home),
            patch.object(core, "CONFIG_PATH", self.home / "config.json"),
            patch.object(core, "STATE_PATH", self.home / "state.json"),
            patch("socket.socket.connect", side_effect=AssertionError("real network forbidden")),
            patch("socket.create_connection", side_effect=AssertionError("real network forbidden")),
            patch("webbrowser.open", side_effect=AssertionError("device control forbidden")),
            patch("subprocess.Popen", side_effect=AssertionError("external process forbidden")),
        ):
            guard.start()
            self.addCleanup(guard.stop)
        self.initial = {"rainyun": {"accounts": "keep-account-secret"},
                        "kuaishou": {"custom": 7}}
        core._write_json(core.CONFIG_PATH, self.initial)
        self.calls = []
        self.response = None
        self.transport = httpx.MockTransport(self.respond)

    def cookie(self, *, uid="12345", kpn="KUAISHOU", token=None):
        token = self.SECRET if token is None else token
        return f"userId={uid}; kuaishou.api_st={token}; kpn={kpn}; did=local-device-cookie"

    def account(self, variant="kuaishou"):
        kpn = "NEBULA" if variant == "nebula" else "KUAISHOU"
        return activity.parse_app_accounts(self.cookie(kpn=kpn))[0]

    def body(self, variant="kuaishou", *, coin="1234", cash="1.25", uid="12345"):
        fields = {"totalCoin": coin, "allCash": cash} if variant == "nebula" else {
            "coinAmount": coin, "cashAmountDisplay": cash}
        fields["userData"] = {"userId": uid, "nickname": "离线账号"} if uid is not None else {}
        return {"result": 1, "data": fields, "error_msg": self.RAW_SECRET}

    def respond(self, request):
        self.calls.append(request)
        self.assertIn(str(request.url), {self.ORDINARY, self.NEBULA})
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.content, b"")
        if isinstance(self.response, Exception):
            raise self.response
        if isinstance(self.response, httpx.Response):
            return self.response
        return httpx.Response(200, text=json.dumps(self.response))

    def query(self, variant="kuaishou"):
        return activity.query_account(self.account(variant), transport=self.transport)

    def assert_safe(self, value):
        text = str(value) if isinstance(value, Exception) else json.dumps(value, ensure_ascii=False)
        for secret in (self.SECRET, self.RAW_SECRET, self.SALT, "local-device-cookie",
                       "keep-account-secret", "private-query-token", "evil.example"):
            self.assertNotIn(secret, text)
        self.assertNotIn("kuaishou.api_st=", text)

    def assert_rejected(self, raw):
        with self.assertRaises(activity.ActivityError) as caught:
            activity.parse_app_accounts(raw)
        self.assertTrue(str(caught.exception))
        self.assert_safe(caught.exception)

    def assert_query_rejected(self, response, variant="kuaishou"):
        self.response = response
        before = len(self.calls)
        with self.assertRaises(activity.ActivityError) as caught:
            self.query(variant)
        self.assertEqual(len(self.calls) - before, 1, "失败后不得重试或访问其他地址")
        self.assertTrue(str(caught.exception))
        self.assert_safe(caught.exception)
        return str(caught.exception)

    def test_parse_raw_remarked_and_multiline_accounts(self):
        for raw in ("", "  \r\n  "):
            with self.subTest(empty=repr(raw)):
                self.assertEqual(activity.parse_app_accounts(raw), [])
        raw = self.cookie() + "\r\n\r\n极速账号#" + self.cookie(kpn="NEBULA")
        rows = activity.parse_app_accounts(raw)
        self.assertEqual(len(rows), 2)
        self.assertEqual([row["variant"] for row in rows], ["kuaishou", "nebula"])
        self.assertEqual([row["user_id"] for row in rows], ["12345", "12345"])
        self.assertEqual(rows[1]["name"], "极速账号")
        for row in rows:
            self.assertTrue({"name", "user_id", "variant", "cookie"}.issubset(row))
            self.assertIn(self.SECRET, row["cookie"])
        self.assertEqual(self.calls, [])

    def test_parse_rejects_missing_invalid_and_duplicate_credentials(self):
        bad = (
            "kuaishou.api_st=" + self.SECRET + "; kpn=KUAISHOU",
            "userId=12345; kpn=KUAISHOU",
            "userId=12345; kuaishou.api_st=" + self.SECRET,
            self.cookie(uid=""), self.cookie(uid="-1"), self.cookie(uid="abc"),
            self.cookie(token=""), self.cookie(kpn=""), self.cookie(kpn="OTHER"),
            self.cookie() + "; userId=12345",
            self.cookie() + "; kuaishou.api_st=another-private-token",
            self.cookie() + "; kpn=KUAISHOU",
            self.cookie() + "\n第二号#" + self.cookie(),
        )
        for index, raw in enumerate(bad):
            with self.subTest(case=index):
                self.assert_rejected(raw)
        self.assertEqual(self.calls, [])

    def test_parse_rejects_controls_and_legacy_salt_proxy_without_echoing_them(self):
        for control in ("\x00", "\x01", "\x1f", "\x7f", "\t"):
            with self.subTest(control=repr(control)):
                self.assert_rejected(self.cookie(token=self.SECRET + control + "suffix"))
                self.assert_rejected("备注" + control + "#" + self.cookie())
        for suffix in ("#" + self.SALT, "#" + self.SALT + "#http://evil.example/private-query-token"):
            with self.subTest(legacy_fields=suffix.count("#")):
                self.assert_rejected("备注#" + self.cookie() + suffix)
        self.assertEqual(self.calls, [])

    def test_each_variant_uses_its_single_official_readonly_endpoint(self):
        for variant, endpoint in (("kuaishou", self.ORDINARY), ("nebula", self.NEBULA)):
            with self.subTest(variant=variant):
                self.response = self.body(variant)
                account = self.account(variant)
                original = copy.deepcopy(account)
                before = len(self.calls)
                result = activity.query_account(account, transport=self.transport)
                self.assertEqual(len(self.calls) - before, 1)
                request = self.calls[-1]
                self.assertEqual(str(request.url), endpoint)
                self.assertEqual(request.url.scheme, "https")
                self.assertFalse(request.url.query)
                self.assertIn("kuaishou.api_st=" + self.SECRET, request.headers["cookie"])
                self.assertEqual(result["wallet"], {"coin": 1234, "cash": "1.25"})
                self.assertIs(result["balance_observed"], True)
                self.assertIs(result["identity_verified"], True)
                self.assertFalse(result.get("reward_verified", False))
                self.assertFalse(result.get("tasks_completed", 0))
                self.assertEqual(account, original)
                self.assert_safe(result)
                self.assertNotIn("12345", json.dumps(result))
                self.assertNotIn("离线账号", json.dumps(result, ensure_ascii=False))
        self.assertEqual(core._read_json(core.CONFIG_PATH), self.initial)
        self.assertFalse(core.STATE_PATH.exists())

    def test_zero_and_numeric_wallet_values_are_observations_not_defaulted_amounts(self):
        for variant in ("kuaishou", "nebula"):
            for coin, cash in ((0, "0.00"), ("0", 0), (8, 1.25), ("0008", "001.250"),
                               ("9007199254740993", "9007199254740993.25")):
                with self.subTest(variant=variant, coin=coin, cash=cash):
                    self.response = self.body(variant, coin=coin, cash=cash)
                    wallet = self.query(variant)["wallet"]
                    self.assertIs(type(wallet["coin"]), int)
                    self.assertEqual(wallet["coin"], int(coin))
                    self.assertIsInstance(wallet["cash"], str)
                    self.assertRegex(wallet["cash"], r"^[0-9]+(?:\.[0-9]+)?$")
                    self.assertEqual(Decimal(wallet["cash"]), Decimal(str(cash)))

    def test_missing_identity_never_becomes_verified_and_mismatched_identity_stops(self):
        for variant in ("kuaishou", "nebula"):
            with self.subTest(variant=variant):
                for identity in ({}, None):
                    self.response = self.body(variant, uid=None)
                    if identity is None:
                        self.response["data"].pop("userData")
                    result = self.query(variant)
                    self.assertIs(result["balance_observed"], True)
                    self.assertIs(result["identity_verified"], False)
                    self.assertEqual(result["wallet"]["coin"], 1234)
                    self.assert_safe(result)
                self.assert_query_rejected(self.body(variant, uid="99999"), variant)

    def test_raw_json_numeric_cash_keeps_decimal_precision_for_both_variants(self):
        payloads = {
            "kuaishou": (b'{"result":1,"data":{"coinAmount":9007199254740993,'
                         b'"cashAmountDisplay":9007199254740992.01,'
                         b'"userData":{"userId":"12345"}}}'),
            "nebula": (b'{"result":1,"data":{"totalCoin":9007199254740993,'
                       b'"allCash":9007199254740992.01,'
                       b'"userData":{"userId":"12345"}}}'),
        }
        for variant, raw in payloads.items():
            with self.subTest(variant=variant):
                self.response = httpx.Response(200, content=raw,
                    headers={"content-type": "application/json"})
                result = self.query(variant)
                self.assertEqual(result["wallet"], {
                    "coin": 9007199254740993, "cash": "9007199254740992.01"})
                self.assertIs(result["balance_observed"], True)
                self.assertIs(result["identity_verified"], True)
                self.assert_safe(result)

    def test_missing_or_invalid_wallet_fields_never_default_to_zero(self):
        for variant, coin_key, cash_key in (("kuaishou", "coinAmount", "cashAmountDisplay"),
                                             ("nebula", "totalCoin", "allCash")):
            for key in (coin_key, cash_key):
                body = self.body(variant)
                del body["data"][key]
                with self.subTest(variant=variant, missing=key):
                    self.assert_query_rejected(body, variant)
            for coin in (None, True, False, -1, "-1", 1.5, "1.5", "", "NaN", [], {}):
                with self.subTest(variant=variant, invalid_coin=repr(coin)):
                    self.assert_query_rejected(self.body(variant, coin=coin), variant)
            for cash in (None, True, False, -1, "-0.01", "", "NaN", "Infinity", float("inf"), [], {}):
                with self.subTest(variant=variant, invalid_cash=repr(cash)):
                    self.assert_query_rejected(self.body(variant, cash=cash), variant)

    def test_malformed_success_envelope_cannot_produce_a_wallet(self):
        for body in ([], None, {"result": 1}, {"result": 1, "data": []},
                     {"result": 1, "data": None}, {"result": True, "data": self.body()["data"]}):
            with self.subTest(body_type=type(body).__name__, envelope=repr(body)[:60]):
                self.assert_query_rejected(body)

    def test_official_protection_code_stops_once_and_does_not_echo_server_text(self):
        message = self.assert_query_rejected({
            "result": 50, "data": self.body()["data"],
            "error_msg": self.RAW_SECRET + self.SECRET,
            "captchaUrl": "https://evil.example/?token=private-query-token",
        })
        self.assertIn("50", message)

    def test_http_errors_and_redirects_never_follow_or_retry_or_echo_body(self):
        for status in (301, 302, 307, 401, 403, 429, 500, 503):
            with self.subTest(status=status):
                self.assert_query_rejected(httpx.Response(status, text=self.RAW_SECRET + self.SECRET,
                    headers={"location": "https://evil.example/?token=private-query-token"}))

    def test_invalid_json_and_transport_failures_are_safe_and_single_attempt(self):
        for response in (httpx.Response(200, text=self.RAW_SECRET + self.SECRET),
                         httpx.Response(200, content=b""),
                         httpx.Response(200, content=b"{invalid-json"),
                         httpx.ConnectError("https://evil.example/?token=" + self.SECRET),
                         httpx.ReadTimeout(self.RAW_SECRET + self.SECRET)):
            with self.subTest(failure=type(response).__name__):
                self.assert_query_rejected(response)
        self.assertEqual(core._read_json(core.CONFIG_PATH), self.initial)
        self.assertFalse(core.STATE_PATH.exists())

    def test_tampered_query_account_is_rejected_before_any_request(self):
        for changed in (None, {}, {"variant": "nebula"}, {"user_id": "99999"},
                        {"cookie": "bad-cookie-" + self.SECRET}):
            account = self.account()
            if changed is None:
                account = None
            elif changed:
                account.update(changed)
            else:
                account = {}
            with self.subTest(changed=None if changed is None else list(changed)):
                with self.assertRaises(activity.ActivityError) as caught:
                    activity.query_account(account, transport=self.transport)
                self.assert_safe(caught.exception)
        self.assertEqual(self.calls, [])

    def test_saved_app_credentials_are_masked_and_blank_save_preserves_them(self):
        app_cookie = "自有账号#" + self.cookie()
        public = core.save_config("kuaishou", {"app_accounts": app_cookie})
        self.assertEqual(public["app_accounts"], "")
        self.assertIs(public["has_app_accounts"], True)
        self.assert_safe(public)
        self.assertTrue(ks.has_credentials(core.load_config("kuaishou")))
        task = core.task("kuaishou")
        with patch.object(task, "running", False), patch.object(task, "start", return_value=True) as start:
            outcome = core.start_all(["kuaishou"])
        self.assertEqual(outcome["started"], ["kuaishou"])
        self.assertEqual(start.call_args.args[1]["app_accounts"], app_cookie)
        public = core.save_config("kuaishou", {"app_accounts": "  "})
        self.assertEqual(core.load_config("kuaishou")["app_accounts"], app_cookie)
        self.assertEqual(core._read_json(core.CONFIG_PATH)["rainyun"], self.initial["rainyun"])
        self.assert_safe(public)
        self.assertEqual(self.calls, [])

    def test_run_and_status_report_observed_balance_without_completing_rewards(self):
        config = {"accounts": "", "app_accounts": "自有账号#" + self.cookie()}
        observed = {"wallet": {"coin": 20, "cash": "0.30"},
                    "balance_observed": True, "identity_verified": False,
                    "variant_label": "快手普通版"}
        for entry in (ks.run, ks.status):
            with self.subTest(entry=entry.__name__):
                logs = []
                with patch.object(activity, "query_account", return_value=observed) as query, \
                        patch.object(ks, "profile", side_effect=AssertionError("web account conversion forbidden")):
                    result = entry(copy.deepcopy(config), logs.append)
                query.assert_called_once()
                self.assertTrue(result["query_ok"])
                self.assertIs(result["read_only"], True)
                self.assertIs(result["balance_observed"], True)
                self.assertIs(result["identity_verified"], False)
                self.assertFalse(result["ok"])
                self.assertEqual(result["tasks_completed"], 0)
                self.assertIs(result["reward_verified"], False)
                account = result["accounts"][0]
                self.assertEqual(account["wallet"], observed["wallet"])
                self.assertTrue(account["pending"])
                self.assertFalse(account["ok"])
                self.assertIs(account["identity_verified"], False)
                self.assertEqual(account["tasks_completed"], 0)
                self.assertIs(account["reward_verified"], False)
                self.assert_safe(result)
                self.assert_safe(logs)
        self.assertEqual(self.calls, [])
        self.assertEqual(core._read_json(core.CONFIG_PATH), self.initial)

    def test_one_app_query_failure_preserves_other_accounts_observed_balance(self):
        config = {"accounts": "", "app_accounts": "普通版#" + self.cookie() +
                  "\n极速版#" + self.cookie(kpn="NEBULA")}
        observed = {"wallet": {"coin": 88, "cash": "0.50"},
                    "balance_observed": True, "identity_verified": True,
                    "variant_label": "快手普通版"}
        with patch.object(activity, "query_account", side_effect=[observed, activity.ActivityError(
                "App 活动余额查询被官方请求校验拒绝（HTTP 200，业务码 50）")]) as query:
            logs = []
            result = ks.run(config, logs.append)
        self.assertEqual(query.call_count, 2)
        self.assertFalse(result["query_ok"])
        self.assertTrue(result["balance_observed"])
        self.assertFalse(result["identity_verified"])
        self.assertEqual(result["accounts"][0]["wallet"], observed["wallet"])
        self.assertNotIn("wallet", result["accounts"][1])
        self.assertIn("50", result["accounts"][1]["error"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["tasks_completed"], 0)
        self.assertFalse(result["reward_verified"])
        self.assert_safe(result)
        self.assert_safe(logs)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
