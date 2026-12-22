"""Offline storage isolation and rotation checks for Xingchi accounts."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.ai_checkin import core, xingchi, xingchi_accounts as store  # noqa: E402


class XingchiAccountStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        patcher = patch.object(core, "BASE_DIR", Path(self.temp.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_distinct_users_remain_separate_and_reading_returns_private_copies(self):
        first = store.upsert({"id": 22, "username": "First user"}, "first-access", "first-refresh")
        second = store.upsert({"id": 23, "username": "Second user"}, "second-access", "second-refresh")
        self.assertNotEqual(first["id"], second["id"])
        rows = store.accounts()
        self.assertEqual(len(rows), 2)
        self.assertEqual({row["id"] for row in rows}, {first["id"], second["id"]})
        rows[0]["enabled"] = False
        self.assertTrue(all(row["enabled"] for row in store.accounts()))
        self.assertEqual(len(store.summaries()), 2)

    def test_same_identity_updates_its_credentials_and_preserves_disabled_state_and_result(self):
        first = store.upsert({"id": 22, "username": "Old name"}, "old-access", "old-refresh")
        store.set_enabled(first["id"], False)
        store.record_result(first["id"], {"ok": True, "status": "already", "message": "今日已签到"})
        before = store.summaries()[0]
        updated = store.upsert({"id": 22, "username": "New name"}, "new-access", "")
        self.assertEqual(updated["id"], first["id"])
        self.assertEqual(len(store.accounts()), 1)
        row = store.accounts()[0]
        self.assertFalse(row["enabled"])
        self.assertEqual(row["token"], "new-access")
        self.assertEqual(row["refresh_token"], "")
        after = store.summaries()[0]
        self.assertEqual(after["status"], before["status"])
        self.assertEqual(after["message"], before["message"])
        self.assertEqual(after["at"], before["at"])

    def test_summaries_never_return_credentials_or_raw_identity_fields(self):
        store.upsert({"id": 22, "username": "Visible name", "email": "private@example.invalid",
                      "nested": {"private": "private-detail"}}, "private-access", "private-refresh")
        result = store.summaries()
        self.assertEqual(len(result), 1)
        serialized = json.dumps(result)
        for secret in ("private-access", "private-refresh", "private@example.invalid", "private-detail"):
            self.assertNotIn(secret, serialized)
        self.assertFalse({"token", "refresh_token", "auth_token", "credential"} & set(result[0]))

    def test_refresh_rotation_is_scoped_to_one_account(self):
        first = store.upsert({"id": 22}, "first-access", "first-refresh")
        second = store.upsert({"id": 23}, "second-access", "second-refresh")
        store.persist_tokens(first["id"], ("first-access", "first-refresh"), "rotated-access", "rotated-refresh")
        rows = {row["id"]: row for row in store.accounts()}
        self.assertEqual((rows[first["id"]]["token"], rows[first["id"]]["refresh_token"]),
                         ("rotated-access", "rotated-refresh"))
        self.assertEqual((rows[second["id"]]["token"], rows[second["id"]]["refresh_token"]),
                         ("second-access", "second-refresh"))

    def test_stale_refresh_cannot_overwrite_a_new_login_for_the_same_user(self):
        account = store.upsert({"id": 22}, "old-access", "old-refresh")
        store.upsert({"id": 22}, "new-login-access", "new-login-refresh")
        with self.assertRaises(Exception):
            store.persist_tokens(account["id"], ("old-access", "old-refresh"), "rotated-access", "rotated-refresh")
        row = store.accounts()[0]
        self.assertEqual((row["token"], row["refresh_token"]), ("new-login-access", "new-login-refresh"))

    def test_removed_account_cannot_be_recreated_by_an_inflight_refresh(self):
        first = store.upsert({"id": 22}, "first-access", "first-refresh")
        second = store.upsert({"id": 23}, "second-access", "second-refresh")
        store.remove(first["id"])
        with self.assertRaises(Exception):
            store.persist_tokens(first["id"], ("first-access", "first-refresh"), "rotated-access", "rotated-refresh")
        self.assertEqual([row["id"] for row in store.accounts()], [second["id"]])

    def test_write_failure_does_not_report_a_successful_account_import(self):
        with patch.object(store.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(Exception):
                store.upsert({"id": 22}, "private-access", "private-refresh")
        self.assertEqual(store.accounts(), [])

    def test_result_recording_preserves_credentials_and_redacts_them_from_summary(self):
        account = store.upsert({"id": 22}, "private-access", "private-refresh")
        store.record_result(account["id"], {
            "status": "failed", "message": "private-access private-refresh",
        })
        row = store.accounts()[0]
        self.assertEqual((row["token"], row["refresh_token"]), ("private-access", "private-refresh"))
        serialized = json.dumps(store.summaries())
        self.assertNotIn("private-access", serialized)
        self.assertNotIn("private-refresh", serialized)
        self.assertEqual(store.summaries()[0]["status"], "failed")

    def test_corrupt_store_is_not_silently_replaced_and_error_hides_its_contents(self):
        path = Path(self.temp.name) / "xingchi_accounts.json"
        private_content = "private-broken-credentials"
        path.write_text(private_content, encoding="utf-8")
        for action in (store.accounts, store.summaries,
                       lambda: store.upsert({"id": 22}, "private-access", "private-refresh")):
            with self.subTest(action=action), self.assertRaises(RuntimeError) as caught:
                action()
            self.assertNotIn(private_content, str(caught.exception))
            self.assertEqual(path.read_text(encoding="utf-8"), private_content)

    def test_legacy_config_migrates_once_after_profile_identity_validation(self):
        with patch.object(xingchi, "_request", return_value={"id": 22, "username": "Legacy user"}) as request:
            migrated = store.migrate_legacy({"xingchi_token": "Bearer legacy-access",
                                             "xingchi_refresh_token": "legacy-refresh"})
            repeated = store.migrate_legacy({"xingchi_token": "legacy-access",
                                             "xingchi_refresh_token": "legacy-refresh"})

        self.assertEqual(request.call_args.args, ("/auth/me", "legacy-access"))
        request.assert_called_once()
        self.assertTrue(migrated)
        self.assertFalse(repeated)
        self.assertTrue(store.is_managed())
        account = store.accounts()[0]
        self.assertEqual((account["token"], account["refresh_token"]),
                         ("legacy-access", "legacy-refresh"))

    def test_unavailable_profile_validation_leaves_legacy_fallback_available(self):
        with patch.object(xingchi, "_request", side_effect=xingchi._ApiError()):
            migrated = store.migrate_legacy({"xingchi_token": "legacy-access",
                                             "xingchi_refresh_token": "legacy-refresh"})

        self.assertFalse(migrated)
        self.assertEqual(store.accounts(), [])
        self.assertFalse(store.is_managed())

    def test_profile_without_identity_is_not_migrated(self):
        with patch.object(xingchi, "_request", return_value={"username": "No ID"}):
            migrated = store.migrate_legacy({"xingchi_token": "legacy-access"})

        self.assertFalse(migrated)
        self.assertEqual(store.accounts(), [])
        self.assertFalse(store.is_managed())

    def test_empty_managed_list_never_migrates_or_falls_back_to_legacy(self):
        account = store.upsert({"id": 22, "username": "Managed user"},
                               "managed-access")
        self.assertTrue(store.remove(account["id"]))

        with patch.object(xingchi, "_request") as request:
            migrated = store.migrate_legacy({"xingchi_token": "legacy-access",
                                             "xingchi_refresh_token": "legacy-refresh"})

        self.assertFalse(migrated)
        request.assert_not_called()
        self.assertEqual(store.accounts(), [])
        self.assertTrue(store.is_managed())

    def test_login_imported_during_legacy_profile_check_is_not_overwritten(self):
        def verify_profile(*args, **kwargs):
            store.upsert({"id": 22, "username": "New login"},
                         "new-login-access", "new-login-refresh")
            return {"id": 22, "username": "Legacy login"}

        with patch.object(xingchi, "_request", side_effect=verify_profile):
            migrated = store.migrate_legacy({"xingchi_token": "legacy-access",
                                             "xingchi_refresh_token": "legacy-refresh"})

        self.assertFalse(migrated)
        row = store.accounts()[0]
        self.assertEqual((row["token"], row["refresh_token"]),
                         ("new-login-access", "new-login-refresh"))

    def test_legacy_refresh_cannot_restore_credentials_after_last_managed_account_is_removed(self):
        account = store.upsert({"id": 22}, "managed-access", "managed-refresh")
        self.assertTrue(store.remove(account["id"]))

        with patch.object(core, "load_config") as load, \
                patch.object(core, "save_config") as save:
            with self.assertRaises(RuntimeError):
                store.persist_legacy_tokens(("legacy-access", "legacy-refresh"),
                                            "rotated-access", "rotated-refresh")

        load.assert_not_called()
        save.assert_not_called()
        self.assertEqual(store.accounts(), [])


if __name__ == "__main__":
    unittest.main()
