"""摇钱树普通签到离线测试；不读账号，不连接网络。"""
from copy import deepcopy
from datetime import datetime, timezone, timedelta
import hashlib
import hmac
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks.moneytree_actions import (
    MoneyTreeError, MoneyTreeHTTP, _signature, claim_free_sign_in, perform_free_sign_in,
)


NOW = int(datetime(2026, 11, 29, 17, 13, tzinfo=timezone(timedelta(hours=8))).timestamp())


def detail(wait=1):
    return {"waitState": wait, "lockExpireTime": "0",
            "optHour": {"rewardId": "2489", "rewardCnt": 50, "doublingCount": 2},
            "checkInList": [{"weekDay": day, "checkInState": int(wait == 3 and day == 7),
                             "checkInReward": {"rewardId": "2713", "rewardCnt": 1,
                                               "doublingCount": 2}} for day in range(1, 8)]}


def water_config(amount=10):
    return {"rewards": [{"giftId": "800", "giftNum": str(amount)}]}


def coin_config(amount=1):
    return {"rewards": [{"giftId": "PR-Cloud-20251105-75633524878", "giftName": "金币",
                         "giftNum": str(amount), "giftPlatType": "128"}]}


class FakeHTTP:
    def __init__(self, wait=1):
        self.now = NOW
        self.state = {"t": str(NOW)}
        self.detail = detail(wait)
        self.assets = {"assets": [{"assetId": "800", "assetNum": "7"}]}
        self.coin = 0
        self.claim_unit = "water"
        self.reward_map = {"2713": water_config(), "2489": water_config(1)}
        self.check_in_date = "20260101"
        self.calls = []
        self.submitted = False
        self.apply_claim = True
        self.claim_error = None
        self.after_errors = {}
        self.after_override = {}
        rid, count = ("2713", 1) if wait == 1 else ("2489", 50)
        self.response = {"waitState": 5, "rewardList": [{"rewardId": rid, "rewardCount": count}]}

    def coin_balance(self):
        self.calls.append(("CoinBalance", None))
        if self.submitted and "CoinBalance" in self.after_errors:
            raise self.after_errors["CoinBalance"]
        if self.submitted and "CoinBalance" in self.after_override:
            return self.after_override["CoinBalance"]
        return self.coin

    def request(self, method, data):
        self.calls.append((method, deepcopy(data)))
        if self.submitted and method in self.after_errors:
            raise self.after_errors[method]
        if self.submitted and method in self.after_override:
            return deepcopy(self.after_override[method])
        if method == "StateDetail":
            return deepcopy(self.state)
        if method == "CheckInDetail":
            return deepcopy(self.detail)
        if method == "Assets":
            return deepcopy(self.assets)
        if method == "CheckIn":
            self.submitted = True
            if self.apply_claim:
                rid = str(self.response["rewardList"][0]["rewardId"])
                count = self.response["rewardList"][0]["rewardCount"]
                amount = sum(int(gift["giftNum"]) for gift in self.reward_map[rid]["rewards"]) * count
                self.detail["waitState"] = 5
                self.detail["lockExpireTime"] = str(NOW + 3600)
                self.detail["checkInList"][6]["checkInState"] = 1
                if self.claim_unit == "coin":
                    self.coin += amount
                else:
                    self.assets["assets"][0]["assetNum"] = str(int(self.assets["assets"][0]["assetNum"]) + amount)
            if self.claim_error:
                raise self.claim_error
            return deepcopy(self.response)
        raise AssertionError(method)

    def run(self):
        return claim_free_sign_in(self, clock=lambda: self.now)

    def writes(self):
        return [call for call in self.calls if call[0] == "CheckIn"]


