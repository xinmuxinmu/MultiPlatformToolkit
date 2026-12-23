"""Offline share-action intent, host binding, no-retry and task verification."""
from copy import deepcopy
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import qishui_share_action_jobs as jobs
from modules.douyin_fans.qishui import API_HOST, TASK_HOST


NOW = datetime(2026, 11, 29, 9, 30, tzinfo=timezone(timedelta(hours=8)))
ARTIST, ANCHOR, TRACK = "123456", "654321", "424242"
SECRET = "offline-share-action-jobs-secret"


def task_page(completed=0, total=2, *, date=None, observed=NOW.isoformat(), tasks=None, ok=True):
    return {"ok": ok, "observed_at": observed, "observed_date": date or NOW.date().isoformat(),
            "tasks": tasks if tasks is not None else [{"api_task_type": 11005,
                "progress": {"completed_num": completed, "total_num": total}}],
            "attempts": [{"method": "GET", "endpoint": "offline-action-task"}]}


class ShareActionJobTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="qishui-share-action-offline-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = {"_session_scope": "a" * 64, "qishui_artist_id": ARTIST,
                       "qishui_anchor_uid": ANCHOR, "qishui_room_id": "0",
                       "qishui_session_file": "offline-session.json"}
        self.api = {"host": API_HOST, "headers": {"x-tt-token": SECRET}, "cookies": [], "common_params": {}}
        self.task = {"host": TASK_HOST, "headers": {"x-tt-token": "offline-task-secret"}, "cookies": [], "common_params": {}}
        self.session = {"scope": "a" * 64, "services": {API_HOST: self.api, TASK_HOST: self.task}}
        self.content = {"artist": {"id": ARTIST, "anchor_uid": ANCHOR},
                        "tracks": [{"id": TRACK, "name": "离线歌曲", "artist_ids": [ARTIST]}],
                        "attempts": [{"method": "GET", "endpoint": "offline-action-content"}]}
        self.clock = self.patched(jobs, "_now", return_value=NOW)
        self.load = self.patched(jobs.qishui, "load_session", return_value=self.session)
        self.catalogue = self.patched(jobs.qishui, "fetch_content", return_value=self.content)
        self.tasks = self.patched(jobs.qishui_jobs, "_fetch_tasks", return_value=task_page())
        self.submit = self.patched(jobs.qishui_share_action, "submit_share_action", return_value={
            "accepted": True, "ambiguous": False,
            "attempts": [{"method": "POST", "endpoint": "offline-count-shared"}]})

    def patched(self, target, name, **kwargs):
        manager = patch.object(target, name, **kwargs)
        value = manager.start()
        self.addCleanup(manager.stop)
        return value

    def payload(self, number=1, track=TRACK):
        return {"request_id": "offline-action-request-%04d" % number, "track_id": track}

    def execute(self, payload=None, *, config=None, recheck=False):
        return jobs.execute_share_action(self.config if config is None else config,
            self.payload() if payload is None else payload, journal_root=self.root, recheck=recheck)

    def paths(self):
        return list(self.root.rglob("share-action-job-*.json"))

    def record(self):
        return json.loads(self.paths()[0].read_text(encoding="utf-8"))

    def test_valid_action_is_journaled_before_post_and_receipt_before_task_read(self):
        def submit(**kwargs):
            record = self.record()
            self.assertEqual(record["status"], "share_action_dispatching")
            self.assertTrue(record["ambiguous"])
            self.assertEqual(len(list(self.root.rglob("reserved-*.json"))), 1)
            return {"accepted": True, "ambiguous": False, "attempts": []}
        self.submit.side_effect = submit
        pages = iter((task_page(1), task_page(2)))
        def tasks(*args):
            page = next(pages)
            if page["tasks"][0]["progress"]["completed_num"] == 2:
                self.assertTrue(self.record()["accepted"])
                self.assertEqual(self.record()["status"], "share_action_accepted")
            return page
        self.tasks.side_effect = tasks
        out = self.execute()
        self.assertEqual(self.load.call_count, 2)
        for call in self.load.call_args_list:
            self.assertEqual(call.args, ("offline-session.json",))
            self.assertEqual(call.kwargs, {"expected_scope": "a" * 64})
        self.catalogue.assert_called_once_with(ARTIST, self.api)
        self.submit.assert_called_once_with(track_id=TRACK, service=self.api)
        self.assertEqual(self.tasks.call_count, 2)
        for call in self.tasks.call_args_list:
            self.assertEqual(call.args, (self.config, self.task))
        job = out["share_action_job"]
        self.assertEqual(job["status"], "share_action_counter_increased")
        self.assertTrue(job["accepted"])
        self.assertTrue(job["task_counter_increased"])
        self.assertTrue(job["task_complete"])
        self.assertFalse(out["result"]["verified"])
        self.assertEqual(self.record()["operation"], "count_shared")
        self.assertEqual(self.paths()[0].parent.name, "share-action-v1")
        for secret in (SECRET, "offline-task-secret", "track_id", "scope", "payload_hash"):
            self.assertNotIn(secret, json.dumps(job))
        self.assertNotIn(SECRET, self.paths()[0].read_text(encoding="utf-8"))

    def test_receipt_without_task_increase_is_not_completion(self):
        out = self.execute()
        job = out["share_action_job"]
        self.assertEqual(job["status"], "share_action_accepted")
        self.assertTrue(job["accepted"])
        self.assertFalse(job["task_counter_increased"])
        self.assertFalse(job["task_complete"])
        self.assertFalse(out["result"]["verified"])

    def test_invalid_payload_and_unpinned_scope_do_not_read_or_send(self):
        for value in (None, {}, {"request_id": "short", "track_id": TRACK},
                      {**self.payload(), "recipient_key": "forbidden"}, {**self.payload(), "track_id": 424242}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.execute(value if value is not None else {})
        for scope in (None, "", "A" * 64, "a" * 63):
            with self.subTest(scope=scope), self.assertRaises(ValueError):
                self.execute(config={**self.config, "_session_scope": scope})
        self.load.assert_not_called()
        self.submit.assert_not_called()

    def test_missing_host_or_wrong_session_fingerprint_blocks_before_content(self):
        sessions = [{**self.session, "scope": "b" * 64}]
        sessions += [{**self.session, "services": {host: service for host, service in self.session["services"].items()
                                                   if host != missing}} for missing in (API_HOST, TASK_HOST)]
        for number, session in enumerate(sessions, 1):
            self.load.return_value = session
            self.assertEqual(self.execute(self.payload(number))["share_action_job"]["status"], "share_action_blocked")
        self.catalogue.assert_not_called()
        self.tasks.assert_not_called()
        self.submit.assert_not_called()

    def test_live_artist_anchor_and_track_ownership_are_all_required(self):
        cases = []
        for key in ("id", "anchor_uid"):
            body = deepcopy(self.content); body["artist"][key] = "999"; cases.append(body)
        body = deepcopy(self.content); body["tracks"] = []; cases.append(body)
        body = deepcopy(self.content); body["tracks"][0]["artist_ids"] = ["999"]; cases.append(body)
        for number, content in enumerate(cases, 1):
            self.catalogue.return_value = content
            self.assertEqual(self.execute(self.payload(number))["share_action_job"]["status"], "share_action_blocked")
        self.tasks.assert_not_called()
        self.submit.assert_not_called()

    def test_preflight_requires_unique_fresh_valid_11005_counter(self):
        row = task_page()["tasks"][0]
        cases = [task_page(ok=False), task_page(tasks=[]), task_page(tasks=[row, deepcopy(row)]),
                 task_page(-1), task_page(3), task_page(True), task_page("0"), task_page(0, 0),
                 task_page(0, "2"), task_page(date="2026-11-28"), task_page(observed=None),
                 task_page(observed=NOW.replace(tzinfo=None).isoformat()),
                 task_page(observed=(NOW - timedelta(seconds=301)).isoformat()),
                 task_page(observed=(NOW + timedelta(seconds=301)).isoformat()),
                 task_page(tasks=[{**row, "api_task_type": 11004}]),
                 task_page(tasks=[{**row, "api_task_type": "11005"}])]
        for number, listed in enumerate(cases, 1):
            with self.subTest(number=number):
                self.tasks.return_value = listed
                self.assertEqual(self.execute(self.payload(number))["share_action_job"]["status"], "share_action_blocked")
        self.submit.assert_not_called()
        self.assertEqual(list(self.root.rglob("reserved-*.json")), [])

    def test_complete_task_does_not_reserve_or_send(self):
        self.tasks.return_value = task_page(2)
        out = self.execute()
        self.assertEqual(out["share_action_job"]["status"], "share_action_not_needed")
        self.assertTrue(out["share_action_job"]["task_complete"])
        self.submit.assert_not_called()
        self.assertEqual(list(self.root.rglob("reserved-*.json")), [])

    def test_same_request_is_only_a_journal_lookup_and_cannot_change_song(self):
        first = self.execute()
        for mock in (self.load, self.catalogue, self.tasks):
            mock.reset_mock()
        second = self.execute()
        self.assertEqual(first["share_action_job"], second["share_action_job"])
        self.load.assert_not_called()
        self.catalogue.assert_not_called()
        self.tasks.assert_not_called()
        with self.assertRaises(ValueError):
            self.execute(self.payload(track="999"))
        self.submit.assert_called_once()

    def test_new_request_cannot_repeat_same_song_today_but_another_song_can(self):
        self.execute()
        out = self.execute(self.payload(2))
        self.assertEqual(out["share_action_job"]["status"], "share_action_blocked")
        self.assertIn("阻止重复", out["share_action_job"]["message"])
        self.content["tracks"].append({"id": "777777", "artist_ids": [ARTIST]})
        self.assertTrue(self.execute(self.payload(3, "777777"))["share_action_job"]["accepted"])
        self.assertEqual(self.submit.call_count, 2)

    def test_new_explicit_request_recovers_a_song_after_failed_artist_preflight(self):
        self.content["artist"]["anchor_uid"] = "999999"
        blocked = self.execute()["share_action_job"]
        self.assertEqual(blocked["status"], "share_action_blocked")
        self.assertFalse(blocked["accepted"])
        self.assertFalse(blocked["ambiguous"])
        self.submit.assert_not_called()
        original_path = self.paths()[0]
        original = original_path.read_bytes()
        self.content["artist"]["anchor_uid"] = ANCHOR
        recovered = self.execute(self.payload(2))["share_action_job"]
        self.assertTrue(recovered["accepted"])
        self.assertEqual(original_path.read_bytes(), original)
        self.submit.assert_called_once()

    def test_new_request_takes_only_a_proven_unsubmitted_reservation(self):
        write = jobs.qishui_jobs._write
        def fail_dispatch(path, value, **kwargs):
            if value.get("status") == "share_action_dispatching":
                raise OSError(SECRET)
            return write(path, value, **kwargs)
        with patch.object(jobs.qishui_jobs, "_write", side_effect=fail_dispatch):
            self.execute()
        original_path = self.paths()[0]
        original = original_path.read_bytes()
        self.submit.assert_not_called()
        self.assertTrue(self.execute(self.payload(2))["share_action_job"]["accepted"])
        reservation = json.loads(next(self.root.rglob("reserved-*.json")).read_text(encoding="utf-8"))
        self.assertEqual(reservation["request_id"], self.payload(2)["request_id"])
        self.assertEqual(original_path.read_bytes(), original)
        self.assertEqual(self.execute(self.payload(3))["share_action_job"]["status"], "share_action_blocked")
        self.submit.assert_called_once()

    def test_uncertain_foreign_or_corrupt_reservation_owner_cannot_be_replaced(self):
        write = jobs.qishui_jobs._write
        def fail_dispatch(path, value, **kwargs):
            if value.get("status") == "share_action_dispatching":
                raise OSError(SECRET)
            return write(path, value, **kwargs)
        with patch.object(jobs.qishui_jobs, "_write", side_effect=fail_dispatch):
            self.execute()
        owner_path = self.paths()[0]
        owner = json.loads(owner_path.read_text(encoding="utf-8"))
        reservation_path = next(self.root.rglob("reserved-*.json"))
        reservation = reservation_path.read_bytes()
        changes = [{"scope": "f" * 64}, {"track_id": "777777"}, {"payload_hash": "wrong"},
                   {"request_id": self.payload(99)["request_id"]}, {"observed_date": "2026-11-28"},
                   {"format": "foreign-format"}, {"operation": "im_send"},
                   {"status": "share_action_dispatching"}, {"status": "share_action_preflight"},
                   {"status": "share_action_rejected"}, {"accepted": True},
                   {"accepted": 0}, {"ambiguous": True}, {"ambiguous": 0}]
        for number, change in enumerate(changes, 2):
            with self.subTest(change=change):
                owner_path.write_text(json.dumps({**owner, **change}), encoding="utf-8")
                before = owner_path.read_bytes()
                result = self.execute(self.payload(number))["share_action_job"]
                self.assertEqual(result["status"], "share_action_blocked")
                self.assertEqual(owner_path.read_bytes(), before)
                self.assertEqual(reservation_path.read_bytes(), reservation)
        owner_path.write_text("{broken", encoding="utf-8")
        self.assertEqual(self.execute(self.payload(99))["share_action_job"]["status"], "share_action_blocked")
        self.assertEqual(owner_path.read_text(encoding="utf-8"), "{broken")
        self.assertEqual(reservation_path.read_bytes(), reservation)
        self.submit.assert_not_called()

    def test_scope_lock_prevents_two_action_requests_from_dispatching_together(self):
        nested = []
        entered = False
        def submit(**kwargs):
            nonlocal entered
            if not entered:
                entered = True
                nested.append(self.execute(self.payload(2))["share_action_job"])
            return {"accepted": True, "ambiguous": False, "attempts": []}
        self.submit.side_effect = submit
        self.assertTrue(self.execute()["share_action_job"]["accepted"])
        self.assertEqual(nested[0]["status"], "share_action_blocked")
        self.assertFalse(nested[0]["ambiguous"])
        self.submit.assert_called_once()
        self.assertEqual(len(self.paths()), 2)

    def test_busy_scope_records_an_unsent_job_for_later_explicit_recovery(self):
        with patch.object(jobs.qishui_listening_jobs, "_process_lock",
                          side_effect=jobs.qishui_listening_jobs._Blocked()):
            blocked = self.execute()["share_action_job"]
        self.assertEqual(blocked["status"], "share_action_blocked")
        owner_path = self.paths()[0]
        owner = self.record()
        self.assertTrue(jobs._definitely_not_dispatched(owner))
        self.assertEqual(owner["scope"], jobs._scope(self.config))
        self.assertEqual(owner["track_id"], TRACK)
        self.assertEqual(owner["request_id"], self.payload()["request_id"])
        before = owner_path.read_bytes()
        self.submit.assert_not_called()
        self.assertTrue(self.execute(self.payload(2))["share_action_job"]["accepted"])
        self.assertEqual(owner_path.read_bytes(), before)
        self.submit.assert_called_once()

    def test_lock_failure_keeps_existing_receipt_and_validates_request_payload(self):
        self.execute()
        before = self.paths()[0].read_bytes()
        with patch.object(jobs.qishui_listening_jobs, "_process_lock", side_effect=OSError(SECRET)):
            self.assertTrue(self.execute()["share_action_job"]["accepted"])
            with self.assertRaises(ValueError):
                self.execute(self.payload(track="777777"))
        self.assertEqual(self.paths()[0].read_bytes(), before)
        self.submit.assert_called_once()

    def test_unlock_error_after_post_preserves_the_actual_receipt(self):
        process_lock = jobs.qishui_listening_jobs._process_lock
        @contextmanager
        def failing_unlock(directory):
            with process_lock(directory):
                yield
            raise OSError(SECRET)
        with patch.object(jobs.qishui_listening_jobs, "_process_lock", side_effect=failing_unlock):
            out = self.execute()["share_action_job"]
        self.assertTrue(out["accepted"])
        self.assertFalse(out["ambiguous"])
        self.assertNotEqual(out["status"], "share_action_blocked")
        self.assertTrue(self.record()["accepted"])
        self.assertEqual(self.execute(self.payload(2))["share_action_job"]["status"], "share_action_blocked")
        self.submit.assert_called_once()

    def test_next_server_date_has_a_separate_track_reservation(self):
        self.execute()
        tomorrow = NOW + timedelta(days=1)
        self.clock.return_value = tomorrow
        self.tasks.return_value = task_page(date=tomorrow.date().isoformat(), observed=tomorrow.isoformat())
        self.assertTrue(self.execute(self.payload(2))["share_action_job"]["accepted"])
        self.assertEqual(self.submit.call_count, 2)

    def test_timeout_and_malformed_result_are_ambiguous_without_retry(self):
        for index, response in enumerate((TimeoutError(SECRET), None, {"accepted": True, "ambiguous": True}), 1):
            with self.subTest(response_type=type(response).__name__):
                track = str(424242 + index)
                self.content["tracks"].append({"id": track, "artist_ids": [ARTIST]})
                self.submit.side_effect = response if isinstance(response, Exception) else None
                self.submit.return_value = response
                payload = self.payload(index, track)
                out = self.execute(payload)
                self.assertEqual(out["share_action_job"]["status"], "share_action_ambiguous")
                self.assertFalse(out["share_action_job"]["accepted"])
                self.assertTrue(out["share_action_job"]["ambiguous"])
                self.assertNotIn(SECRET, json.dumps(out))
                self.execute(payload)
                self.execute(self.payload(index + 20, track))
        self.assertEqual(self.submit.call_count, 3)

    def test_task_increase_with_ambiguous_action_is_never_a_send_receipt(self):
        self.submit.return_value = {"accepted": False, "ambiguous": True}
        self.tasks.side_effect = [task_page(1), task_page(2)]
        job = self.execute()["share_action_job"]
        self.assertEqual(job["status"], "share_action_ambiguous")
        self.assertFalse(job["accepted"])
        self.assertTrue(job["task_counter_increased"])
        self.assertTrue(job["task_complete"])

    def test_postcheck_missing_stale_reset_or_changed_total_does_not_prove_increase(self):
        cases = [task_page(ok=False), task_page(tasks=[]), task_page(2, 3),
                 task_page(2, observed=(NOW - timedelta(seconds=1)).isoformat()),
                 task_page(2, date="2026-11-28"), task_page(2, observed=None)]
        for number, after in enumerate(cases, 1):
            track = str(424242 + number)
            self.content["tracks"].append({"id": track, "artist_ids": [ARTIST]})
            self.tasks.side_effect = [task_page(), after]
            job = self.execute(self.payload(number, track))["share_action_job"]
            self.assertTrue(job["accepted"])
            self.assertIsNone(job["counter_after"])
            self.assertIsNone(job["task_complete"])

    def test_only_read_recheck_uses_task_service_and_never_content_or_post(self):
        self.execute()
        self.load.return_value = {**self.session, "services": {TASK_HOST: self.task}}
        self.tasks.return_value = task_page(2)
        self.catalogue.reset_mock()
        self.load.reset_mock()
        self.tasks.reset_mock()
        job = self.execute({"request_id": self.payload()["request_id"]}, recheck=True)["share_action_job"]
        self.assertTrue(job["task_counter_increased"])
        self.assertTrue(job["task_complete"])
        self.load.assert_called_once()
        self.tasks.assert_called_once_with(self.config, self.task)
        self.catalogue.assert_not_called()
        self.submit.assert_called_once()

    def test_recheck_cannot_find_old_conversation_journal(self):
        old = self.root / jobs.qishui_jobs._scope(self.config) / "share"
        old.mkdir(parents=True)
        (old / ("share-job-" + jobs.qishui_jobs._digest(self.payload()["request_id"]) + ".json")).write_text("{}")
        with self.assertRaises(ValueError):
            self.execute({"request_id": self.payload()["request_id"]}, recheck=True)
        self.load.assert_not_called()
        self.submit.assert_not_called()

    def test_initial_intent_write_failure_prevents_all_live_requests(self):
        with patch.object(jobs.qishui_jobs, "_write", side_effect=OSError(SECRET)):
            out = self.execute()
        self.assertEqual(out["share_action_job"]["status"], "share_action_blocked")
        self.assertNotIn(SECRET, str(out))
        self.load.assert_not_called()
        self.submit.assert_not_called()

    def test_concurrent_exclusive_intent_loser_never_starts_preflight(self):
        with patch.object(jobs.qishui_jobs, "_write", side_effect=FileExistsError()):
            out = self.execute()
        self.assertEqual(out["share_action_job"]["status"], "share_action_pending")
        self.load.assert_not_called()
        self.submit.assert_not_called()

    def test_session_drift_on_final_local_check_blocks_before_dispatch(self):
        self.load.side_effect = [self.session, ValueError(SECRET)]
        out = self.execute()
        self.assertEqual(out["share_action_job"]["status"], "share_action_blocked")
        self.assertNotIn(SECRET, str(out))
        self.assertEqual(list(self.root.rglob("reserved-*.json")), [])
        self.submit.assert_not_called()

    def test_dispatch_write_failure_prevents_post_and_keeps_reservation(self):
        write = jobs.qishui_jobs._write
        def fail_dispatch(path, value, **kwargs):
            if value.get("status") == "share_action_dispatching":
                raise OSError(SECRET)
            return write(path, value, **kwargs)
        with patch.object(jobs.qishui_jobs, "_write", side_effect=fail_dispatch):
            out = self.execute()
        self.assertEqual(out["share_action_job"]["status"], "share_action_blocked")
        self.assertEqual(len(list(self.root.rglob("reserved-*.json"))), 1)
        self.submit.assert_not_called()

    def test_post_result_save_failure_preserves_dispatch_and_blocks_repost(self):
        write = jobs.qishui_jobs._write
        def fail_result(path, value, **kwargs):
            if value.get("status") == "share_action_accepted":
                raise OSError(SECRET)
            return write(path, value, **kwargs)
        with patch.object(jobs.qishui_jobs, "_write", side_effect=fail_result):
            job = self.execute()["share_action_job"]
        self.assertTrue(job["accepted"])
        self.assertEqual(self.record()["status"], "share_action_dispatching")
        self.execute()
        self.execute(self.payload(2))
        self.submit.assert_called_once()
        before = self.paths()[0].read_bytes()
        self.tasks.return_value = task_page(2)
        checked = self.execute({"request_id": self.payload()["request_id"]}, recheck=True)["share_action_job"]
        self.assertFalse(checked["accepted"])
        self.assertTrue(checked["ambiguous"])
        self.assertTrue(checked["task_counter_increased"])
        self.assertEqual(self.paths()[0].read_bytes(), before)

    def test_postcheck_save_failure_keeps_accepted_durable_receipt(self):
        write = jobs.qishui_jobs._write
        self.tasks.side_effect = [task_page(), task_page(1)]
        def fail_after_read(path, value, **kwargs):
            if value.get("status") == "share_action_counter_increased":
                raise OSError(SECRET)
            return write(path, value, **kwargs)
        with patch.object(jobs.qishui_jobs, "_write", side_effect=fail_after_read):
            job = self.execute()["share_action_job"]
        self.assertTrue(job["accepted"])
        self.assertIsNone(job["counter_after"])
        self.assertTrue(self.record()["accepted"])
        self.assertEqual(self.record()["status"], "share_action_accepted")
        self.submit.assert_called_once()

    def test_recheck_load_or_write_failure_preserves_original_record(self):
        self.execute()
        before = self.paths()[0].read_bytes()
        self.load.side_effect = ValueError(SECRET)
        out = self.execute({"request_id": self.payload()["request_id"]}, recheck=True)
        self.assertTrue(out["share_action_job"]["accepted"])
        self.assertEqual(self.paths()[0].read_bytes(), before)
        self.load.side_effect = None
        with patch.object(jobs.qishui_jobs, "_write", side_effect=OSError(SECRET)) as write:
            out = self.execute({"request_id": self.payload()["request_id"]}, recheck=True)
        self.assertTrue(out["share_action_job"]["accepted"])
        write.assert_called_once()
        self.assertEqual(self.paths()[0].read_bytes(), before)
        self.assertNotIn(SECRET, str(out))
        self.submit.assert_called_once()

    def test_corrupt_or_foreign_operation_record_fails_closed(self):
        self.execute()
        record = self.record(); record["operation"] = "im_send"
        self.paths()[0].write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.execute()
        self.paths()[0].write_text("{broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.execute()
        self.submit.assert_called_once()


class ShareActionRealAdapterTests(unittest.TestCase):
    def test_real_session_content_action_and_task_adapters_never_send_a_message(self):
        with tempfile.TemporaryDirectory(prefix="qishui-action-adapters-offline-") as temporary:
            root = Path(temporary)
            session_file = root / "session.json"
            session_file.write_text(json.dumps({"format": jobs.qishui.SESSION_FORMAT, "services": {
                API_HOST: {"headers": {"x-tt-token": "offline-api-token",
                                       "x-common-params-v2": "device_id=9876543210987654321&channel=offline"},
                           "cookies": [{"name": "sessionid", "value": "offline-api-cookie", "domain": ".qishui.com"}]},
                TASK_HOST: {"headers": {"x-tt-token": "offline-task-token"},
                            "cookies": [{"name": "sessionid", "value": "offline-task-cookie", "domain": "amemv.com"}]}
            }}), encoding="utf-8")
            config = {"qishui_session_file": str(session_file),
                      "_session_scope": jobs.qishui.session_scope(str(session_file)),
                      "qishui_artist_id": ARTIST, "qishui_anchor_uid": ANCHOR, "qishui_room_id": "0"}
            requests, reported = [], []
            def handler(request):
                requests.append((request.method, request.url.host, request.url.path))
                if request.url.host == TASK_HOST:
                    self.assertEqual(request.method, "GET")
                    self.assertEqual(request.url.path, "/webcast/fansclub/homepage/")
                    self.assertEqual(request.headers["x-tt-token"], "offline-task-token")
                    self.assertEqual(request.headers["cookie"], "sessionid=offline-task-cookie")
                    self.assertEqual(request.url.params["source"], "12")
                    return httpx.Response(200, json={"status_code": 0, "extra": {"now": int(NOW.timestamp() * 1000)},
                        "data": {"extra": {"artist_id": ARTIST}, "club_info": {"anchor_id": ANCHOR},
                                 "user_task": {"items": [{"task_type": 11005,
                                     "completed_num": 2 if reported else 1, "total_num": 2}]}}})
                self.assertEqual(request.url.host, API_HOST)
                self.assertEqual(request.headers["x-tt-token"], "offline-api-token")
                self.assertEqual(request.headers["cookie"], "sessionid=offline-api-cookie")
                if request.url.path == f"/luna/artists/{ARTIST}/info":
                    self.assertEqual(request.method, "GET")
                    return httpx.Response(200, json={"status_code": 0, "artist_info": {
                        "id": ARTIST, "name": "离线歌手", "user": {"id": ANCHOR}}})
                if request.url.path == f"/luna/artists/{ARTIST}/tracks":
                    self.assertEqual(request.method, "POST")
                    return httpx.Response(200, json={"status_info": {}, "track_wrappers": [{"track": {
                        "id": TRACK, "name": "离线歌曲", "artists": [{"id": ARTIST}], "duration": 180000}}]})
                self.assertEqual(request.url.path, "/luna/count/shared")
                self.assertEqual(request.method, "POST")
                self.assertEqual(json.loads(request.content), {"items": [{"item_id": int(TRACK), "item_type": "track"}],
                    "share_platform": "aweme", "extra": '{"share_source":"fans_club_music_share_task"}'})
                reported.append(True)
                return httpx.Response(200, json={"status_info": {"now": int(NOW.timestamp()), "log_id": "private-offline-receipt"}})
            client = httpx.Client
            def offline_client(*args, **kwargs):
                kwargs["transport"] = httpx.MockTransport(handler)
                return client(*args, **kwargs)
            payload = {"request_id": "offline-real-adapter-request", "track_id": TRACK}
            with patch.object(jobs, "_now", return_value=NOW), patch("httpx.Client", side_effect=offline_client):
                out = jobs.execute_share_action(config, payload, journal_root=root / "journal")
                self.assertEqual(out["share_action_job"]["status"], "share_action_counter_increased")
                self.assertEqual(len(requests), 5)
                self.assertTrue(out["share_action_job"]["task_complete"])
                self.assertFalse(out["result"]["verified"])
                jobs.execute_share_action(config, payload, journal_root=root / "journal")
                self.assertEqual(len(requests), 5)
                jobs.execute_share_action(config, {"request_id": payload["request_id"]},
                                          journal_root=root / "journal", recheck=True)
                self.assertEqual(len(requests), 6)
            self.assertEqual(len(reported), 1)
            self.assertNotIn("private-offline-receipt", json.dumps(out))
            for _, _, path in requests:
                self.assertNotIn("/im/", path)
                self.assertNotIn("user_list", path)
                self.assertNotIn("media_v2", path)


if __name__ == "__main__":
    unittest.main()
