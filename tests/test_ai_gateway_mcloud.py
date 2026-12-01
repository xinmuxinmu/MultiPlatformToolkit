import base64
import json
import sys
import unittest
from pathlib import Path

import requests

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.ai_gateway.base import GatewayError
from modules.ai_gateway.providers import mcloud


def _sse(value, event=""):
    rows = ([f"event: {event}"] if event else []) + ["data: " + json.dumps(value, ensure_ascii=False), ""]
    return [line.encode() for line in rows]


class Response:
    def __init__(self, value=None, *, events=(), status=200, content_type=None):
        self.value = value
        self.events = events
        self.status_code = status
        self.headers = {"Content-Type": content_type or ("text/event-stream" if events else "application/json")}
        self.closed = False

    def json(self):
        if isinstance(self.value, Exception):
            raise self.value
        return self.value

    def iter_lines(self):
        for line in self.events:
            if isinstance(line, Exception):
                raise line
            yield line

    def close(self):
        self.closed = True


class FakeHttp:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _authorization(prefix="mobile", account="13800138000", token="private-token"):
    encoded = base64.b64encode(f"{prefix}:{account}:{token}".encode()).decode()
    return "Basic " + encoded


def _config_success(data):
    return Response({"success": True, "data": data})


def _chat_events():
    first = {"success": True, "data": {"flowResult": {"outContent": "Hel"}}}
    second = {"success": True, "data": {"flowResult": {"outContent": "Hello world",
                                                                      "reasoningContent": "thinking"}}}
    done = {"success": True, "data": {"flowResult": {"outContent": "Hello world",
                                                                   "reasoningContent": "thinking",
                                                                   "finishReason": "stop"}}}
    return Response(events=_sse(first) + _sse(second) + _sse(done) + [b"data: [DONE]", b""])


