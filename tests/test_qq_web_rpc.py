"""Offline guard tests for the experimental, fixed-read web RPC transport."""
import base64
import json
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks import web_rpc as rpc


COOKIE = "uin=12345678; qqmusic_key=private-cookie-value"


def bare_client():
    client = object.__new__(rpc.WebReadClient)
    client.uin = "12345678"
    client.cookie = COOKIE
    client._comm = {"ct": 24, "cv": 4747474, "uin": 12345678}
    client._asset = Path("public-vendor.js")
    return client


class FixedReadAllowlistTests(unittest.TestCase):
    def test_only_exact_read_methods_and_parameters_are_allowed(self):
        for module, method, param in (
            (*rpc._BAR, rpc._BAR_PARAM),
            (*rpc._MEDALS, rpc._MEDALS_PARAM),
        ):
            self.assertEqual(rpc.WebReadClient._read_request(module, method, dict(param)),
                             {"module": module, "method": method, "param": dict(param)})

        invalid = [
            ("example.Module", "Read", {}),
            (*rpc._BAR, {**rpc._BAR_PARAM, "uin": "12345678"}),
            (*rpc._BAR, {**rpc._BAR_PARAM, "type": True}),
            (*rpc._MEDALS, {**rpc._MEDALS_PARAM, "Limit": 1}),
            (*rpc._MEDALS, []),
        ]
        for module, method, param in invalid:
            with self.subTest(module=module, method=method, param=param):
                with self.assertRaises(rpc.WebReadError):
                    rpc.WebReadClient._read_request(module, method, param)

    def test_invalid_request_stops_before_crypto_or_http(self):
        client = bare_client()
        client._crypto = Mock(side_effect=AssertionError("crypto must not run"))
        with patch.object(rpc.urllib.request, "build_opener",
                          side_effect=AssertionError("HTTP must not run")):
            with self.assertRaises(rpc.WebReadError):
                client._request([{"module": "write.Module", "method": "Report", "param": {}}])
        client._crypto.assert_not_called()


class ResponseProjectionTests(unittest.TestCase):
    def test_counters_are_exposed_only_for_matching_account_and_strict_integers(self):
        project = bare_client()._project_data
        data = {"userInfo": {"uin": 12345678},
                "listenTime": {"listenTimeSec": 120, "listenCnt": 2,
                               "activeHour": 1, "private": "never expose"},
                "profile": "never expose"}
        self.assertEqual(project(rpc._BAR[0], 0, data), {
            "account_binding_verified": True,
            "listenTime": {"listenTimeSec": 120, "listenCnt": 2, "activeHour": 1},
        })

        for identity in ("87654321", 0, True, None):
            with self.subTest(identity=identity):
                result = project(rpc._BAR[0], 0, {
                    "userInfo": {"uin": identity}, "listenTime": {"listenTimeSec": 0}})
                self.assertEqual(result, {"account_binding_verified": False})

        result = project(rpc._BAR[0], 0, {
            "userInfo": {"uin": "12345678"},
            "listenTime": {"listenTimeSec": True, "listenCnt": 1.5, "activeHour": "2"}})
        self.assertEqual(result, {"account_binding_verified": True, "listenTime": {}})

    def test_medal_control_discards_profile_and_medal_payload(self):
        project = bare_client()._project_data
        self.assertEqual(project(rpc._MEDALS[0], 0, {
            "medals": [{"token": "private"}], "user": {"uin": "private"}}),
            {"response_object_present": True})
        self.assertIsNone(project(rpc._BAR[0], -1, {"private": "response"}))


class TransportBoundaryTests(unittest.TestCase):
    def test_cookie_stays_out_of_crypto_process_and_result_is_projected(self):
        client = bare_client()
        response_body = b"synthetic-encrypted-response"
        response_json = {
            "code": 0,
            "req_1": {"code": 0, "data": {"medals": [{"private": "discard"}]}},
            "req_2": {"code": 0, "data": {
                "userInfo": {"uin": "12345678"},
                "listenTime": {"listenTimeSec": 90, "listenCnt": 1, "activeHour": 1},
                "profile": "discard",
            }},
        }
        client._crypto = Mock(side_effect=[
            {"ok": True, "sign": "zzc12345678", "body": base64.b64encode(b"cipher").decode("ascii")},
            {"ok": True, "text": json.dumps(response_json)},
        ])
        response = Mock(status=200, headers={"Content-Type": "application/octet-stream"})
        response.read.return_value = response_body
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        opener = Mock()
        opener.open.return_value = response
        builder = Mock(return_value=opener)

        with patch.object(rpc.urllib.request, "build_opener", builder):
            result = client.read_control_and_bar()

        self.assertEqual(result, {
            "control_rpc_succeeded": True, "report_rpc_succeeded": True,
            "account_binding_verified": True, "listen_seconds": 90,
            "listen_count": 1, "active_hour": 1,
            "track_attributed": False, "medal_verified": False,
        })
        crypto_request = client._crypto.call_args_list[0].args[0]
        self.assertNotIn("private-cookie-value", json.dumps(crypto_request))
        self.assertNotIn("private-cookie-value", json.dumps(client._crypto.call_args_list[1].args[0]))
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url.split("/", 3)[:3], ["https:", "", "u6.y.qq.com"])
        self.assertEqual(request.get_header("Cookie"), COOKIE)
        self.assertIsInstance(opener.open.call_args.kwargs["timeout"], (int, float))
        self.assertTrue(any(isinstance(handler, rpc._NoRedirect)
                            for handler in builder.call_args.args))
        self.assertNotIn("discard", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
