import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient


SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.ai_checkin import routes  # noqa: E402


class XingchiCredentialSaveTests(unittest.TestCase):
    def setUp(self):
        self.config = {
            "platforms": {"xingchi": True, "qoder": False},
            "schedule": {"enabled": False, "time": "10:20"},
            "xingchi_token": "old-web-token",
            "xingchi_refresh_token": "old-refresh-token",
            "qoder_token": "qoder-pat",
        }

    def save(self, body):
        with patch.object(routes.core, "load_config", return_value=self.config), \
                patch.object(routes.core, "save_config") as save_config:
            result = routes.save(body)
        self.assertTrue(result["ok"])
        return save_config.call_args.args[0]

    def test_web_credentials_are_saved_independently_of_qoder(self):
        saved = self.save({
            "xingchi_token": "  new-web-token  ",
            "xingchi_refresh_token": "  new-refresh-token  ",
        })
        self.assertEqual(saved["xingchi_token"], "new-web-token")
        self.assertEqual(saved["xingchi_refresh_token"], "new-refresh-token")
        self.assertEqual(saved["qoder_token"], "qoder-pat")

    def test_omitted_credentials_survive_other_setting_changes(self):
        saved = self.save({"platforms": {"xingchi": False}})
        self.assertFalse(saved["platforms"]["xingchi"])
        self.assertEqual(saved["xingchi_token"], "old-web-token")
        self.assertEqual(saved["xingchi_refresh_token"], "old-refresh-token")

    def test_optional_refresh_token_can_be_cleared(self):
        saved = self.save({"xingchi_refresh_token": " "})
        self.assertEqual(saved["xingchi_refresh_token"], "")
        self.assertEqual(saved["xingchi_token"], "old-web-token")


