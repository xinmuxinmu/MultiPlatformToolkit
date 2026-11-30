import copy
import json
import sys
import time
import unittest
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.ai_gateway.base import GatewayError
from modules.ai_gateway.providers.qwen import QwenProvider
from modules.ai_gateway.providers.qwen_maas import MAAS_BASE
from test_ai_qwen_maas import credential


RATE_LIMIT_MESSAGE = "千问办公请求受限（HTTP 429），请稍后重试或在官方客户端检查额度"
SECRET = "upstream-private-token-and-user-prompt"


class TrackedErrorStream(httpx.SyncByteStream):
    def __init__(self, body):
        self.body = body
        self.bytes_yielded = 0
        self.closed = False

    def __iter__(self):
        for offset in range(0, len(self.body), 1024):
            chunk = self.body[offset:offset + 1024]
            self.bytes_yielded += len(chunk)
            yield chunk

    def close(self):
        self.closed = True


class QwenMaasErrorTests(unittest.TestCase):
    def request_error(self, body, status=429, *, content_type="application/json", max_tokens=131072):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.requests = []
        self.cred = credential()
        self.cred["_qwen_models"] = {"fetched_at": time.time(), "models": [
            {"id": "flash", "format": "openai/chat-completions"},
        ]}
        self.cred["_qwen_maas"] = {
            "access_token": "maas-private-token", "session_id": "session-existing",
            "expires_at_ms": (time.time() + 3600) * 1000, "ttl_ms": 3600000,
            "base_url": MAAS_BASE,
        }
        self.original_lease = copy.deepcopy(self.cred["_qwen_maas"])
        self.stream = TrackedErrorStream(body)
        self.response = httpx.Response(status, stream=self.stream, headers={"content-type": content_type})

        def handle(request):
            self.requests.append(request)
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.url.path, "/v1/chat/completions")
            return self.response

        transport = httpx.MockTransport(handle)
        provider = QwenProvider(client_factory=lambda **kwargs: httpx.Client(transport=transport, **kwargs))
        self.payload = {"model": "flash", "messages": [{"role": "user", "content": "Hi"}],
                        "max_tokens": max_tokens}
        original_payload = copy.deepcopy(self.payload)
        with self.assertRaises(GatewayError) as caught:
            list(provider.chat(self.cred, self.payload))
        self.assertEqual(self.payload, original_payload)
        self.assertEqual(len(self.requests), 1)
        sent = json.loads(self.requests[0].content)
        self.assertEqual(sent["max_tokens"], max_tokens)
        self.assertTrue(self.response.is_closed)
        self.assertTrue(self.stream.closed)
        self.assertNotIn(SECRET, str(caught.exception))
        return caught.exception

    def assert_generic_429(self, body, **kwargs):
        error = self.request_error(body, **kwargs)
        self.assertEqual(error.status_code, 429)
        self.assertEqual(error.code, "upstream_error")
        self.assertEqual(str(error), RATE_LIMIT_MESSAGE)
        self.assertEqual(self.cred["_qwen_maas"], self.original_lease)
        return error

    def test_known_quota_codes_and_type_return_fixed_safe_error(self):
        for detail in (
            {"code": "balance_insufficient"},
            {"code": "insufficient_quota"},
            {"type": "insufficient_quota"},
            {"code": "unknown", "type": "insufficient_quota"},
        ):
            with self.subTest(detail=detail):
                error = self.request_error(json.dumps({"error": {**detail, "message": SECRET}}))
                self.assertEqual(error.status_code, 429)
                self.assertEqual(error.code, "insufficient_quota")
                self.assertIn("额度不足", str(error))
                self.assertEqual(self.cred["_qwen_maas"], self.original_lease)

    def test_quota_http_402_is_preserved(self):
        error = self.request_error(json.dumps({"error": {"code": "balance_insufficient",
                                                          "message": SECRET}}), status=402)
        self.assertEqual(error.status_code, 402)
        self.assertEqual(error.code, "insufficient_quota")
        self.assertIn("额度不足", str(error))
        self.assertEqual(self.cred["_qwen_maas"], self.original_lease)

    def test_unknown_429_is_generic_and_keeps_credentials_and_client_token_limit(self):
        self.assert_generic_429(json.dumps({"error": {"code": "private-" + SECRET,
                                                      "type": SECRET, "message": SECRET}}))

    def test_quota_words_in_message_are_not_trusted_classification(self):
        self.assert_generic_429(json.dumps({"error": {"code": "rate_limit_exceeded",
            "message": "insufficient_quota balance_insufficient " + SECRET}}))

    def test_invalid_json_non_json_and_invalid_encoding_are_generic(self):
        for body, content_type in (
            (b"not-json " + SECRET.encode(), "text/plain"),
            (("<html>" + SECRET + "</html>").encode(), "text/html"),
            (b'{"error":', "application/json"),
            (b'\xff\xfe\xff', "application/json"),
            (b"", "application/json"),
        ):
            with self.subTest(body=body[:20]):
                self.assert_generic_429(body, content_type=content_type)

    def test_invalid_json_shapes_and_non_string_codes_are_generic(self):
        for value in (
            None, [], "insufficient_quota",
            {"code": "balance_insufficient"},
            {"error": "insufficient_quota"},
            {"error": ["insufficient_quota"]},
            {"error": {"code": ["balance_insufficient"]}},
            {"error": {"code": {"type": "insufficient_quota"}}},
            {"error": {"type": ["insufficient_quota"]}},
            {"error": {"code": 429, "type": True}},
        ):
            with self.subTest(value=value):
                self.assert_generic_429(json.dumps(value))

    def test_exact_known_values_are_required(self):
        for detail in (
            {"code": "BALANCE_INSUFFICIENT"},
            {"code": "balance_insufficient "},
            {"type": "insufficient_quota_" + SECRET},
        ):
            with self.subTest(detail=detail):
                self.assert_generic_429(json.dumps({"error": detail}))

    def test_8192_byte_json_body_can_be_classified(self):
        prefix = b'{"error":{"code":"balance_insufficient"}}'
        error = self.request_error(prefix + b" " * (8192 - len(prefix)))
        self.assertEqual(error.status_code, 429)
        self.assertEqual(error.code, "insufficient_quota")

    def test_oversized_json_body_is_generic_and_read_is_bounded(self):
        prefix = b'{"error":{"code":"balance_insufficient"}}'
        for size in (8193, 1024 * 1024):
            with self.subTest(size=size):
                body = prefix + b" " * (size - len(prefix))
                self.assert_generic_429(body)
                self.assertLessEqual(self.stream.bytes_yielded, 16 * 1024)

    def test_401_invalidates_lease_without_replaying_or_adopting_quota_body(self):
        error = self.request_error(json.dumps({"error": {"code": "balance_insufficient",
                                                          "message": SECRET}}), status=401)
        self.assertEqual(error.status_code, 401)
        self.assertEqual(error.code, "upstream_error")
        self.assertEqual(str(error), "千问办公对话失败（HTTP 401）")
        self.assertNotIn("_qwen_maas", self.cred)

    def test_unknown_402_stays_generic_without_echoing_body(self):
        error = self.request_error(json.dumps({"error": {"code": SECRET, "message": SECRET}}), status=402)
        self.assertEqual(error.status_code, 402)
        self.assertEqual(error.code, "upstream_error")
        self.assertEqual(str(error), "千问办公对话失败（HTTP 402）")


if __name__ == "__main__":
    unittest.main()
