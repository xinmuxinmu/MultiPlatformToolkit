"""Offline account-import and gateway-boundary checks for China Mobile."""
import copy
from concurrent.futures import ThreadPoolExecutor
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from modules.ai_gateway import routes
from modules.ai_gateway.base import GatewayError
from modules.ai_gateway.connection import build_connection_info
from modules.ai_gateway.core import Gateway
from test_ai_gateway_core import FakeProvider, MemoryStore


class CredentialProvider(FakeProvider):
    id = "mcloud"
    name = "中国移动云盘（灵犀）"
    capabilities = dict(login=False, local_import=False, chat=True, checkin=False,
                        credential_import=True, tools_supported=False,
                        api_formats=["openai-chat-completions"])

    def __init__(self):
        super().__init__()
        self.import_calls = []
        self.failure = None
        self.result = None

    def import_credential(self, options):
        self.import_calls.append(copy.deepcopy(options))
        if self.failure:
            raise self.failure
        if self.result is not None:
            return copy.deepcopy(self.result)
        return {"credential": {"authorization": options["authorization"],
                               "user_id": "user-domain-a"},
                "external_id": "user-domain-a", "label": "移动云盘账号"}


class MCloudGatewayImportTests(unittest.TestCase):
    def setUp(self):
        self.provider = CredentialProvider()
        self.store = MemoryStore()
        self.gateway = Gateway(store=self.store, providers={"mcloud": self.provider,
                                                            "fake": FakeProvider()})
        self.patch = patch.object(routes, "GATEWAY", self.gateway)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.app = FastAPI()
        self.app.add_exception_handler(GatewayError, routes.error_response)
        self.app.include_router(routes.router)
        self.app.include_router(routes.proxy_router)
        self.client = TestClient(self.app, base_url="http://127.0.0.1:8765",
                                 client=("127.0.0.1", 44000))
        self.addCleanup(self.client.close)
        self.path = "/ai-gateway/api/credentials/mcloud"
        self.payload = {"authorization": "Basic private-credential-one", "user_id": ""}

    def test_local_import_saves_only_private_credential_and_returns_public_account(self):
        response = self.client.post(self.path, json=self.payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        result = response.json()
        self.assertEqual(result["count"], 1)
        account = result["accounts"][0]
        self.assertEqual(account["provider"], "mcloud")
        self.assertEqual(account["external_id"], "user-domain-a")
        self.assertEqual(self.provider.import_calls, [self.payload])
        self.assertEqual(self.store.credential(account["id"]),
                         {"authorization": self.payload["authorization"],
                          "user_id": "user-domain-a"})
        for secret in (self.payload["authorization"], "credential", self.store.key):
            self.assertNotIn(secret, response.text)
        self.assertNotIn(self.payload["authorization"], self.client.get("/ai-gateway/api/state").text)

    def test_reimport_updates_same_account_and_keeps_existing_gateway_key(self):
        original_key = self.store.api_key()
        first = self.client.post(self.path, json=self.payload).json()["accounts"][0]
        replacement = {**self.payload, "authorization": "Basic private-credential-two"}
        second = self.client.post(self.path, json=replacement).json()["accounts"][0]
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(self.store.accounts()), 1)
        self.assertEqual(self.store.credential(first["id"])["authorization"],
                         replacement["authorization"])
        self.assertEqual(self.store.api_key(), original_key)

    def test_unsupported_and_unknown_provider_are_rejected_before_import(self):
        for provider_id, status, code in (("fake", 422, "capability_unavailable"),
                                          ("unknown", 404, "provider_not_found")):
            with self.subTest(provider=provider_id):
                response = self.client.post("/ai-gateway/api/credentials/" + provider_id,
                                            json=self.payload)
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json()["error"]["code"], code)
        self.assertEqual(self.provider.import_calls, [])
        self.assertEqual(self.store.writes, 0)

    def test_malformed_provider_identity_never_enters_account_store(self):
        invalid_rows = ([], {}, {"credential": {}, "external_id": "id"},
                        {"credential": "not-a-dict", "external_id": "id"},
                        {"credential": {"authorization": "private"}, "external_id": 123},
                        {"credential": {"authorization": "private"}, "external_id": " "})
        for row in invalid_rows:
            with self.subTest(row=row):
                self.provider.result = row
                response = self.client.post(self.path, json=self.payload)
                self.assertEqual(response.status_code, 502)
                self.assertEqual(response.json()["error"]["code"], "invalid_identity")
                self.assertNotIn("private", response.text)
        self.assertEqual(self.store.writes, 0)

    def test_failed_validation_keeps_existing_account_credential(self):
        account = self.gateway.import_credential("mcloud", self.payload)["accounts"][0]
        before = self.store.credential(account["id"])
        self.provider.failure = GatewayError("中国移动云盘登录态无效", 401, "credential_expired")
        response = self.client.post(self.path, json={"authorization": "Basic private-broken"})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error"]["code"], "credential_expired")
        self.assertEqual(self.store.credential(account["id"]), before)
        self.assertEqual(self.store.writes, 1)

    def test_unexpected_import_error_is_sanitized_without_storing(self):
        self.provider.failure = ValueError("contains private-credential-one")
        response = self.client.post(self.path, json=self.payload)
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["error"]["code"], "upstream_error")
        self.assertNotIn("private", response.text)
        self.assertEqual(self.store.writes, 0)

    def test_import_rejects_external_origin_host_or_client_before_reading_credential(self):
        for headers in ({"Origin": "https://evil.invalid"}, {"Host": "evil.invalid"}):
            with self.subTest(headers=headers):
                response = self.client.post(self.path, json=self.payload, headers=headers)
                self.assertEqual(response.status_code, 403)
                self.assertNotIn(self.payload["authorization"], response.text)
        with TestClient(self.app, base_url="http://127.0.0.1:8765",
                        client=("192.0.2.4", 1234)) as remote:
            self.assertEqual(remote.post(self.path, json=self.payload).status_code, 403)
        self.assertEqual(self.provider.import_calls, [])
        self.assertEqual(self.store.writes, 0)

    def test_imported_models_use_unified_key_and_provider_qualified_model_ids(self):
        self.client.post(self.path, json=self.payload)
        self.assertEqual(self.client.get("/v1/models").status_code, 401)
        for headers in ({"Authorization": "Bearer " + self.store.key},
                        {"x-api-key": self.store.key}):
            response = self.client.get("/v1/models", headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual({row["id"] for row in response.json()["data"]},
                             {"mcloud/text", "mcloud/tools"})
            self.assertNotIn(self.payload["authorization"], response.text)
        self.assertEqual(len(self.provider.import_calls), 1)

    def test_connection_info_marks_mobile_cloud_text_limits_and_openai_only(self):
        info = build_connection_info(
            "http://127.0.0.1:8765/v1", self.gateway.state()["providers"],
            [{"provider": "mcloud", "enabled": True}],
            [{"id": "mcloud/DeepSeek-V4.1-Flash"}],
        )
        provider = next(row for row in info["providers"] if row["id"] == "mcloud")
        model = next(row for row in info["models"] if row["id"] == "mcloud/DeepSeek-V4.1-Flash")
        self.assertEqual(provider["api_formats"], ["openai-chat-completions"])
        self.assertEqual(model["api_formats"], ["openai-chat-completions"])
        self.assertEqual(provider["input_mode"], "messages")
        self.assertIs(provider["tools_supported"], False)
        self.assertIs(provider["agent_compatible"], False)
        for restriction in ("tools", "工具结果", "图片", "Agent", "Anthropic"):
            self.assertIn(restriction, provider["usage_note"])
        self.assertEqual(info["example"]["body"]["model"], "mcloud/DeepSeek-V4.1-Flash")

    def test_anthropic_messages_format_is_rejected_before_mobile_upstream(self):
        self.gateway.import_credential("mcloud", self.payload)
        with patch.object(self.gateway, "chat") as chat:
            response = self.client.post(
                "/v1/messages",
                headers={"Authorization": "Bearer " + self.store.key},
                json={"model": "mcloud/text", "max_tokens": 12,
                      "messages": [{"role": "user", "content": "hello"}]},
            )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "unsupported_format")
        chat.assert_not_called()


