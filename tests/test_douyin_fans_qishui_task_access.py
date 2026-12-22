"""Local-only connection/task evidence ordering; no real sessions or requests."""
from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import core, fans_tasks, qishui, qishui_login as login


class TaskAccessTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.addCleanup(patch.stopall)
        patch.object(core, "HOME", self.home).start()
        patch.object(core, "_BUSY", False).start()
        patch.object(core, "_LAST_RESULT", None).start()
        patch.object(core, "_LAST_RESULT_SCOPE", None).start()
        patch.object(httpx.Client, "request", side_effect=AssertionError("network")).start()
        login._CACHE.clear()
        self.addCleanup(login._CACHE.clear)
        self.session = self.home / "private-session.json"
        self.set_services({qishui.API_HOST, qishui.TASK_HOST})
        self.config = {**core.DEFAULT_CONFIG, "provider": "qishui",
                       "qishui_session_file": str(self.session)}
        core._write_json(self.home / "config.json", self.config)
        self.now = datetime.now(core._SHANGHAI).replace(microsecond=0)
        self.before = self.now - timedelta(seconds=60)
        self.progress = {"id": "comment", "source": "official_http_snapshot",
                         "status": "进度 1 / 4",
                         "progress": {"completed_num": 1, "total_num": 4}}

    def set_services(self, hosts):
        self.session.write_text(json.dumps({"format": qishui.SESSION_FORMAT,
            "services": {host: {"headers": {"x-tt-token": "offline-private-token"},
                                "cookies": [], "common_params": {}} for host in hosts}}), encoding="utf-8")

    def receipt(self, stamp=None, **changes):
        return {**login._result(stage="connected", configured=True, connected=True,
                api=True, tasks=True, checked_at=(stamp or self.now).isoformat(),
                message="只读检查已确认"), **changes}

    def probe(self, stamp=None, **changes):
        return {"provider": "qishui", "checked_at": (stamp or self.now).isoformat(),
                "task_list_available": False, "authentication_required": False,
                "message": "本次任务状态未确认", **changes}

    def save_snapshot(self, probe):
        selected = core._effective_config(self.config)
        core._write_json(core._snapshot_path(selected), {
            "tasks": [self.progress], "observed_at": self.before.isoformat(),
            "http_observed_date": self.before.date().isoformat(),
            "qishui": {"stale": True, "intimacy": {"intimacy": 123}},
            "http_probe": probe})

    def test_current_failure_is_visible_without_zeroing_prior_same_day_progress(self):
        self.save_snapshot(self.probe(authentication_required=True))
        value = core.state()
        self.assertEqual(value["qishui"]["task_access"]["status"], "login_required")
        self.assertEqual(value["qishui"]["task_access"]["checked_at"], self.now.isoformat())
        self.assertEqual(value["tasks"][0]["progress"], self.progress["progress"])
        self.assertEqual(value["last_observed_at"], self.before.isoformat())
        self.assertEqual(value["qishui"]["intimacy"], {"intimacy": 123})
        self.assertFalse(core.load_config()["qishui_execution_enabled"])

    def test_only_exact_legacy_fixed_message_is_a_login_failure(self):
        for changes, expected in (({"message": "网络错误", "business_code": 20003}, "unconfirmed"),
                ({"message": "未登录"}, "unconfirmed"),
                ({"message": fans_tasks.TASK_LOGIN_REQUIRED_MESSAGE}, "login_required")):
            with self.subTest(changes=changes):
                probe = self.probe(**changes)
                probe.pop("authentication_required")
                self.save_snapshot(probe)
                self.assertEqual(core.state()["qishui"]["task_access"]["status"], expected)
        self.save_snapshot(self.probe(message=fans_tasks.TASK_LOGIN_REQUIRED_MESSAGE))
        self.assertEqual(core.state()["qishui"]["task_access"]["status"], "unconfirmed")

    def test_legacy_child_summary_uses_only_the_final_exact_task_receipt(self):
        receipt = {"method": "GET", "endpoint": fans_tasks.BASE_URL + fans_tasks.TASK_PATH,
                   "http_status": 200, "business_code": 20003,
                   "message": fans_tasks.TASK_LOGIN_REQUIRED_MESSAGE}
        for attempts, explicit, expected in (
                ([receipt], None, "login_required"),
                ([receipt], False, "unconfirmed"),
                ([{**receipt, "endpoint": "https://other.example/"}], None, "unconfirmed"),
                ([{**receipt, "business_code": 8}], None, "unconfirmed"),
                ([{**receipt, "message": "unrelated business error"}], None, "unconfirmed"),
                ([receipt, {**receipt, "business_code": 0, "message": "observed"}],
                 None, "unconfirmed")):
            with self.subTest(attempts=attempts, explicit=explicit):
                probe = self.probe(message="Original comment remains unconfirmed", attempts=attempts)
                if explicit is None:
                    probe.pop("authentication_required")
                else:
                    probe["authentication_required"] = explicit
                self.save_snapshot(probe)
                self.assertEqual(core.state()["qishui"]["task_access"]["status"], expected)

    def test_newer_native_verification_overrides_old_task_login_failure(self):
        self.save_snapshot(self.probe(self.before, authentication_required=True))
        login._remember(self.config, self.receipt())
        value = core.state()["qishui"]
        self.assertEqual(value["task_access"]["status"], "available")
        self.assertEqual(value["task_access"]["checked_at"], self.now.isoformat())
        self.assertEqual(value["connection"]["session_kind"], "native")

    def test_newer_network_failure_is_unconfirmed_even_after_success_or_expiry(self):
        for stage in ("connected", "session_expired"):
            with self.subTest(stage=stage):
                login._remember(self.config, self.receipt(self.before, stage=stage))
                self.save_snapshot(self.probe())
                self.assertEqual(core.state()["qishui"]["task_access"]["status"], "unconfirmed")

    def test_current_expiry_has_an_explicit_status(self):
        self.save_snapshot(self.probe(self.before, task_list_available=True))
        login._remember(self.config, self.receipt(stage="session_expired", connected=False, tasks_available=False))
        self.assertEqual(core.state()["qishui"]["task_access"]["status"], "session_expired")

    def test_configured_without_check_time_does_not_replace_task_probe(self):
        self.save_snapshot(self.probe(authentication_required=True))
        self.assertIsNone(login.status()["checked_at"])
        self.assertEqual(core.state()["qishui"]["task_access"]["status"], "login_required")

    def test_old_success_never_claims_current_access_but_keeps_check_time(self):
        old = self.now - timedelta(seconds=3600)
        self.save_snapshot(self.probe(old, task_list_available=True))
        value = core.state()["qishui"]["task_access"]
        self.assertEqual(value["status"], "unconfirmed")
        self.assertEqual(value["checked_at"], old.isoformat())

    def test_naive_invalid_or_future_times_do_not_override_valid_probe(self):
        self.save_snapshot(self.probe(self.before, authentication_required=True))
        for stamp in ("invalid", self.now.replace(tzinfo=None).isoformat(),
                      (self.now + timedelta(days=1)).isoformat()):
            with self.subTest(stamp=stamp):
                login._remember(self.config, self.receipt(checked_at=stamp))
                self.assertEqual(core.state()["qishui"]["task_access"]["status"], "login_required")

    def test_pc_only_can_never_project_task_access_available(self):
        self.set_services({qishui.PC_API_HOST})
        self.save_snapshot(self.probe(task_list_available=True))
        login._remember(self.config, self.receipt(stage="pc_connected"))
        value = core.state()["qishui"]
        self.assertEqual(value["connection"]["session_kind"], "pc")
        self.assertEqual(value["task_access"]["status"], "pc_only")

    def test_unknown_or_invalid_session_cannot_use_a_recent_successful_probe(self):
        for kind, stage in (("unknown", "configured"), ("native", "session_invalid")):
            with self.subTest(kind=kind, stage=stage):
                connection = {**self.receipt(), "session_kind": kind, "stage": stage}
                access = core._qishui_task_access(self.probe(task_list_available=True), connection)
                self.assertEqual(access["status"], "unconfirmed")

    def test_not_configured_and_unknown_services_are_local_safe_receipts(self):
        core.save_config({"qishui_session_file": ""})
        self.assertEqual(core.state()["qishui"]["task_access"]["status"], "not_configured")
        self.set_services({qishui.TASK_HOST})
        core.save_config({"qishui_session_file": str(self.session)})
        self.assertEqual(login.status()["session_kind"], "unknown")

    def test_new_session_or_pinned_scope_drift_cannot_use_old_connection_cache(self):
        login._remember(self.config, self.receipt())
        pinned = core._effective_config(self.config)
        self.session.write_text(self.session.read_text(encoding="utf-8") + " ", encoding="utf-8")
        receipt = login.status(config=pinned)
        self.assertEqual(receipt["stage"], "session_invalid")
        self.assertFalse(receipt["connected"])
        self.assertFalse(login.status()["connected"])

    def test_state_new_fields_have_only_safe_receipt_keys_and_never_request_network(self):
        self.save_snapshot(self.probe(message="offline-private-token"))
        login._remember(self.config, self.receipt())
        value = core.state()["qishui"]
        self.assertEqual(set(value["task_access"]), {"status", "checked_at", "message"})
        public = json.dumps({key: value[key] for key in ("connection", "task_access")})
        for private in ("offline-private-token", str(self.session), str(self.home)):
            self.assertNotIn(private, public)
        self.assertFalse(value["connection"]["identity_verified"])

    def test_refresh_and_child_outcomes_persist_structured_auth_failure(self):
        self.save_snapshot(self.probe(self.before, task_list_available=True))
        listed = {"ok": False, "tasks": [], "attempts": [{"method": "GET"}],
                  "authentication_required": True, "message": fans_tasks.TASK_LOGIN_REQUIRED_MESSAGE}
        with (patch.object(qishui, "fetch_content_with_fallback", return_value={}),
              patch.object(fans_tasks, "fetch_tasks", return_value=listed),
              patch("modules.douyin_fans.qishui_listening_media.inspect_capture_authorization", return_value={})):
            core._perform_qishui(core._effective_config(self.config), "refresh")
        selected = core._effective_config(self.config)
        snapshot = core._read_json(core._snapshot_path(selected), {})
        self.assertTrue(snapshot["http_probe"]["authentication_required"])
        self.assertEqual(snapshot["tasks"][0]["progress"], self.progress["progress"])
        for required in (True, False):
            outcome = {"result": {"message": "动作结果待确认"}, "content": {},
                       "listed": {**listed, "authentication_required": required},
                       "attempts": [{"method": "GET"}]}
            core._save_qishui_outcome(selected, deepcopy(outcome))
            snapshot = core._read_json(core._snapshot_path(selected), {})
            self.assertIs(snapshot["http_probe"]["authentication_required"], required)


if __name__ == "__main__":
    unittest.main()
