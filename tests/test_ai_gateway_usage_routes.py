"""Check usage routes against the real gateway and isolated local SQLite store."""
from copy import deepcopy
import json
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from modules.ai_gateway import routes
from modules.ai_gateway.base import GatewayError
from modules.ai_gateway.core import Gateway
from modules.ai_gateway.usage import UsageStore
from test_ai_gateway_core import FakeProvider, MemoryStore


class UsageRouteTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.usage = UsageStore(Path(directory.name) / "usage.sqlite3")
        self.addCleanup(self.usage.close)
        self.accounts = MemoryStore()
        self.accounts.upsert("fake", {"token": "private-token"}, "user", "User")
        self.provider = FakeProvider()
        self.gateway = Gateway(store=self.accounts, providers={"fake": self.provider}, usage=self.usage)
        active = patch.object(routes, "GATEWAY", self.gateway)
        active.start()
        self.addCleanup(active.stop)
        self.app = FastAPI()
        self.app.add_exception_handler(GatewayError, routes.error_response)
        self.app.include_router(routes.router)
        self.app.include_router(routes.proxy_router)
        self.client = TestClient(self.app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 42001))
        self.addCleanup(self.client.close)
        self.headers = {"Authorization": "Bearer " + self.accounts.key}
        self.payload = {"model": "fake/text", "messages": [{"role": "user", "content": "private prompt"}]}

    def summary(self, query=""):
        response = self.client.get("/ai-gateway/api/usage" + query)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        return response.json()

    def test_empty_statistics_are_complete_and_assets_are_served_locally(self):
        result = self.summary()
        self.assertEqual(result["lifetime"]["requests"], 0)
        self.assertIsNone(result["period"]["cost_usd"])
        self.assertEqual(len(result["trend"]), 7)
        for path, expected_type in (("usage.js", "text/javascript"), ("usage.css", "text/css")):
            response = self.client.get("/ai-gateway/" + path)
            self.assertEqual(response.status_code, 200)
            self.assertIn(expected_type, response.headers["Content-Type"])
            self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIn("usageMetrics", self.client.get("/ai-gateway/").text)

    def test_nonstream_and_stream_both_persist_once_without_changing_usage_response(self):
        for streaming in (False, True):
            response = self.client.post("/v1/chat/completions", json={**self.payload, "stream": streaming}, headers=self.headers)
            self.assertEqual(response.status_code, 200, response.text)
            if streaming:
                self.assertIn("data: [DONE]", response.text)
            else:
                self.assertEqual(response.json()["usage"]["total_tokens"], 5)
        stats = self.summary()
        self.assertEqual(stats["today"]["requests"], 2)
        self.assertEqual(stats["period"]["measured_requests"], 2)
        self.assertEqual(stats["lifetime"]["input_tokens"], 6)
        self.assertEqual(stats["lifetime"]["output_tokens"], 4)
        self.assertEqual(stats["lifetime"]["total_tokens"], 10)
        self.assertEqual(len(stats["recent"]), 2)
        self.assertNotIn("private-token", json.dumps(stats))
        self.assertNotIn("private prompt", json.dumps(stats))
        self.assertEqual(self.summary("?provider=other")["period"]["requests"], 0)
        self.assertEqual(self.summary("?model=fake/text")["period"]["requests"], 2)

    def test_anthropic_call_and_late_stream_error_are_counted_with_outcome(self):
        response = self.client.post("/v1/messages", json={**self.payload, "max_tokens": 100}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        def failing(_credential, _payload):
            yield {"choices": [{"index": 0, "delta": {"content": "partial"}, "finish_reason": None}]}
            raise RuntimeError("private-exception-body")
        self.provider.chat = failing
        response = self.client.post("/v1/chat/completions", json={**self.payload, "stream": True}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertIn('"error"', response.text)
        self.assertNotIn("private-exception-body", response.text)
        stats = self.summary()
        self.assertEqual(stats["period"]["requests"], 2)
        self.assertEqual(stats["period"]["successful_requests"], 1)
        self.assertEqual(stats["period"]["failed_requests"], 1)

    def test_prices_validate_and_apply_only_to_future_calls(self):
        self.client.post("/v1/chat/completions", json=self.payload, headers=self.headers)
        payload = {"model": "fake/text", "input": 1.5, "output": 2, "cache_read": 0, "cache_creation": None}
        response = self.client.put("/ai-gateway/api/usage/pricing", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.json()["models"][0], payload)
        self.assertEqual(self.client.get("/ai-gateway/api/usage/pricing").json(), response.json())
        self.client.post("/v1/chat/completions", json=self.payload, headers=self.headers)
        stats = self.summary()
        self.assertEqual(stats["today"]["priced_requests"], 1)
        self.assertEqual(stats["today"]["unpriced_requests"], 1)
        self.assertIsNone(stats["today"]["cost_usd"])
        self.assertEqual(sorted(row["cost_usd"] is None for row in stats["recent"]), [False, True])
        invalid = [{}, {"model": "bare"}, {**payload, "input": -1}, {**payload, "output": True},
                   {**payload, "cache_read": "3"}, {**payload, "unknown": 0}, {**payload, "model": None}]
        for body in invalid:
            with self.subTest(body=body):
                response = self.client.put("/ai-gateway/api/usage/pricing", json=body)
                self.assertEqual(response.status_code, 400, response.text)

    def test_statistics_and_prices_stay_under_local_management_boundary(self):
        paths = ("/ai-gateway/api/usage", "/ai-gateway/api/usage/pricing", "/ai-gateway/usage.js")
        for path in paths:
            for headers in ({"Origin": "https://evil.invalid"}, {"Host": "evil.invalid"}):
                with self.subTest(path=path, headers=headers):
                    self.assertEqual(self.client.get(path, headers=headers).status_code, 403)
        with TestClient(self.app, base_url="http://127.0.0.1:8765", client=("192.0.2.11", 42000)) as remote:
            self.assertEqual(remote.get(paths[0]).status_code, 403)
            self.assertEqual(remote.put(paths[1], json={"model": "fake/text", "input": 1}).status_code, 403)
        for query in ("?days=0", "?days=91", "?days=1.5", "?granularity=week", "?provider=../", "?model=bare"):
            with self.subTest(query=query):
                self.assertIn(self.client.get(paths[0] + query).status_code, (400, 422))


if __name__ == "__main__":
    unittest.main()
