"""Offline common-client checks through real text adapters and gateway routes."""
import base64
import copy
from contextlib import contextmanager
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from modules.ai_gateway import client_compat, routes
from modules.ai_gateway.base import GatewayError
from modules.ai_gateway.core import Gateway
from modules.ai_gateway.providers import mcloud, trae, zhipu
from test_ai_gateway_core import MemoryStore
from test_ai_gateway_mcloud import Response as MobileResponse
from test_ai_gateway_mcloud import _authorization, _config_success, _sse
from test_ai_gateway_trae import Response as TraeResponse, catalog_row
from test_ai_gateway_zhipu import Response as ZhipuResponse, chat_frame


HEADER = "X-AI-Gateway-Ignored-Parameters"
MODELS = {"mcloud": "vlm_huoshan_2_0_lite_thinking_vision",
          "trae": "Seed", "zhipu": "glm-5.3-flash"}
HINTS = {"temperature": 0.73, "top_p": 0.91, "frequency_penalty": 0.25,
         "presence_penalty": -0.25, "max_tokens": 4096,
         "max_completion_tokens": 8192, "seed": -1234567}
NOOPS = {"tools": [], "functions": [], "tool_choice": "none", "function_call": "none",
         "parallel_tool_calls": False, "stop": [], "response_format": {"type": "text"},
         "logprobs": False}
ANSWER = "Offline OK"
PRIVATE_VALUE = "sentinel-private-parameter-value"


class FakeHttp:
    """Only supplied responses can be consumed; no network fallback exists."""

    def __init__(self, responses=()):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, copy.deepcopy(kwargs)))
        if not self.responses:
            raise AssertionError("Unexpected upstream HTTP request")
        return self.responses.pop(0)

    def post(self, url, **kwargs):
        return self.request("POST", url, **kwargs)


def _fixture(provider_id):
    if provider_id == "mcloud":
        credential = {"authorization": _authorization("pc"), "account": "13800138000",
                      "user_id": "offline-mobile-user"}
        done = {"success": True, "data": {"flowResult": {"outContent": ANSWER,
                "modelType": MODELS[provider_id], "finishReason": "stop"}}}
        responses = [_config_success({"modelList": [{"modelType": MODELS[provider_id]}]}),
                     _config_success({}), MobileResponse(events=_sse(done))]
        provider_class = mcloud.MCloudProvider
    elif provider_id == "trae":
        credential = {"access_token": "offline-trae-token", "device_id": "offline-device",
                      "machine_id": "offline-machine", "user_id": "offline-trae-user"}
        responses = [TraeResponse(body={"config_info_list": [catalog_row(MODELS[provider_id])]}),
                     TraeResponse(events=[("output", {"response": ANSWER}),
                                          ("done", {"finish_reason": "stop"})])]
        provider_class = trae.TraeProvider
    else:
        credential = {"access_token": "offline-zhipu-token", "device_id": "offline-device"}
        responses = [ZhipuResponse(json_value={"status": 0, "result": {"main_chat": {
                         "models": [{"selected_model": MODELS[provider_id]}]}}}),
                     ZhipuResponse(content_type="text/event-stream",
                                   events=[chat_frame(ANSWER, status="finish")])]
        provider_class = zhipu.ZhipuProvider
    return provider_class, credential, responses


@contextmanager
def _route_client(provider_id, *, prepare_responses=True):
    provider_class, credential, responses = _fixture(provider_id)
    http = FakeHttp(responses if prepare_responses else ())
    provider = provider_class(http=http)
    store = MemoryStore()
    store.upsert(provider_id, credential, "offline-user", "Offline account")
    gateway = Gateway(store=store, providers={provider_id: provider})
    app = FastAPI()
    app.add_exception_handler(GatewayError, routes.error_response)
    app.include_router(routes.proxy_router)
    with patch.object(routes, "GATEWAY", gateway), TestClient(
            app, base_url="http://127.0.0.1:8765",
            headers={"Authorization": "Bearer " + store.key}) as client:
        yield client, http, responses


def _payload(provider_id, *, stream=False, blocks=False, extra=None):
    content = ([{"type": "text", "text": "Offline"},
                {"type": "text", "text": "request"}] if blocks else "Offline request")
    return {"model": provider_id + "/" + MODELS[provider_id],
            "messages": [{"role": "user", "content": content}], "stream": stream,
            "n": 1, "stream_options": {"include_usage": True}, **(extra or {})}


def _wire_bodies(calls):
    bodies = [copy.deepcopy(options["json"]) for _method, _url, options in calls
              if "json" in options]
    for body in bodies:
        body.pop("session_id", None)
        body.pop("conversation_id", None)
        if isinstance(body.get("dialogueInput"), dict):
            body["dialogueInput"].pop("inputTime", None)
    return bodies


