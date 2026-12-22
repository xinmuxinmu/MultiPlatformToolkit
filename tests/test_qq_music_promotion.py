"""Offline protocol tests; no account or advertisement requests are made."""
from email.message import Message
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, patch
import urllib.error
import urllib.request
from urllib.parse import unquote
from urllib.response import addinfourl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks import music_promotion as promotion


class Response:
    def __init__(self, payload, *, status=200, url=promotion._ENDPOINT):
        self.status, self.url = status, url
        self.raw = payload if type(payload) is bytes else json.dumps(payload).encode()
        self.read = Mock(side_effect=lambda limit: self.raw[:limit])

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def geturl(self):
        return self.url


class MusicPromotionTests(unittest.TestCase):
    def client(self, **overrides):
        return SimpleNamespace(**{"uin": "12345678", "cookie": "qqmusic_key=private-cookie",
                                  **overrides})

    def payload(self, history=True):
        return {"ret_code": 0, "data": {"ret_code": 0, "has_free_light_record": history}}

    def query(self, payload, *, response=None, client=None):
        opener = Mock()
        response = response or Response(payload)
        opener.open.return_value = response
        with patch.object(promotion.urllib.request, "build_opener", return_value=opener) as build:
            result = promotion.get_user_free_light_history(client or self.client())
        return result, opener, build, response

    def assert_error(self, payload, *, code=None):
        opener = Mock()
        opener.open.return_value = Response(payload)
        with patch.object(promotion.urllib.request, "build_opener", return_value=opener):
            with self.assertRaises(promotion.MusicPromotionError) as caught:
                promotion.get_user_free_light_history(self.client())
        self.assertEqual(opener.open.call_count, 1)
        self.assertEqual(caught.exception.error_code, code)
        self.assertNotIn("private", str(caught.exception))
        self.assertNotIn("登录", str(caught.exception))
        return caught.exception

    def test_exact_bodyless_fixed_https_request_and_headers(self):
        result, opener, build, response = self.query(self.payload())
        self.assertEqual(result, {"has_free_light_record": True, "request_succeeded": True,
                                  "reward_verified": False})
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, promotion._ENDPOINT)
        self.assertEqual(request.get_method(), "POST")
        self.assertIsNone(request.data)
        headers = {key.lower(): value for key, value in request.header_items()}
        self.assertNotIn("content-type", headers)
        self.assertNotIn("content-length", headers)
        self.assertEqual(headers, {
            "cookie": "qqmusic_key=private-cookie", "user-agent": "MultiPlatformToolkit/1.6.0",
            "accept": "application/json", "origin": "https://y.qq.com",
            "referer": "https://y.qq.com/tmead/promotion/h5/fans-medal",
            "x-mp-source": "3", "x-mp-report": '{"adtag":"","search_id":""}',
            "x-mp-user": "%7B%22uin%22%3A%2212345678%22%2C%22dev%22%3A%7B%22app_ver%22%3A%22%22%2C%22qimei36%22%3A%22%22%7D%7D"})
        self.assertEqual(json.loads(unquote(headers["x-mp-user"])),
                         {"uin": "12345678", "dev": {"app_ver": "", "qimei36": ""}})
        self.assertEqual(opener.open.call_args.kwargs, {"timeout": 20})
        self.assertEqual(opener.open.call_count, 1)
        self.assertIsInstance(build.call_args.args[0], promotion._NoRedirect)
        response.read.assert_called_once_with(1024 * 1024 + 1)

    def test_false_history_remains_false_and_never_verifies_reward(self):
        result, *_ = self.query(self.payload(False))
        self.assertIs(result["has_free_light_record"], False)
        self.assertIs(result["request_succeeded"], True)
        self.assertIs(result["reward_verified"], False)

    def test_only_three_safe_result_fields_leave_module(self):
        payload = self.payload()
        payload.update({"profile": "private-account", "token": "private-token"})
        payload["data"].update({"uin": "private-account", "details": ["private-response"]})
        result, *_ = self.query(payload)
        self.assertEqual(set(result), {"has_free_light_record", "request_succeeded", "reward_verified"})
        self.assertNotIn("private", repr(result))

    def test_each_outer_success_code_name_and_all_consistent_codes_are_supported(self):
        for codes in ({"ret_code": 0}, {"code": 0}, {"ret": 0},
                      {"ret_code": 0, "code": 0, "ret": 0}):
            with self.subTest(codes=codes):
                result, *_ = self.query({**codes, "data": {"has_free_light_record": True}})
                self.assertTrue(result["request_succeeded"])

    def test_outer_codes_must_be_strict_integer_zero(self):
        for key in ("ret_code", "code", "ret"):
            for code in (False, True, None, "0", 0.0, [], {}):
                with self.subTest(key=key, code_type=type(code).__name__):
                    self.assert_error({key: code, "data": {"has_free_light_record": True}})

    def test_nonzero_outer_business_codes_are_safe_and_do_not_suggest_relogin(self):
        for code in (200003, -9001043, 123456789):
            with self.subTest(code=code):
                self.assert_error({"ret_code": code, "message": "private-account",
                                   "data": {"has_free_light_record": True}}, code=code)

    def test_missing_and_conflicting_outer_codes_are_rejected(self):
        self.assert_error({"data": {"has_free_light_record": True}})
        for codes in ({"ret_code": 0, "code": 17}, {"code": 0, "ret": 17},
                      {"ret_code": 17, "ret": 0}):
            with self.subTest(codes=codes):
                self.assert_error({**codes, "data": {"has_free_light_record": True}}, code=17)
        self.assert_error({"ret_code": 0, "ret": False, "data": {"has_free_light_record": True}})

    def test_present_nested_codes_are_all_strict_integer_zero(self):
        for key in ("ret_code", "retCode"):
            for code in (False, True, None, "0", 0.0, [], {}):
                with self.subTest(key=key, code_type=type(code).__name__):
                    self.assert_error({"ret_code": 0, "data": {key: code, "has_free_light_record": True}})
            self.assert_error({"ret_code": 0, "data": {key: 91, "has_free_light_record": True}}, code=91)
        self.assert_error({"ret_code": 0, "data": {"ret_code": 0, "retCode": 3,
                                                    "has_free_light_record": True}}, code=3)
        result, *_ = self.query({"ret": 0, "data": {"ret_code": 0, "retCode": 0,
                                                     "has_free_light_record": False}})
        self.assertIs(result["has_free_light_record"], False)

    def test_unsafe_integer_business_codes_are_not_attached(self):
        for code in (2**31, -(2**31) - 1, 2**100):
            with self.subTest(code=code):
                self.assert_error({"ret_code": code, "data": {"has_free_light_record": True}})

    def test_history_requires_strict_boolean(self):
        for value in (None, 0, 1, "true", "false", [], {}, 0.0):
            with self.subTest(value_type=type(value).__name__):
                self.assert_error(self.payload(value))
        self.assert_error({"ret_code": 0, "data": {"ret_code": 0}})

    def test_invalid_top_level_and_missing_or_invalid_data_are_rejected(self):
        for value in ([], None, "private-response", 0, True):
            with self.subTest(value_type=type(value).__name__):
                self.assert_error(value)
                self.assert_error({"ret_code": 0, "data": value})
        self.assert_error({"ret_code": 0})

    def test_duplicate_json_codes_and_invalid_json_are_rejected(self):
        for raw in (b'{"ret_code":1,"ret_code":0,"data":{"has_free_light_record":true}}',
                    b'{"ret_code":0,"data":{"ret_code":1,"ret_code":0,"has_free_light_record":true}}',
                    b'private-cookie not json', b'\xffprivate-account'):
            with self.subTest(raw_length=len(raw)):
                self.assert_error(raw)

    def test_only_http_200_is_accepted_even_with_success_payload(self):
        for status in (False, True, "200", 199, 201, 204, 301, 403, 500):
            with self.subTest(status=status):
                opener = Mock()
                response = Response(self.payload(), status=status)
                opener.open.return_value = response
                with patch.object(promotion.urllib.request, "build_opener", return_value=opener):
                    with self.assertRaises(promotion.MusicPromotionError):
                        promotion.get_user_free_light_history(self.client())
                response.read.assert_not_called()
                self.assertEqual(opener.open.call_count, 1)

    def test_final_response_url_must_still_be_the_fixed_endpoint(self):
        for url in ("http://tmead.y.qq.com/mpproxy/v2/GetUserFreeLightInfo",
                    "https://other.invalid/GetUserFreeLightInfo", promotion._ENDPOINT + "?other=1"):
            response = Response(self.payload(), url=url)
            with self.subTest(url=url), self.assertRaises(promotion.MusicPromotionError):
                self.query(None, response=response)
            response.read.assert_not_called()

    def test_redirects_do_not_forward_cookie_or_user_header(self):
        native_build_opener = urllib.request.build_opener
        for status in (301, 302, 303, 307, 308):
            for location in ("https://other.invalid/private",
                             "https://tmead.y.qq.com/mpproxy/v2/ParticipateFreeLight"):
                requests = []
                class FakeHTTPS(urllib.request.HTTPSHandler):
                    def https_open(self, request):
                        requests.append(request)
                        headers = Message()
                        headers["Location"] = location
                        response = addinfourl(BytesIO(b"private-response"), headers, request.full_url, status)
                        response.msg = "private-location"
                        return response
                def build(*handlers):
                    return native_build_opener(*handlers, FakeHTTPS())
                with self.subTest(status=status, location=location):
                    with patch.object(promotion.urllib.request, "build_opener", side_effect=build):
                        with self.assertRaises(promotion.MusicPromotionError) as caught:
                            promotion.get_user_free_light_history(self.client())
                    self.assertEqual(len(requests), 1)
                    self.assertEqual(requests[0].full_url, promotion._ENDPOINT)
                    self.assertEqual(caught.exception.error_code, status)
                    self.assertNotIn("private", str(caught.exception))

    def test_response_limit_accepts_one_mib_and_rejects_one_byte_more(self):
        raw = json.dumps(self.payload()).encode()
        exact = raw + b" " * (promotion._MAX_RESPONSE_BYTES - len(raw))
        result, *_ = self.query(exact)
        self.assertTrue(result["request_succeeded"])
        self.assert_error(exact + b" ")

    def test_transport_and_read_errors_are_redacted_without_retry(self):
        for error in (TimeoutError("private-cookie"), urllib.error.URLError("private-token"),
                      RuntimeError("private-response")):
            opener = Mock()
            opener.open.side_effect = error
            with self.subTest(error_type=type(error).__name__):
                with patch.object(promotion.urllib.request, "build_opener", return_value=opener):
                    with self.assertRaises(promotion.MusicPromotionError) as caught:
                        promotion.get_user_free_light_history(self.client())
                self.assertEqual(opener.open.call_count, 1)
                self.assertNotIn("private", str(caught.exception))
        response = Response(self.payload())
        response.read.side_effect = OSError("private-response")
        with self.assertRaises(promotion.MusicPromotionError) as caught:
            self.query(None, response=response)
        self.assertNotIn("private", str(caught.exception))
        response.read.assert_called_once()

    def test_http_error_is_redacted_and_response_body_is_not_read(self):
        body = Mock()
        error = urllib.error.HTTPError(promotion._ENDPOINT, 500, "private-response", {}, body)
        opener = Mock()
        opener.open.side_effect = error
        with patch.object(promotion.urllib.request, "build_opener", return_value=opener):
            with self.assertRaises(promotion.MusicPromotionError) as caught:
                promotion.get_user_free_light_history(self.client())
        self.assertEqual(opener.open.call_count, 1)
        self.assertEqual(caught.exception.error_code, 500)
        self.assertNotIn("private", str(caught.exception))
        body.read.assert_not_called()
        body.close.assert_called_once()

    def test_invalid_saved_parameters_stop_before_transport(self):
        clients = [self.client(cookie=value) for value in (None, "", "x=secret\r\nInjected: x", "x=\x00")]
        clients += [self.client(uin=value) for value in (None, False, True, 0, -1, "", "0",
                                                        "private-account", "１２３", [], {})]
        for client in clients:
            with self.subTest(uin_type=type(client.uin).__name__):
                with patch.object(promotion.urllib.request, "build_opener") as build:
                    with self.assertRaises(promotion.MusicPromotionError) as caught:
                        promotion.get_user_free_light_history(client)
                build.assert_not_called()
                self.assertNotIn("private", str(caught.exception))

    def test_accepted_identity_type_and_value_are_preserved_in_encoded_json(self):
        for uin in (12345678, "0012345678", "1234567890123456789"):
            with self.subTest(uin_type=type(uin).__name__):
                _, opener, *_ = self.query(self.payload(), client=self.client(uin=uin))
                request = opener.open.call_args.args[0]
                headers = {key.lower(): value for key, value in request.header_items()}
                self.assertEqual(json.loads(unquote(headers["x-mp-user"]))["uin"], uin)


if __name__ == "__main__":
    unittest.main()