class QRProvider(CredentialProvider):
    capabilities = {**CredentialProvider.capabilities, "login": True}
    hint = "请使用中国移动云盘 App 或微信扫码，并在手机上确认登录。"

    def __init__(self):
        super().__init__()
        self.poll_calls = 0
        self.login_result = {"status": "pending"}

    def start_login(self, _options):
        return {"auth_url": "https://yun.139.com/w/#/qrcLogin?sID=public-session",
                "expires_in": 300, "login_hint": self.hint,
                "private_challenge": "private-qr-challenge", "cookie": "private-cookie"}

    def poll_login(self, _session):
        self.poll_calls += 1
        if self.failure:
            raise self.failure
        return copy.deepcopy(self.login_result)


class MCloudGatewayLoginTests(unittest.TestCase):
    def setUp(self):
        self.provider = QRProvider()
        self.store = MemoryStore()
        self.gateway = Gateway(store=self.store, providers={"mcloud": self.provider})
        gateway_patch = patch.object(routes, "GATEWAY", self.gateway)
        gateway_patch.start()
        self.addCleanup(gateway_patch.stop)
        app = FastAPI()
        app.add_exception_handler(GatewayError, routes.error_response)
        app.include_router(routes.router)
        self.client = TestClient(app, base_url="http://127.0.0.1:8765",
                                 client=("127.0.0.1", 44000))
        self.addCleanup(self.client.close)

    def start(self):
        response = self.client.post("/ai-gateway/api/login/mcloud", json={})
        self.assertEqual(response.status_code, 200)
        return response.json()

    @staticmethod
    def authorized_result():
        return {"status": "authorized", "external_id": "user-domain-a", "label": "移动扫码账号",
                "credential": {"authorization": "Basic private-qr-credential",
                               "user_id": "user-domain-a"}}

    def test_qr_start_exposes_only_safe_contract_and_optional_hint(self):
        result = self.start()
        self.assertEqual(result["login_hint"], self.provider.hint)
        self.assertTrue(result["qr_data"].startswith("data:image/png;base64,"))
        self.assertEqual(set(result), {"id", "provider", "status", "auth_url",
                                       "expires_at", "qr_data", "login_hint"})
        self.assertNotIn("private", str(result))
        self.assertEqual(self.store.writes, 0)

    def test_login_hint_ignores_invalid_type_length_and_control_characters(self):
        for hint in (None, 7, {}, "", " " * 5, "x" * 301, "unsafe\nvalue"):
            with self.subTest(hint=hint):
                self.provider.hint = hint
                self.assertNotIn("login_hint", self.start())

    def test_success_updates_same_account_once_without_rotating_gateway_key(self):
        existing = self.store.upsert("mcloud", {"authorization": "Basic previous"},
                                     "user-domain-a", "Old label")
        original_key = self.store.api_key()
        session = self.start()
        self.provider.login_result = self.authorized_result()
        path = "/ai-gateway/api/login/" + session["id"]
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "authorized")
        self.assertEqual(response.json()["account"]["id"], existing["id"])
        self.assertEqual(len(self.store.accounts()), 1)
        self.assertEqual(self.store.credential(existing["id"]), self.authorized_result()["credential"])
        self.assertEqual(self.store.api_key(), original_key)
        self.assertNotIn("private-qr", response.text)
        self.assertEqual(self.gateway.sessions[session["id"]]["private"], {})
        self.assertEqual(self.client.get(path).json(), response.json())
        self.assertEqual(self.provider.poll_calls, 1)
        self.assertEqual(self.store.writes, 2)

    def test_pending_scanned_and_failed_validation_do_not_save_account(self):
        session = self.start()
        path = "/ai-gateway/api/login/" + session["id"]
        for status in ("pending", "scanned"):
            self.provider.login_result = {"status": status}
            self.assertEqual(self.client.get(path).json(), {"status": status})
        self.provider.failure = GatewayError("中国移动云盘未确认登录身份", 401, "invalid_identity")
        response = self.client.get(path)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error"]["code"], "invalid_identity")
        self.assertEqual(self.store.writes, 0)

    def test_cancel_and_expiry_before_poll_never_call_provider_or_save(self):
        cancelled = self.start()["id"]
        self.assertEqual(self.client.delete("/ai-gateway/api/login/" + cancelled).status_code, 200)
        self.assertNotIn(cancelled, self.gateway.sessions)
        self.assertEqual(self.client.get("/ai-gateway/api/login/" + cancelled).status_code, 404)
        expired = self.start()["id"]
        self.gateway.sessions[expired]["expires_at"] = 0
        self.assertEqual(self.client.get("/ai-gateway/api/login/" + expired).json(), {"status": "expired"})
        self.assertEqual(self.gateway.sessions[expired]["private"], {})
        self.assertEqual(self.provider.poll_calls, 0)
        self.assertEqual(self.store.writes, 0)

    def test_cancel_during_network_poll_returns_immediately_and_discards_authorization(self):
        session = self.start()["id"]
        entered, release = threading.Event(), threading.Event()

        def blocked_poll(_session):
            entered.set()
            if not release.wait(4):
                raise AssertionError("test poll was not released")
            return self.authorized_result()

        with patch.object(self.provider, "poll_login", blocked_poll), ThreadPoolExecutor(max_workers=2) as pool:
            polling = pool.submit(self.client.get, "/ai-gateway/api/login/" + session)
            self.assertTrue(entered.wait(2))
            cancellation = pool.submit(self.client.delete, "/ai-gateway/api/login/" + session)
            try:
                self.assertEqual(cancellation.result(timeout=1).status_code, 200)
                self.assertNotIn(session, self.gateway.sessions)
                self.assertFalse(polling.done())
            finally:
                release.set()
            response = polling.result(timeout=2)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "session_not_found")
        self.assertEqual(self.store.writes, 0)

    def test_expiry_during_network_poll_discards_authorization(self):
        session = self.start()["id"]
        entered, release = threading.Event(), threading.Event()

        def blocked_poll(_session):
            entered.set()
            if not release.wait(4):
                raise AssertionError("test poll was not released")
            return self.authorized_result()

        with patch.object(self.provider, "poll_login", blocked_poll), ThreadPoolExecutor(max_workers=1) as pool:
            polling = pool.submit(self.client.get, "/ai-gateway/api/login/" + session)
            try:
                self.assertTrue(entered.wait(2))
                with self.gateway.lock:
                    self.gateway.sessions[session]["expires_at"] = 0
            finally:
                release.set()
            response = polling.result(timeout=2)
        self.assertEqual(response.json(), {"status": "expired"})
        self.assertEqual(self.gateway.sessions[session]["private"], {})
        self.assertEqual(self.store.writes, 0)


if __name__ == "__main__":
    unittest.main()