class ClientOptionHelperTests(unittest.TestCase):
    def validate(self, extra, **kwargs):
        payload = {"model": "offline", "messages": [], **extra}
        before = copy.deepcopy(payload)
        client_compat.validate_client_options(payload, "Offline", {"model", "messages"}, **kwargs)
        self.assertEqual(payload, before)

    def test_valid_boundaries_nulls_and_inert_defaults_preserve_the_request(self):
        self.assertEqual(tuple(client_compat.IGNORED_GENERATION_PARAMETERS), tuple(sorted(HINTS)))
        for extra in ({**HINTS, **NOOPS, "stream_options": {"include_usage": True}},
                      {key: None for key in (*HINTS, *NOOPS, "stream_options")},
                      {"temperature": 0, "top_p": 0, "frequency_penalty": -2,
                       "presence_penalty": 2, "max_tokens": 1,
                       "max_completion_tokens": 10 ** 400, "seed": -(10 ** 400)},
                      {"temperature": 2, "top_p": 1, "frequency_penalty": 2,
                       "presence_penalty": -2}):
            with self.subTest(extra=extra):
                self.validate(extra)
        self.assertEqual(client_compat.ignored_parameters(
            {"seed": 0, "temperature": 0, "top_p": None, "private": PRIVATE_VALUE}),
            ["seed", "temperature"])
        self.assertEqual(client_compat.ignored_parameters(None), [])
        self.validate({"vendor_default": None}, allow_unknown_null=True)

    def test_invalid_hint_values_are_rejected_without_echoing_values(self):
        invalid = {"temperature": [True, False, -0.1, 2.1, float("nan"), float("inf")],
                   "top_p": [True, -0.1, 1.1, -float("inf")],
                   "frequency_penalty": [-2.1, 2.1], "presence_penalty": [-2.1, 2.1],
                   "max_tokens": [0, -1, True, 1.5],
                   "max_completion_tokens": [0, -1, False, 1.5],
                   "seed": [True, False, 1.5]}
        for field, values in invalid.items():
            for value in [*values, PRIVATE_VALUE, {}, []]:
                with self.subTest(field=field, value=value), self.assertRaises(GatewayError) as caught:
                    self.validate({field: value})
                self.assertEqual((caught.exception.status_code, caught.exception.code),
                                 (400, "unsupported_parameter"))
                self.assertIn(field, str(caught.exception))
                self.assertNotIn(PRIVATE_VALUE, str(caught.exception))

    def test_real_features_malformed_options_and_unknown_fields_are_not_ignored(self):
        rejected = [{"tools": [{"type": "function"}]}, {"functions": [{"name": PRIVATE_VALUE}]},
                    {"tool_choice": "auto"}, {"function_call": {"name": PRIVATE_VALUE}},
                    {"parallel_tool_calls": True}, {"parallel_tool_calls": 0},
                    {"stop": [PRIVATE_VALUE]}, {"stop": ""}, {"logprobs": True},
                    {"response_format": {"type": "json_object"}},
                    {"response_format": {"type": "text", "extra": PRIVATE_VALUE}},
                    {"stream_options": []}, {"stream_options": {"include_usage": 1}},
                    {"stream_options": {"private": PRIVATE_VALUE}},
                    {"vendor_default": None}, {"Bad\r\nInjected:": PRIVATE_VALUE}]
        for extra in rejected:
            with self.subTest(extra=extra), self.assertRaises(GatewayError) as caught:
                self.validate(extra)
            self.assertEqual((caught.exception.status_code, caught.exception.code),
                             (400, "unsupported_parameter"))
            self.assertNotIn(PRIVATE_VALUE, str(caught.exception))
            self.assertNotIn("Injected", str(caught.exception))


