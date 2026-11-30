"""Offline intent-journal, target-binding and no-retry comment-job checks."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import core, qishui_jobs as jobs
from modules.douyin_fans.qishui import API_HOST, TASK_HOST


NOW = datetime(2026, 11, 29, 9, 30, tzinfo=timezone(timedelta(hours=8)))
TRACK, ARTIST, ANCHOR = "424242", "123456", "654321"
RECEIPT = "8000000000000000001"
TEXT = "这是一条由用户明确提供的离线测试评论。"
API_SECRET = "offline-jobs-api-credential"
TASK_SECRET = "offline-jobs-task-credential"


def task_page(completed=3, total=4, *, date=None, tasks=None, ok=True, observed=NOW.isoformat()):
    return {"ok": ok, "app_context": "qishui", "observed_at": observed,
            "observed_date": date or NOW.date().isoformat(),
            "tasks": tasks if tasks is not None else [{"api_task_type": 11004,
                "progress": {"completed_num": completed, "total_num": total}}],
            "attempts": [{"method": "GET", "endpoint": "offline-task-list"}]}


class QishuiCommentJobTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="qishui-jobs-offline-")
        self.addCleanup(temporary.cleanup)
        self.journal_root = Path(temporary.name)
        self.config = {"_session_scope": "a" * 64, "qishui_artist_id": ARTIST,
                       "qishui_anchor_uid": ANCHOR, "qishui_room_id": "0",
                       "qishui_session_file": "offline-session.json"}
        self.api_service = {"host": API_HOST, "headers": {"x-tt-token": API_SECRET},
                            "cookies": [], "common_params": {}}
        self.task_service = {"host": TASK_HOST, "headers": {"x-tt-token": TASK_SECRET},
                             "cookies": [], "common_params": {}}
        self.session = {"scope": self.config["_session_scope"],
                        "services": {API_HOST: self.api_service, TASK_HOST: self.task_service}}
        self.content = {"artist": {"id": ARTIST, "anchor_uid": ANCHOR},
                        "tracks": [{"id": TRACK, "artist_ids": [ARTIST]}],
                        "attempts": [{"method": "GET", "endpoint": "offline-artist"}]}
        self.clock = self.patched(jobs, "_now", return_value=NOW)
        self.load = self.patched(jobs.qishui, "load_session", return_value=self.session)
        self.fetch_content = self.patched(jobs.qishui, "fetch_content", return_value=self.content)
        self.fetch_tasks = self.patched(jobs.fans_tasks, "fetch_tasks", return_value=task_page())
        self.submit = self.patched(jobs.qishui_actions, "submit_comment", return_value={
            "accepted": True, "ambiguous": False, "receipt_id": RECEIPT,
            "attempts": [{"method": "POST", "endpoint": "offline-comment-create"}]})
        self.readback = self.patched(jobs.qishui_actions, "readback_comment", return_value={
            "visible": True, "attempts": [{"method": "GET", "endpoint": "offline-comments"}]})

    def patched(self, target, name, **kwargs):
        manager = patch.object(target, name, **kwargs)
        result = manager.start()
        self.addCleanup(manager.stop)
        return result

    def payload(self, number=1, *, text=TEXT, track_id=TRACK):
        return {"request_id": "offline-request-%04d" % number, "track_id": track_id, "text": text}

    def execute(self, payload=None, *, config=None, recheck=False):
        return jobs.execute_comment(self.config if config is None else config,
            self.payload() if payload is None else payload, journal_root=self.journal_root, recheck=recheck)

    def records(self):
        return [json.loads(path.read_text(encoding="utf-8"))
                for path in self.journal_root.rglob("job-*.json")]

    def test_only_transient_windows_replace_errors_retry_the_same_local_update(self):
        for module, writer in ((jobs, jobs._write), (core, core._write_json)):
            for code in (5, 32, 33):
                with self.subTest(writer=module.__name__, winerror=code):
                    path = self.journal_root / f"{module.__name__}-local-{code}.json"
                    path.write_text('{"stage": "before"}', encoding="utf-8")
                    locked = PermissionError("offline local replacement is busy")
                    locked.winerror = code
                    calls = []
                    def replace(source, target):
                        calls.append((source, target))
                        self.assertEqual(json.loads(source.read_text(encoding="utf-8")),
                                         {"stage": "after"})
                        if len(calls) == 1:
                            raise locked
                        # Simulate success without delegating to a real Windows
                        # replace, which can independently encounter a file lock.
                    with (patch.object(module.os, "replace", side_effect=replace),
                          patch.object(module.time, "sleep") as sleep):
                        writer(path, {"stage": "after"})
                    self.assertEqual(len(calls), 2)
                    self.assertEqual(calls[0], calls[1])
                    self.assertNotEqual(calls[0][0], path.with_suffix(".json.tmp"))
                    self.assertFalse(calls[0][0].exists())
                    sleep.assert_called_once_with(0.02)
            for code, expected in ((32, 4), (13, 1)):
                with self.subTest(writer=module.__name__, persistent_winerror=code):
                    path = self.journal_root / f"{module.__name__}-persistent-{code}.json"
                    path.write_text('{"stage": "before"}', encoding="utf-8")
                    denied = PermissionError("offline persistent replacement denial")
                    denied.winerror = code
                    with (patch.object(module.os, "replace", side_effect=denied) as replace,
                          patch.object(module.time, "sleep") as sleep):
                        with self.assertRaises(PermissionError):
                            writer(path, {"stage": "after"})
                    self.assertEqual(replace.call_count, expected)
                    self.assertEqual(sleep.call_count, expected - 1)
                    self.assertEqual(jobs._read(path), {"stage": "before"})
            # Exercise real replacement separately from deterministic lock injection.
            path = self.journal_root / f"{module.__name__}-real.json"
            writer(path, {"stage": "before"})
            writer(path, {"stage": "after"})
            self.assertEqual(jobs._read(path), {"stage": "after"})
        self.assertEqual(list(self.journal_root.glob("*.tmp")), [])
        self.load.assert_not_called()
        self.submit.assert_not_called()

    def test_valid_intent_binds_session_artist_track_and_task_service(self):
        self.fetch_tasks.side_effect = [task_page(3), task_page(4)]
        out = self.execute()
        self.load.assert_called_once_with("offline-session.json", expected_scope="a" * 64)
        self.fetch_content.assert_called_once_with(ARTIST, self.api_service)
        self.submit.assert_called_once_with(track_id=TRACK, text=TEXT, service=self.api_service)
        self.readback.assert_called_once_with(track_id=TRACK, receipt_id=RECEIPT, service=self.api_service)
        for call in self.fetch_tasks.call_args_list:
            self.assertEqual(call.args, ({"artist_id": ARTIST, "anchor_uid": ANCHOR, "room_id": "0"},))
            self.assertEqual(call.kwargs, {"app_context": "qishui",
                "headers": self.task_service["headers"], "cookies": [], "common_params": {}})
        job = out["comment_job"]
        self.assertEqual(job["status"], "comment_counter_increased")
        self.assertTrue(job["accepted"])
        self.assertTrue(job["visible"])
        self.assertTrue(job["task_counter_increased"])
        self.assertTrue(job["task_complete"])
        self.assertFalse(out["result"]["verified"])

    def test_session_load_failure_blocks_before_content_or_post(self):
        self.load.side_effect = ValueError("会话文件已变化")
        self.assertEqual(self.execute()["comment_job"]["status"], "comment_blocked")
        self.fetch_content.assert_not_called()
        self.fetch_tasks.assert_not_called()
        self.submit.assert_not_called()

    def test_both_host_scoped_sessions_are_required_before_content(self):
        for number, missing in enumerate((API_HOST, TASK_HOST), 1):
            with self.subTest(missing=missing):
                self.load.return_value = {"services": {host: value for host, value in self.session["services"].items()
                                                       if host != missing}}
                self.assertEqual(self.execute(self.payload(number))["comment_job"]["status"], "comment_blocked")
        self.fetch_content.assert_not_called()
        self.submit.assert_not_called()

    def test_artist_anchor_and_live_track_ownership_must_all_match(self):
        invalid = []
        value = deepcopy(self.content); value["artist"]["id"] = "777"; invalid.append(value)
        value = deepcopy(self.content); value["artist"]["anchor_uid"] = "777"; invalid.append(value)
        value = deepcopy(self.content); value["tracks"] = []; invalid.append(value)
        value = deepcopy(self.content); value["tracks"][0]["artist_ids"] = ["777"]; invalid.append(value)
        for number, content in enumerate(invalid, 1):
            with self.subTest(number=number):
                self.fetch_content.return_value = content
                self.assertEqual(self.execute(self.payload(number))["comment_job"]["status"], "comment_blocked")
        self.fetch_tasks.assert_not_called()
        self.submit.assert_not_called()

    def test_preflight_requires_today_one_unambiguous_valid_11004_counter(self):
        row = task_page()["tasks"][0]
        invalid = [task_page(ok=False), task_page(tasks=[]), task_page(tasks=[row, deepcopy(row)]),
                   task_page(date="2026-11-28"), task_page(-1), task_page(5), task_page(0, 0),
                   task_page(True), task_page("3"), task_page(3, "4"),
                   task_page(tasks=[{"api_task_type": 11005, "progress": row["progress"]}])]
        for number, listed in enumerate(invalid, 1):
            with self.subTest(number=number):
                self.fetch_tasks.return_value = listed
                out = self.execute(self.payload(number))
                self.assertEqual(out["comment_job"]["status"], "comment_blocked")
                self.assertIsNone(out["comment_job"]["counter_before"])
        self.submit.assert_not_called()

    def test_same_day_stale_naive_missing_or_inconsistent_server_time_blocks(self):
        invalid = [task_page(observed=(NOW - timedelta(seconds=301)).isoformat()),
                   task_page(observed=(NOW + timedelta(seconds=301)).isoformat()),
                   task_page(observed=NOW.replace(tzinfo=None).isoformat()),
                   task_page(observed=None), task_page(observed="not-a-time"),
                   task_page(observed=(NOW - timedelta(days=1)).isoformat())]
        for number, listed in enumerate(invalid, 1):
            with self.subTest(number=number):
                self.fetch_tasks.return_value = listed
                self.assertEqual(self.execute(self.payload(number))["comment_job"]["status"], "comment_blocked")
        self.submit.assert_not_called()

    def test_completed_task_never_creates_comment_or_reservation(self):
        self.fetch_tasks.return_value = task_page(4)
        out = self.execute()
        self.assertEqual(out["comment_job"]["status"], "comment_not_needed")
        self.assertTrue(out["comment_job"]["task_complete"])
        self.submit.assert_not_called()
        self.readback.assert_not_called()
        self.assertEqual(list(self.journal_root.rglob("reserved-*.json")), [])

    def test_repeating_same_request_id_is_pure_journal_lookup(self):
        first = self.execute()
        for mock in (self.load, self.fetch_content, self.fetch_tasks, self.readback):
            mock.reset_mock()
        second = self.execute()
        self.assertEqual(first["comment_job"], second["comment_job"])
        self.submit.assert_called_once()
        for mock in (self.load, self.fetch_content, self.fetch_tasks, self.readback):
            mock.assert_not_called()

    def test_same_request_id_cannot_change_text_or_track(self):
        self.execute()
        for payload in (self.payload(text=TEXT + "修改"), self.payload(track_id="777")):
            with self.subTest(track=payload["track_id"]):
                with self.assertRaises(ValueError):
                    self.execute(payload)
        self.submit.assert_called_once()

    def test_same_track_and_text_with_new_request_id_cannot_repeat(self):
        self.execute()
        out = self.execute(self.payload(2))
        self.assertEqual(out["comment_job"]["status"], "comment_blocked")
        self.assertIn("阻止重复", out["comment_job"]["message"])
        self.submit.assert_called_once()

    def test_transport_timeout_is_ambiguous_and_never_retried(self):
        self.submit.side_effect = TimeoutError("offline timeout")
        out = self.execute()
        self.assertEqual(out["comment_job"]["status"], "comment_ambiguous")
        self.assertTrue(out["comment_job"]["ambiguous"])
        self.assertFalse(out["comment_job"]["accepted"])
        self.execute()
        self.execute(self.payload(2))
        self.submit.assert_called_once()
        self.readback.assert_not_called()

    def test_malformed_network_success_is_ambiguous_without_repost(self):
        self.submit.return_value = {"accepted": False, "ambiguous": True, "receipt_id": "",
                                    "attempts": [{"method": "POST", "http_status": 200}]}
        out = self.execute()
        self.assertEqual(out["comment_job"]["status"], "comment_ambiguous")
        self.assertIsNone(out["comment_job"]["visible"])
        self.execute()
        self.execute(self.payload(2))
        self.submit.assert_called_once()
        self.readback.assert_not_called()

    def test_acceptance_is_durable_before_any_failing_verification(self):
        observed_records = []
        def fail_after_checking_saved_receipt(**kwargs):
            observed_records.append(self.records()[0])
            raise RuntimeError("offline readback unavailable")
        self.readback.side_effect = fail_after_checking_saved_receipt
        self.fetch_tasks.side_effect = [task_page(), RuntimeError("offline task read unavailable")]
        out = self.execute()
        self.assertEqual(len(observed_records), 1)
        self.assertTrue(observed_records[0]["accepted"])
        self.assertEqual(observed_records[0]["receipt_id"], RECEIPT)
        self.assertEqual(observed_records[0]["status"], "comment_accepted")
        self.assertTrue(out["comment_job"]["accepted"])
        self.assertIsNone(out["comment_job"]["visible"])
        self.assertIsNone(out["comment_job"]["counter_after"])
        self.execute()
        self.submit.assert_called_once()

    def test_recheck_only_reads_receipt_and_counters_never_catalogue_or_create(self):
        self.execute()
        for mock in (self.submit, self.fetch_content, self.readback, self.fetch_tasks):
            mock.reset_mock()
        self.fetch_tasks.return_value = task_page(4)
        out = self.execute({"request_id": self.payload()["request_id"]}, recheck=True)
        self.submit.assert_not_called()
        self.fetch_content.assert_not_called()
        self.readback.assert_called_once()
        self.fetch_tasks.assert_called_once()
        self.assertTrue(out["comment_job"]["task_counter_increased"])
        self.assertTrue(all(attempt["method"] == "GET" for attempt in out["attempts"]))

    def test_recheck_session_failure_preserves_accepted_and_active_intent_without_writing(self):
        self.execute()
        path = next(self.journal_root.rglob("job-*.json"))
        original = jobs._read(path)
        for mock in (self.submit, self.fetch_content, self.readback, self.fetch_tasks):
            mock.reset_mock()
        for status in ("comment_accepted", "comment_preflight", "comment_dispatching", "comment_pending"):
            for error in (ValueError("offline session changed"), OSError("offline session unreadable")):
                with self.subTest(status=status, error=type(error).__name__):
                    record = {**original, "status": status, "accepted": status == "comment_accepted",
                              "ambiguous": status == "comment_dispatching"}
                    jobs._write(path, record)
                    before = path.read_bytes()
                    with (patch.object(jobs.qishui, "load_session", side_effect=error),
                          patch.object(jobs, "_write") as write):
                        out = self.execute({"request_id": self.payload()["request_id"]}, recheck=True)
                    write.assert_not_called()
                    self.assertEqual(path.read_bytes(), before)
                    self.assertEqual(out["comment_job"]["status"], status)
                    self.assertEqual(out["comment_job"]["accepted"], record["accepted"])
                    self.assertEqual(out["comment_job"]["ambiguous"], record["ambiguous"])
                    self.assertIn("原评论执行记录保持不变", out["comment_job"]["message"])
        self.submit.assert_not_called()
        self.fetch_content.assert_not_called()
        self.readback.assert_not_called()
        self.fetch_tasks.assert_not_called()

    def test_recheck_local_save_failure_keeps_original_receipt_and_does_not_write_blocked(self):
        first = self.execute()["comment_job"]
        path = next(self.journal_root.rglob("job-*.json"))
        before = path.read_bytes()
        for mock in (self.submit, self.fetch_content, self.readback, self.fetch_tasks):
            mock.reset_mock()
        self.fetch_tasks.return_value = task_page(4)
        with patch.object(jobs, "_write", side_effect=OSError("offline update denied")) as write:
            out = self.execute({"request_id": self.payload()["request_id"]}, recheck=True)
        write.assert_called_once()
        self.assertEqual(write.call_args.args[1]["status"], "comment_counter_increased")
        self.assertEqual(path.read_bytes(), before)
        for field in ("status", "accepted", "ambiguous", "visible", "counter_after", "task_complete"):
            self.assertEqual(out["comment_job"][field], first[field])
        self.assertIn("原评论执行记录保持不变", out["comment_job"]["message"])
        self.assertEqual(jobs._read(path)["receipt_id"], RECEIPT)
        self.assertTrue(all(attempt["method"] == "GET" for attempt in out["attempts"]))
        self.submit.assert_not_called()
        self.fetch_content.assert_not_called()
        self.readback.assert_called_once()
        self.fetch_tasks.assert_called_once()

    def test_unknown_or_different_scope_recheck_never_loads_session_or_posts(self):
        self.execute()
        self.load.reset_mock()
        for name, value in (("_session_scope", "b" * 64), ("qishui_artist_id", "888"),
                            ("qishui_anchor_uid", "999"), ("qishui_room_id", "123")):
            with self.subTest(changed=name):
                with self.assertRaises(ValueError):
                    self.execute({"request_id": self.payload()["request_id"]},
                                 config={**self.config, name: value}, recheck=True)
        with self.assertRaises(ValueError):
            self.execute({"request_id": self.payload(9)["request_id"]}, recheck=True)
        self.load.assert_not_called()
        self.submit.assert_called_once()

    def test_cross_day_counter_increase_is_not_attributed(self):
        self.execute()
        tomorrow = NOW + timedelta(days=1)
        self.clock.return_value = tomorrow
        self.fetch_tasks.return_value = task_page(4, date=tomorrow.date().isoformat(), observed=tomorrow.isoformat())
        out = self.execute({"request_id": self.payload()["request_id"]}, recheck=True)
        self.assertTrue(out["comment_job"]["accepted"])
        for field in ("counter_after", "task_counter_increased", "task_complete"):
            self.assertIsNone(out["comment_job"][field])
        self.submit.assert_called_once()

    def test_same_day_out_of_order_or_stale_after_counter_is_not_attributed(self):
        for number, observed in enumerate(((NOW - timedelta(seconds=1)).isoformat(),
                                            (NOW - timedelta(seconds=301)).isoformat()), 1):
            with self.subTest(observed=observed):
                self.fetch_tasks.side_effect = [task_page(), task_page(4, observed=observed)]
                out = self.execute(self.payload(number, text=TEXT + str(number)))
                self.assertIsNone(out["comment_job"]["counter_after"])
                self.assertIsNone(out["comment_job"]["task_counter_increased"])

    def test_changed_task_total_is_not_attributed(self):
        self.fetch_tasks.side_effect = [task_page(3), task_page(5, 5)]
        out = self.execute()
        self.assertIsNone(out["comment_job"]["counter_after"])
        self.assertIsNone(out["comment_job"]["task_counter_increased"])
        self.assertFalse(out["result"]["verified"])

    def test_corrupted_or_oversized_journal_fails_closed(self):
        self.execute()
        path = next(self.journal_root.rglob("job-*.json"))
        self.load.reset_mock()
        for bad in ("{invalid", "[]", "x" * 65537):
            with self.subTest(kind=bad[:8]):
                path.write_text(bad, encoding="utf-8")
                with self.assertRaises(ValueError):
                    self.execute()
        self.load.assert_not_called()
        self.submit.assert_called_once()

    def test_unwritable_initial_journal_blocks_all_network(self):
        with patch.object(jobs, "_write", side_effect=OSError("offline denied")):
            with self.assertRaises(OSError):
                self.execute()
        for mock in (self.load, self.fetch_content, self.fetch_tasks, self.submit):
            mock.assert_not_called()

    def test_dispatch_journal_failure_stops_before_post(self):
        original_write = jobs._write
        def fail_dispatch(path, value, **kwargs):
            if value.get("status") == "comment_dispatching":
                raise OSError("offline write failure")
            return original_write(path, value, **kwargs)
        with patch.object(jobs, "_write", side_effect=fail_dispatch):
            out = self.execute()
        self.assertEqual(out["comment_job"]["status"], "comment_blocked")
        self.submit.assert_not_called()

    def test_failure_saving_post_result_leaves_reservation_and_cannot_repost(self):
        original_write = jobs._write
        def fail_accepted(path, value, **kwargs):
            if value.get("accepted") is True:
                raise OSError("offline post-result write failure")
            return original_write(path, value, **kwargs)
        with patch.object(jobs, "_write", side_effect=fail_accepted):
            with self.assertRaises(OSError):
                self.execute()
        persisted = self.records()[0]
        self.assertEqual(persisted["status"], "comment_dispatching")
        self.assertTrue(persisted["ambiguous"])
        self.assertEqual(self.execute()["comment_job"]["status"], "comment_dispatching")
        out = self.execute({"request_id": self.payload()["request_id"]}, recheck=True)
        self.assertEqual(out["comment_job"]["status"], "comment_dispatching")
        self.execute(self.payload(2))
        self.submit.assert_called_once()
        self.readback.assert_not_called()

    def test_journal_omits_plaintext_text_credentials_and_public_omits_receipt(self):
        out = self.execute()
        stored = "\n".join(path.read_text(encoding="utf-8") for path in self.journal_root.rglob("*.json"))
        public = json.dumps(out, ensure_ascii=False)
        for secret in (TEXT, API_SECRET, TASK_SECRET):
            self.assertNotIn(secret, stored)
            self.assertNotIn(secret, public)
        self.assertNotIn(RECEIPT, public)
        self.assertNotIn("receipt_id", public)
        self.assertEqual(self.records()[0]["receipt_id"], RECEIPT)

    def test_extra_capture_or_replay_parameters_are_rejected_offline(self):
        for key in ("headers", "cookie", "session_file", "capture", "transport", "receipt_id"):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    self.execute({**self.payload(), key: "not-accepted"})
        self.load.assert_not_called()
        self.submit.assert_not_called()

    def test_jobs_and_adapter_share_local_comment_length_limit(self):
        for invalid in ("x" * (jobs.qishui_actions.MAX_COMMENT_CHARS + 1), "\ud800", "\x00", "  "):
            with self.subTest(length=len(invalid)):
                with self.assertRaises(ValueError):
                    self.execute(self.payload(text=invalid))
        self.load.assert_not_called()
        self.submit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
