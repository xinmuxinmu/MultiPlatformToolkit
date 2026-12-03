"""Local multi-account registry for Qishui; account labels are not identities."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import core, qishui, qishui_accounts, routes


def session_document(token):
    return {"format": qishui.SESSION_FORMAT, "services": {
        qishui.API_HOST: {"headers": {"x-tt-token": token}, "cookies": [], "common_params": {}}
    }}


class QishuiAccountTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home_patch = patch.object(core, "HOME", Path(self.temporary.name))
        self.home_patch.start()
        self.addCleanup(self.home_patch.stop)
        core.save_config({"provider": "qishui", "qishui_session_file": "",
                          "qishui_execution_enabled": False})

    def session(self, name, *, managed=False):
        folder = core.HOME / "qishui_sessions" if managed else Path(self.temporary.name) / "external"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_text(json.dumps(session_document("offline-" + name)), encoding="utf-8")
        return path

    def test_legacy_session_migrates_once_to_a_safe_label(self):
        path = self.session("legacy.json")
        core._write_json(core.HOME / "config.json", {
            **core.DEFAULT_CONFIG, "provider": "qishui", "qishui_session_file": str(path)})
        first = qishui_accounts.list_accounts(core.HOME, str(path))
        again = qishui_accounts.list_accounts(core.HOME, str(path))
        self.assertEqual(len(first["accounts"]), 1)
        self.assertEqual(first, again)
        self.assertEqual(first["accounts"][0]["name"], "已有汽水会话")
        self.assertFalse(first["accounts"][0]["identity_verified"])
        self.assertNotIn(str(path), json.dumps(first, ensure_ascii=False))
        self.assertNotIn("offline-legacy", json.dumps(first, ensure_ascii=False))

    def test_login_paths_register_accounts_and_switch_closes_execution(self):
        first, second = self.session("first.json"), self.session("second.json")
        core.save_config({"qishui_session_file": str(first)})
        first_id = qishui_accounts.list_accounts(core.HOME, str(first))["current_id"]
        core.save_config({"qishui_session_file": str(second), "qishui_execution_enabled": True})
        before = qishui_accounts.list_accounts(core.HOME, str(second))
        self.assertEqual(len(before["accounts"]), 2)
        selected = qishui_accounts.select_account(first_id)
        self.assertEqual(selected["current_id"], first_id)
        self.assertEqual(core.load_config()["qishui_session_file"], str(first.resolve()))
        self.assertFalse(core.load_config()["qishui_execution_enabled"])
        self.assertEqual([row["name"] for row in selected["accounts"]], ["汽水账号 1", "汽水账号 2"])

    def test_disconnect_retains_accounts_and_delete_only_removes_managed_files(self):
        from modules.douyin_fans import qishui_login

        external = self.session("external.json")
        owned = self.session("owned.json", managed=True)
        core.save_config({"qishui_session_file": str(external)})
        external_id = qishui_accounts.list_accounts(core.HOME, str(external))["current_id"]
        core.save_config({"qishui_session_file": str(owned)})
        state = qishui_accounts.list_accounts(core.HOME, str(owned))
        owned_id = state["current_id"]
        qishui_login.disconnect()
        after_disconnect = qishui_accounts.list_accounts(core.HOME, "")
        self.assertEqual(after_disconnect["current_id"], "")
        self.assertEqual(len(after_disconnect["accounts"]), 2)
        qishui_accounts.delete_account(external_id)
        self.assertTrue(external.exists())
        self.assertTrue(owned.exists())
        qishui_accounts.delete_account(owned_id)
        self.assertFalse(owned.exists())

    def test_account_routes_return_labels_without_session_paths(self):
        path = self.session("route.json")
        core.save_config({"qishui_session_file": str(path)})
        app = FastAPI()
        app.include_router(routes.router)
        client = TestClient(app)
        listing = client.get("/douyin-fans/api/qishui-accounts").json()
        self.assertTrue(listing["ok"])
        self.assertEqual(listing["current_id"], listing["active"])
        self.assertNotIn("session_file", json.dumps(listing))
        account_id = listing["active"]
        renamed = client.post("/douyin-fans/api/qishui-accounts/rename",
                              json={"id": account_id, "name": "工作账号"})
        self.assertEqual(renamed.status_code, 200)
        self.assertEqual(renamed.json()["accounts"][0]["name"], "工作账号")
        self.assertEqual(client.post("/douyin-fans/api/qishui-accounts/select",
                                     json={"id": "missing"}).status_code, 400)
        self.assertEqual(client.post("/douyin-fans/api/qishui-accounts/delete",
                                     json={"id": account_id}).status_code, 200)


if __name__ == "__main__":
    unittest.main()
