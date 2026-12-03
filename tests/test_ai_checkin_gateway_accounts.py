import sys
import unittest
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.ai_checkin import core
from modules.ai_gateway.base import GatewayError


class Store:
    def __init__(self, rows=None, managed=None, error=None):
        self.rows = list(rows or [])
        self.managed = set(managed or [])
        self.error = error

    def accounts(self, provider):
        if self.error:
            raise self.error
        return list(self.rows)

    def was_managed(self, provider):
        return provider in self.managed or bool(self.rows)


class Gateway:
    def __init__(self, rows=None, provider_caps=None, imported=0, result=None,
                 managed=None, store_error=None):
        self.store = Store(rows, managed=managed, error=store_error)
        self.provider_caps = provider_caps or {"checkin": True, "local_import": True}
        self.imported = imported
        self.result = result or {"status": "success", "message": "账号签到成功",
                                "accounts": [{"account": "账号 A", "status": "success"}]}
        self.calls = []

    def provider(self, key):
        self.calls.append(("provider", key))
        return type("Provider", (), {"capabilities": self.provider_caps,
                                       "name": key})()

    def import_local(self, key):
        self.calls.append(("import_local", key))
        if self.imported:
            self.store.rows = [{"id": "account-1", "enabled": True}]
        return {"count": self.imported}

    def checkin(self, key, dry=False):
        self.calls.append(("checkin", key, dry))
        return self.result


class AICheckinGatewayAccountTests(unittest.TestCase):
    def test_saved_enabled_accounts_are_used_for_platform_checkin(self):
        gateway = Gateway(rows=[{"id": "a1", "enabled": True}])
        with patch("modules.ai_gateway.core.GATEWAY", gateway):
            result = core.run_platform("trae", {}, dry=True)
        self.assertIn(("checkin", "trae", True), gateway.calls)
        self.assertEqual(result["status"], "success")
        self.assertTrue(result["ok"])

    def test_current_local_session_is_imported_before_first_managed_checkin(self):
        gateway = Gateway(imported=1)
        with patch("modules.ai_gateway.core.GATEWAY", gateway):
            result = core.run_platform("qoder_cn", {}, dry=False)
        self.assertIn(("import_local", "qoder_cn"), gateway.calls)
        self.assertIn(("checkin", "qoder_cn", False), gateway.calls)
        self.assertTrue(result["ok"])

    def test_disabled_managed_accounts_are_not_reimported_or_run(self):
        gateway = Gateway(rows=[{"id": "a1", "enabled": False}])
        with patch("modules.ai_gateway.core.GATEWAY", gateway):
            result = core.run_platform("minimax", {}, dry=False)
        self.assertFalse(any(call[0] == "import_local" for call in gateway.calls))
        self.assertFalse(any(call[0] == "checkin" for call in gateway.calls))
        self.assertEqual(result["status"], "skipped")

    def test_deleted_last_managed_account_stays_empty(self):
        gateway = Gateway(managed={"minimax"})
        with patch("modules.ai_gateway.core.GATEWAY", gateway):
            result = core.run_platform("minimax", {}, dry=False)

        self.assertFalse(any(call[0] == "import_local" for call in gateway.calls))
        self.assertFalse(any(call[0] == "checkin" for call in gateway.calls))
        self.assertEqual(result["status"], "skipped")
        self.assertIn("账号列表为空", result["message"])

    def test_account_store_read_failure_does_not_fall_back_to_legacy_login(self):
        gateway = Gateway(store_error=GatewayError("vault unavailable", 503, "store_unavailable"))
        with patch("modules.ai_gateway.core.GATEWAY", gateway):
            result = core.run_platform("trae", {}, dry=False)

        self.assertFalse(any(call[0] == "import_local" for call in gateway.calls))
        self.assertFalse(any(call[0] == "checkin" for call in gateway.calls))
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "failed")
        self.assertIn("AI 账号库读取失败", result["message"])

    def test_unknown_signin_capability_stays_skipped(self):
        gateway = Gateway(provider_caps={"checkin": False, "local_import": True,
                                         "reason": "签到接口未确认"})
        with patch("modules.ai_gateway.core.GATEWAY", gateway):
            result = core.run_platform("workbuddy_ai", {}, dry=False)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["message"], "签到接口未确认")


if __name__ == "__main__":
    unittest.main()
