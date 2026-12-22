"""Exercise automatic key creation through the real encrypted temporary store."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fastapi import FastAPI
from fastapi.testclient import TestClient
from modules.ai_gateway import routes
from modules.ai_gateway.base import GatewayError
from modules.ai_gateway.core import Gateway
from modules.ai_gateway.store import AccountStore


@unittest.skipUnless(os.name == "nt", "real current-user DPAPI is Windows-only")
class GatewayAutomaticKeyTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "accounts.json"
        self.store = AccountStore(self.path)
        gateway = Gateway(store=self.store, providers={})
        gateway_patch = patch.object(routes, "GATEWAY", gateway)
        gateway_patch.start()
        self.addCleanup(gateway_patch.stop)
        app = FastAPI()
        app.add_exception_handler(GatewayError, routes.error_response)
        app.include_router(routes.router)
        app.include_router(routes.proxy_router)
        self.client = TestClient(app, base_url="http://127.0.0.1:8765",
                                 client=("127.0.0.1", 44000))
        self.addCleanup(self.client.close)

    def test_first_read_creates_encrypted_key_and_both_auth_headers_accept_it(self):
        self.assertFalse(self.path.exists())
        response = self.client.get("/ai-gateway/api/key")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        key = response.json()["api_key"]
        self.assertRegex(key, r"^mpt-[A-Za-z0-9_-]{43}$")
        stored = self.path.read_bytes()
        self.assertNotIn(key.encode(), stored)
        self.assertEqual(AccountStore(self.path).api_key(), key)
        self.assertEqual(self.client.get("/ai-gateway/api/key").json()["api_key"], key)
        self.assertEqual(self.path.read_bytes(), stored)
        for headers in ({"Authorization": "Bearer " + key}, {"x-api-key": key}):
            models = self.client.get("/v1/models", headers=headers)
            self.assertEqual(models.status_code, 200)
            self.assertEqual(models.json()["data"], [])
        rejected = self.client.get("/v1/models", headers={"Authorization": "Bearer <API_KEY>"})
        self.assertEqual(rejected.status_code, 401)
        self.assertEqual(rejected.json()["error"]["code"], "invalid_api_key")
        self.assertEqual(self.path.read_bytes(), stored)
        self.assertNotIn(key, self.client.get("/ai-gateway/api/state").text)
        self.assertNotIn(key, self.client.get("/ai-gateway/api/connection").text)

    def test_unreadable_existing_key_reports_failure_without_replacing_it(self):
        self.store.api_key()
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["api_key"] = "invalid-ciphertext"
        self.path.write_text(json.dumps(data), encoding="utf-8")
        stored = self.path.read_bytes()
        response = self.client.get("/ai-gateway/api/key")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "vault_unavailable")
        self.assertNotIn("api_key", response.json())
        self.assertEqual(self.path.read_bytes(), stored)

    def test_foreign_origin_cannot_generate_or_read_a_key(self):
        response = self.client.get("/ai-gateway/api/key", headers={"Origin": "https://evil.invalid"})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
