"""Account isolation, fresh-read and Beijing scheduling checks (no live calls)."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock
from urllib.parse import parse_qs

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.amap import activity, core

SECRET = "synthetic-private-uid-cookie-value"
ACCOUNT_A = "a" * 64
ACCOUNT_B = "b" * 64


def snapshot(*, can_claim=True, task_id="fresh-parent", logged_in=True):
    value = activity.normalize_activity({"actName": "Synthetic campaign", "isLogin": logged_in,
        "actData": {"common": {"roundList": []}}})
    value.update(credential_mode="authenticated", _execution={
        "activity_id": activity.BUILTIN_ACTIVITY_ID, "scene": "", "round_id": "fresh-round",
        "parent_task_id": task_id, "user_act_status": 3 if can_claim else 4,
        "act_status": 2, "authenticated": logged_in, "can_claim_parent": can_claim})
    return value


class AmapAutomationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name) / "amap"
        self.events = []
        self.login = Mock()
        self.login.has_session.return_value = True
        self.login.accounts.return_value = {"active_id": "", "accounts": []}
        self.identity = {"uid": SECRET, "account_key": ACCOUNT_A, "cookies": [
            {"name": "sessionid", "value": SECRET, "domain": ".amap.com", "path": "/",
             "expires": -1, "secure": True}]}
        self.login.check.side_effect = self.checked_login
        self.login.session_material.side_effect = lambda: deepcopy(self.identity)
        self.client = Mock()
        self.client.read.side_effect = self.fresh_read
        self.client.claim_parent.side_effect = self.accept_claim
        self.client.bonus_records.side_effect = self.records
        self.service = core.AmapService(self.home, client=self.client, login=self.login)

    def checked_login(self):
        self.events.append("login-check")
        return {"is_login": True, "profile": {"nickname": "S***"}, "verified_at": "test-time"}

    def fresh_read(self, context, identity=None):
        self.assertEqual(context, activity.builtin_context())
        self.assertEqual(identity["account_key"], self.identity["account_key"])
        self.events.append("read")
        return snapshot(can_claim="claim" not in self.events)

    def accept_claim(self, context, identity, task_id):
        self.assertEqual(task_id, "fresh-parent")
        self.events.append("claim")
        return {"accepted": True, "code": 1, "reason": "accepted"}

    def records(self, context, identity):
        self.events.append("bonus")
        ids = {"old-record", "new-record"} if "claim" in self.events else {"old-record"}
        return {"records": [], "record_ids": ids}

    def stored(self):
        return json.loads(self.service.path.read_text(encoding="utf-8"))

    def result(self):
        return self.service.state()["automation"]["results"][0]

    def save_positive_cache(self, *, account_key=ACCOUNT_A):
        saved = core._default()
        saved.update(account_key=account_key, activity=snapshot(task_id="cached-parent"))
        saved["automation"].update(logs=[{"message": "old-account-log"}],
                                   results=[{"message": "old-account-result"}])
        self.service._save(saved)

    def test_run_always_checks_account_and_reads_before_claim_then_reconciles(self):
        self.save_positive_cache()
        public = self.service.run(wait=True)
        self.assertEqual(self.events, ["login-check", "read", "bonus", "claim", "read", "bonus"])
        self.assertEqual(self.result()["status"], "已核验领取")
        self.assertFalse(public["automation"]["running"])
        self.assertNotIn("_execution", public["activity"])
        self.assertNotIn(SECRET, json.dumps(public))
        self.assertNotIn(SECRET, self.service.path.read_text(encoding="utf-8"))

    def test_cached_positive_state_cannot_authorize_a_claim_when_fresh_read_says_no(self):
        self.save_positive_cache()
        self.client.read.side_effect = lambda context, identity=None: snapshot(can_claim=False)
        self.service.run(wait=True)
        self.client.read.assert_called_once()
        self.client.claim_parent.assert_not_called()
        self.client.bonus_records.assert_not_called()
        self.assertEqual(self.result()["status"], "已跳过")

    def test_saved_session_allows_reward_check_before_any_claimable_snapshot(self):
        public = self.service.state()
        self.assertTrue(public["capabilities"]["reward_check_available"])
        self.assertFalse(public["capabilities"]["automatic_task_execution"])
        self.assertEqual(len(public["tasks"]), 6)
        self.assertNotIn("bind_plate", {task["id"] for task in public["tasks"]})
        self.login.check.assert_not_called()
        self.client.read.side_effect = lambda *args, **kwargs: snapshot(can_claim=False)
        checked = self.service.run(wait=True)
        self.assertEqual(checked["automation"]["results"][0]["status"], "已跳过")
        self.client.claim_parent.assert_not_called()
        self.login.has_session.return_value = False
        self.assertFalse(self.service.state()["capabilities"]["reward_check_available"])

    def test_code1_without_new_received_record_is_pending_never_completed(self):
        self.client.bonus_records.side_effect = lambda *args: {"records": [], "record_ids": {"same-record"}}
        self.service.run(wait=True)
        self.assertEqual(self.result()["status"], "待核验")
        self.assertEqual(self.client.claim_parent.call_count, 1)
        self.assertEqual(self.client.read.call_count, 2)
        self.assertNotIn("已核验领取", self.result()["status"])

    def test_new_record_with_same_parent_still_claimable_is_pending(self):
        # Another channel may issue an unrelated reward while this claim is
        # processing. An unrelated new record cannot overrule unchanged status.
        self.client.read.side_effect = lambda context, identity=None: snapshot(can_claim=True)
        self.service.run(wait=True)
        self.assertEqual(self.client.read.call_count, 2)
        self.assertEqual(self.client.bonus_records.call_count, 2)
        self.assertEqual(self.result()["status"], "待核验")

    def test_new_record_requires_same_activity_parent_round_and_authenticated_known_transition(self):
        for changed in ({"activity_id": "other-activity"}, {"parent_task_id": "other-parent"},
                        {"round_id": "other-round"}, {"authenticated": False},
                        {"user_act_status": 999}, {"user_act_status": None}):
            with self.subTest(changed=changed):
                self.events.clear()
                post = snapshot(can_claim=False)
                post["_execution"].update(changed)
                self.client.read.side_effect = [snapshot(), post]
                self.service.run(wait=True)
                self.assertEqual(self.result()["status"], "待核验")

    def test_any_possible_write_exception_is_followed_by_both_authoritative_reads(self):
        for error in (activity.AmapError(SECRET), RuntimeError(SECRET)):
            with self.subTest(exception=type(error).__name__):
                self.events.clear()
                self.client.reset_mock()
                def failed_claim(*args):
                    self.events.append("claim")
                    raise error
                self.client.claim_parent.side_effect = failed_claim
                self.service.run(wait=True)
                self.assertEqual(self.events, ["login-check", "read", "bonus", "claim", "read", "bonus"])
                self.assertEqual(self.result()["status"], "待核验")
                self.assertNotIn(SECRET, json.dumps(self.service.state()))

    def test_no_preclaim_bonus_snapshot_means_no_write(self):
        self.client.bonus_records.side_effect = activity.AmapError(SECRET)
        self.service.run(wait=True)
        self.client.claim_parent.assert_not_called()
        self.assertEqual(self.client.read.call_count, 1)
        self.assertEqual(self.result()["status"], "执行未完成")
        self.assertNotIn(SECRET, self.service.path.read_text(encoding="utf-8"))

    def test_failed_fresh_index_cannot_fall_back_to_cached_claimability(self):
        self.save_positive_cache()
        self.client.read.side_effect = activity.AmapError(SECRET)
        self.service.run(wait=True)
        self.client.claim_parent.assert_not_called()
        self.client.bonus_records.assert_not_called()
        self.assertFalse(self.service.state()["capabilities"]["automatic_task_execution"])
        self.assertTrue(self.service.state()["activity"]["stale"])

    def test_failed_postclaim_index_still_reads_records_but_cannot_verify_completion(self):
        self.client.read.side_effect = [snapshot(), activity.AmapError(SECRET)]
        self.service.run(wait=True)
        self.assertEqual(self.client.bonus_records.call_count, 2)
        self.assertEqual(self.result()["status"], "待核验")
        self.assertTrue(self.service.state()["activity"]["stale"])

    def test_failed_postclaim_record_read_cannot_verify_completion(self):
        self.client.bonus_records.side_effect = [
            {"records": [], "record_ids": {"old-record"}}, activity.AmapError(SECRET)]
        self.service.run(wait=True)
        self.assertEqual(self.client.read.call_count, 2)
        self.assertEqual(self.result()["status"], "待核验")

    def test_business_rejection_is_reconciled_but_not_promoted_by_new_record(self):
        def rejected(*args):
            self.events.append("claim")
            return {"accepted": False, "code": 1323, "reason": "already_claimed"}
        self.client.claim_parent.side_effect = rejected
        self.service.run(wait=True)
        self.assertEqual(self.events, ["login-check", "read", "bonus", "claim", "read", "bonus"])
        self.assertEqual(self.result()["status"], "未领取")

    def test_restart_never_trusts_saved_positive_activity_as_live_authorization(self):
        self.service.refresh()
        restarted = core.AmapService(self.home, client=self.client, login=self.login)
        checks = self.login.check.call_count
        public = restarted.state()
        self.assertEqual(self.login.check.call_count, checks)
        self.assertFalse(public["connection"]["is_login"])
        self.assertFalse(public["connection"]["ugc_verified"])
        self.assertFalse(public["capabilities"]["automatic_task_execution"])
        self.assertTrue(public["activity"]["stale"])
        self.client.read.side_effect = lambda context, identity=None: snapshot(can_claim=False)
        restarted.run(wait=True)
        self.client.claim_parent.assert_not_called()

    def test_account_switch_discards_old_progress_and_logs_before_new_read(self):
        self.save_positive_cache()
        self.identity["account_key"] = ACCOUNT_B
        def new_account_read(context, identity=None):
            stored = self.stored()
            self.assertEqual(stored["account_key"], ACCOUNT_B)
            self.assertEqual(stored["activity"], {})
            self.assertNotIn("old-account", json.dumps(stored["automation"]))
            return snapshot(can_claim=False)
        self.client.read.side_effect = new_account_read
        self.service.run(wait=True)
        self.assertEqual(self.stored()["account_key"], ACCOUNT_B)
        self.client.claim_parent.assert_not_called()
        self.assertEqual(self.result()["status"], "已跳过")

    def test_failed_current_login_invalidates_previously_verified_public_auth(self):
        self.service.refresh()
        self.assertTrue(self.service.state()["connection"]["ugc_verified"])
        self.login.check.side_effect = activity.AmapError(SECRET)
        self.service.run(wait=True)
        public = self.service.state()
        self.client.claim_parent.assert_not_called()
        self.assertFalse(public["connection"]["is_login"])
        self.assertFalse(public["connection"]["ugc_verified"])
        self.assertFalse(public["capabilities"]["automatic_task_execution"])
        self.assertTrue(public["activity"]["stale"])
        self.assertNotIn(SECRET, json.dumps(public))

    def test_busy_run_rejects_concurrent_writes_and_trigger_without_starting_another(self):
        started, release = threading.Event(), threading.Event()
        def blocked_read(context, identity=None):
            started.set()
            if not release.wait(5):
                raise RuntimeError("test worker release timed out")
            return snapshot(can_claim=False)
        self.service.configure_automation({"enabled": True, "time": "00:00"})
        self.client.read.side_effect = blocked_read
        self.service.run()
        try:
            self.assertTrue(started.wait(3))
            self.assertTrue(self.service.state()["automation"]["running"])
            self.assertFalse(self.service.state()["capabilities"]["reward_check_available"])
            for operation in (lambda: self.service.run(wait=True), self.service.refresh,
                              self.service.logout,
                              lambda: self.service.configure_automation({"enabled": False, "time": "09:30"})):
                with self.assertRaises(core.BusyError):
                    operation()
            self.assertFalse(self.service.trigger_due(datetime(2026, 12, 3, 12, 0)))
        finally:
            release.set()
            self.service._worker.join(3)
        self.assertFalse(self.service._worker.is_alive())
        self.assertFalse(self.service.state()["automation"]["running"])
        self.assertEqual(self.client.read.call_count, 1)
        self.client.claim_parent.assert_not_called()

    def test_same_scheduled_beijing_date_is_idempotent_even_after_restart(self):
        self.client.read.side_effect = lambda context, identity=None: snapshot(can_claim=False)
        self.service.run(wait=True, scheduled_date="2026-12-03")
        calls = self.client.read.call_count
        self.service.run(wait=True, scheduled_date="2026-12-03")
        restarted = core.AmapService(self.home, client=self.client, login=self.login)
        restarted.run(wait=True, scheduled_date="2026-12-03")
        self.assertEqual(self.client.read.call_count, calls)
        self.assertEqual(self.stored()["automation"]["last_schedule_date"], "2026-12-03")

    def test_due_time_and_daily_identity_are_in_beijing_even_when_input_is_utc(self):
        self.client.read.side_effect = lambda context, identity=None: snapshot(can_claim=False)
        self.service.configure_automation({"enabled": True, "time": "09:30"})
        self.assertFalse(self.service.trigger_due(datetime(2026, 12, 3, 1, 29, tzinfo=timezone.utc)))
        self.assertTrue(self.service.trigger_due(datetime(2026, 12, 3, 1, 30, tzinfo=timezone.utc)))
        self.service._worker.join(3)
        self.assertEqual(self.stored()["automation"]["last_schedule_date"], "2026-12-03")
        self.assertFalse(self.service.trigger_due(datetime(2026, 12, 3, 15, 59, tzinfo=timezone.utc)))
        self.assertFalse(self.service.trigger_due(datetime(2026, 12, 3, 16, 0, tzinfo=timezone.utc)))
        self.assertTrue(self.service.trigger_due(datetime(2026, 12, 4, 1, 30, tzinfo=timezone.utc)))
        self.service._worker.join(3)
        self.assertEqual(self.stored()["automation"]["last_schedule_date"], "2026-12-04")
        self.assertEqual(self.client.read.call_count, 2)

    def test_naive_due_time_is_beijing_and_absent_session_does_not_consume_day(self):
        self.client.read.side_effect = lambda context, identity=None: snapshot(can_claim=False)
        self.service.configure_automation({"enabled": True, "time": "09:30"})
        self.assertFalse(self.service.trigger_due(datetime(2026, 12, 3, 9, 29)))
        self.login.has_session.return_value = False
        self.assertFalse(self.service.trigger_due(datetime(2026, 12, 3, 9, 30)))
        self.assertEqual(self.stored()["automation"]["last_schedule_date"], "")
        self.login.has_session.return_value = True
        self.assertTrue(self.service.trigger_due(datetime(2026, 12, 3, 9, 30)))
        self.service._worker.join(3)
        self.assertEqual(self.stored()["automation"]["last_schedule_date"], "2026-12-03")

    def test_prewrite_login_failure_retries_after_five_minutes_even_after_restart(self):
        self.service.configure_automation({"enabled": True, "time": "09:30"})
        self.login.check.side_effect = [activity.AmapError(SECRET), {"is_login": True, "profile": {}}]
        self.client.read.side_effect = lambda *args, **kwargs: snapshot(can_claim=False)
        self.assertTrue(self.service.trigger_due(datetime(2026, 12, 3, 9, 30)))
        self.service._worker.join(3)
        public = self.service.state()
        self.assertEqual(public["automation"]["retry_at"], "2026-12-03T09:35:00+08:00")
        self.assertNotIn(SECRET, json.dumps(public))
        self.client.read.assert_not_called()
        restarted = core.AmapService(self.home, client=self.client, login=self.login)
        self.assertFalse(restarted.trigger_due(datetime(2026, 12, 3, 9, 34, 59)))
        self.assertTrue(restarted.trigger_due(datetime(2026, 12, 3, 9, 35)))
        restarted._worker.join(3)
        self.assertFalse(restarted._worker.is_alive())
        self.assertEqual(self.client.read.call_count, 1)
        self.client.claim_parent.assert_not_called()
        self.assertEqual(self.stored()["automation"]["last_schedule_date"], "2026-12-03")
        self.assertEqual(self.stored()["automation"]["schedule_retry"]["attempts"], 2)
        self.assertEqual(restarted.state()["automation"]["retry_at"], "")

    def test_read_failures_stop_after_three_daily_attempts_and_reset_next_day(self):
        self.service.configure_automation({"enabled": True, "time": "09:30"})
        self.client.read.side_effect = activity.AmapError(SECRET)
        for minute in (30, 35, 40):
            self.assertTrue(self.service.trigger_due(datetime(2026, 12, 3, 9, minute)))
            self.service._worker.join(3)
            self.assertFalse(self.service._worker.is_alive())
        self.assertFalse(self.service.trigger_due(datetime(2026, 12, 3, 9, 45)))
        self.assertEqual(self.client.read.call_count, 3)
        self.assertEqual(self.stored()["automation"]["schedule_retry"]["attempts"], 3)
        self.client.claim_parent.assert_not_called()
        self.assertTrue(self.service.trigger_due(datetime(2026, 12, 4, 9, 30)))
        self.service._worker.join(3)
        self.assertEqual(self.stored()["automation"]["schedule_retry"]["attempts"], 1)

    def test_preclaim_record_failure_is_retryable_but_never_authorizes_write(self):
        self.service.configure_automation({"enabled": True, "time": "09:30"})
        self.client.bonus_records.side_effect = activity.AmapError(SECRET)
        self.assertTrue(self.service.trigger_due(datetime(2026, 12, 3, 9, 30)))
        self.service._worker.join(3)
        self.client.claim_parent.assert_not_called()
        self.assertEqual(self.service.state()["automation"]["retry_at"], "2026-12-03T09:35:00+08:00")
        self.assertEqual(self.result()["status"], "执行未完成")

    def test_possible_claim_write_disables_scheduled_retry_even_when_reconciliation_fails(self):
        self.service.configure_automation({"enabled": True, "time": "09:30"})
        self.client.claim_parent.side_effect = activity.AmapError(SECRET)
        self.client.read.side_effect = [snapshot(), activity.AmapError(SECRET)]
        self.assertTrue(self.service.trigger_due(datetime(2026, 12, 3, 9, 30)))
        self.service._worker.join(3)
        self.assertEqual(self.result()["status"], "待核验")
        self.assertEqual(self.client.claim_parent.call_count, 1)
        self.assertEqual(self.client.bonus_records.call_count, 2)
        self.assertEqual(self.service.state()["automation"]["retry_at"], "")
        self.assertFalse(self.service.trigger_due(datetime(2026, 12, 3, 9, 35)))
        restarted = core.AmapService(self.home, client=self.client, login=self.login)
        self.assertFalse(restarted.trigger_due(datetime(2026, 12, 3, 23, 59)))
        self.assertEqual(self.client.claim_parent.call_count, 1)

    def test_manual_possible_write_cancels_queued_read_retry_before_sending(self):
        self.service.configure_automation({"enabled": True, "time": "09:30"})
        self.client.read.side_effect = activity.AmapError(SECRET)
        self.assertTrue(self.service.trigger_due(datetime(2026, 12, 3, 9, 30)))
        self.service._worker.join(3)
        self.assertTrue(self.service.state()["automation"]["retry_at"])
        self.client.read.side_effect = [snapshot(), activity.AmapError(SECRET)]
        def uncertain_claim(*args):
            saved = self.stored()["automation"]
            self.assertEqual(saved["last_schedule_date"], "2026-12-03")
            self.assertEqual(saved["schedule_retry"]["not_before"], "")
            raise activity.AmapError(SECRET)
        self.client.claim_parent.side_effect = uncertain_claim
        self.service.run(wait=True)
        self.assertEqual(self.result()["status"], "待核验")
        self.assertEqual(self.service.state()["automation"]["retry_at"], "")
        restarted = core.AmapService(self.home, client=self.client, login=self.login)
        self.assertFalse(restarted.trigger_due(datetime(2026, 12, 3, 9, 35)))
        self.client.claim_parent.assert_called_once()

    def test_near_midnight_failure_does_not_move_retry_into_another_date(self):
        self.service.configure_automation({"enabled": True, "time": "23:58"})
        self.client.read.side_effect = activity.AmapError(SECRET)
        self.assertTrue(self.service.trigger_due(datetime(2026, 12, 3, 23, 58)))
        self.service._worker.join(3)
        self.assertEqual(self.service.state()["automation"]["retry_at"], "")
        self.assertEqual(self.stored()["automation"]["last_schedule_date"], "2026-12-03")
        self.assertFalse(self.service.trigger_due(datetime(2026, 12, 4, 0, 3)))

    def test_real_activity_http_layer_and_service_complete_only_after_received_record(self):
        endpoints = []
        def handler(request):
            params = parse_qs(request.url.query.decode())
            endpoint = params["urlname"][0]
            endpoints.append(endpoint)
            self.assertEqual(request.headers["cookie"], "sessionid=" + SECRET)
            if endpoint == activity.INDEX_URL:
                data = {"actId": activity.BUILTIN_ACTIVITY_ID, "isLogin": True, "actStatus": 2,
                        "userActStatus": 4 if activity.REWARD_URL in endpoints else 3,
                        "actData": {"common": {"roundList": [{"roundId": "round-one", "stepList": [
                            {"task_id": "real-parent", "stepId": "child-not-parent"}]}]}}}
            elif endpoint == activity.BONUS_URL:
                data = {"bonusList": [{"record_id_str": "new-record", "bonus_id_str": "award-one"}]
                        if activity.REWARD_URL in endpoints else []}
            else:
                self.assertEqual(endpoint, activity.REWARD_URL)
                self.assertEqual(params["method"], ["post"])
                logical = json.loads(params["param"][0])
                self.assertIn({"task_id": "real-parent", "sign": 1}, logical)
                data = {}
            body = activity.CALLBACK + "(" + json.dumps({"code": 1, "data": data}) + ");"
            return httpx.Response(200, text=body)
        self.service.client = activity.ActivityClient(transport=httpx.MockTransport(handler))
        public = self.service.run(wait=True)
        self.assertEqual(endpoints, [activity.INDEX_URL, activity.BONUS_URL, activity.REWARD_URL,
                                     activity.INDEX_URL, activity.BONUS_URL])
        self.assertEqual(public["automation"]["results"][0]["status"], "已核验领取")
        self.assertFalse(public["capabilities"]["automatic_task_execution"])
        self.assertNotIn("_execution", public["activity"])
        self.assertNotIn(SECRET, json.dumps(public))


if __name__ == "__main__":
    unittest.main()
