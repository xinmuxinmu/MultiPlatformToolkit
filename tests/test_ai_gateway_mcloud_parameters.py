"""Offline client-parameter compatibility checks for China Mobile cloud AI."""
import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from modules.ai_gateway import routes
from modules.ai_gateway.base import GatewayError
from modules.ai_gateway.core import Gateway
from modules.ai_gateway.providers import mcloud
from test_ai_gateway_core import FakeProvider, MemoryStore
from test_ai_gateway_mcloud import FakeHttp, _authorization, _chat_events, _config_success


MODEL = "deepseek-flash"
HEADER = "X-AI-Gateway-Ignored-Parameters"
HINTS = {"temperature": 0.73, "top_p": 0.91, "frequency_penalty": 0.25,
         "presence_penalty": -0.25, "max_tokens": 4096,
         "max_completion_tokens": 8192, "seed": -1234567}
NOOPS = {"tools": [], "functions": [], "tool_choice": "none", "function_call": "none",
         "parallel_tool_calls": False, "stop": [], "response_format": {"type": "text"},
         "logprobs": False}


def _payload(**extra):
    return {"model": MODEL, "messages": [{"role": "system", "content": "Be concise"},
                                            {"role": "user", "content": "Offline parameter check"}],
            "stream": True, "n": 1, "stream_options": {"include_usage": True}, **extra}


def _responses():
    return [_config_success({"modelList": [{"modelType": MODEL}]}),
            _config_success({}), _chat_events()]


def _wire(calls):
    values = [copy.deepcopy(call[2]["json"]) for call in calls]
    for value in values:
        if isinstance(value.get("dialogueInput"), dict):
            value["dialogueInput"].pop("inputTime", None)
    return values


class MCloudGenerationParameterTests(unittest.TestCase):
    credential = {"authorization": _authorization("pc"), "account": "13800138000",
                  "user_id": "parameter-test-user"}

    def run_chat(self, extra=None):
        responses = _responses()
        http = FakeHttp(*responses)
        payload = _payload(**(extra or {}))
        before, credential = copy.deepcopy(payload), copy.deepcopy(self.credential)
        chunks = list(mcloud.MCloudProvider(http=http).chat(credential, payload))
        self.assertEqual(payload, before)
        self.assertEqual(credential, self.credential)
        self.assertEqual(len(http.calls), 3)
        self.assertTrue(all(response.closed for response in responses))
        text = "".join(chunk["choices"][0]["delta"].get("content", "") for chunk in chunks)
        self.assertEqual(text, "Hello world")
        return http.calls

    def assert_rejected_before_http(self, extra):
        http = FakeHttp()
        payload = _payload(**extra)
        before = copy.deepcopy(payload)
        with self.assertRaises(GatewayError) as caught:
            list(mcloud.MCloudProvider(http=http).chat(copy.deepcopy(self.credential), payload))
        self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(caught.exception.code, "unsupported_parameter")
        self.assertEqual(http.calls, [])
        # NaN is not equal to itself, so compare this matrix with JSON's stable
        # diagnostic representation instead of ordinary dictionary equality.
        self.assertEqual(json.dumps(payload, sort_keys=True), json.dumps(before, sort_keys=True))
        self.assertNotIn("private-parameter-value", str(caught.exception))
        self.assertNotIn(self.credential["authorization"], str(caught.exception))
        return str(caught.exception)

    def test_common_client_hints_are_ignored_without_changing_wire_or_input(self):
        baseline = self.run_chat()
        compatible = self.run_chat({**HINTS, **NOOPS})
        self.assertEqual(_wire(compatible), _wire(baseline))
        for method, url, kwargs in compatible:
            self.assertEqual(method, "POST")
            self.assertTrue(url.startswith(mcloud.ORIGIN + "/"))
            self.assertEqual(kwargs["headers"]["Authorization"], self.credential["authorization"])
            self.assertFalse(kwargs["allow_redirects"])

    def test_valid_numeric_boundaries_and_nullable_defaults_are_accepted(self):
        values = {"temperature": (0, 0.5, 2), "top_p": (0, 0.5, 1),
                  "frequency_penalty": (-2, 0.25, 2), "presence_penalty": (-2, -0.25, 2),
                  "max_tokens": (1, 8192), "max_completion_tokens": (1, 8192),
                  "seed": (-123, 0, 123)}
        for field, accepted in values.items():
            for value in accepted:
                with self.subTest(field=field, value=value):
                    self.run_chat({field: value})
        baseline = self.run_chat()
        all_null = self.run_chat({field: None for field in (*HINTS, *NOOPS)})
        self.assertEqual(_wire(all_null), _wire(baseline))

    def test_hint_metadata_is_a_fixed_tuple_and_reports_only_sorted_non_null_names(self):
        provider = mcloud.MCloudProvider(http=FakeHttp())
        self.assertIsInstance(provider.ignored_generation_parameters, tuple)
        self.assertEqual(set(provider.ignored_generation_parameters), set(HINTS))
        payload = {"seed": 5, "top_p": None, "temperature": 0,
                   "max_tokens": None, "private_extension": "private-parameter-value"}
        before = copy.deepcopy(payload)
        self.assertEqual(list(provider.ignored_parameters(payload)), ["seed", "temperature"])
        self.assertEqual(list(provider.ignored_parameters({field: None for field in HINTS})), [])
        self.assertEqual(payload, before)
        self.assertEqual(provider.http.calls, [])

    def test_invalid_numeric_types_nonfinite_values_and_ranges_fail_before_http(self):
        ranges = {"temperature": (0, 2), "top_p": (0, 1),
                  "frequency_penalty": (-2, 2), "presence_penalty": (-2, 2)}
        for field, (lower, upper) in ranges.items():
            rejected = (True, False, "private-parameter-value", {}, [],
                        float("nan"), float("inf"), -float("inf"), lower - 0.01, upper + 0.01)
            for value in rejected:
                with self.subTest(field=field, value=value):
                    message = self.assert_rejected_before_http({field: value})
                    self.assertIn(field, message)
        for field in ("seed", "max_tokens", "max_completion_tokens"):
            rejected = (True, False, 1.5, "private-parameter-value", {}, [],
                        float("nan"), float("inf")) + (() if field == "seed" else (0, -1))
            for value in rejected:
                with self.subTest(field=field, value=value):
                    self.assert_rejected_before_http({field: value})

    def test_actual_tools_stop_json_mode_and_logprobs_still_fail_before_http(self):
        rejected = (
            {"tools": [{"type": "function", "function": {"name": "private-parameter-value"}}]},
            {"functions": [{"name": "private-parameter-value"}]},
            {"tool_choice": "auto"}, {"function_call": {"name": "private-parameter-value"}},
            {"parallel_tool_calls": True}, {"parallel_tool_calls": 0},
            {"stop": ["private-parameter-value"]}, {"stop": ""},
            {"response_format": {"type": "json_object"}},
            {"response_format": {"type": "json_schema", "json_schema": {"name": "private-parameter-value"}}},
            {"response_format": {"type": "text", "extra": "private-parameter-value"}},
            {"logprobs": True}, {"logprobs": 0},
        )
        for extra in rejected:
            with self.subTest(extra=extra):
                self.assert_rejected_before_http(extra)


