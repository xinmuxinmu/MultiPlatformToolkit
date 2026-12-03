import base64
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.ai_checkin import core as _checkin_core  # noqa: F401 - registers bundled vendor imports
from modules.ai_gateway.providers.local_checkin import (
    DuMateCheckinProvider, LobsterCheckinProvider, MiniMaxCheckinProvider,
)
from modules.ai_checkin.vendor.platforms.dumate import DuMateCheckin
from modules.ai_checkin.vendor.platforms.lobster import LobsterCheckin
from modules.ai_checkin.vendor.platforms.minimax import MiniMaxCheckin


class LocalCheckinProviderTests(unittest.TestCase):
    def test_minimax_imports_each_oauth_record_without_exposing_record_key(self):
        with tempfile.TemporaryDirectory() as root:
            auth = Path(root) / "auth.json"
            auth.write_text(json.dumps({"records": {
                "record-one": {"accessToken": "access-one", "refreshToken": "refresh-one",
                                  "expiresAtMs": 1000},
                "record-two": {"accessToken": "access-two", "refreshToken": "refresh-two",
                                  "expiresAtMs": 2000},
                "empty": {"refreshToken": "no-access"},
            }}), encoding="utf-8")
            with patch.object(MiniMaxCheckin, "OAUTH_CRED_FILE", str(auth)):
                rows = MiniMaxCheckinProvider().import_local()
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0]["external_id"], rows[1]["external_id"])
        self.assertNotIn("record-one", json.dumps(rows))
        self.assertEqual(rows[0]["credential"]["kind"], "oauth")

    def test_minimax_refresh_updates_the_selected_vault_record_in_memory(self):
        credential = {"kind": "oauth", "accessToken": "old",
                      "refreshToken": "refresh", "expiresAtMs": 1}
        adapter = MiniMaxCheckin(dry=False, account=credential)
        with patch.object(adapter, "_refresh_oauth", return_value={
                "accessToken": "new", "refreshToken": "rotated",
                "expiresAtMs": 4_000_000_000_000, "generation": 2}):
            self.assertEqual(adapter._oauth_access_token(), "new")
        self.assertEqual(credential["accessToken"], "new")
        self.assertEqual(credential["refreshToken"], "rotated")

    def test_dumate_imports_multiple_profiles_separately(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            (folder / ".cookie-key").write_bytes(b"k" * 32)
            (folder / "auth.json").write_text(json.dumps({
                "activeProfileId": "first",
                "accountProfiles": [
                    {"profileId": "first", "encryptedCookies": "encrypted-first"},
                    {"profileId": "second", "encryptedCookies": "encrypted-second"},
                ],
            }), encoding="utf-8")
            with patch.object(DuMateCheckin, "APP_DIR_CANDIDATES", [str(folder)]), \
                 patch.object(DuMateCheckin, "_decrypt_cookies",
                              side_effect=lambda _key, value: [{"name": "BDUSS",
                                                               "value": value,
                                                               "domain": ".bce.baidu.com"}]):
                rows = DuMateCheckinProvider().import_local()
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0]["external_id"], rows[1]["external_id"])
        self.assertEqual(rows[0]["credential"]["cookies"][0]["value"], "encrypted-first")
        adapter = DuMateCheckin(dry=True, account=rows[1]["credential"])
        self.assertEqual(adapter._load_active_cookies()[0]["value"], "encrypted-second")

    def test_lobster_imports_current_local_account_with_stable_jwt_identity(self):
        with tempfile.TemporaryDirectory() as root:
            db = Path(root) / "lobsterai.sqlite"
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE kv (key TEXT, value TEXT)")
            payload = base64.urlsafe_b64encode(json.dumps({"sub": "user-42"}).encode()).decode().rstrip("=")
            token = "header." + payload + ".signature"
            conn.execute("INSERT INTO kv VALUES (?, ?)", ("auth_tokens", json.dumps({"accessToken": token})))
            conn.commit()
            conn.close()
            with patch.object(LobsterCheckin, "DB_CANDIDATES", [str(db)]):
                rows = LobsterCheckinProvider().import_local()
                again = LobsterCheckinProvider().import_local()
        self.assertEqual(rows[0]["external_id"], again[0]["external_id"])
        self.assertEqual(rows[0]["credential"]["access_token"], token)
        adapter = LobsterCheckin(dry=True, account=rows[0]["credential"])
        self.assertEqual(adapter._load_token(), token)

    def test_checkin_passes_saved_credentials_to_the_platform_adapter(self):
        class FakeCheckin:
            def __init__(self, dry, account):
                self.dry, self.account = dry, account

            def run(self):
                return {"status": "success", "message": self.account["label"]}

        provider = MiniMaxCheckinProvider()
        provider.checkin_class = FakeCheckin
        credential = {"label": "saved-account"}
        self.assertEqual(provider.checkin(credential, dry=True),
                         {"status": "success", "message": "saved-account"})

    def test_local_checkin_providers_advertise_import_and_checkin_only(self):
        for provider in (MiniMaxCheckinProvider(), DuMateCheckinProvider(), LobsterCheckinProvider()):
            self.assertTrue(provider.capabilities["local_import"])
            self.assertTrue(provider.capabilities["checkin"])
            self.assertFalse(provider.capabilities["chat"])


if __name__ == "__main__":
    unittest.main()