class ClaimTests(unittest.TestCase):
    def test_sunday_normal_exact_payload_and_independent_verification(self):
        http = FakeHTTP()
        result = http.run()
        self.assertEqual((result["state"], result["changed"], result["verified"]), ("claimed", True, True))
        self.assertEqual(http.writes(), [("CheckIn", {"weekDay": 7, "type": 1, "ad": None})])
        self.assertEqual([call[0] for call in http.calls], ["StateDetail", "CheckInDetail", "Assets",
                         "CheckIn", "StateDetail", "CheckInDetail", "Assets"])
        self.assertEqual(result["readback"]["inventory_delta"], 10)

    def test_hourly_normal_uses_hour_reward(self):
        http = FakeHTTP(3)
        result = http.run()
        self.assertTrue(result["verified"])
        self.assertEqual(result["rewards"], [{"rewardId": 2489, "rewardCount": 50}])
        self.assertEqual(result["readback"]["inventory_delta"], 50)

    def test_coin_reward_uses_independent_coin_balance_and_verifies(self):
        http = FakeHTTP()
        http.reward_map["2713"] = coin_config(1)
        http.detail["checkInList"][6]["checkInReward"]["rewardCnt"] = 100
        http.response["rewardList"][0]["rewardCount"] = 100
        http.claim_unit = "coin"
        http.coin = 0
        result = http.run()
        self.assertEqual((result["state"], result["changed"], result["verified"]), ("claimed", True, True))
        self.assertEqual(result["readback"]["unit"], "coin")
        self.assertEqual(result["readback"]["asset_id"], "coin")
        self.assertEqual(result["readback"]["inventory_before"], 0)
        self.assertEqual(result["readback"]["inventory_after"], 100)
        self.assertEqual(result["readback"]["inventory_delta"], 100)
        self.assertEqual([call[0] for call in http.calls], ["StateDetail", "CheckInDetail", "CoinBalance",
                         "CheckIn", "StateDetail", "CheckInDetail", "Assets", "CoinBalance"])

    def test_coin_reward_must_match_all_config_fields_before_write(self):
        variants = (
            {"giftId": "PR-Cloud-20251105-75633524878", "giftName": "金币", "giftNum": "1", "giftPlatType": "129"},
            {"giftId": "PR-Cloud-20251105-75633524878", "giftName": "金币", "giftNum": "1"},
            {"giftId": "PR-Other-20251105-75633524878", "giftName": "金币", "giftNum": "1", "giftPlatType": "128"},
            {"giftId": "PR-Cloud-20251105-75633524878", "giftName": "水滴", "giftNum": "1", "giftPlatType": "128"},
            {"giftId": "800", "giftName": "金币", "giftNum": "1", "giftPlatType": "128"},
        )
        for gift in variants:
            with self.subTest(gift=gift):
                http = FakeHTTP()
                http.reward_map["2713"] = {"rewards": [gift]}
                self.assertEqual(http.run()["state"], "unsupported_reward")
                self.assertFalse(http.writes())

    def test_coin_reward_mixed_with_water_is_blocked_before_write(self):
        http = FakeHTTP()
        http.reward_map["2713"] = {"rewards": [
            coin_config()["rewards"][0],
            {"giftId": "800", "giftName": "水滴", "giftNum": "1", "giftPlatType": "0"},
        ]}
        self.assertEqual(http.run()["state"], "unsupported_reward")
        self.assertFalse(http.writes())

    def test_coin_balance_mismatch_or_read_error_is_unconfirmed(self):
        for mode in ("mismatch", "error"):
            http = FakeHTTP()
            http.reward_map["2713"] = coin_config(1)
            http.claim_unit = "coin"
            if mode == "mismatch":
                http.apply_claim = False
            else:
                http.after_errors["CoinBalance"] = MoneyTreeError("private")
            result = http.run()
            self.assertEqual((result["state"], result["changed"], result["verified"]),
                             ("unconfirmed", True, False))
            self.assertEqual(len(http.writes()), 1)
            self.assertNotIn("private", json.dumps(result))

    def test_unknown_current_2713_is_blocked_before_write(self):
        http = FakeHTTP()
        http.reward_map = {}
        result = http.run()
        self.assertEqual((result["state"], result["changed"], result["verified"]),
                         ("unsupported_reward", False, False))
        self.assertEqual([call[0] for call in http.calls], ["StateDetail", "CheckInDetail"])
        self.assertFalse(http.writes())

    def test_non_water_and_mixed_rewards_blocked(self):
        for gifts in ([{"giftId": "128", "giftNum": 1}],
                      [{"giftId": "unknown", "giftNum": 1}],
                      [{"giftId": "800", "giftNum": 1}, {"giftId": "128", "giftNum": 1}]):
            http = FakeHTTP()
            http.reward_map["2713"] = {"rewards": gifts}
            self.assertEqual(http.run()["state"], "unsupported_reward")
            self.assertFalse(http.writes())

    def test_ad_locked_unknown_states_never_write(self):
        for wait in (0, 2, 4, 5):
            http = FakeHTTP(wait)
            self.assertEqual(http.run()["state"], "not_available")
            self.assertFalse(http.writes())

    def test_explicit_future_lock_and_future_feature_date_never_write(self):
        for mode in ("lock", "date"):
            http = FakeHTTP()
            if mode == "lock": http.detail["lockExpireTime"] = str(NOW + 5)
            else: http.check_in_date = "20261201"
            self.assertEqual(http.run()["state"], "not_available")
            self.assertFalse(http.writes())

    def test_server_time_and_calendar_validation_before_write(self):
        for mode in ("stale", "duplicate", "missing", "bool", "state"):
            http = FakeHTTP()
            if mode == "stale": http.state["t"] = str(NOW - 301)
            elif mode == "duplicate": http.detail["checkInList"][6]["weekDay"] = 1
            elif mode == "missing": http.detail["checkInList"].pop()
            elif mode == "bool": http.detail["waitState"] = True
            else: http.detail["checkInList"][6]["checkInState"] = 1
            with self.subTest(mode=mode), self.assertRaises(MoneyTreeError): http.run()
            self.assertFalse(http.writes())

    def test_no_replay_after_confirmed_claim(self):
        http = FakeHTTP()
        http.run()
        self.assertEqual(http.run()["state"], "not_available")
        self.assertEqual(len(http.writes()), 1)

    def test_success_response_without_real_balance_or_state_is_unconfirmed(self):
        http = FakeHTTP()
        http.apply_claim = False
        result = http.run()
        self.assertEqual((result["state"], result["changed"], result["verified"]), ("unconfirmed", True, False))
        self.assertEqual(len(http.writes()), 1)

    def test_timeout_after_applied_write_stays_unconfirmed_and_reads_back(self):
        http = FakeHTTP()
        http.claim_error = MoneyTreeError("private session forbidden", error_source="transport")
        result = http.run()
        self.assertEqual((result["state"], result["changed"], result["verified"]), ("unconfirmed", True, False))
        self.assertEqual(result["readback"]["inventory_delta"], 10)
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual(len(http.writes()), 1)

    def test_readback_error_does_not_prevent_other_readback_or_retry(self):
        http = FakeHTTP()
        http.after_errors["CheckInDetail"] = RuntimeError("secret")
        result = http.run()
        self.assertEqual(result["state"], "unconfirmed")
        self.assertEqual(http.calls[-1], ("Assets", {}))
        self.assertEqual(len(http.writes()), 1)
        self.assertNotIn("secret", json.dumps(result))

    def test_response_reward_mismatch_and_extra_balance_not_success(self):
        for mode in ("response", "balance", "day"):
            http = FakeHTTP()
            if mode == "response": http.response["rewardList"][0]["rewardCount"] = 2
            elif mode == "balance": http.after_override["Assets"] = {"assets": [{"assetId": 800, "assetNum": 18}]}
            else: http.after_override["StateDetail"] = {"t": str(NOW + 86400)}
            self.assertEqual(http.run()["state"], "unconfirmed")
            self.assertEqual(len(http.writes()), 1)

    def test_invalid_inventory_is_not_silently_zero(self):
        for rows in (None, [{"assetId": 800, "assetNum": True}],
                     [{"assetId": 800, "assetNum": 1}] * 2):
            http = FakeHTTP()
            http.assets["assets"] = rows
            with self.assertRaises(MoneyTreeError): http.run()
            self.assertFalse(http.writes())