class MCloudGatewayTests(unittest.TestCase):
    def test_import_builds_basic_binds_identity_and_ignores_external_origins(self):
        http = FakeHttp(Response({"success": True, "data": {"userDomainId": "user-a"}}),
                        _config_success({"modelList": [{"modelType": "deepseek-flash"},
                                                         {"modelType": "glm"}] }))
        result = mcloud.MCloudProvider(http=http).import_credential({
            "account": "13800138000", "realToken": "private-token", "userId": "user-a",
            "baseUrl": "https://attacker.test", "apiKey": "unrelated"})
        self.assertEqual(result["external_id"], "user-a")
        self.assertEqual(result["credential"], {"authorization": _authorization(),
                                                    "account": "13800138000", "user_id": "user-a"})
        self.assertTrue(result["label"].endswith("****8000"))
        self.assertEqual([call[1] for call in http.calls],
                         [mcloud.USER_URL, mcloud.ORIGIN + mcloud.CONFIG_PATH + "/get"])
        self.assertTrue(all(call[2]["headers"]["Authorization"] == _authorization() for call in http.calls))
        self.assertTrue(all(call[2]["headers"]["x-yun-client-info"] == mcloud.CLIENT_INFO
                            for call in http.calls))
        self.assertTrue(all("attacker.test" not in call[1] and "Cookie" not in call[2] for call in http.calls))

    def test_import_accepts_pc_prefix_and_rejects_invalid_or_mismatched_credentials(self):
        auth = _authorization("pc")
        http = FakeHttp(Response({"success": True, "data": {"userDomainId": "user-a"}}),
                        _config_success({"modelList": [{"modelType": "model-a"}] }))
        self.assertEqual(mcloud.MCloudProvider(http=http).import_credential({"authorization": auth})[
            "credential"]["authorization"], auth)
        for value in ("", "Bearer token", "Basic $$$", _authorization(account="bad-phone")):
            with self.subTest(value=value), self.assertRaises(GatewayError) as caught:
                mcloud.MCloudProvider(http=FakeHttp()).import_credential({"authorization": value})
            self.assertEqual(caught.exception.code, "invalid_credential")
        mismatch = FakeHttp(Response({"success": True, "data": {"userDomainId": "actual"}}))
        with self.assertRaises(GatewayError) as caught:
            mcloud.MCloudProvider(http=mismatch).import_credential({"authorization": auth, "user_id": "other"})
        self.assertEqual(caught.exception.code, "credential_identity_mismatch")
        self.assertEqual(len(mismatch.calls), 1)

    def test_import_blank_optional_fields_fall_back_and_getuser_success_may_be_omitted(self):
        http = FakeHttp(Response({"data": {"userDomainId": "user-a"}}),
                        _config_success({"modelList": [{"modelType": "model-a"}]}))
        result = mcloud.MCloudProvider(http=http).import_credential({
            "authorization": "  ", "account": "13800138000", "realToken": "private-token",
            "user_id": "  "})
        self.assertEqual(result["external_id"], "user-a")
        self.assertEqual(result["credential"]["authorization"], _authorization())
        self.assertNotIn("x-yun-api-version", http.calls[0][2]["headers"])
        self.assertNotIn("x-yun-tid", http.calls[0][2]["headers"])
        self.assertEqual(http.calls[1][2]["headers"]["x-yun-api-version"], "v2")
        for value in ({"success": False, "data": {"userDomainId": "user-a"}},
                      {"code": "1001", "data": {"userDomainId": "user-a"}}):
            with self.subTest(value=value), self.assertRaises(GatewayError):
                mcloud.MCloudProvider(http=FakeHttp(Response(value))).import_credential(
                    {"authorization": _authorization()})

    def test_models_only_exposes_deduplicated_account_switchable_models(self):
        response = _config_success({"modelList": [{"modelType": "deepseek-flash"},
                                                    {"modelType": "glm"},
                                                    {"modelType": "deepseek-flash"},
                                                    {"code": "catalog-only"}, None]})
        http = FakeHttp(response)
        models = mcloud.MCloudProvider(http=http).models({"authorization": _authorization(), "user_id": "user-a"})
        self.assertEqual(models, [{"id": "deepseek-flash"}, {"id": "glm"}])
        self.assertEqual(http.calls[0][2]["json"], {"userId": "user-a", "sourceChannel": "101",
                                                         "versionInfo": {"h5Version": "2.4.2"}})
        self.assertTrue(response.closed)

    def test_chat_switches_model_then_parses_accumulated_text_and_reasoning(self):
        chat = _chat_events()
        http = FakeHttp(_config_success({"modelList": [{"modelType": "deepseek-flash"}]}),
                        _config_success({}), chat)
        provider = mcloud.MCloudProvider(http=http)
        payload = {"model": "deepseek-flash", "messages": [
            {"role": "system", "content": "Be concise"},
            {"role": "user", "content": "First"},
            {"role": "assistant", "content": "Reply"},
            {"role": "user", "content": "Second"}],
            "reasoning_effort": "high", "web_search": True}
        chunks = list(provider.chat({"authorization": _authorization(), "user_id": "stream-user"}, payload))
        self.assertEqual([call[1] for call in http.calls], [
            mcloud.ORIGIN + mcloud.CONFIG_PATH + "/get", mcloud.ORIGIN + mcloud.CONFIG_PATH,
            mcloud.ORIGIN + mcloud.CHAT_PATH])
        self.assertEqual(http.calls[1][2]["json"], {"userId": "stream-user", "sourceChannel": "101",
                                                       "modelType": "deepseek-flash",
                                                       "modelThinkingStatus": True,
                                                       "networkSearchStatus": True})
        request = http.calls[2][2]["json"]["dialogueInput"]
        self.assertEqual(request["dialogue"], "[user]\nFirst\n\n[assistant]\nReply\n\n[user]\nSecond")
        self.assertEqual(request["prompt"], "Be concise")
        self.assertTrue(request["enableModelThinking"])
        self.assertTrue(request["enableForceNetworkSearch"])
        self.assertEqual(http.calls[2][2]["headers"]["x-yun-client-info"], mcloud.CLIENT_INFO)
        text = "".join(chunk["choices"][0]["delta"].get("content", "") for chunk in chunks)
        reasoning = "".join(chunk["choices"][0]["delta"].get("reasoning_content", "")
                          for chunk in chunks)
        self.assertEqual(text, "Hello world")
        self.assertEqual(reasoning, "thinking")
        self.assertEqual(chunks[-1]["choices"][0]["finish_reason"], "stop")
        self.assertTrue(chat.closed)

    def test_chat_rejects_tools_multimodal_and_unavailable_models(self):
        provider = mcloud.MCloudProvider(http=FakeHttp())
        credential = {"authorization": _authorization(), "user_id": "user-a"}
        requests_to_reject = [
            ({"model": "model", "messages": [{"role": "user", "content": "hi"}],
              "tools": [{"type": "function", "function": {"name": "read_file"}}]}, "unsupported_parameter"),
            ({"model": "model", "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": "https://example.test/image.png"}}]}]},
             "unsupported_content")
        ]
        for payload, code in requests_to_reject:
            with self.subTest(code=code), self.assertRaises(GatewayError) as caught:
                list(provider.chat(credential, payload))
            self.assertEqual(caught.exception.code, code)
        self.assertEqual(provider.http.calls, [])
        http = FakeHttp(_config_success({"modelList": [{"modelType": "other"}] }))
        with self.assertRaises(GatewayError) as caught:
            list(mcloud.MCloudProvider(http=http).chat(credential, {
                "model": "not-enabled", "messages": [{"role": "user", "content": "hi"}]}))
        self.assertEqual(caught.exception.code, "model_not_available")
        self.assertEqual(len(http.calls), 1)

    def test_successful_model_config_acknowledgement_may_have_null_data(self):
        ack = Response({"success": True, "code": "0000", "data": None})
        http = FakeHttp(_config_success({"modelList": [{"modelType": "model"}]}), ack, _chat_events())
        chunks = list(mcloud.MCloudProvider(http=http).chat(
            {"authorization": _authorization(), "user_id": "null-ack-user"},
            {"model": "model", "messages": [{"role": "user", "content": "Hi"}]}))
        self.assertEqual(chunks[-1]["choices"][0]["finish_reason"], "stop")
        self.assertEqual(len(http.calls), 3)
        self.assertTrue(ack.closed)

    def test_null_catalog_data_is_not_an_acknowledgement(self):
        response = Response({"success": True, "code": "0000", "data": None})
        http = FakeHttp(response)
        with self.assertRaises(GatewayError) as caught:
            mcloud.MCloudProvider(http=http).models(
                {"authorization": _authorization(), "user_id": "null-catalog-user"})
        self.assertEqual(caught.exception.code, "invalid_upstream_response")
        self.assertEqual(len(http.calls), 1)
        self.assertTrue(response.closed)

    def test_processing_is_not_a_terminal_finish_reason(self):
        for stop_location in ("both", "data", "flow", None):
            with self.subTest(stop_location=stop_location):
                packet = {"success": True, "data": {"finishReason": "processing", "flowResult": {
                    "outContent": "OK", "finishReason": "processing", "errorCode": "0000"}}}
                events = _sse(packet)
                if stop_location:
                    events += _sse({"success": True, "data": {
                        "finishReason": "stop" if stop_location in ("both", "data") else "processing",
                        "flowResult": {"outContent": "OK", "errorCode": "0000",
                            "finishReason": "stop" if stop_location in ("both", "flow") else "processing"}}})
                stream = Response(events=events + [b"data: [DONE]", b""])
                http = FakeHttp(_config_success({"modelList": [{"modelType": "model"}]}),
                                _config_success({}), stream)
                chunks = mcloud.MCloudProvider(http=http).chat(
                    {"authorization": _authorization(), "user_id": "processing-user"},
                    {"model": "model", "messages": [{"role": "user", "content": "Hi"}]})
                if stop_location:
                    packets = list(chunks)
                    text = "".join(c["choices"][0]["delta"].get("content", "") for c in packets)
                    self.assertEqual(text, "OK")
                    self.assertEqual(packets[-1]["choices"][0]["finish_reason"], "stop")
                else:
                    with self.assertRaises(GatewayError) as caught:
                        list(chunks)
                    self.assertEqual(caught.exception.code, "incomplete_stream")
                self.assertTrue(stream.closed)

    def test_conflicting_finish_reason_cannot_be_hidden_by_processing_or_stop(self):
        for flow_finish, data_finish in (("processing", "length"), ("length", "processing"),
                                         ("stop", "error"), ("error", "stop")):
            for write_end in (False, True):
                with self.subTest(flow=flow_finish, data=data_finish, write_end=write_end):
                    packet = {"success": True, "data": {"finishReason": data_finish,
                        "isTypeWriteEnd": write_end, "flowResult": {"outContent": "partial",
                            "finishReason": flow_finish, "errorCode": "0000"}}}
                    response = Response(events=_sse(packet) + [b"data: [DONE]", b""])
                    http = FakeHttp(_config_success({"modelList": [{"modelType": "model"}]}),
                                    _config_success({}), response)
                    chunks = []
                    with self.assertRaises(GatewayError) as caught:
                        chunks.extend(mcloud.MCloudProvider(http=http).chat(
                            {"authorization": _authorization(), "user_id": "conflicting-finish-user"},
                            {"model": "model", "messages": [{"role": "user", "content": "Hi"}]}))
                    self.assertEqual(caught.exception.code, "invalid_stream")
                    self.assertTrue(all(chunk["choices"][0]["finish_reason"] is None for chunk in chunks))
                    self.assertTrue(response.closed)

    def test_image_request_explains_client_switch_without_sending_or_discarding_image(self):
        http = FakeHttp()
        payload = {"model": "vision", "messages": [{"role": "user", "content": [
            {"type": "text", "text": "Describe this"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,private-image"}},
        ]}]}
        with self.assertRaises(GatewayError) as caught:
            list(mcloud.MCloudProvider(http=http).chat(
                {"authorization": _authorization(), "user_id": "image-user"}, payload))
        self.assertEqual(caught.exception.code, "unsupported_content")
        self.assertIn("support_image", str(caught.exception))
        self.assertIn("关闭图片/视觉能力", str(caught.exception))
        self.assertNotIn("private-image", str(caught.exception))
        self.assertEqual(http.calls, [])

    def test_common_client_hints_and_disabled_features_use_upstream_defaults(self):
        http = FakeHttp(_config_success({"modelList": [{"modelType": "model"}]}),
                        _config_success({}), _chat_events())
        provider = mcloud.MCloudProvider(http=http)
        payload = {"model": "model", "messages": [{"role": "user", "content": "hi"}],
                   "temperature": 0.5, "top_p": 1, "frequency_penalty": 0, "presence_penalty": 0,
                   "max_tokens": 100, "max_completion_tokens": 200, "seed": -1,
                   "tools": [], "functions": [], "tool_choice": "none", "function_call": "none",
                   "parallel_tool_calls": False, "stop": [], "response_format": {"type": "text"},
                   "logprobs": False}
        self.assertTrue(list(provider.chat({"authorization": _authorization(), "user_id": "hint-user"}, payload)))
        self.assertEqual(provider.ignored_parameters(payload), sorted(provider.ignored_generation_parameters))
        for _, _, request in http.calls:
            body = request["json"]
            for field in (*provider.ignored_generation_parameters, "tools", "stop", "response_format", "logprobs"):
                self.assertNotIn(field, body)
                self.assertNotIn(field, body.get("dialogueInput", {}))
        self.assertEqual(provider.ignored_parameters({"temperature": None, "top_p": 0, "secret": "private"}), ["top_p"])

    def test_invalid_hints_and_unknown_fields_are_rejected_without_values(self):
        base = {"messages": [{"role": "user", "content": "hi"}]}
        for field, value in (("temperature", True), ("temperature", float("nan")),
                             ("top_p", 1.01), ("max_tokens", 0), ("max_completion_tokens", 1.0),
                             ("seed", False)):
            with self.subTest(field=field), self.assertRaises(GatewayError) as caught:
                mcloud._dialogue({**base, field: value})
            self.assertEqual(caught.exception.code, "unsupported_parameter")
        with self.assertRaises(GatewayError) as caught:
            mcloud._dialogue({**base, "client_hint": "private-marker", "bad\nfield": "another-private"})
        self.assertIn("client_hint", str(caught.exception))
        self.assertIn("invalid_field", str(caught.exception))
        self.assertNotIn("private", str(caught.exception))

    def test_stream_error_timeout_and_client_close_release_resources(self):
        error_response = Response(events=_sse({"success": False, "code": "private-upstream-detail"}))
        error_provider = mcloud.MCloudProvider(http=FakeHttp(
            _config_success({"modelList": [{"modelType": "model"}]}), _config_success({}), error_response))
        error_stream = error_provider.chat({"authorization": _authorization(), "user_id": "error-user"}, {
            "model": "model", "messages": [{"role": "user", "content": "hi"}]})
        with self.assertRaises(GatewayError) as caught:
            list(error_stream)
        self.assertEqual(caught.exception.code, "upstream_error")
        self.assertNotIn("private-upstream-detail", str(caught.exception))
        self.assertTrue(error_response.closed)

        timed_out = Response(events=[requests.Timeout("private timeout details")])
        timeout_provider = mcloud.MCloudProvider(http=FakeHttp(
            _config_success({"modelList": [{"modelType": "model"}]}), _config_success({}), timed_out))
        timeout_stream = timeout_provider.chat({"authorization": _authorization(), "user_id": "timeout-user"}, {
            "model": "model", "messages": [{"role": "user", "content": "hi"}]})
        with self.assertRaises(GatewayError) as caught:
            list(timeout_stream)
        self.assertEqual(caught.exception.code, "upstream_timeout")
        self.assertNotIn("private timeout details", str(caught.exception))
        self.assertTrue(timed_out.closed)

        opened = _chat_events()
        provider = mcloud.MCloudProvider(http=FakeHttp(
            _config_success({"modelList": [{"modelType": "model"}]}), _config_success({}), opened))
        stream = provider.chat({"authorization": _authorization(), "user_id": "close-user"}, {
            "model": "model", "messages": [{"role": "user", "content": "hi"}]})
        next(stream)
        self.assertTrue(mcloud._lock("close-user").locked())
        stream.close()
        self.assertTrue(opened.closed)
        lock = mcloud._lock("close-user")
        self.assertTrue(lock.acquire(blocking=False))
        lock.release()

    def test_unlabelled_equal_deltas_are_preserved_and_terminal_snapshots_are_deduplicated(self):
        events = []
        for text in ("哈", "哈"):
            events += _sse({"success": True, "data": {"flowResult": {"outContent": text}}})
        events += _sse({"success": True, "data": {"flowResult": {"outContent": "哈哈"},
                                                       "isTypeWriteEnd": True}})
        http = FakeHttp(_config_success({"modelList": [{"modelType": "model"}]}),
                        _config_success({}), Response(events=events))
        chunks = list(mcloud.MCloudProvider(http=http).chat(
            {"authorization": _authorization(), "user_id": "repeat-user"},
            {"model": "model", "messages": [{"role": "user", "content": "hi"}]}))
        self.assertEqual("".join(chunk["choices"][0]["delta"].get("content", "") for chunk in chunks), "哈哈")
        self.assertEqual(chunks[-1]["choices"][0]["finish_reason"], "stop")

    def test_stream_errors_including_final_error_msg_never_emit_successful_stop(self):
        cases = [
            (_sse({"success": True, "data": {"flowResult": {"outContent": "partial"}}}),
             "incomplete_stream"),
            (_sse({"success": True, "data": {"flowResult": {"outContent": "partial",
                                                                   "finishReason": "stop",
                                                                   "errorMsg": "失败 private detail"}}}),
             "upstream_error"),
            (_sse({"success": True, "data": {"flowResult": {"errorCode": "1001"}}}),
             "upstream_error"),
            (_sse({"success": True, "data": {"flowResult": {"finishReason": "stop"}}}),
             "empty_response"),
            ([b"data: [DONE]", b""], "incomplete_stream"),
            ([b"data: not-json", b""], "invalid_stream"),
            (_sse({"success": True, "data": {"flowResult": {"outContent": "partial",
                                                                   "modelType": "other"}}}),
             "model_mismatch"),
        ]
        for events, code in cases:
            with self.subTest(code=code):
                response = Response(events=events)
                http = FakeHttp(_config_success({"modelList": [{"modelType": "model"}]}),
                                _config_success({}), response)
                stream = mcloud.MCloudProvider(http=http).chat(
                    {"authorization": _authorization(), "user_id": "error-user"},
                    {"model": "model", "messages": [{"role": "user", "content": "hi"}]})
                chunks = []
                with self.assertRaises(GatewayError) as caught:
                    chunks.extend(stream)
                self.assertEqual(caught.exception.code, code)
                self.assertNotIn("private detail", str(caught.exception))
                self.assertTrue(all(chunk["choices"][0]["finish_reason"] is None for chunk in chunks))
                self.assertTrue(response.closed)

    def test_network_errors_and_upstream_messages_are_sanitized(self):
        http = FakeHttp(requests.ConnectionError("private-token must not leak"))
        with self.assertRaises(GatewayError) as caught:
            mcloud.MCloudProvider(http=http).models({"authorization": _authorization(), "user_id": "user-a"})
        self.assertEqual(caught.exception.code, "upstream_unavailable")
        self.assertNotIn("private-token", str(caught.exception))
        http = FakeHttp(Response({"success": False, "message": "private-upstream-data"}))
        with self.assertRaises(GatewayError) as caught:
            mcloud.MCloudProvider(http=http).models({"authorization": _authorization(), "user_id": "user-a"})
        self.assertEqual(caught.exception.code, "upstream_error")
        self.assertNotIn("private-upstream-data", str(caught.exception))

    def test_provider_metadata_disables_tool_use_and_checkin(self):
        provider = mcloud.MCloudProvider()
        self.assertEqual(provider.id, "mcloud")
        self.assertTrue(provider.capabilities["chat"])
        self.assertFalse(provider.capabilities["checkin"])
        self.assertFalse(provider.capabilities["tools_supported"])
        self.assertEqual(provider.capabilities["api_formats"], ["openai-chat-completions"])


if __name__ == "__main__":
    unittest.main()
