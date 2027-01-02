import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest.mock import patch

import httpx

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.ai_gateway.base import GatewayError
from modules.ai_gateway.core import Gateway
from modules.ai_gateway.providers import workbuddy
from modules.ai_gateway.providers.workbuddy import WorkBuddyProvider, WorkBuddyAIProvider
from modules.ai_gateway.store import AccountStore


class WorkBuddyGatewayTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        journal_patch = patch.object(workbuddy, "CHECKIN_JOURNAL_HOME", Path(temporary.name))
        journal_patch.start()
        self.addCleanup(journal_patch.stop)

    def provider(self, handler, cls=WorkBuddyProvider):
        transport = httpx.MockTransport(handler)
        return cls(client_factory=lambda **kwargs: httpx.Client(transport=transport, **kwargs))

    def test_device_oauth_is_per_session_and_keeps_regions(self):
        requests = []

        def handler(request):
            requests.append(request)
            if request.url.path.endswith("/state"):
                self.assertEqual(request.url.params["platform"], "CLI")
                return httpx.Response(200, json={"code": 0, "data": {"state": "signed-state",
                    "authUrl": "https://www.workbuddy.ai/login?state=signed-state"}})
            if request.url.path.endswith("/token"):
                self.assertEqual(request.url.params["state"], "signed-state")
                return httpx.Response(200, json={"code": 0, "data": {"auth": {
                    "accessToken": "private-access", "refreshToken": "private-refresh", "expiresIn": 3600}}})
            return httpx.Response(200, json={"code": 0, "data": {"account": {"uid": "user-1", "nickname": "Example"}}})

        provider = self.provider(handler, WorkBuddyAIProvider)
        session = provider.start_login()
        result = provider.poll_login(session)
        self.assertEqual(result["status"], "authorized")
        self.assertEqual(result["external_id"], "user-1")
        self.assertEqual(result["label"], "Example")
        self.assertEqual(result["credential"]["realm"], "intl")
        self.assertTrue(all(r.url.host == "www.workbuddy.ai" for r in requests))

    def test_business_pending_is_not_success_even_on_http_error(self):
        provider = self.provider(lambda r: httpx.Response(400, json={"code": 11217}))
        result = provider.poll_login({"state": "state", "expires_at": time.time() + 60})
        self.assertEqual(result, {"status": "pending"})

    def test_business_error_never_imports_a_token_or_echoes_response(self):
        provider = self.provider(lambda r: httpx.Response(200, json={"code": 7000, "msg": "secret-token",
            "data": {"auth": {"accessToken": "secret-token"}}}))
        with self.assertRaises(GatewayError) as caught:
            provider.poll_login({"state": "state", "expires_at": time.time() + 60})
        self.assertNotIn("secret-token", str(caught.exception))

    def test_refresh_rotates_only_the_passed_credential(self):
        def handler(request):
            self.assertEqual(request.headers["X-Refresh-Token"], "old-refresh")
            self.assertEqual(request.headers["X-Auth-Refresh-Source"], "workbuddy")
            return httpx.Response(200, json={"code": 0, "data": {"accessToken": "new-access",
                "refreshToken": "new-refresh", "expiresIn": 3600}})
        provider = self.provider(handler)
        credential = {"realm": "cn", "access_token": "old-access", "refresh_token": "old-refresh"}
        self.assertIs(provider.refresh(credential), credential)
        self.assertEqual(credential["refresh_token"], "new-refresh")
        self.assertGreater(credential["expires_at"], time.time() + 3500)

    def test_model_list_reads_real_catalog_and_falls_back(self):
        paths = []
        def handler(request):
            paths.append(request.url.path)
            if request.url.path == "/v3/config":
                return httpx.Response(404, json={"code": 404})
            return httpx.Response(200, json={"code": 0, "data": {"models": [{"id": "model-real"}]}})
        provider = self.provider(handler)
        models = provider.models({"access_token": "access", "realm": "cn"})
        self.assertEqual(models[0]["id"], "model-real")
        self.assertEqual(paths, ["/v3/config", "/v2/enterprises/personal/models"])

    def test_catalog_excludes_generators_but_keeps_chat_with_image_input(self):
        provider = self.provider(lambda r: httpx.Response(200, json={
            "code": 0, "data": {"models": [
                {"id": "vision-chat", "supportsImages": True},
                {"id": "image-generator", "tags": ["text-to-image"]},
                {"id": "video-generator", "tags": ["image-to-video", "text-to-video"]},
                {"id": "plain-chat", "tags": ["fast", {}]},
                "legacy-chat",
            ]}}))
        rows = provider.models({"access_token": "access"})
        self.assertEqual([row["id"] for row in rows], ["vision-chat", "plain-chat", "legacy-chat"])

    def test_stream_preserves_tools_reasoning_usage_and_excludes_refresh(self):
        frames = [
            {"choices": [{"index": 0, "delta": {"reasoning_content": "think", "tool_calls": [{
                "index": 0, "id": "call-1", "type": "function", "function": {"name": "weather", "arguments": "{"}}]},
                "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"arguments": "} "}}]},
                "finish_reason": "tool_calls"}]},
            {"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20}},
        ]
        original = {"model": "model-real", "stream": False, "max_completion_tokens": 100,
                    "messages": [{"role": "user", "content": "weather?"}]}
        def handler(request):
            self.assertNotIn("X-Refresh-Token", request.headers)
            outgoing = json.loads(request.content)
            self.assertTrue(outgoing["stream"])
            self.assertTrue(outgoing["stream_options"]["include_usage"])
            self.assertEqual(outgoing["messages"][0]["role"], "system")
            self.assertEqual(outgoing["max_tokens"], 100)
            stream = "".join("data: " + json.dumps(frame) + "\n\n" for frame in frames) + "data: [DONE]\n\n"
            return httpx.Response(200, text=stream, headers={"Content-Type": "text/event-stream"})
        provider = self.provider(handler)
        actual = list(provider.chat({"access_token": "access", "refresh_token": "refresh", "uid": "user"}, original))
        self.assertEqual(actual, frames)
        self.assertFalse(original["stream"])
        self.assertEqual(original["messages"][0]["role"], "user")

    def test_stream_business_error_and_empty_done_fail(self):
        for stream in ("data: {\"error\":{\"message\":\"private\"}}\n\n", "data: [DONE]\n\n"):
            with self.subTest(stream=stream):
                provider = self.provider(lambda r: httpx.Response(200, text=stream))
                with self.assertRaises(GatewayError):
                    list(provider.chat({"access_token": "access"}, {"model": "m", "messages": [{"role": "user", "content": "hello"}]}))

    def test_chat_rejection_reports_business_code_without_upstream_details(self):
        provider = self.provider(lambda r: httpx.Response(400, json={
            "code": 11128, "msg": "secret-token", "requestId": "private-request",
        }), WorkBuddyAIProvider)
        with self.assertRaises(GatewayError) as caught:
            list(provider.chat({"access_token": "access", "realm": "intl"}, {
                "model": "default-model", "messages": [{"role": "user", "content": "hello"}],
            }))
        self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(caught.exception.code, "upstream_request_rejected")
        self.assertIn("11128", str(caught.exception))
        self.assertNotIn("secret-token", str(caught.exception))
        self.assertNotIn("private-request", str(caught.exception))

    def test_international_chat_uses_desktop_conversation_headers(self):
        seen = []
        def handler(request):
            self.assertEqual(request.url.host, "www.workbuddy.ai")
            self.assertEqual(request.headers["X-IDE-Type"], "WorkBuddy")
            self.assertEqual(request.headers["X-Product"], "SaaS")
            self.assertEqual(request.headers["X-Domain"], "www.workbuddy.ai")
            self.assertEqual(request.headers["X-Tenant-Id"], "enterprise")
            self.assertNotIn("X-Refresh-Token", request.headers)
            fields = [request.headers[name] for name in (
                "X-Conversation-ID", "X-Conversation-Request-ID",
                "X-Conversation-Message-ID", "acp-connection-id")]
            for value in fields:
                self.assertEqual(str(uuid.UUID(value)), value)
            seen.append(fields)
            frame = {"choices": [{"index": 0, "delta": {"content": "OK"}, "finish_reason": "stop"}]}
            return httpx.Response(200, text="data: " + json.dumps(frame) + "\n\ndata: [DONE]\n\n")
        provider = self.provider(handler, WorkBuddyAIProvider)
        credential = {"access_token": "access", "refresh_token": "refresh",
                      "realm": "intl", "enterprise_id": "enterprise"}
        for _ in range(2):
            list(provider.chat(credential, {"model": "fast-model",
                "messages": [{"role": "user", "content": "hello"}]}))
        self.assertEqual(len(set(seen[0] + seen[1])), 8)

    def test_chat_http_error_handles_nonjson_and_untrusted_business_codes(self):
        for body in (b"not JSON", b'[]', b'{"code": "secret-token"}', b'{"code": true}'):
            with self.subTest(body=body):
                provider = self.provider(lambda r: httpx.Response(429, content=body))
                with self.assertRaises(GatewayError) as caught:
                    list(provider.chat({"access_token": "access"}, {
                        "model": "m", "messages": [{"role": "user", "content": "hello"}],
                    }))
                self.assertEqual(caught.exception.status_code, 429)
                self.assertEqual(caught.exception.code, "upstream_error")
                self.assertNotIn("secret-token", str(caught.exception))

    def test_local_import_decrypts_with_hidden_node_mode_and_no_http(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            auth_dir = root / "CodeBuddyExtension/Data/Public/auth"
            auth_dir.mkdir(parents=True)
            path = auth_dir / "workbuddy-desktop.info"
            encrypted = {"$wbEncrypted": 1, "envelope": "opaque"}
            path.write_text(json.dumps({"account": {"uid": "local-1", "nickname": "Local"},
                "auth": {"accessToken": encrypted, "refreshToken": encrypted, "domain": "www.workbuddy.cn"}}), encoding="utf-8")
            provider = self.provider(lambda r: self.fail("local import must not call HTTP"))
            seen = []
            def fake_run(args, **kwargs):
                seen.append(args[-1])
                self.assertEqual(kwargs["env"]["ELECTRON_RUN_AS_NODE"], "1")
                self.assertNotIn("NODE_OPTIONS", kwargs["env"])
                self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
                self.assertTrue(str(args[1]).endswith("wb_helper.js"))
                return subprocess.CompletedProcess(args, 0, stdout=b"local-secret", stderr=b"")
            with (
                patch.dict(os.environ, {"LOCALAPPDATA": folder, "WB_REFERENCE_ACCOUNTS_DIR": str(root / "reference"), "NODE_OPTIONS": "unsafe"}),
                patch.object(Path, "home", return_value=root),
                patch.object(provider, "_runtime", return_value=root / "WorkBuddy.exe"),
                patch("modules.ai_gateway.providers.workbuddy.subprocess.run", side_effect=fake_run),
            ):
                accounts = provider.import_local()
            self.assertEqual(seen, ["auth.accessToken", "auth.refreshToken"])
            self.assertEqual(accounts[0]["external_id"], "local-1")
            self.assertEqual(accounts[0]["credential"]["refresh_token"], "local-secret")

    def test_reference_multi_account_import_keeps_realm_and_does_not_mutate_source(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            reference = root / "reference"
            reference.mkdir()
            for realm in ("cn", "intl"):
                (reference / (realm + ".json")).write_text(json.dumps({"realm": realm, "uid": realm + "-user",
                    "accessToken": "access", "refreshToken": "refresh", "expiresAt": 123456}), encoding="utf-8")
            before = {p.name: p.read_bytes() for p in reference.iterdir()}
            with (
                patch.dict(os.environ, {"LOCALAPPDATA": folder, "WB_REFERENCE_ACCOUNTS_DIR": str(reference)}),
                patch.object(Path, "home", return_value=root),
            ):
                cn = self.provider(lambda r: self.fail("unexpected network")).import_local()
                intl = self.provider(lambda r: self.fail("unexpected network"), WorkBuddyAIProvider).import_local()
            self.assertEqual([x["external_id"] for x in cn], ["cn-user"])
            self.assertEqual([x["external_id"] for x in intl], ["intl-user"])
            self.assertEqual(before, {p.name: p.read_bytes() for p in reference.iterdir()})

    def test_legacy_checkin_accounts_migrate_with_disabled_status_and_realm_filter(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            legacy = root / "auths"
            legacy.mkdir()
            reference = root / "reference"
            reference.mkdir()
            records = {
                "workbuddy-cn-disabled.json": {
                    "auth": {"accessToken": "cn-private-token",
                             "refreshToken": "cn-refresh",
                             "expiresAt": 2_000_000_000,
                             "domain": "www.workbuddy.cn"},
                    "account": {"uid": "legacy-cn", "nickname": "CN User"},
                    "disabled": True,
                },
                "workbuddy-intl-enabled.json": {
                    "auth": {"accessToken": "intl-private-token",
                             "refreshToken": "intl-refresh",
                             "expiresAt": 2_000_000_000,
                             "domain": "www.workbuddy.ai"},
                    "account": {"uid": "legacy-intl", "nickname": "Intl User"},
                    "disabled": False,
                },
            }
            for name, payload in records.items():
                (legacy / name).write_text(json.dumps(payload), encoding="utf-8")
            with (
                patch.dict(os.environ, {"LOCALAPPDATA": folder,
                                        "WB_REFERENCE_ACCOUNTS_DIR": str(reference),
                                        "WB_AUTHS_DIR": str(legacy)}),
                patch.object(Path, "home", return_value=root),
            ):
                cn = self.provider(lambda r: self.fail("unexpected network")).import_local()
                intl = self.provider(lambda r: self.fail("unexpected network"),
                                     WorkBuddyAIProvider).import_local()

        self.assertEqual([row["external_id"] for row in cn], ["legacy-cn"])
        self.assertFalse(cn[0]["enabled"])
        self.assertEqual(cn[0]["credential"]["access_token"], "cn-private-token")
        self.assertEqual([row["external_id"] for row in intl], ["legacy-intl"])
        self.assertNotIn("cn-private-token", cn[0]["label"])
        self.assertNotIn("intl-private-token", intl[0]["label"])

    def test_gateway_import_preserves_legacy_disabled_status_in_vault(self):
        class LegacyProvider:
            id = "workbuddy"
            name = "WorkBuddy"
            capabilities = {"local_import": True}

            def import_local(self):
                return [{"credential": {"access_token": "private-token"},
                         "external_id": "legacy-user", "label": "Legacy User",
                         "enabled": False}]

        with tempfile.TemporaryDirectory() as folder:
            store = AccountStore(Path(folder) / "accounts.json")
            gateway = Gateway(store=store, providers={"workbuddy": LegacyProvider()}, usage=object())
            with patch("modules.ai_gateway.store.seal", return_value="sealed"):
                imported = gateway.import_local("workbuddy")
            self.assertTrue(store.was_managed("workbuddy"))

        self.assertEqual(imported["count"], 1)
        self.assertFalse(imported["accounts"][0]["enabled"])

    def test_already_signed_skips_claim_and_already_code_requires_readback(self):
        paths = []
        def handler(request):
            paths.append(request.url.path)
            self.assertEqual(request.url.host, "www.workbuddy.cn")
            return httpx.Response(200, json={"code": 0, "data": {"today_checked_in": True}})
        provider = self.provider(handler)
        result = provider.checkin({"access_token": "access", "realm": "cn", "uid": "already-user"})
        self.assertEqual(result["status"], "already")
        self.assertEqual(paths, ["/v2/billing/meter/checkin-activity-status"])
        replies = iter([httpx.Response(200, json={"code": 0, "data": {"today_checked_in": False}}),
                        httpx.Response(200, json={"code": 0, "data": {"Response": {"Data": {"Accounts": []}}}}),
                        httpx.Response(400, json={"code": 10001}),
                        httpx.Response(200, json={"code": 0, "data": {"today_checked_in": True}}),
                        httpx.Response(200, json={"code": 0, "data": {"Response": {"Data": {"Accounts": []}}}})])
        provider = self.provider(lambda r: next(replies))
        self.assertEqual(provider.checkin({"access_token": "access", "uid": "claim-user"})["status"], "already")

    def test_dry_and_international_checkin_have_no_network(self):
        provider = self.provider(lambda r: self.fail("unexpected network"))
        self.assertEqual(provider.checkin({}, dry=True)["status"], "skipped")
        self.assertEqual(provider.checkin({"realm": "intl"})["status"], "skipped")

    def test_inactive_and_unrecognized_checkin_state_never_claim(self):
        for state in ({"active": False}, {}):
            with self.subTest(state=state):
                paths = []
                def handler(request):
                    paths.append(request.url.path)
                    return httpx.Response(200, json={"code": 0, "data": state})
                provider = self.provider(handler)
                if state:
                    self.assertEqual(provider.checkin({"access_token": "access", "uid": "inactive-user"})["status"], "skipped")
                else:
                    with self.assertRaises(GatewayError):
                        provider.checkin({"access_token": "access", "uid": "unknown-user"})
                self.assertEqual(paths, ["/v2/billing/meter/checkin-activity-status"])


if __name__ == "__main__":
    unittest.main()
