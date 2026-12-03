import json
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from modules.ai_gateway.base import GatewayError
from modules.ai_gateway.providers.doubao import DoubaoProvider, _catalog_models, _read_desktop_context


class _Response:
    status_code = 200
    is_success = True
    headers = {"content-type": "text/event-stream"}

    def __init__(self, lines):
        self._lines = lines

    def iter_lines(self):
        return iter(self._lines)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _Client:
    response = None
    request = None
    catalog = None
    catalog_requests = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def stream(self, method, url, **kwargs):
        self.request = (method, url, kwargs)
        type(self).request = self.request
        return self.response

    def post(self, url, **kwargs):
        type(self).catalog_requests.append((url, kwargs))
        return _CatalogResponse(type(self).catalog)


class _CatalogResponse:
    status_code = 200
    is_success = True

    def __init__(self, value):
        self.value = value

    def json(self):
        return self.value


class DoubaoProviderTests(TestCase):
    def setUp(self):
        self.credential = {"cookies": "sessionid=test", "device_id": "1234567890123456"}
        _Client.request = None
        _Client.catalog_requests = []
        _Client.catalog = self._catalog()

    @staticmethod
    def _model(key="seed-lite-7b", name="豆包 2.1 Lite", **extra):
        return {"model_item_key": key, "item_id": 10001, "name": name, "default_mode": "3",
                "model_extra_params": {"memory_profile": "256k", "total_window_size": "256000"},
                "reasoning_effort_config": {"default_level": 4,
                                            "option_list": [{"level": 3}, {"level": 4}, {"level": 5}]},
                **extra}

    @classmethod
    def _catalog(cls, models=None, *, modes=None, use_mode_models=True):
        models = [cls._model()] if models is None else models
        if modes is None:
            modes = [{"mode_id": "3", "agent_mode": 1, "model_list": {"item_list": models}}]
        return {"code": 0, "data": {"entry_list": [{
            "action_bar_key": "coco_deep_thinking", "active_switch_conf": {
                "use_menu_conf_v2": True, "menu_conf_v2": {
                    "use_mode_model_list": use_mode_models, "mode_list": {"item_list": modes},
                    "model_list": {"item_list": models}}}}]}}

    def test_import_local_keeps_cookie_private_and_stable_identity(self):
        provider = DoubaoProvider()
        profiles = ([("Default", [{"name": "sessionid", "value": "session-a", "domain": ".doubao.com"}])], "ok")
        with patch("modules.ai_gateway.providers.doubao.protocol.read_client_profiles", return_value=profiles), \
             patch("modules.ai_gateway.providers.doubao._read_desktop_context",
                   return_value={"device_id": self.credential["device_id"]}):
            first = provider.import_local()[0]
            second = provider.import_local()[0]
        self.assertEqual(first["external_id"], second["external_id"])
        self.assertEqual(first["credential"],
                         {"cookies": "sessionid=session-a", "device_id": self.credential["device_id"]})
        self.assertEqual(first["label"], "豆包 · Default")

    def test_import_local_keeps_each_profile_as_a_separate_account(self):
        provider = DoubaoProvider()
        profiles = ([
            ("Default", [{"name": "sessionid", "value": "session-a", "domain": ".doubao.com"}]),
            ("Profile 2", [{"name": "sessionid", "value": "session-b", "domain": ".doubao.com"}]),
        ], "ok")
        with patch("modules.ai_gateway.providers.doubao.protocol.read_client_profiles", return_value=profiles), \
             patch("modules.ai_gateway.providers.doubao._read_desktop_context",
                   return_value={"device_id": self.credential["device_id"]}):
            accounts = provider.import_local()

        self.assertEqual([row["label"] for row in accounts], ["豆包 · Default", "豆包 · Profile 2"])
        self.assertEqual(len({row["external_id"] for row in accounts}), 2)
        self.assertEqual([row["credential"]["cookies"] for row in accounts],
                         ["sessionid=session-a", "sessionid=session-b"])
        self.assertNotIn("session-a", str([row["label"] for row in accounts]))

    def test_desktop_context_reads_only_native_field_and_rejects_ambiguous_devices(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / "Local State"
            state.write_text(json.dumps({"aha": {"device": {"device_id": "1234567890123456"}},
                                         "device_id": "incorrect-browser-id"}), encoding="utf-8")
            with patch("modules.ai_gateway.providers.doubao.protocol.sys.platform", "win32"), \
                 patch("modules.ai_gateway.providers.doubao.protocol._windows_client_roots", return_value=[root]):
                self.assertEqual(_read_desktop_context(), {"device_id": "1234567890123456"})
                other = root / "other"
                other.mkdir()
                (other / "Local State").write_text(json.dumps({
                    "aha": {"device": {"device_id": "9999999999999999"}}}), encoding="utf-8")
                with patch("modules.ai_gateway.providers.doubao.protocol._windows_client_roots",
                           return_value=[root, other]):
                    self.assertEqual(_read_desktop_context(), {})
                state.write_text(json.dumps({"aha": {"device": {"device_id": "bad\r\nvalue"}}}), encoding="utf-8")
                self.assertEqual(_read_desktop_context(), {})

    def test_missing_device_context_requires_reimport_before_network(self):
        provider = DoubaoProvider(client_factory=_Client)
        with self.assertRaises(GatewayError) as error:
            list(provider.chat({"cookies": "sessionid=test"},
                               {"model": "doubao", "messages": [{"role": "user", "content": "hi"}]}))
        self.assertEqual(error.exception.code, "desktop_context_missing")
        self.assertIsNone(_Client.request)

    def test_chat_translates_sse_completion_and_finish(self):
        cmpl = {
            "event_type": 2001,
            "event_data": json.dumps({"message": {"content": json.dumps({"text": "hello"})}}),
        }
        fin = {"event_type": 2003, "event_data": "{}"}
        _Client.response = _Response([f"data: {json.dumps(cmpl)}", "", f"data: {json.dumps(fin)}", ""])
        provider = DoubaoProvider(client_factory=_Client)
        chunks = list(provider.chat(self.credential, {"model": "doubao", "messages": [{"role": "user", "content": "hi"}]}))
        self.assertEqual(chunks[0]["choices"][0]["delta"]["content"], "hello")
        self.assertEqual(chunks[-1]["choices"][0]["finish_reason"], "stop")
        self.assertEqual(_Client.request[0:2],
                         ("POST", "https://www.doubao.com/samantha/chat/completion"))
        body = _Client.request[2]["json"]
        self.assertEqual(json.loads(body["messages"][0]["content"]), {"text": "hi"})
        self.assertEqual(body["messages"][0]["content_type"], 2001)
        self.assertTrue(body["local_conversation_id"].startswith("local_"))
        self.assertTrue(body["completion_option"]["need_create_conversation"])
        self.assertEqual(_Client.request[2]["params"]["aid"], "582478")
        self.assertEqual(_Client.request[2]["params"]["web_platform"], "desktop")
        self.assertEqual(body["completion_option"]["event_id"], "0")
        self.assertEqual(body["completion_option"]["launch_stage"], 1)
        self.assertEqual(_Client.request[2]["params"]["device_id"], self.credential["device_id"])
        self.assertEqual(_Client.request[2]["params"]["fp"], "verify_" + self.credential["device_id"])

    def test_chat_rejects_non_text_messages(self):
        provider = DoubaoProvider()
        with self.assertRaises(GatewayError) as error:
            list(provider.chat(self.credential, {"model": "doubao", "messages": [{"role": "user", "content": [{"type": "image_url"}]}]}))
        self.assertEqual(error.exception.code, "unsupported_content")

    @staticmethod
    def _lines(events):
        lines = []
        for name, value in events:
            lines.extend(["event: " + name, "data: " + json.dumps(value), ""])
        return lines

    @staticmethod
    def _block(text, **extra):
        return {"block_id": "b1", "block_type": 10000,
                "content": {"text_block": {"text": text}}, **extra}

    def _chat(self, events):
        _Client.response = _Response(self._lines(events))
        return DoubaoProvider(client_factory=_Client).chat(
            self.credential,
            {"model": "doubao", "messages": [{"role": "user", "content": "hi"}]},
        )

    def test_named_sse_patches_do_not_duplicate_final_snapshot_or_echo_user(self):
        events = [
            ("SSE_HEARTBEAT", {}),
            ("FULL_MSG_NOTIFY", {"message": {"user_type": 1, "message_id": "question",
                                                 "content_block": [self._block("hi")]}}),
            ("STREAM_MSG_NOTIFY", {"meta": {"message_id": "answer", "user_type": 2},
                                     "content": {"content_block": [self._block("O")]}}),
            ("STREAM_CHUNK", {"message_id": "answer", "patch_op": [
                {"patch_object": 1, "patch_type": 1,
                 "patch_value": {"content_block": [self._block("K", patch_type=1)]}},
            ]}),
            ("FULL_MSG_NOTIFY", {"message": {"user_type": 2, "message_id": "answer",
                                                 "content_block": [self._block("OK")]}}),
            ("SSE_REPLY_END", {"end_type": 1}),
            ("SSE_REPLY_END", {"end_type": 3}),
        ]
        chunks = list(self._chat(events))
        self.assertEqual("".join(x["choices"][0]["delta"].get("content", "") for x in chunks), "OK")
        self.assertEqual(sum(x["choices"][0]["finish_reason"] == "stop" for x in chunks), 1)

    def test_http_200_stream_error_is_rate_limit_not_success(self):
        events = [("SSE_HEARTBEAT", {}),
                  ("STREAM_ERROR", {"error_code": 710022002, "error_msg": "secret-cookie"}),
                  ("SSE_REPLY_END", {"end_type": 3})]
        with self.assertRaises(GatewayError) as error:
            list(self._chat(events))
        self.assertEqual(error.exception.status_code, 429)
        self.assertEqual(error.exception.code, "rate_limited")
        self.assertNotIn("secret-cookie", str(error.exception))

    def test_error_after_text_and_early_close_do_not_emit_success_stop(self):
        text = ("STREAM_MSG_NOTIFY", {"meta": {"message_id": "answer"},
                                        "content": {"content_block": [self._block("O")]}})
        for end, code in [([], "invalid_stream"),
                          ([("STREAM_ERROR", {"error_code": 710022002})], "rate_limited")]:
            with self.subTest(code=code):
                chunks = self._chat([text] + end)
                self.assertEqual(next(chunks)["choices"][0]["delta"]["content"], "O")
                with self.assertRaises(GatewayError) as error:
                    next(chunks)
                self.assertEqual(error.exception.code, code)

    def test_complete_stream_without_text_is_invalid(self):
        with self.assertRaises(GatewayError) as error:
            list(self._chat([("SSE_REPLY_END", {"end_type": 3})]))
        self.assertEqual(error.exception.code, "invalid_stream")

    def test_http_200_json_error_is_not_sse_success(self):
        class JsonResponse(_Response):
            headers = {"content-type": "application/json; charset=utf-8"}

            def read(self):
                return b""

            def json(self):
                return {"code": 710022002, "msg": "secret-cookie"}

        _Client.response = JsonResponse([])
        provider = DoubaoProvider(client_factory=_Client)
        with self.assertRaises(GatewayError) as error:
            list(provider.chat(self.credential,
                               {"messages": [{"role": "user", "content": "hi"}]}))
        self.assertEqual(error.exception.status_code, 429)
        self.assertNotIn("secret-cookie", str(error.exception))

    def test_verified_catalog_and_unknown_model_rejection(self):
        provider = DoubaoProvider(client_factory=_Client)
        self.assertTrue(provider.capabilities["chat"])
        self.assertEqual(provider.capabilities["api_formats"], ["openai-chat-completions"])
        self.assertFalse(provider.capabilities["tools_supported"])
        self.assertEqual([m["id"] for m in provider.models(self.credential)], ["doubao", "seed-lite-7b"])
        with self.assertRaises(GatewayError) as error:
            list(provider.chat(self.credential,
                               {"model": "imaginary", "messages": [{"role": "user", "content": "hi"}]}))
        self.assertEqual(error.exception.code, "model_not_found")
        self.assertIsNone(_Client.request)
        self.assertEqual(len(_Client.catalog_requests), 1)

    def test_catalog_excludes_subscription_only_models_and_thinking_levels(self):
        models = [self._model(), self._model("5", "豆包 2.1 Pro", item_id=5,
                                            subscribe_config={"need_upgrade": True})]
        _Client.catalog = self._catalog(models)
        provider = DoubaoProvider(client_factory=_Client)
        self.assertEqual(provider.models(self.credential), [
            {"id": "doubao", "name": "豆包电脑版默认模型"},
            {"id": "seed-lite-7b", "name": "豆包 2.1 Lite"}])
        with self.assertRaises(GatewayError) as error:
            list(provider.chat(self.credential, {"model": "5",
                               "messages": [{"role": "user", "content": "hi"}]}))
        self.assertEqual(error.exception.code, "subscription_required")
        self.assertEqual(error.exception.status_code, 402)
        self.assertIsNone(_Client.request)
        self.assertEqual(len(_Client.catalog_requests), 1)

    def test_catalog_obeys_mode_support_and_preferred_mode_without_duplicate_aliases(self):
        selected = self._model()
        modes = [
            {"mode_id": "1", "agent_mode": 2, "model_list": {"item_list": [self._model("0", "快速")]}},
            {"mode_id": "2", "agent_mode": 1, "model_list": {"item_list": [selected]}},
            {"mode_id": "3", "agent_mode": 1,
             "support_models": [{"model_item_key": selected["model_item_key"]}],
             "model_list": {"item_list": [selected, self._model("unsupported", "Not supported")]}}]
        entries = _catalog_models(self._catalog(modes=modes))
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["id"], "seed-lite-7b")
        self.assertEqual(entries[0]["mode_id"], "3")
        self.assertEqual(entries[0]["reasoning_effort"], 4)

    def test_catalog_supports_global_and_legacy_menus_and_invalid_catalog_fails(self):
        entries = _catalog_models(self._catalog(use_mode_models=False))
        self.assertEqual(entries[0]["id"], "seed-lite-7b")
        legacy = {"code": 0, "data": {"entry_list": [{
            "action_bar_key": "coco_deep_thinking", "active_switch_conf": {
                "menu_conf": {"item_list": [self._model(agent_mode=1)]}}}]}}
        self.assertEqual(_catalog_models(legacy)[0]["mode_id"], "3")
        for response in (None, {"code": 1}, {"code": 0}, self._catalog([]),
                         self._catalog([self._model(item_id=True)]),
                         self._catalog([self._model(key="bad/key")])):
            with self.subTest(response=response), self.assertRaises(GatewayError):
                _catalog_models(response)

    def test_catalog_cache_is_scoped_to_login_device_and_expires(self):
        provider = DoubaoProvider(client_factory=_Client)
        with patch("modules.ai_gateway.providers.doubao.time.monotonic", return_value=100):
            provider.models(self.credential)
            provider.models(self.credential)
            provider.models({**self.credential, "cookies": "sessionid=second"})
            provider.models({**self.credential, "device_id": "9876543210"})
        self.assertEqual(len(_Client.catalog_requests), 3)
        with patch("modules.ai_gateway.providers.doubao.time.monotonic", return_value=401):
            provider.models(self.credential)
        self.assertEqual(len(_Client.catalog_requests), 4)

    def test_selected_model_is_forwarded_with_catalog_context_to_im_route(self):
        events = [
            ("STREAM_MSG_NOTIFY", {"meta": {"message_id": "answer", "user_type": 2},
                                   "content": {"content_block": [self._block("OK")]}}),
            ("SSE_REPLY_END", {"end_type": 3})]
        _Client.response = _Response(self._lines(events))
        chunks = list(DoubaoProvider(client_factory=_Client).chat(self.credential, {
            "model": "seed-lite-7b", "messages": [{"role": "user", "content": "hi"}]}))
        self.assertEqual(_Client.request[:2], ("POST", "https://www.doubao.com/chat/completion"))
        body = _Client.request[2]["json"]
        self.assertEqual(body["messages"][0]["content_block"][0]["content"]["text_block"]["text"], "hi")
        self.assertEqual(body["option"]["model_config"], {
            "model_item_key": "seed-lite-7b", "model_extra_params": self._model()["model_extra_params"],
            "reasoning_effort": 4})
        self.assertEqual(body["option"]["need_deep_think"], 10001)
        self.assertEqual(body["option"]["conversation_init_ext"]["mode_id"], "3")
        self.assertEqual(body["option"]["aggregate_params"]["model_item_key"], "seed-lite-7b")
        self.assertEqual(chunks[0]["choices"][0]["delta"]["content"], "OK")
        self.assertEqual(chunks[-1]["choices"][0]["finish_reason"], "stop")

    def test_unsupported_options_and_malformed_text_fail_before_network(self):
        payload = {"model": "doubao", "messages": [{"role": "user", "content": "hi"}]}
        for options in ({"tools": [{"type": "function"}]}, {"enable_thinking": True},
                        {"_doubao_conversation_id": "private-conversation"},
                        {"messages": [{"role": "user", "content": [{"type": "text", "text": {}}]}]}):
            with self.subTest(options=options), self.assertRaises(GatewayError):
                list(DoubaoProvider(client_factory=_Client).chat(self.credential, {**payload, **options}))
        self.assertIsNone(_Client.request)

    @staticmethod
    def _legacy_event(text, *, delta=True, stream_id="answer", content_type=2001):
        return ("", {"event_type": 2001, "event_data": json.dumps({
            "stream_id": stream_id, "is_delta": delta,
            "message": {"content_type": content_type, "content": json.dumps({"text": text})},
        })})

    def test_desktop_delta_full_snapshot_and_loading_are_not_duplicated(self):
        chunks = list(self._chat([self._legacy_event("loading", content_type=2003),
                                  self._legacy_event("O"), self._legacy_event("K"),
                                  self._legacy_event("OK", delta=False),
                                  ("", {"event_type": 2003, "event_data": "{}"})]))
        self.assertEqual("".join(c["choices"][0]["delta"].get("content", "") for c in chunks), "OK")
        self.assertEqual(chunks[-1]["choices"][0]["finish_reason"], "stop")

    def test_desktop_nested_error_and_unknown_code_are_not_success(self):
        for code, expected in ((710022002, "rate_limited"), (710022004, "upstream_error")):
            with self.subTest(code=code), self.assertRaises(GatewayError) as error:
                list(self._chat([("", {"event_type": 2005, "event_data": json.dumps({
                    "error_detail": {"code": code, "message": "private-cookie"}})})]))
            self.assertEqual(error.exception.code, expected)
            self.assertNotIn("private-cookie", str(error.exception))

    def test_desktop_full_snapshot_incompatible_replacement_fails(self):
        stream = self._chat([self._legacy_event("old"), self._legacy_event("replacement", delta=False)])
        next(stream)
        with self.assertRaises(GatewayError) as error:
            next(stream)
        self.assertEqual(error.exception.code, "invalid_stream")

    def test_desktop_streams_keep_independent_snapshot_state(self):
        chunks = list(self._chat([self._legacy_event("A", stream_id="first"),
                                  self._legacy_event("B", stream_id="second"),
                                  self._legacy_event("AB", delta=False, stream_id="first"),
                                  self._legacy_event("BC", delta=False, stream_id="second"),
                                  ("", {"event_type": 2003, "event_data": "{}"})]))
        self.assertEqual([c["choices"][0]["delta"].get("content") for c in chunks[:-1]],
                         ["A", "B", "B", "C"])

    def test_desktop_invalid_content_is_not_forwarded_as_reply(self):
        value = {"event_type": 2001, "event_data": json.dumps({
            "message": {"content_type": 2001, "content": "private-invalid-content"}})}
        with self.assertRaises(GatewayError) as error:
            list(self._chat([("", value)]))
        self.assertEqual(error.exception.code, "invalid_stream")
        self.assertNotIn("private-invalid-content", str(error.exception))

    def test_desktop_empty_snapshot_fails_but_status_only_packet_does_not(self):
        stream = self._chat([self._legacy_event("old"), self._legacy_event("", delta=False)])
        next(stream)
        with self.assertRaises(GatewayError) as error:
            next(stream)
        self.assertEqual(error.exception.code, "invalid_stream")
        chunks = list(self._chat([self._legacy_event("OK"),
                                  ("", {"event_type": 2001, "event_data": json.dumps({
                                      "is_delta": False, "is_finish": True, "message": {}})}),
                                  ("", {"event_type": 2003, "event_data": "{}"})]))
        self.assertEqual(chunks[-1]["choices"][0]["finish_reason"], "stop")

    def test_tool_history_is_rejected_instead_of_silently_dropped(self):
        for field in ("tool_calls", "function_call"):
            with self.subTest(field=field), self.assertRaises(GatewayError) as error:
                DoubaoProvider._payload({"messages": [
                    {"role": "assistant", "content": None, field: [{"name": "weather"}]},
                    {"role": "user", "content": "continue"}]})
            self.assertEqual(error.exception.code, "unsupported_content")