class MCloudParameterRouteTests(unittest.TestCase):
    def setUp(self):
        self.http = FakeHttp()
        self.provider = mcloud.MCloudProvider(http=self.http)
        self.other = FakeProvider()
        self.store = MemoryStore()
        self.credential = {"authorization": _authorization("pc"), "account": "13800138000",
                           "user_id": "parameter-route-user"}
        self.account = self.store.upsert("mcloud", self.credential, "parameter-route-user", "Offline user")
        self.gateway = Gateway(store=self.store, providers={"mcloud": self.provider, "fake": self.other})
        route_patch = patch.object(routes, "GATEWAY", self.gateway)
        route_patch.start()
        self.addCleanup(route_patch.stop)
        app = FastAPI()
        app.add_exception_handler(GatewayError, routes.error_response)
        app.include_router(routes.proxy_router)
        self.client = TestClient(app, base_url="http://127.0.0.1:8765",
                                 headers={"Authorization": "Bearer " + self.store.key})
        self.addCleanup(self.client.close)
        self.key_before = self.store.key
        self.rows_before = self.store.accounts()

    def assert_identity_unchanged(self):
        self.assertEqual(self.store.api_key(), self.key_before)
        self.assertEqual(self.store.credential(self.account["id"]), self.credential)
        self.assertEqual(self.store.accounts(), self.rows_before)
        self.assertEqual(self.store.writes, 1)

    def request(self, extra=None, *, stream=False):
        payload = _payload(**(extra or {}))
        payload.update(model="mcloud/" + MODEL, stream=stream)
        before = copy.deepcopy(payload)
        response = self.client.post("/v1/chat/completions", json=payload)
        self.assertEqual(payload, before)
        return response

    def test_trae_style_hints_succeed_for_streaming_and_collected_responses(self):
        for stream in (False, True):
            with self.subTest(stream=stream):
                responses = _responses()
                self.http.responses.extend(responses)
                response = self.request({**HINTS, **NOOPS}, stream=stream)
                self.assertEqual(response.status_code, 200, response.text)
                reported = [field.strip() for field in response.headers[HEADER].split(",")]
                self.assertEqual(reported, sorted(HINTS))
                if stream:
                    self.assertIn("text/event-stream", response.headers["Content-Type"])
                    packets = [json.loads(line[6:]) for line in response.text.splitlines()
                               if line.startswith("data: ") and line != "data: [DONE]"]
                    text = "".join(packet["choices"][0]["delta"].get("content", "") for packet in packets)
                    self.assertEqual(text, "Hello world")
                    self.assertTrue(response.text.rstrip().endswith("data: [DONE]"))
                else:
                    self.assertEqual(response.json()["choices"][0]["message"]["content"], "Hello world")
                    self.assertEqual(response.json()["model"], "mcloud/" + MODEL)
                self.assertNotIn(self.key_before, response.text)
                self.assertNotIn(self.credential["authorization"], response.text)
                self.assertEqual([call[1] for call in self.http.calls[-3:]], [
                    mcloud.ORIGIN + mcloud.CONFIG_PATH + "/get",
                    mcloud.ORIGIN + mcloud.CONFIG_PATH, mcloud.ORIGIN + mcloud.CHAT_PATH])
                for call in self.http.calls[-3:]:
                    self.assertEqual(call[2]["headers"]["Authorization"], self.credential["authorization"])
                    self.assertEqual(call[2]["json"]["userId"], self.credential["user_id"])
                    self.assertFalse(set(call[2]["json"]) & set(HINTS))
                self.assertTrue(all(upstream.closed for upstream in responses))
                self.assert_identity_unchanged()

    def test_absent_or_null_hints_do_not_add_the_ignored_parameter_header(self):
        for extra in ({}, {field: None for field in (*HINTS, *NOOPS)}):
            with self.subTest(extra=extra):
                self.http.responses.extend(_responses())
                response = self.request(extra)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertNotIn(HEADER, response.headers)
                self.assert_identity_unchanged()

    def test_invalid_parameters_and_real_features_are_400_before_any_upstream_http(self):
        cases = ({"temperature": True}, {"top_p": 1.1}, {"max_tokens": 0},
                 {"seed": "private-parameter-value"},
                 {"tools": [{"type": "function", "function": {"name": "private-parameter-value"}}]},
                 {"stop": ["private-parameter-value"]},
                 {"response_format": {"type": "json_object"}}, {"logprobs": True})
        for stream in (False, True):
            for extra in cases:
                with self.subTest(extra=extra, stream=stream):
                    response = self.request(extra, stream=stream)
                    self.assertEqual(response.status_code, 400, response.text)
                    self.assertEqual(response.json()["error"]["code"], "unsupported_parameter")
                    self.assertNotIn(HEADER, response.headers)
                    self.assertNotIn("private-parameter-value", response.text)
                    self.assertNotIn(self.key_before, response.text)
                    self.assertEqual(self.http.calls, [])
                    self.assert_identity_unchanged()

    def test_unknown_parameters_report_only_sorted_safe_names_never_values(self):
        response = self.request({"zeta_hint": "private-parameter-value",
                                 "alpha_hint": {"api_key": self.key_before},
                                 "Bad\r\nInjected:": self.credential["authorization"]})
        self.assertEqual(response.status_code, 400, response.text)
        message = response.json()["error"]["message"]
        self.assertIn("alpha_hint", message)
        self.assertIn("zeta_hint", message)
        self.assertIn("invalid_field", message)
        self.assertLess(message.index("alpha_hint"), message.index("zeta_hint"))
        for secret in ("private-parameter-value", self.key_before, self.credential["authorization"], "Injected"):
            self.assertNotIn(secret, message)
        self.assertEqual(self.http.calls, [])
        self.assert_identity_unchanged()

    def test_other_providers_do_not_gain_the_mobile_ignored_parameter_header(self):
        self.store.upsert("fake", {"token": "private-other-token"}, "other-user")
        payload = {"model": "fake/text", "messages": [{"role": "user", "content": "hi"}], **HINTS}
        response = self.client.post("/v1/chat/completions", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(HEADER, response.headers)
        self.assertTrue(all(self.other.requests[0][field] == value for field, value in HINTS.items()))
        self.assertEqual(self.http.calls, [])
        self.assertEqual(self.store.api_key(), self.key_before)


if __name__ == "__main__":
    unittest.main()
