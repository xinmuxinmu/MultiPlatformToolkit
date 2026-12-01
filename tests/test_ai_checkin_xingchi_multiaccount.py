"""Exercise the complete account iteration and credential persistence path offline."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.ai_checkin import core, xingchi, xingchi_accounts as store
from modules.ai_checkin.xingchi_login import LOGIN


class XingchiMultiaccountCheckinTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        for target, name, value in ((core, "BASE_DIR", Path(self.temp.name)),
                                    (LOGIN, "snapshot", lambda: {"stage": "idle"})):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.cfg = {"xingchi_token": "legacy-access", "xingchi_refresh_token": "legacy-refresh"}
        self.first = store.upsert({"id": 1, "username": "First"}, "access-one", "refresh-one")
        self.second = store.upsert({"id": 2, "username": "Second"}, "access-two", "refresh-two")

    def test_every_enabled_account_runs_and_persists_its_own_result(self):
        with patch.object(xingchi, "checkin", side_effect=[
            {"ok": True, "status": "already", "message": "今日已签到"},
            {"ok": True, "status": "success", "message": "签到成功"},
        ]) as checkin:
            result = core.run_platform("xingchi", self.cfg)
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "success")
        self.assertEqual([call.args for call in checkin.call_args_list],
                         [("access-one", "refresh-one"), ("access-two", "refresh-two")])
        self.assertEqual([row["status"] for row in store.summaries()], ["already", "success"])
        for secret in ("access-one", "refresh-one", "access-two", "refresh-two"):
            self.assertNotIn(secret, json.dumps(result))

    def test_one_account_failure_continues_to_next_and_aggregate_reports_failure(self):
        with patch.object(xingchi, "checkin", side_effect=[
            RuntimeError("access-one refresh-one"),
            {"ok": True, "status": "already", "message": "今日已签到"},
        ]) as checkin:
            result = core.run_platform("xingchi", self.cfg)
        self.assertEqual(checkin.call_count, 2)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "failed")
        self.assertIn("First", result["message"])
        self.assertIn("Second", result["message"])
        self.assertNotIn("access-one", result["message"])
        self.assertEqual([row["status"] for row in store.summaries()], ["failed", "already"])

    def test_disabled_accounts_are_not_checked_and_no_manual_fallback_when_all_disabled(self):
        store.set_enabled(self.first["id"], False)
        with patch.object(xingchi, "checkin", return_value={
            "ok": True, "status": "already", "message": "今日已签到",
        }) as checkin:
            core.run_platform("xingchi", self.cfg)
        self.assertEqual(checkin.call_args.args, ("access-two", "refresh-two"))
        store.set_enabled(self.second["id"], False)
        with patch.object(xingchi, "checkin") as checkin:
            result = core.run_platform("xingchi", self.cfg)
        checkin.assert_not_called()
        self.assertEqual(result["status"], "skipped")

    def test_each_refresh_callback_targets_only_its_account_and_preserves_other_metadata(self):
        def checkin(token, refresh, dry=False, on_refresh=None):
            on_refresh(token + "-new", refresh + "-new")
            return {"ok": True, "status": "already", "message": "今日已签到"}
        with patch.object(xingchi, "checkin", side_effect=checkin):
            result = core.run_platform("xingchi", self.cfg)
        self.assertTrue(result["ok"])
        self.assertEqual([(row["token"], row["refresh_token"]) for row in store.accounts()],
                         [("access-one-new", "refresh-one-new"), ("access-two-new", "refresh-two-new")])
        self.assertEqual(self.cfg["xingchi_token"], "legacy-access")

    def test_preview_does_not_touch_network_credentials_or_saved_account_results(self):
        before = (Path(self.temp.name) / "xingchi_accounts.json").read_bytes()
        with patch.object(xingchi._OPENER, "open") as network:
            result = core.run_platform("xingchi", self.cfg, dry=True)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(len(result["accounts"]), 2)
        network.assert_not_called()
        self.assertEqual((Path(self.temp.name) / "xingchi_accounts.json").read_bytes(), before)

    def test_login_in_progress_prevents_scheduler_start(self):
        task = core.Task()
        with patch.object(LOGIN, "snapshot", return_value={"stage": "waiting"}), \
                patch("threading.Thread") as thread:
            self.assertFalse(task.start(["xingchi"], self.cfg))
        thread.assert_not_called()
        self.assertFalse(task.running)

    def test_corrupt_account_file_fails_without_using_manual_credentials(self):
        (Path(self.temp.name) / "xingchi_accounts.json").write_text("broken-secret", encoding="utf-8")
        with patch.object(xingchi, "checkin") as checkin:
            result = core.run_platform("xingchi", self.cfg)
        checkin.assert_not_called()
        self.assertFalse(result["ok"])
        self.assertNotIn("broken-secret", result["message"])


if __name__ == "__main__":
    unittest.main()