class Response:
    status = 200
    def __init__(self, data): self.data = data
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def read(self, count): return json.dumps(self.data).encode()[:count]


class Opener:
    def __init__(self, results): self.results, self.requests = list(results), []
    def open(self, request, timeout):
        self.requests.append(request)
        result = self.results.pop(0)
        if isinstance(result, Exception): raise result
        return Response(result)


class Client:
    cookie = "qqmusic_key=offline-test-only"
    user_agent = "Offline test"


SESSION = {"error_code": 0, "data": {"openid": "offline-openid", "session_key": "YWJj"}}


class ProtocolTests(unittest.TestCase):
    def test_entry_reads_config_once_before_calling_claim(self):
        config = {"reward": {"v": 7, "rewardMap": {"2489": water_config(1)}}}
        opener = Opener([SESSION, config])
        result = {"state": "offline-sentinel"}

        def inspect_claim(http):
            self.assertEqual(http.reward_map, config["reward"]["rewardMap"])
            self.assertEqual(len(opener.requests), 2)
            return result

        with patch("urllib.request.build_opener", return_value=opener), patch(
                "modules.qq_tasks.moneytree_actions.claim_free_sign_in",
                side_effect=inspect_claim) as claim:
            self.assertIs(perform_free_sign_in(Client()), result)
        claim.assert_called_once()
        self.assertEqual([request.full_url.split("?")[0].rsplit("/", 1)[-1]
                          for request in opener.requests], ["quickSession", "Config"])

    def test_entry_config_failure_stops_without_claim_or_checkin(self):
        failure = urllib.error.HTTPError("https://example.invalid", 500, "secret", {}, None)
        opener = Opener([SESSION, failure])
        with patch("urllib.request.build_opener", return_value=opener), patch(
                "modules.qq_tasks.moneytree_actions.claim_free_sign_in") as claim:
            with self.assertRaises(MoneyTreeError) as caught:
                perform_free_sign_in(Client())
        self.assertEqual(caught.exception.error_code, 500)
        self.assertFalse(caught.exception.changed)
        claim.assert_not_called()
        self.assertEqual([request.full_url.split("?")[0].rsplit("/", 1)[-1]
                          for request in opener.requests], ["quickSession", "Config"])

    def test_successful_config_is_required_to_unlock_verified_water_transport(self):
        after = detail(5)
        after["checkInList"][6]["checkInState"] = 1
        config = {"base": {"v": 3, "checkIn": {"checkInDate": "20260101"}},
                  "reward": {"v": 7, "rewardMap": {"2713": water_config()}},
                  "tree": {"v": 2}, "template": {"version": "template-1"},
                  "theme": {"version": "theme-4"}}
        opener = Opener([SESSION, config, {"t": str(NOW)}, detail(),
                         {"assets": [{"assetId": 800, "assetNum": 7}]},
                         {"rewardList": [{"rewardId": 2713, "rewardCount": 1}]},
                         {"t": str(NOW)}, after,
                         {"assets": [{"assetId": 800, "assetNum": 17}]}])
        with patch("urllib.request.build_opener", return_value=opener), patch("time.time", return_value=NOW):
            http = MoneyTreeHTTP(Client())
            http.request("Config")
            result = claim_free_sign_in(http, clock=lambda: NOW)
        self.assertTrue(result["verified"])
        request = opener.requests[5]
        self.assertEqual(json.loads(request.data), {"weekDay": 7, "type": 1, "ad": None})
        heads = {k.lower(): v for k, v in request.header_items()}
        self.assertEqual(json.loads(heads["x-gopen-game-opt-ver"]),
                         dict(v_base=3, v_gift=7, v_tree=2,
                              v_template="template-1", v_theme="theme-4"))

    def test_config_no_cache_payload_and_version_header_match_official_types(self):
        versions = dict(v_base=0, v_gift=0, v_tree=0, v_template="", v_theme="")
        opener = Opener([SESSION, {}])
        with patch("urllib.request.build_opener", return_value=opener):
            http = MoneyTreeHTTP(Client())
            http.request("Config", versions)
        request = opener.requests[1]
        self.assertEqual(json.loads(request.data), versions)
        heads = {k.lower(): v for k, v in request.header_items()}
        self.assertEqual(json.loads(heads["x-gopen-game-opt-ver"]), versions)

    def test_config_string_versions_are_preserved_in_next_request_body_and_header(self):
        config = {"base": {"v": 3}, "reward": {"v": 7}, "tree": {"v": 2},
                  "template": {"v": 99, "version": "template-20261130"},
                  "theme": {"v": 99, "version": "theme-20261130"}}
        expected = dict(v_base=3, v_gift=7, v_tree=2,
                        v_template="template-20261130", v_theme="theme-20261130")
        opener = Opener([SESSION, config, {}])
        with patch("urllib.request.build_opener", return_value=opener):
            http = MoneyTreeHTTP(Client())
            http.request("Config")
            http.request("Config", expected)
        request = opener.requests[2]
        self.assertEqual(json.loads(request.data), expected)
        heads = {k.lower(): v for k, v in request.header_items()}
        self.assertEqual(json.loads(heads["x-gopen-game-opt-ver"]), expected)

    def test_config_wrong_request_types_fail_before_network(self):
        versions = dict(v_base=0, v_gift=0, v_tree=0, v_template="", v_theme="")
        opener = Opener([SESSION])
        with patch("urllib.request.build_opener", return_value=opener):
            http = MoneyTreeHTTP(Client())
            for change in ({"v_template": 0}, {"v_theme": 0}, {"v_base": False},
                           {"v_gift": "0"}, {"v_tree": 0.0}):
                with self.subTest(change=change), self.assertRaises(MoneyTreeError):
                    http.request("Config", {**versions, **change})
        self.assertEqual(len(opener.requests), 1)

    def test_malformed_config_version_cannot_partially_update_cache(self):
        for bad in (True, 1, None, "bad\r\nversion", "x" * 257):
            config = {"base": {"v": 3}, "template": {"version": bad}}
            opener = Opener([SESSION, config, {}])
            with patch("urllib.request.build_opener", return_value=opener):
                http = MoneyTreeHTTP(Client())
                with self.subTest(bad=bad), self.assertRaises(MoneyTreeError):
                    http.request("Config")
                http.request("Assets")
            heads = {k.lower(): v for k, v in opener.requests[2].header_items()}
            self.assertEqual(json.loads(heads["x-gopen-game-opt-ver"]),
                             dict(v_base=0, v_gift=0, v_tree=0, v_template="", v_theme=""))

    def test_signature_includes_versions_and_actual_json_and_query(self):
        url = "https://apigame.y.qq.com/game_tree.Api/Assets?t=123"
        headers = {"Accept": "application/json", "Content-Type": "application/json",
                   "X-GOpen-App-Id": "30000037", "x-gopen-game-opt-ver": "{}"}
        canonical = "POST\napplication/json\napplication/json\n{}\nx-gopen-app-id:30000037\nx-gopen-game-opt-ver:{}\n/game_tree.Api/Assets?t=123"
        expected = hmac.new(b"abc", canonical.encode(), hashlib.sha256).hexdigest()
        self.assertEqual(_signature(url, "{}", headers, "YWJj"), expected)
        headers["x-gopen-game-opt-ver"] = "1"
        self.assertNotEqual(_signature(url, "{}", headers, "YWJj"), expected)

    def test_fixed_appid_headers_empty_object_and_no_redirect_handler(self):
        opener = Opener([SESSION, {"assets": []}])
        with patch("urllib.request.build_opener", return_value=opener) as build:
            http = MoneyTreeHTTP(Client())
            http.request("Assets", None)
        self.assertEqual(json.loads(opener.requests[0].data), {"appid": "30000037", "platid": 4})
        request = opener.requests[1]
        heads = {k.lower(): v for k, v in request.header_items()}
        self.assertEqual(heads["x-gopen-app-id"], "30000037")
        self.assertEqual(json.loads(heads["x-gopen-game-opt-ver"]),
                         dict(v_base=0, v_gift=0, v_tree=0, v_template="", v_theme=""))
        self.assertEqual(request.data, b"{}")
        self.assertEqual(request.get_method(), "POST")
        handler = build.call_args.args[0]
        self.assertIsNone(handler.redirect_request(None, None, 302, "", {}, "https://elsewhere.invalid"))

    def test_all_unrelated_and_malformed_writes_are_rejected_before_network(self):
        opener = Opener([SESSION])
        with patch("urllib.request.build_opener", return_value=opener):
            http = MoneyTreeHTTP(Client())
            for method in ("WaterPoolGet", "SignIn", "Shake", "WateringSelf", "StageGet", "InviteAward"):
                with self.assertRaises(MoneyTreeError): http.request(method, {})
            for payload in ({"weekDay": 7, "type": 10, "ad": None},
                            {"weekDay": 7, "type": 1, "ad": {}},
                            {"weekDay": True, "type": 1, "ad": None}):
                with self.assertRaises(MoneyTreeError): http.request("CheckIn", payload)
        self.assertEqual(len(opener.requests), 1)

    def test_http500_never_retried_and_error_excludes_body(self):
        failure = urllib.error.HTTPError("https://example.invalid/private-session", 500, "secret", {}, io.BytesIO(b"secret"))
        opener = Opener([SESSION, failure])
        with patch("urllib.request.build_opener", return_value=opener):
            http = MoneyTreeHTTP(Client())
            with self.assertRaises(MoneyTreeError) as caught: http.request("Config")
        self.assertEqual(len(opener.requests), 2)
        self.assertEqual(caught.exception.error_code, 500)
        self.assertFalse(caught.exception.changed)
        self.assertNotIn("secret", str(caught.exception))
        self.assertNotIn("private-session", str(caught.exception))

    def test_low_level_cannot_bypass_reward_guard_or_day(self):
        opener = Opener([SESSION])
        with patch("urllib.request.build_opener", return_value=opener), patch("time.time", return_value=NOW):
            http = MoneyTreeHTTP(Client())
            http._state, http._detail = {"t": str(NOW)}, detail()
            http._state_observed_at = NOW
            with self.assertRaises(MoneyTreeError): http.request("CheckIn", {"weekDay": 7, "type": 1, "ad": None})
            http.reward_map = {"2713": water_config()}
            with self.assertRaises(MoneyTreeError): http.request("CheckIn", {"weekDay": 6, "type": 1, "ad": None})
        self.assertEqual(len(opener.requests), 1)

    def test_transport_locks_out_second_checkin_after_unknown_write(self):
        failure = urllib.error.HTTPError("https://example.invalid", 500, "secret", {}, None)
        opener = Opener([SESSION, failure])
        with patch("urllib.request.build_opener", return_value=opener), patch("time.time", return_value=NOW):
            http = MoneyTreeHTTP(Client())
            http._state, http._detail = {"t": str(NOW)}, detail()
            http._state_observed_at = NOW
            http.reward_map = {"2713": water_config()}
            for index in range(2):
                with self.assertRaises(MoneyTreeError) as caught:
                    http.request("CheckIn", {"weekDay": 7, "type": 1, "ad": None})
                self.assertEqual(caught.exception.changed, index == 0)
        self.assertEqual(len(opener.requests), 2)

    def test_cached_state_crossing_midnight_cannot_use_old_weekday(self):
        midnight = int(datetime(2026, 11, 30, 0, 0, tzinfo=timezone(timedelta(hours=8))).timestamp())
        opener = Opener([SESSION])
        with patch("urllib.request.build_opener", return_value=opener), patch("time.time", return_value=midnight + 1):
            http = MoneyTreeHTTP(Client())
            http._state, http._detail = {"t": str(midnight - 1)}, detail()
            http._state_observed_at = midnight - 1
            http.reward_map = {"2713": water_config()}
            with self.assertRaises(MoneyTreeError):
                http.request("CheckIn", {"weekDay": 7, "type": 1, "ad": None})
        self.assertEqual(len(opener.requests), 1)


if __name__ == "__main__":
    unittest.main()
