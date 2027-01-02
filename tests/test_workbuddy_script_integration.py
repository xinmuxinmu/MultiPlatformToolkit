"""Offline checks for script-format WorkBuddy accounts and verified check-ins."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PySide6.QtWidgets import QApplication, QWidget

from app.desktop.ai_gateway_page import CredentialImportDialog
from modules.ai_gateway import routes
from modules.ai_gateway.base import GatewayError
from modules.ai_gateway.core import Gateway
from modules.ai_gateway.providers import workbuddy
from modules.ai_gateway.providers.workbuddy import WorkBuddyProvider
from test_ai_gateway_core import MemoryStore


class WorkBuddyScriptTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.journal_home = Path(temporary.name)
        journal_patch = patch.object(workbuddy, "CHECKIN_JOURNAL_HOME", self.journal_home)
        journal_patch.start()
        self.addCleanup(journal_patch.stop)
        day_patch = patch.object(workbuddy, "_task_day", return_value="2027-01-02")
        day_patch.start()
        self.addCleanup(day_patch.stop)

    def provider(self, handler):
        transport = httpx.MockTransport(handler)
        return WorkBuddyProvider(client_factory=lambda **kwargs: httpx.Client(transport=transport, **kwargs))

    def test_script_line_import_checks_identity_and_keeps_tokens_private(self):
        def handler(request):
            self.assertEqual(request.url.host, "copilot.tencent.com")
            self.assertEqual(request.headers["Authorization"], "Bearer private-access")
            self.assertEqual(request.headers["X-User-Id"], "u-1")
            self.assertNotIn("X-Refresh-Token", request.headers)
            return httpx.Response(200, json={"code": 0, "data": {"account": {"uid": "u-1"}}})

        store = MemoryStore()
        gateway = Gateway(store=store, providers={"workbuddy": self.provider(handler)})
        app = FastAPI()
        app.add_exception_handler(GatewayError, routes.error_response)
        app.include_router(routes.router)
        with patch.object(routes, "GATEWAY", gateway), TestClient(
                app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 44000)) as client:
            response = client.post("/ai-gateway/api/credentials/workbuddy",
                json={"account_line": "private-access#u-1#主号#private-refresh"})
        self.assertEqual(response.status_code, 200)
        account = response.json()["accounts"][0]
        self.assertEqual(account["label"], "主号")
        self.assertEqual(store.credential(account["id"])["refresh_token"], "private-refresh")
        self.assertNotIn("private-access", response.text)
        self.assertNotIn("private-refresh", response.text)

    def test_mismatched_or_malformed_account_is_not_imported(self):
        provider = self.provider(lambda request: httpx.Response(200,
            json={"code": 0, "data": {"account": {"uid": "other"}}}))
        with self.assertRaises(GatewayError) as caught:
            provider.import_credential({"account_line": "private#u-1#remark"})
        self.assertEqual(caught.exception.code, "account_mismatch")
        for line in ("private", "#u-1", "private#", "private#u-1\nprivate2#u-2",
                     "private#u-1#remark#refresh#extra"):
            with self.subTest(line=line), self.assertRaises(GatewayError) as caught:
                provider.import_credential({"account_line": line})
            self.assertNotIn("private", str(caught.exception))

    def test_precise_resource_balance_preserves_zero_and_paginates(self):
        pages = []
        def handler(request):
            payload = json.loads(request.content)
            pages.append(payload["PageNumber"])
            self.assertEqual(payload["ProductCode"], "p_tcaca")
            self.assertTrue(payload["OnlyValidPeriod"])
            accounts = ([{"CycleCapacityRemainPrecise": "0", "CapacityRemain": 999}] * 100
                        if payload["PageNumber"] == 1 else
                        [{"CycleCapacityRemainPrecise": "1.25"}, {"CapacityRemain": "2.5"}])
            return httpx.Response(200, json={"code": 0, "data": {"Response": {"Data": {"Accounts": accounts}}}})
        self.assertEqual(self.provider(handler)._credit_balance({"access_token": "private"}), 3.75)
        self.assertEqual(pages, [1, 2])

    def test_checkin_requires_status_readback_and_reports_balance_delta(self):
        counts = {"status": 0, "balance": 0, "claim": 0}
        def handler(request):
            if request.url.path.endswith("checkin-activity-status"):
                counts["status"] += 1
                return httpx.Response(200, json={"code": 0, "data": {"today_checked_in": counts["status"] == 2}})
            if request.url.path.endswith("get-user-resource"):
                counts["balance"] += 1
                value = 20 if counts["balance"] == 1 else 120
                return httpx.Response(200, json={"code": 0, "data": {"Response": {"Data": {"Accounts": [
                    {"CycleCapacityRemainPrecise": value}]}}}})
            counts["claim"] += 1
            return httpx.Response(200, json={"code": 0, "data": {"credit": 999}})
        result = self.provider(handler).checkin({"access_token": "private", "uid": "test-user"})
        self.assertEqual(result["status"], "success")
        self.assertFalse(result["reward_verified"])
        self.assertEqual(result["gained"], 100)
        self.assertNotIn("999", result["message"])
        self.assertIn("本次奖励到账尚未确认", result["message"])
        self.assertEqual(counts, {"status": 2, "balance": 2, "claim": 1})

    def test_lost_claim_response_only_reads_back_and_never_replays(self):
        claims = []
        def handler(request):
            if request.url.path.endswith("daily-checkin"):
                saved = json.loads(next(self.journal_home.glob("*.json")).read_text(encoding="utf-8"))
                self.assertEqual(saved["days"]["2027-01-02"]["status"], "pending")
                claims.append(request)
                raise httpx.ReadTimeout("private-server-message", request=request)
            if request.url.path.endswith("checkin-activity-status"):
                return httpx.Response(200, json={"code": 0, "data": {"today_checked_in": False}})
            return httpx.Response(500, json={"code": 9000})
        result = self.provider(handler).checkin({"access_token": "private", "uid": "test-user"})
        self.assertEqual(len(claims), 1)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["outcome_unknown"])
        self.assertFalse(result["reward_verified"])
        self.assertNotIn("private", result["message"])
        # A fresh provider and rotated token retain the same UID's durable guard.
        again = self.provider(handler).checkin({"access_token": "rotated", "uid": "test-user"})
        self.assertTrue(again["outcome_unknown"])
        self.assertEqual(len(claims), 1)

    def test_pending_is_resolved_only_by_status_and_confirmed_guard_survives_stale_state(self):
        checked_in = False
        claims = []
        def handler(request):
            if request.url.path.endswith("checkin-activity-status"):
                return httpx.Response(200, json={"code": 0, "data": {"today_checked_in": checked_in}})
            if request.url.path.endswith("daily-checkin"):
                claims.append(request)
                return httpx.Response(200, json={"code": 0})
            return httpx.Response(500, json={"code": 9000})
        credential = {"access_token": "private", "uid": "test-user"}
        self.assertTrue(self.provider(handler).checkin(credential)["pending"])
        checked_in = True
        result = self.provider(handler).checkin(credential)
        self.assertEqual(result["status"], "already")
        saved = json.loads(next(self.journal_home.glob("*.json")).read_text(encoding="utf-8"))
        self.assertEqual(saved["days"]["2027-01-02"]["status"], "confirmed")
        checked_in = False
        result = self.provider(handler).checkin(credential)
        self.assertTrue(result["completion_previously_confirmed"])
        self.assertEqual(len(claims), 1)

    def test_journal_isolates_uid_and_beijing_task_day_without_saving_secrets(self):
        claims = []
        def handler(request):
            if request.url.path.endswith("checkin-activity-status"):
                return httpx.Response(200, json={"code": 0, "data": {"today_checked_in": False}})
            if request.url.path.endswith("daily-checkin"):
                claims.append(request.headers["X-User-Id"])
                raise httpx.ReadTimeout("lost", request=request)
            return httpx.Response(500, json={"code": 9000})
        for uid in ("user-a", "user-b", "user-a"):
            self.provider(handler).checkin({"access_token": "private", "uid": uid})
        self.assertEqual(claims, ["user-a", "user-b"])
        with patch.object(workbuddy, "_task_day", return_value="2027-01-03"):
            self.provider(handler).checkin({"access_token": "private", "uid": "user-a"})
        self.assertEqual(claims, ["user-a", "user-b", "user-a"])
        self.assertEqual(len(list(self.journal_home.glob("*.json"))), 2)
        for path in self.journal_home.glob("*.json"):
            self.assertNotIn("private", path.read_text(encoding="utf-8"))
            self.assertNotIn("user-", path.read_text(encoding="utf-8"))

    def test_already_business_code_without_readback_keeps_pending_across_runs(self):
        claims = []
        def handler(request):
            if request.url.path.endswith("checkin-activity-status"):
                return httpx.Response(200, json={"code": 0, "data": {"today_checked_in": False}})
            if request.url.path.endswith("daily-checkin"):
                claims.append(request)
                return httpx.Response(400, json={"code": 10001})
            return httpx.Response(500, json={"code": 9000})
        for _ in range(2):
            result = self.provider(handler).checkin({"access_token": "private", "uid": "test-user"})
            self.assertTrue(result["outcome_unknown"])
        self.assertEqual(len(claims), 1)

    def test_missing_identity_corrupt_journal_or_failed_persist_never_claim(self):
        calls = []
        def handler(request):
            calls.append(request.url.path)
            self.assertFalse(request.url.path.endswith("daily-checkin"))
            if request.url.path.endswith("checkin-activity-status"):
                return httpx.Response(200, json={"code": 0, "data": {"today_checked_in": False}})
            return httpx.Response(500, json={"code": 9000})
        provider = self.provider(handler)
        with self.assertRaises(GatewayError) as caught:
            provider.checkin({"access_token": "private"})
        self.assertEqual(caught.exception.code, "missing_account_id")
        self.assertEqual(calls, [])
        journal = workbuddy._CheckinJournal("cn", "test-user")
        journal.path.write_text("broken", encoding="utf-8")
        with self.assertRaises(GatewayError) as caught:
            provider.checkin({"access_token": "private", "uid": "test-user"})
        self.assertEqual(caught.exception.code, "checkin_journal_unavailable")
        self.assertEqual(calls, [])
        journal.path.unlink()
        with patch.object(workbuddy, "replace_file", side_effect=OSError("disk failed")):
            with self.assertRaises(GatewayError) as caught:
                provider.checkin({"access_token": "private", "uid": "test-user"})
        self.assertEqual(caught.exception.code, "checkin_journal_unavailable")
        self.assertEqual(len(calls), 2)

    def test_cross_midnight_readback_cannot_confirm_previous_day(self):
        states = iter([False, True])
        def handler(request):
            if request.url.path.endswith("checkin-activity-status"):
                return httpx.Response(200, json={"code": 0, "data": {"today_checked_in": next(states)}})
            return httpx.Response(200, json={"code": 0})
        with patch.object(workbuddy, "_task_day", side_effect=[
                "2027-01-02", "2027-01-02", "2027-01-02",
                "2027-01-02", "2027-01-03"]):
            result = self.provider(handler).checkin({"access_token": "private", "uid": "test-user"})
        self.assertTrue(result["pending"])
        saved = json.loads(next(self.journal_home.glob("*.json")).read_text(encoding="utf-8"))
        self.assertEqual(saved["days"]["2027-01-02"]["status"], "pending")

    def test_confirmation_save_failure_preserves_known_completion_and_pending_guard(self):
        states = iter([False, True, False])
        claims = []
        def handler(request):
            if request.url.path.endswith("checkin-activity-status"):
                return httpx.Response(200, json={"code": 0, "data": {"today_checked_in": next(states)}})
            if request.url.path.endswith("daily-checkin"):
                claims.append(request)
            return httpx.Response(200, json={"code": 0})
        original_replace = workbuddy.replace_file
        saves = []
        def save_once(source, destination):
            saves.append(destination)
            if len(saves) == 2:
                raise OSError("disk failed")
            return original_replace(source, destination)
        credential = {"access_token": "private", "uid": "test-user"}
        with patch.object(workbuddy, "replace_file", side_effect=save_once):
            result = self.provider(handler).checkin(credential)
        self.assertEqual(result["status"], "success")
        self.assertIn("完成记录保存失败", result["message"])
        result = self.provider(handler).checkin(credential)
        self.assertTrue(result["pending"])
        self.assertEqual(len(claims), 1)

    def test_near_expiry_refresh_rotates_the_saved_credential_before_status(self):
        paths = []
        def handler(request):
            paths.append(request.url.path)
            if request.url.path.endswith("/refresh"):
                self.assertEqual(request.headers["X-Refresh-Token"], "old-refresh")
                return httpx.Response(200, json={"code": 0, "data": {"token": "new-access",
                    "refresh_token": "new-refresh", "expiresIn": 86400 * 60}})
            self.assertEqual(request.headers["Authorization"], "Bearer new-access")
            return httpx.Response(200, json={"code": 0, "data": {"today_checked_in": True}})
        credential = {"access_token": "old-access", "refresh_token": "old-refresh",
                      "expires_at": time.time() + 10 * 86400, "uid": "test-user"}
        result = self.provider(handler).checkin(credential)
        self.assertEqual(result["status"], "already")
        self.assertEqual(credential["access_token"], "new-access")
        self.assertEqual(credential["refresh_token"], "new-refresh")
        self.assertEqual(paths, ["/v2/plugin/auth/token/refresh",
                                "/v2/billing/meter/checkin-activity-status"])

    def test_confirmed_signin_with_balance_failure_keeps_completion(self):
        states = iter([False, True])
        def handler(request):
            if request.url.path.endswith("checkin-activity-status"):
                return httpx.Response(200, json={"code": 0, "data": {"today_checked_in": next(states)}})
            if request.url.path.endswith("get-user-resource"):
                return httpx.Response(503, json={"code": 9000})
            return httpx.Response(200, json={"code": 0})
        result = self.provider(handler).checkin({"access_token": "private", "uid": "test-user"})
        self.assertEqual(result["status"], "success")
        self.assertFalse(result["reward_verified"])
        self.assertIsNone(result["after"])


class WorkBuddyImportDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def dialog(self, failure=None):
        class API:
            def __init__(self):
                self.posts = []
            def post(self, path, callback, *, body, quiet, error, done):
                self.posts.append((path, body.copy()))
                if failure and failure in body["account_line"]:
                    error("server-echo-private-input")
                else:
                    callback({"count": 1})
                done()
        api = API()
        parent = QWidget()
        dialog = CredentialImportDialog(api, {"id": "workbuddy", "name": "WorkBuddy"}, parent)
        self.addCleanup(parent.close)
        self.addCleanup(dialog.reject)
        return dialog, api

    def test_multiaccount_import_uses_existing_api_and_deduplicates_uid(self):
        dialog, api = self.dialog()
        dialog.account_lines.setPlainText("secret1#u1#A#refresh1\nsecret2#u2#B\nsecret3#u1#duplicate")
        dialog.import_credential()
        self.assertEqual([body["account_line"] for _, body in api.posts],
                         ["secret1#u1#A#refresh1", "secret2#u2#B"])
        self.assertTrue(dialog.closed)
        self.assertEqual(dialog.account_lines.toPlainText(), "")
        self.assertTrue(dialog.file.isHidden())
        self.assertTrue(dialog.authorization.isHidden())

    def test_partial_failure_keeps_only_failed_lines_without_echoing_server(self):
        dialog, api = self.dialog(failure="u2")
        dialog.account_lines.setPlainText("secret1#u1#A\nsecret2#u2#B")
        dialog.import_credential()
        self.assertFalse(dialog.closed)
        self.assertEqual(len(api.posts), 2)
        self.assertEqual(dialog.account_lines.toPlainText(), "secret2#u2#B")
        self.assertIn("已导入 1 个账号", dialog.status.text())
        self.assertNotIn("server-echo-private-input", dialog.status.text())
        self.assertTrue(dialog.submit.isEnabled())
        dialog.reject()
        self.assertEqual(dialog.account_lines.toPlainText(), "")

    def test_empty_uid_lines_are_kept_separately_when_import_fails(self):
        dialog, api = self.dialog(failure="##")
        lines = "secret1##A\nsecret2##B"
        dialog.account_lines.setPlainText(lines)
        dialog.import_credential()
        self.assertEqual([body["account_line"] for _, body in api.posts], lines.splitlines())
        self.assertFalse(dialog.closed)
        self.assertEqual(dialog.account_lines.toPlainText(), lines)


if __name__ == "__main__":
    unittest.main()