class ClientCompatibilityRouteTests(unittest.TestCase):
    def setUp(self):
        # TestClient uses the in-process ASGI transport; any accidental provider
        # fallback to a requests session must fail instead of reaching a server.
        guard = patch("requests.sessions.Session.request",
                      side_effect=AssertionError("Real network is forbidden in offline tests"))
        guard.start()
        self.addCleanup(guard.stop)

    def assert_answer(self, response, provider_id, stream):
        self.assertEqual(response.status_code, 200, response.text)
        if stream:
            self.assertIn("text/event-stream", response.headers["Content-Type"])
            data = [line[6:] for line in response.text.splitlines() if line.startswith("data: ")]
            self.assertEqual(data.count("[DONE]"), 1)
            self.assertEqual(data[-1], "[DONE]")
            packets = [json.loads(value) for value in data[:-1]]
            self.assertFalse(any("error" in packet for packet in packets), response.text)
            text = "".join(choice.get("delta", {}).get("content", "")
                           for packet in packets for choice in packet.get("choices", []))
            self.assertEqual(text, ANSWER)
            self.assertTrue(any(choice.get("finish_reason") == "stop"
                                for packet in packets for choice in packet.get("choices", [])))
        else:
            result = response.json()
            self.assertEqual(result["model"], provider_id + "/" + MODELS[provider_id])
            self.assertEqual(result["choices"][0]["message"]["content"], ANSWER)
            self.assertEqual(result["choices"][0]["finish_reason"], "stop")
        for private in ("test-private-api-key", "offline-trae-token", "offline-zhipu-token",
                        "opaque-private-signature", _authorization("pc")):
            self.assertNotIn(private, response.text)

    def assert_no_hint_keys(self, value):
        if isinstance(value, dict):
            self.assertFalse(set(value) & set(HINTS), value)
            for nested in value.values():
                self.assert_no_hint_keys(nested)
        elif isinstance(value, list):
            for nested in value:
                self.assert_no_hint_keys(nested)

    def test_trae_style_hints_defaults_and_text_blocks_work_in_both_response_modes(self):
        for provider_id in MODELS:
            for stream in (False, True):
                for blocks in (False, True):
                    with self.subTest(provider=provider_id, stream=stream, blocks=blocks), \
                            _route_client(provider_id) as (client, http, upstream):
                        response = client.post("/v1/chat/completions", json=_payload(
                            provider_id, stream=stream, blocks=blocks, extra={**HINTS, **NOOPS}))
                        self.assert_answer(response, provider_id, stream)
                        self.assertEqual(response.headers[HEADER], ", ".join(sorted(HINTS)))
                        self.assert_no_hint_keys(_wire_bodies(http.calls))
                        self.assertTrue(all(item.closed for item in upstream))
                        self.assertEqual(http.responses, [])
                        body = http.calls[-1][2]["json"]
                        expected_text = "Offline\nrequest" if blocks else "Offline request"
                        if provider_id == "mcloud":
                            self.assertEqual(body["dialogueInput"]["dialogue"], expected_text)
                        else:
                            self.assertEqual(body["messages"][0]["content"],
                                             [{"type": "text", "text": expected_text}])

    def test_header_contains_only_names_of_non_null_hints(self):
        extra = {**{field: None for field in HINTS}, "seed": -987654321, "temperature": 0.37}
        for provider_id in MODELS:
            for stream in (False, True):
                with self.subTest(provider=provider_id, stream=stream), \
                        _route_client(provider_id) as (client, _http, _upstream):
                    response = client.post("/v1/chat/completions",
                                           json=_payload(provider_id, stream=stream, extra=extra))
                    self.assert_answer(response, provider_id, stream)
                    self.assertEqual(response.headers[HEADER], "seed, temperature")
                    self.assertNotIn("987654321", response.headers[HEADER])
                    self.assertNotIn("0.37", response.headers[HEADER])

    def test_absent_and_all_null_hints_do_not_add_a_header(self):
        for provider_id in MODELS:
            for stream in (False, True):
                for extra in ({}, {field: None for field in (*HINTS, *NOOPS, "stream_options")}):
                    with self.subTest(provider=provider_id, stream=stream, extra=extra), \
                            _route_client(provider_id) as (client, _http, _upstream):
                        response = client.post("/v1/chat/completions",
                                               json=_payload(provider_id, stream=stream, extra=extra))
                        self.assert_answer(response, provider_id, stream)
                        self.assertNotIn(HEADER, response.headers)

    def test_accepted_hints_and_noops_do_not_change_any_upstream_json_body(self):
        for provider_id in MODELS:
            bodies = []
            for extra in ({}, {**HINTS, **NOOPS}):
                with self.subTest(provider=provider_id, extra=extra), \
                        _route_client(provider_id) as (client, http, _upstream):
                    response = client.post("/v1/chat/completions", json=_payload(provider_id, extra=extra))
                    self.assert_answer(response, provider_id, False)
                    bodies.append(_wire_bodies(http.calls))
            self.assertEqual(bodies[0], bodies[1])

    def test_images_are_rejected_before_any_http_without_dropping_them(self):
        output = io.BytesIO()
        Image.new("RGB", (1, 1), "red").save(output, format="PNG")
        image_data = base64.b64encode(output.getvalue()).decode("ascii")
        image = {"type": "image_url",
                 "image_url": {"url": "data:image/png;base64," + image_data}}
        for provider_id in MODELS:
            for stream in (False, True):
                for content in ([image], [{"type": "text", "text": "Describe this image"}, image]):
                    with self.subTest(provider=provider_id, stream=stream, mixed=len(content) > 1), \
                            _route_client(provider_id, prepare_responses=False) as (client, http, _upstream):
                        payload = _payload(provider_id, stream=stream, extra={**HINTS, **NOOPS})
                        payload["messages"][0]["content"] = copy.deepcopy(content)
                        response = client.post("/v1/chat/completions", json=payload)
                        self.assertEqual(response.status_code, 400, response.text)
                        self.assertIn("error", response.json())
                        self.assertEqual(http.calls, [])
                        self.assertNotIn(HEADER, response.headers)
                        self.assertNotIn(image_data, response.text)


if __name__ == "__main__":
    unittest.main()