class XingchiLoginAndAccountRouteTests(unittest.TestCase):
    def setUp(self):
        application = FastAPI()
        application.include_router(routes.router)
        self.client = TestClient(application)
        self.addCleanup(self.client.close)
        self.login = MagicMock()
        self.login.snapshot.return_value = {"stage": "idle", "msg": ""}
        self.login.start.return_value = True
        self.login.cancel.return_value = {"stage": "cancelled", "msg": "已取消"}
        patcher = patch.object(routes, "XINGCHI_LOGIN", self.login)
        patcher.start()
        self.addCleanup(patcher.stop)
        running = patch.object(routes.core.TASK, "running", False)
        running.start()
        self.addCleanup(running.stop)

    def test_login_start_status_and_cancel_are_safe_state_only_responses(self):
        self.login.snapshot.return_value = {"stage": "launching", "msg": "正在打开登录窗口"}
        started = self.client.post("/ai-checkin/api/xingchi-login")
        self.assertEqual(started.status_code, 200)
        self.assertEqual(started.json(), {"ok": True, "stage": "launching", "msg": "正在打开登录窗口"})
        self.login.start.assert_called_once()
        status = self.client.get("/ai-checkin/api/xingchi-login/status")
        self.assertEqual(status.json(), self.login.snapshot.return_value)
        cancelled = self.client.post("/ai-checkin/api/xingchi-login/cancel")
        self.assertEqual(cancelled.json(), {"stage": "cancelled", "msg": "已取消"})
        self.login.cancel.assert_called_once()
        for response in (started, status, cancelled):
            self.assertFalse({"token", "auth_token", "refresh_token"} & set(response.json()))

    def test_login_does_not_start_while_checkin_is_running(self):
        with patch.object(routes.core.TASK, "running", True):
            response = self.client.post("/ai-checkin/api/xingchi-login")
        self.assertFalse(response.json()["ok"])
        self.assertEqual(response.json()["stage"], "error")
        self.login.start.assert_not_called()

    def test_duplicate_login_start_reports_unsuccessful_without_new_side_effects(self):
        self.login.start.return_value = False
        self.login.snapshot.return_value = {"stage": "waiting", "msg": "等待网页登录"}
        response = self.client.post("/ai-checkin/api/xingchi-login")
        self.assertEqual(response.json(), {"ok": False, "stage": "waiting", "msg": "等待网页登录"})
        self.login.start.assert_called_once()

    def test_run_is_blocked_during_each_active_login_stage(self):
        for stage in ("launching", "waiting", "verifying"):
            with self.subTest(stage=stage):
                self.login.snapshot.return_value = {"stage": stage, "msg": ""}
                with patch.object(routes.core, "load_config", return_value={}), \
                        patch.object(routes.core.TASK, "start") as start:
                    response = self.client.post("/ai-checkin/api/run", json={"targets": ["xingchi"]})
                self.assertEqual(response.status_code, 409)
                self.assertFalse(response.json()["ok"])
                start.assert_not_called()

    def test_token_import_starts_shared_login_worker_and_returns_safe_status_only(self):
        access, refresh = "private-import-access", "private-import-refresh"
        for body, expected_refresh in (({"auth_token": access}, ""),
                                       ({"auth_token": access, "refresh_token": refresh}, refresh)):
            with self.subTest(body=body):
                self.login.start_import.reset_mock()
                self.login.start_import.return_value = True
                self.login.snapshot.side_effect = [
                    {"stage": "idle", "msg": ""},
                    {"stage": "verifying", "msg": "正在核实导入的星驰登录状态"},
                ]
                response = self.client.post("/ai-checkin/api/xingchi-import", json=body)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(set(response.json()), {"ok", "stage", "msg"})
                self.assertEqual(response.json()["stage"], "verifying")
                self.assertTrue(response.json()["ok"])
                self.login.start_import.assert_called_once_with(access, expected_refresh)
                self.assertNotIn(access, response.text)
                self.assertNotIn(refresh, response.text)
        self.login.start.assert_not_called()

    def test_token_import_rejects_invalid_fields_without_starting_a_worker(self):
        for body in ({}, {"auth_token": ""}, {"auth_token": None},
                     {"auth_token": 2}, {"auth_token": True}, {"auth_token": []},
                     {"auth_token": "private-import-access\n"},
                     {"auth_token": "private-import-access", "refresh_token": None},
                     {"auth_token": "private-import-access", "refresh_token": 3},
                     {"auth_token": "private-import-access", "refresh_token": []}):
            with self.subTest(body=body):
                response = self.client.post("/ai-checkin/api/xingchi-import", json=body)
                self.assertEqual(response.status_code, 400)
                self.assertFalse(response.json()["ok"])
                self.assertEqual(response.json()["stage"], "error")
                self.assertNotIn("private-import-access", response.text)
        self.login.start_import.assert_not_called()

    def test_token_import_conflicts_with_running_checkin(self):
        with patch.object(routes.core.TASK, "running", True):
            response = self.client.post("/ai-checkin/api/xingchi-import",
                                        json={"auth_token": "private-import-access"})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["stage"], "error")
        self.assertFalse(response.json()["ok"])
        self.assertNotIn("private-import-access", response.text)
        self.login.start_import.assert_not_called()

    def test_token_import_preserves_each_active_login_stage_as_a_conflict(self):
        for stage in ("launching", "waiting", "verifying"):
            with self.subTest(stage=stage):
                self.login.snapshot.return_value = {"stage": stage, "msg": "existing operation"}
                response = self.client.post("/ai-checkin/api/xingchi-import",
                                            json={"auth_token": "private-import-access"})
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json(),
                                 {"ok": False, "stage": stage, "msg": "existing operation"})
        self.login.start_import.assert_not_called()

    def test_token_import_worker_rejection_returns_current_safe_snapshot(self):
        self.login.start_import.return_value = False
        self.login.snapshot.side_effect = [
            {"stage": "idle", "msg": ""},
            {"stage": "verifying", "msg": "正在结束登录操作"},
        ]
        response = self.client.post("/ai-checkin/api/xingchi-import",
                                    json={"auth_token": "private-import-access"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(),
                         {"ok": False, "stage": "verifying", "msg": "正在结束登录操作"})
        self.assertNotIn("private-import-access", response.text)
        self.login.start_import.assert_called_once_with("private-import-access", "")

    def test_manual_credential_save_is_blocked_while_browser_login_is_active(self):
        self.login.snapshot.return_value = {"stage": "waiting", "msg": ""}
        with patch.object(routes.core, "save_config") as save:
            response = self.client.post("/ai-checkin/api/save", json={"xingchi_token": "private-new-token"})
        self.assertEqual(response.status_code, 409)
        self.assertNotIn("private-new-token", response.text)
        save.assert_not_called()

    def test_account_enabled_must_be_a_json_boolean(self):
        for body in ({}, {"enabled": "false"}, {"enabled": 0}, {"enabled": None}):
            with self.subTest(body=body), patch.object(routes.xingchi_accounts, "set_enabled") as update:
                response = self.client.post("/ai-checkin/api/xingchi-accounts/test-id", json=body)
                self.assertEqual(response.status_code, 400)
                update.assert_not_called()
        for body in ([], "invalid", None):
            with self.subTest(body=body), patch.object(routes.xingchi_accounts, "set_enabled") as update:
                response = self.client.post("/ai-checkin/api/xingchi-accounts/test-id", json=body)
                self.assertEqual(response.status_code, 422)
                update.assert_not_called()

    def test_enable_and_delete_return_only_safe_summaries(self):
        summaries = [{"id": "xc_test", "name": "Account", "enabled": False,
                      "status": "already", "message": "今日已签到", "at": "2026-12-01 10:20"}]
        with patch.object(routes.xingchi_accounts, "set_enabled", return_value=True) as update, \
                patch.object(routes.xingchi_accounts, "remove", return_value=True) as remove, \
                patch.object(routes.xingchi_accounts, "summaries", return_value=summaries), \
                patch.object(routes.xingchi_accounts, "accounts") as private_accounts:
            enabled = self.client.post("/ai-checkin/api/xingchi-accounts/xc_test", json={"enabled": False})
            deleted = self.client.delete("/ai-checkin/api/xingchi-accounts/xc_test")
        update.assert_called_once_with("xc_test", False)
        remove.assert_called_once_with("xc_test")
        private_accounts.assert_not_called()
        for response in (enabled, deleted):
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"ok": True, "xingchi_accounts": summaries})
            self.assertNotIn("token", response.text)

    def test_account_changes_are_conflicts_while_running_or_logging_in(self):
        for running, stage in ((True, "idle"), (False, "launching"),
                               (False, "waiting"), (False, "verifying")):
            with self.subTest(running=running, stage=stage), \
                    patch.object(routes.core.TASK, "running", running), \
                    patch.object(routes.xingchi_accounts, "set_enabled") as update, \
                    patch.object(routes.xingchi_accounts, "remove") as remove:
                self.login.snapshot.return_value = {"stage": stage, "msg": ""}
                updated = self.client.post("/ai-checkin/api/xingchi-accounts/xc_test", json={"enabled": True})
                deleted = self.client.delete("/ai-checkin/api/xingchi-accounts/xc_test")
                self.assertEqual(updated.status_code, 409)
                self.assertEqual(deleted.status_code, 409)
                update.assert_not_called()
                remove.assert_not_called()

    def test_unknown_account_returns_404_for_both_mutations(self):
        with patch.object(routes.xingchi_accounts, "set_enabled", return_value=False), \
                patch.object(routes.xingchi_accounts, "remove", return_value=False), \
                patch.object(routes.xingchi_accounts, "summaries") as summaries:
            updated = self.client.post("/ai-checkin/api/xingchi-accounts/absent", json={"enabled": True})
            deleted = self.client.delete("/ai-checkin/api/xingchi-accounts/absent")
        self.assertEqual(updated.status_code, 404)
        self.assertEqual(deleted.status_code, 404)
        summaries.assert_not_called()

    def test_account_store_errors_are_sanitized(self):
        secret_error = RuntimeError("private-access private-refresh")
        with patch.object(routes.xingchi_accounts, "set_enabled", side_effect=secret_error), \
                patch.object(routes.xingchi_accounts, "remove", side_effect=secret_error):
            updated = self.client.post("/ai-checkin/api/xingchi-accounts/xc_test", json={"enabled": True})
            deleted = self.client.delete("/ai-checkin/api/xingchi-accounts/xc_test")
        for response in (updated, deleted):
            self.assertEqual(response.status_code, 500)
            self.assertFalse(response.json()["ok"])
            self.assertNotIn("private-access", response.text)
            self.assertNotIn("private-refresh", response.text)


if __name__ == "__main__":
    unittest.main()
