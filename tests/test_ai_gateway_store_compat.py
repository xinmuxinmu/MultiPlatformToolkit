import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.ai_gateway.store import AccountStore


class AccountStoreManagedProviderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "accounts.json"
        self.store = AccountStore(self.path)

    def test_managed_provider_history_survives_deleting_last_account(self):
        self.assertFalse(self.store.was_managed("workbuddy"))
        with patch("modules.ai_gateway.store.seal", return_value="sealed"):
            account = self.store.upsert("workbuddy", {"access_token": "secret"},
                                        "user-1", "User", enabled=False)
            self.assertFalse(self.store.upsert("workbuddy", {"access_token": "new"},
                                               "user-1", "User")["enabled"])
        self.assertTrue(self.store.was_managed("workbuddy"))
        self.assertFalse(account["enabled"])

        self.store.delete(account["id"])

        self.assertEqual(self.store.accounts("workbuddy"), [])
        self.assertTrue(AccountStore(self.path).was_managed("workbuddy"))
        self.assertFalse(self.store.was_managed("trae"))

    def test_legacy_account_is_inferred_then_delete_persists_provider_history(self):
        self.path.write_text(json.dumps({
            "version": 1,
            "accounts": [{
                "id": "legacy-account", "provider": "trae",
                "external_id": "legacy-user", "label": "Legacy",
                "enabled": False, "created_at": 1, "updated_at": 1,
                "credential": "opaque-ciphertext",
            }],
        }), encoding="utf-8")

        self.assertTrue(self.store.was_managed("trae"))
        self.store.delete("legacy-account")

        persisted = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(persisted["managed_providers"], ["trae"])
        self.assertTrue(AccountStore(self.path).was_managed("trae"))


if __name__ == "__main__":
    unittest.main()
