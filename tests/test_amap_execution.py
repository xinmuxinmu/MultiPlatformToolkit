"""Offline authentication, protocol and reward-command boundary tests."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.amap import activity


CONTEXT = {"act_id": "demo-act", "scene": "ugc.test:detail"}
SECRET = "synthetic-cookie-private-value"


def cookie(**values):
    return {"name": "sessionid", "value": SECRET, "domain": ".amap.com",
            "path": "/", "secure": True, "expires": -1, **values}


def identity(*cookies, **values):
    return {"uid": "synthetic-user", "cookies": list(cookies or [cookie()]), **values}


def jsonp(value):
    return activity.CALLBACK + "(" + json.dumps(value) + ");"


def index_data(**values):
    return {"actId": CONTEXT["act_id"], "actType": "act_detail_v2", "isLogin": True,
            "userActStatus": 3, "actStatus": 2,
            "actData": {"common": {"roundList": [{"roundId": "round-one", "stepList": [
                {"task_id": "parent-one", "stepId": "child-one", "status": 1}]}]}},
            "actMaterial": {"ugc_comment_task": {"actRecv": 1}}, **values}


class ExecutionProtocolTests(unittest.TestCase):
    def client(self, handler):
        return activity.ActivityClient(transport=httpx.MockTransport(handler), clock=lambda: 1234.5)

    def response_client(self, value):
        return self.client(lambda request: httpx.Response(200, text=jsonp(value)))

    def test_authenticated_index_keeps_exact_logical_array_and_scoped_cookie(self):
        def handler(request):
            self.assertEqual(request.method, "GET")
            self.assertEqual(str(request.url.copy_with(query=None)), activity.PROXY_URL)
            values = parse_qs(request.url.query.decode())
            self.assertEqual(values["urlname"], [activity.INDEX_URL])
            self.assertEqual(values["method"], ["get"])
            self.assertEqual(json.loads(values["param"][0]), [
                {"ts": 1234500, "sign": 1}, {"uid": "synthetic-user"},
                {"act_id": "demo-act"}, {"act_type": "act_detail_v2"},
                {"models": ""}, {"scene": CONTEXT["scene"]}])
            self.assertEqual(request.headers["cookie"], "sessionid=" + SECRET)
            self.assertNotIn("authorization", request.headers)
            return httpx.Response(200, text=jsonp({"code": 1, "data": index_data()}))
        result = self.client(handler).read(CONTEXT, identity())
        self.assertTrue(result["_execution"]["can_claim_parent"])
        self.assertEqual(result["credential_mode"], "authenticated")
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertNotIn("synthetic-user", json.dumps(result))

    def test_parent_claim_exact_logical_post_does_not_send_ts_or_bonus_id(self):
        calls = []
        def handler(request):
            calls.append(request)
            self.assertEqual(request.method, "GET")
            self.assertEqual(str(request.url.copy_with(query=None)), activity.PROXY_URL)
            values = parse_qs(request.url.query.decode())
            self.assertEqual(values["method"], ["post"])
            self.assertEqual(values["urlname"], [activity.REWARD_URL])
            self.assertEqual(json.loads(values["param"][0]), [
                {"act_id": "demo-act", "sign": 1}, {"scene": CONTEXT["scene"]},
                {"task_id": "parent-one", "sign": 1}, {"task_type": "parent"},
                {"tier": 1}, {"uid": "synthetic-user"}])
            return httpx.Response(200, text=jsonp({"code": 1, "data": {"uid": SECRET}}))
        result = self.client(handler).claim_parent(CONTEXT, identity(), "parent-one")
        self.assertEqual(result, {"accepted": True, "code": 1, "reason": "accepted"})
        self.assertNotIn("completed", result)
        self.assertEqual(len(calls), 1)
        self.assertNotIn(SECRET, json.dumps(result))

    def test_business_failures_have_fixed_reasons_without_raw_server_message(self):
        reasons = {1323: "already_claimed", 1336: "incomplete", 1302: "task_missing",
                   1322: "activity_ended", 1334: "activity_expired", 14: "login_required",
                   171: "different_device", 999: "business_error"}
        for code, reason in reasons.items():
            with self.subTest(code=code):
                client = self.response_client({"code": str(code), "message": SECRET})
                result = client.claim_parent(CONTEXT, identity(), "parent-one")
                self.assertEqual(result, {"accepted": False, "code": code, "reason": reason})
                self.assertNotIn(SECRET, json.dumps(result))

    def test_bonus_snapshot_uses_record_ids_not_task_or_award_ids(self):
        def handler(request):
            values = parse_qs(request.url.query.decode())
            self.assertEqual(values["urlname"], [activity.BONUS_URL])
            self.assertEqual(values["method"], ["get"])
            self.assertEqual(json.loads(values["param"][0]), [
                {"uid": "synthetic-user"}, {"tid": "", "sign": 1},
                {"act_id": "demo-act"}, {"scene": CONTEXT["scene"]}])
            return httpx.Response(200, text=jsonp({"code": 1, "data": {"bonusList": [
                {"record_id_str": "record-one", "bonus_id_str": "award-one", "name": "Reward",
                 "rewardTime": "123", "bonusType": "5", "token": SECRET,
                 "bonusMaterial": {"button": {"jumpUrl": "https://invalid/" + SECRET}}},
                {"record_id_str": "record-one"}, {"name": "No record id"}]}}))
        result = self.client(handler).bonus_records(CONTEXT, identity())
        self.assertEqual(result["record_ids"], {"record-one"})
        self.assertEqual(result["records"][0], {"record_id": "record-one", "award_id": "award-one",
                         "name": "Reward", "reward_time": 123, "bonus_type": 5})
        self.assertNotIn(SECRET, repr(result))

    def test_explicit_app_tid_is_preserved_without_uid_substitution(self):
        def handler(request):
            values = parse_qs(request.url.query.decode())
            self.assertEqual(json.loads(values["param"][0])[1], {"tid": "app-tid", "sign": 1})
            return httpx.Response(200, text=jsonp({"code": 1, "data": {"bonusList": []}}))
        self.client(handler).bonus_records(CONTEXT, identity(tid="app-tid"))

    def test_write_and_bonus_read_require_cookie_authorized_for_proxy(self):
        calls = []
        client = self.client(lambda request: calls.append(request))
        for cookies in ([], [cookie(domain="www.amap.com")], [cookie(domain="amap.com")]):
            data = {"uid": "synthetic-user", "cookies": cookies}
            for method in (lambda: client.claim_parent(CONTEXT, data, "parent-one"),
                           lambda: client.bonus_records(CONTEXT, data)):
                with self.assertRaises(activity.AmapError):
                    method()
        self.assertEqual(calls, [])

    def test_bad_context_identity_and_task_ids_do_not_reach_transport(self):
        calls = []
        client = self.client(lambda request: calls.append(request))
        for data in (None, {}, {"uid": True, "cookies": []},
                     {"uid": "synthetic-user", "cookies": "invalid"},
                     {"uid": "synthetic-user", "cookies": [cookie()] * 201}):
            with self.subTest(data=type(data).__name__), self.assertRaises(activity.AmapError):
                client.claim_parent(CONTEXT, data, "parent-one")
        for task_id in (None, True, "", "a" * 129, "https://invalid/task", {"task_id": "parent-one"}):
            with self.assertRaises(activity.AmapError):
                client.claim_parent(CONTEXT, identity(), task_id)
        with self.assertRaises(activity.AmapError):
            client.claim_parent({**CONTEXT, "url": "https://invalid"}, identity(), "parent-one")
        self.assertEqual(calls, [])

    def test_transport_errors_redirects_and_payload_limits_are_sanitized(self):
        calls = []
        def redirected(request):
            calls.append(request)
            return httpx.Response(302, headers={"Location": "https://invalid/" + SECRET})
        with self.assertRaises(activity.AmapError) as caught:
            self.client(redirected).claim_parent(CONTEXT, identity(), "parent-one")
        self.assertEqual(len(calls), 1)
        self.assertNotIn(SECRET, str(caught.exception))
        with patch.object(activity, "MAX_RESPONSE_BYTES", 20), self.assertRaises(activity.AmapError):
            self.response_client({"code": 1, "message": "x" * 100}).claim_parent(CONTEXT, identity(), "parent-one")
        def failed(request):
            raise httpx.ConnectError(SECRET, request=request)
        with self.assertRaises(activity.AmapError) as caught:
            self.client(failed).bonus_records(CONTEXT, identity())
        self.assertNotIn(SECRET, str(caught.exception))

    def test_reward_list_missing_malformed_and_oversized_do_not_produce_empty_proof(self):
        for data in ({}, {"bonusList": {}}, {"bonusList": [None]}, {"bonusList": [{}] * 1001}):
            with self.subTest(data_type=type(data).__name__), self.assertRaises(activity.AmapError):
                self.response_client({"code": 1, "data": data}).bonus_records(CONTEXT, identity())
        with self.assertRaises(activity.AmapError):
            self.response_client({"code": 14, "message": SECRET}).bonus_records(CONTEXT, identity())

    def test_jsonp_validation_applies_to_commands_as_well_as_reads(self):
        for body in (jsonp({"code": 1}) + "alert(1)", jsonp({"code": True}),
                     jsonp({"code": 1.0}), "otherCallback({})", jsonp({"code": -1})):
            with self.subTest(body=body), self.assertRaises(activity.AmapError):
                self.client(lambda r: httpx.Response(200, text=body)).claim_parent(CONTEXT, identity(), "parent-one")


class CookieScopeTests(unittest.TestCase):
    def header(self, *values):
        return activity._cookie_header(list(values), 1234.5)

    def test_domain_and_host_only_scope(self):
        cases = [(cookie(), True), (cookie(domain="wb.amap.com"), True),
                 (cookie(domain=".wb.amap.com"), True),
                 (cookie(domain="amap.com", hostOnly=False), True),
                 (cookie(domain=".amap.com", hostOnly=True), False),
                 (cookie(domain="amap.com"), False), (cookie(domain="www.amap.com"), False),
                 (cookie(domain="wb.amap.com.invalid"), False), (cookie(domain=".com"), False),
                 (cookie(domain=".amap.com", hostOnly="false"), False)]
        for item, expected in cases:
            with self.subTest(domain=item["domain"], hostOnly=item.get("hostOnly")):
                self.assertEqual(bool(self.header(item)), expected)

    def test_path_is_a_directory_or_exact_match_not_simple_prefix(self):
        for path, expected in [("/", True), ("/channel.php", True), ("/channel", False),
                               ("/channel.php/", False), ("/other/", False), ("", False),
                               ("channel.php", False), ("/\n", False)]:
            with self.subTest(path=path):
                self.assertEqual(bool(self.header(cookie(path=path))), expected)
        self.assertEqual(self.header(cookie(name="root"), cookie(name="exact", path="/channel.php")),
                         "exact=" + SECRET + "; root=" + SECRET)

    def test_secure_and_expiry_are_checked_without_reinterpreting_milliseconds(self):
        for values, expected in [({"expires": -1}, True), ({"expires": 1235}, True),
                ({"expires": 1234.5}, False), ({"expires": 0}, False),
                ({"expires": float("nan")}, False), ({"expires": "9999"}, False),
                ({"expires": 10 ** 1000}, False), ({"expires": 1800000000000}, False),
                ({"expires": True}, False), ({"secure": False}, True), ({"secure": "true"}, False)]:
            with self.subTest(values=values):
                self.assertEqual(bool(self.header(cookie(**values))), expected)
        with patch.object(activity, "PROXY_URL", "http://wb.amap.com/channel.php"):
            self.assertEqual(self.header(cookie()), "")

    def test_cookie_header_injection_and_oversized_values_are_ignored(self):
        for values in ({"name": "bad;name"}, {"value": "a; injected=b"}, {"value": "a\nb"},
                       {"value": "a b"}, {"value": "x" * 8193}, {"value": "中文"}):
            with self.subTest(values=values):
                self.assertEqual(self.header(cookie(**values)), "")


class EligibilityMetadataTests(unittest.TestCase):
    def snapshot(self, data, material=None):
        client = activity.ActivityClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, text=jsonp({"code": 1, "data": data}))))
        return client.read(CONTEXT, material or identity())

    def test_parent_metadata_uses_first_round_and_task_id_not_child_step_id(self):
        result = self.snapshot(index_data())
        self.assertEqual(result["_execution"], {"activity_id": "demo-act", "scene": CONTEXT["scene"],
            "round_id": "round-one", "parent_task_id": "parent-one", "user_act_status": 3,
            "act_status": 2, "act_recv": 1, "authenticated": True, "can_claim_parent": True})
        self.assertFalse(result["tasks"][0]["can_execute"])

    def test_status3_alone_is_insufficient_for_execution(self):
        for values in ({"isLogin": False}, {"isLogin": "true"}, {"userActStatus": 1},
                       {"userActStatus": 2}, {"userActStatus": 4}, {"userActStatus": 5},
                       {"actStatus": None}, {"actStatus": 0}, {"actStatus": 3}, {"actStatus": 4},
                       {"actStatus": 999}, {"actStatus": "invalid"}, {"actStatus": True},
                       {"actStatus": 1.0}, {"actStatus": {}}, {"actStatus": []}, {"actData": {}},
                       {"actData": {"common": {"roundList": [{"stepList": [{"task_id": "x"}]}]}}}):
            with self.subTest(values=values):
                self.assertFalse(self.snapshot(index_data(**values))["_execution"]["can_claim_parent"])

    def test_missing_activity_status_allows_authenticated_ready_parent(self):
        data = index_data()
        data.pop("actStatus")
        result = self.snapshot(data)
        self.assertEqual(result["_execution"], {"activity_id": "demo-act", "scene": CONTEXT["scene"],
            "round_id": "round-one", "parent_task_id": "parent-one", "user_act_status": 3,
            "act_status": None, "act_recv": 1, "authenticated": True, "can_claim_parent": True})

    def test_missing_activity_status_keeps_identity_status_and_parent_guards(self):
        for values in ({"isLogin": False}, {"isLogin": "true"},
                       {"userActStatus": 1}, {"userActStatus": 2},
                       {"userActStatus": 4}, {"userActStatus": 5},
                       {"actData": {}},
                       {"actData": {"common": {"roundList": [{"roundId": "round-one", "stepList": [{}]}]}}},
                       {"actData": {"common": {"roundList": [{"stepList": [{"task_id": "x"}]}]}}}):
            with self.subTest(values=values):
                data = index_data(**values)
                data.pop("actStatus")
                self.assertFalse(self.snapshot(data)["_execution"]["can_claim_parent"])
        data = index_data()
        data.pop("actStatus")
        result = self.snapshot(data, identity(cookie(domain="www.amap.com")))
        self.assertFalse(result["_execution"]["authenticated"])
        self.assertFalse(result["_execution"]["can_claim_parent"])

    def test_unscoped_identity_cannot_enable_a_command_even_if_server_returns_login_true(self):
        result = self.snapshot(index_data(), identity(cookie(domain="www.amap.com")))
        self.assertFalse(result["is_login"])
        self.assertFalse(result["task_data_available"])
        self.assertEqual(result["tasks"], [])
        self.assertFalse(result["_execution"]["authenticated"])
        self.assertFalse(result["_execution"]["can_claim_parent"])

    def test_anonymous_read_has_no_private_execution_metadata(self):
        client = activity.ActivityClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, text=jsonp({"code": 1, "data": index_data()}))))
        result = client.read(CONTEXT)
        self.assertNotIn("_execution", result)
        self.assertEqual(result["credential_mode"], "anonymous")


if __name__ == "__main__":
    unittest.main()
