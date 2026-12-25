"""Offline orchestration tests: no network, real audio or production config."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import qishui, qishui_jobs, qishui_run as run

NOW = datetime(2026, 11, 30, 16, 0, tzinfo=timezone(timedelta(hours=8)))


class QishuiRunTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="qishui-run-offline-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = {"provider": "qishui", "qishui_execution_enabled": True,
            "_session_scope": "a" * 64, "qishui_session_file": "offline-session.json",
            "qishui_artist_id": "123", "qishui_anchor_uid": "456", "qishui_room_id": "0"}
        self.payload = {"request_id": "offline-run-request-0001", "text": run.DEFAULT_COMMENT,
            "comment_track_id": "", "share_track_id": "", "listening_track_id": ""}
        self.counts = {11004: 0, 11005: 0, 11003: 0}
        self.tracks = [{"id": str(i), "name": run.PREFERRED_TRACK if i == 3 else "offline-song-" + str(i),
                        "artist_ids": ["123"], "duration_ms": 180000} for i in range(1, 7)]
        self.content = {"artist": {"id": "123", "anchor_uid": "456"}, "tracks": self.tracks}
        self.session = {"scope": "a" * 64, "services": {qishui.API_HOST: {}, qishui.TASK_HOST: {}}}
        self.patched(run, "_now", return_value=NOW)
        self.patched(qishui_jobs, "_now", return_value=NOW)
        self.load = self.patched(qishui, "load_session", return_value=self.session)
        self.auth = self.patched(run.qishui_login, "_check", return_value={
            "connected": True, "api_available": True, "tasks_available": True})
        self.tasks = self.patched(run.qishui_share_jobs, "_tasks", side_effect=lambda *_: self.listed())
        self.catalogue = self.patched(run.qishui_share_jobs, "_content", side_effect=lambda *_: deepcopy(self.content))
        self.comment = self.patched(run.qishui_jobs, "execute_comment", side_effect=self.comment_job)
        self.share = self.patched(run.qishui_share_action_jobs, "execute_share_action", side_effect=self.share_job)
        self.listen = self.patched(run.qishui_listening_jobs, "execute_listening",
            side_effect=AssertionError("daily listening must go straight to HTTP reporting"))
        self.patched(__import__("httpx"), "Client", side_effect=AssertionError("unexpected network"))
        self.comments = []
        self.shares = []
        self.reports = []
        self.updates = []
        self.real_report_listening = run._report_listening
        self.report = self.patched(run, "_report_listening", side_effect=self.report_job)

    def patched(self, target, name, **kwargs):
        manager = patch.object(target, name, **kwargs)
        value = manager.start()
        self.addCleanup(manager.stop)
        return value

    def listed(self):
        return {"ok": True, "observed_date": NOW.date().isoformat(), "observed_at": NOW.isoformat(),
                "tasks": [{"api_task_type": task, "progress": {"completed_num": count,
                           "total_num": {11004: 4, 11005: 2, 11003: 1200}[task]}}
                          for task, count in self.counts.items()]}

    def prepared(self, *_args, **_kwargs):
        return {"share_prepare": {"available": True, "selection_id": "b" * 32,
            "tracks": self.tracks, "recipients": []},
            "listed": self.listed()}

    def child(self, kind, identifier, *, delta=1, accepted=True, ambiguous=False):
        task = {"comment": 11004, "share": 11005, "listening": 11003}[kind]
        before = self.counts[task]
        self.counts[task] += delta
        job_key = {"comment": "comment_job", "share": "share_action_job",
                   "listening": "listening_job"}[kind]
        return {job_key: {"request_id": identifier, "status": kind + "_counter_increased",
                "accepted": accepted, "ambiguous": ambiguous, "counter_comparable": True,
                "audio_muted": kind == "listening", "measured_seconds": max(5, delta),
                "task_counter_increased": delta > 0, "observed_date": NOW.date().isoformat(),
                "counter_before": {"completed_num": before, "total_num": self.listed()["tasks"][[11004, 11005, 11003].index(task)]["progress"]["total_num"]},
                "counter_after": {"completed_num": self.counts[task], "total_num": {11004:4,11005:2,11003:1200}[task]}},
                "listed": self.listed()}

    def comment_job(self, config, payload, **kwargs):
        self.assertTrue(kwargs["execution_allowed"]())
        self.comments.append(dict(payload))
        return self.child("comment", payload["request_id"])

    def share_job(self, config, payload, **kwargs):
        self.assertTrue(kwargs["execution_allowed"]())
        self.shares.append(dict(payload))
        return self.child("share", payload["request_id"])

    def report_job(self, config, content, observe, session, *, stop=None, on_update=None,
                   old_count=0):
        self.assertTrue(callable(stop))
        self.assertTrue(content["tracks"])
        self.assertTrue(all(isinstance(row.get("duration_ms"), int)
                            for row in content["tracks"]))
        self.reports.append({"old_count": old_count, "content": deepcopy(content)})
        before = self.counts[11003]
        self.counts[11003] = max(before, 1200)
        if on_update is not None:
            on_update({"segments": 1, "reported_seconds": self.counts[11003] - before,
                       "measured": 60.0, "completed": self.counts[11003],
                       "total": 1200, "stopped": False})
        return {"ok": True, "reason": "官方听歌计数已通过真实时长上报推进。"}

    def execute(self, *, payload=None, allowed=None):
        return run.run(self.config, self.payload if payload is None else payload, journal_root=self.root,
                       on_update=lambda value: self.updates.append(deepcopy(value)), execution_allowed=allowed)

    def complete_other_tasks(self, keep):
        for key, total in ((11004, 4), (11005, 2), (11003, 1200)):
            self.counts[key] = 0 if key == keep else total

    def test_exact_request_contract_and_no_plaintext_in_durable_run(self):
        for value in (None, {}, {**self.payload, "repeat": 10}, {**self.payload, "track_id": "1"},
                      {**self.payload, "request_id": "short"}, {**self.payload, "text": " "},
                      {**self.payload, "recipient_name": "nono\n"},
                      {**self.payload, "comment_track_id": 1}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                run.validate_run_request(value)
        result = self.execute()
        disk = "".join(path.read_text(encoding="utf-8") for path in self.root.rglob("*.json"))
        self.assertNotIn(run.DEFAULT_COMMENT, disk)
        self.assertFalse(result["result"]["verified"])

    def test_remaining_tasks_use_real_jobs_and_default_artist_track_then_rotate(self):
        out = self.execute()
        self.assertEqual(out["run_job"]["status"], "run_complete")
        self.assertEqual(out["run_job"]["steps_completed"], 7)
        self.assertEqual(self.comments[0]["track_id"], "3")
        self.assertEqual(len({r["track_id"] for r in self.comments}), 4)
        self.assertTrue(all(r["text"] == run.DEFAULT_COMMENT for r in self.comments))
        self.assertEqual([r["track_id"] for r in self.shares], ["3", "1"])
        self.assertEqual(len(self.reports), 1)
        self.assertEqual(self.reports[0]["content"]["tracks"][0]["id"], "3")
        self.assertTrue(any(x["run_job"]["active_listening_request_id"]
                            for x in self.updates if x["run_job"]["stage"] == "listening"))
        self.assertEqual(out["run_job"]["active_listening_request_id"], "")
        self.assertTrue(out["run_job"]["task_complete"])
        self.listen.assert_not_called()

    def test_existing_progress_and_overshoot_are_not_repeated(self):
        self.counts.update({11004: 3, 11005: 2, 11003: 1224})
        out = self.execute()
        self.assertEqual(len(self.comments), 1)
        self.share.assert_not_called()
        self.listen.assert_not_called()
        self.assertEqual(out["run_job"]["status"], "run_complete")

    def test_all_completed_tasks_do_not_require_new_catalogue_or_share_actions(self):
        self.counts.update({11004: 4, 11005: 2, 11003: 1224})
        out = self.execute()
        self.assertEqual(out["run_job"]["status"], "run_complete")
        self.catalogue.assert_not_called()
        self.comment.assert_not_called(); self.share.assert_not_called(); self.listen.assert_not_called()

    def test_parallel_run_is_blocked_even_for_a_different_session_scope(self):
        with run.qishui_listening_jobs._process_lock(self.root / "runs-v1"):
            out = self.execute()
        self.assertEqual(out["run_job"]["status"], "run_blocked")
        self.assertIn("已有一键任务", out["run_job"]["message"])
        self.auth.assert_not_called(); self.comment.assert_not_called(); self.listen.assert_not_called()

    def test_explicit_default_songs_are_honored_before_any_rotation(self):
        self.counts.update({11004: 3, 11005: 1, 11003: 800})
        out = self.execute(payload={**self.payload, "comment_track_id": "1",
            "share_track_id": "2", "listening_track_id": "4"})
        self.assertEqual(out["run_job"]["status"], "run_complete")
        self.assertEqual(self.comments[0]["track_id"], "1")
        self.assertEqual(self.shares[0]["track_id"], "2")
        self.assertEqual(self.reports[0]["content"]["tracks"][0]["id"], "4")

    def test_same_request_never_repeats_and_cannot_change_defaults_or_target(self):
        first = self.execute()
        calls = (self.comment.call_count, self.share.call_count, self.listen.call_count, self.auth.call_count)
        self.assertEqual(self.execute()["run_job"], first["run_job"])
        self.assertEqual(calls, (self.comment.call_count, self.share.call_count, self.listen.call_count, self.auth.call_count))
        with self.assertRaises(ValueError):
            self.execute(payload={**self.payload, "text": "another explicit comment"})
        self.config["qishui_anchor_uid"] = "789"
        with self.assertRaises(ValueError):
            self.execute()

    def test_official_authentication_failure_blocks_every_child_before_writes(self):
        self.auth.return_value = {"connected": False, "api_available": False, "tasks_available": False}
        out = self.execute()
        self.assertEqual(out["run_job"]["status"], "run_blocked")
        self.comment.assert_not_called(); self.share.assert_not_called(); self.listen.assert_not_called()
        self.tasks.assert_not_called(); self.catalogue.assert_not_called()

    def test_preflight_distinguishes_artist_and_task_reads_from_expired_login(self):
        for stage, expected in (("artist_unavailable", "歌手资料"), ("artist_mismatch", "核对设置"),
                                ("verification_failed", "今日粉丝任务"), ("session_expired", "重新登录")):
            with self.subTest(stage=stage):
                self.auth.return_value = {"stage": stage, "connected": False,
                    "api_available": stage == "verification_failed", "tasks_available": False,
                    "message": "private-response-token"}
                out = self.execute(payload={**self.payload, "request_id": "offline-preflight-" + stage})
                job = out["run_job"]
                self.assertEqual(job["status"], "run_blocked")
                self.assertIn(expected, job["message"])
                self.assertEqual("重新登录" in job["message"], stage == "session_expired")
                self.assertNotIn("private-response-token", str(out))
        self.tasks.assert_not_called()
        self.catalogue.assert_not_called()
        self.comment.assert_not_called()
        self.share.assert_not_called()
        self.report.assert_not_called()

    def test_artist_read_failure_after_task_read_is_blocked_before_any_writes(self):
        self.catalogue.side_effect = ValueError("private-response-token")
        out = self.execute()
        job = out["run_job"]
        self.assertEqual(job["status"], "run_blocked")
        self.assertEqual(job["stage"], "preflight")
        self.assertIn("歌手资料", job["message"])
        self.assertNotIn("private-response-token", str(out))
        self.assertEqual(job["steps_completed"], 0)
        self.assertEqual(out["listed"], self.listed())
        self.comment.assert_not_called()
        self.share.assert_not_called()
        self.report.assert_not_called()
        self.assertEqual(list(self.root.rglob("*reserved-*")), [])

    def test_pc_only_session_never_attempts_tasks_or_child_jobs(self):
        self.session["services"] = {qishui.PC_API_HOST: {}}
        out = self.execute()
        self.assertIn(out["run_job"]["status"], {"run_blocked", "run_unconfirmed"})
        self.auth.assert_not_called(); self.comment.assert_not_called()
        self.tasks.assert_not_called(); self.share.assert_not_called(); self.listen.assert_not_called()

    def test_non_today_duplicate_unknown_or_changed_task_ranges_block_preflight(self):
        baseline = self.listed()
        bad = []
        value = deepcopy(baseline); value["observed_date"] = "2026-11-29"; bad.append(value)
        value = deepcopy(baseline); value["tasks"].append(value["tasks"][0]); bad.append(value)
        value = deepcopy(baseline); value["tasks"][0]["progress"]["total_num"] = 8; bad.append(value)
        value = deepcopy(baseline); value["tasks"][0]["progress"]["completed_num"] = True; bad.append(value)
        value = deepcopy(baseline); value["ok"] = False; bad.append(value)
        for index, value in enumerate(bad):
            self.tasks.side_effect = None; self.tasks.return_value = value
            out = self.execute(payload={**self.payload, "request_id": "offline-invalid-task-" + str(index)})
            self.assertEqual(out["run_job"]["status"], "run_blocked")
        self.comment.assert_not_called(); self.share.assert_not_called(); self.listen.assert_not_called()

    def test_explicit_missing_song_is_not_replaced_by_another_song(self):
        out = self.execute(payload={**self.payload, "comment_track_id": "777"})
        self.assertEqual(out["run_job"]["status"], "run_blocked")
        self.comment.assert_not_called(); self.share.assert_not_called(); self.listen.assert_not_called()

    def test_finished_categories_ignore_removed_old_default_songs(self):
        self.counts.update({11004: 4, 11005: 2, 11003: 800})
        out = self.execute(payload={**self.payload, "comment_track_id": "777", "share_track_id": "888"})
        self.assertEqual(out["run_job"]["status"], "run_complete")
        self.comment.assert_not_called(); self.share.assert_not_called()
        self.assertEqual(len(self.reports), 1)

    def test_unreadable_history_directory_fails_closed_without_hiding_a_reservation(self):
        self.complete_other_tasks(11004)
        scope = self.root / ("f" * 64)
        scope.mkdir()
        original = run.os.scandir
        def denied(path):
            if Path(path) == scope:
                raise PermissionError("private path")
            return original(path)
        with patch.object(run.os, "scandir", side_effect=denied):
            out = self.execute()
        self.comment.assert_not_called()
        self.assertEqual(out["run_job"]["status"], "run_blocked")
        self.assertNotIn("private path", str(out))

    def test_history_reparse_entries_fail_closed_without_following_external_paths(self):
        self.complete_other_tasks(11004)
        class Entry:
            name = "old-scope"
            path = "unused-reparse-path"
            def stat(self, *, follow_symlinks):
                self.followed = follow_symlinks
                return type("Info", (), {"st_mode": 0o040755, "st_file_attributes": 0x400})()
        class Scan:
            def __enter__(self): return iter([entry])
            def __exit__(self, *_): return False
        entry = Entry()
        with patch.object(run.os, "scandir", return_value=Scan()):
            with self.assertRaises(run._Blocked):
                run._comment_used(self.root, "3", run.DEFAULT_COMMENT)
        self.assertFalse(entry.followed)

    def test_legacy_comment_reservation_in_another_scope_is_excluded(self):
        self.complete_other_tasks(11004)
        fingerprint = qishui_jobs._digest(["3", run.DEFAULT_COMMENT])
        qishui_jobs._write(self.root / ("f" * 64) / ("reserved-" + fingerprint + ".json"),
                           {"request_id": "old-ambiguous-request"})
        out = self.execute()
        self.assertEqual(out["run_job"]["status"], "run_complete")
        self.assertNotIn("3", {r["track_id"] for r in self.comments})

    def test_a_new_run_cannot_bypass_global_comment_reservations(self):
        self.complete_other_tasks(11004)
        self.execute()
        self.counts[11004] = 0
        first_tracks = {r["track_id"] for r in self.comments}
        self.comments.clear()
        self.config["_session_scope"] = "e" * 64
        self.session["scope"] = "e" * 64
        out = self.execute(payload={**self.payload, "request_id": "offline-new-session-run"})
        self.assertFalse(first_tracks.intersection(r["track_id"] for r in self.comments))
        self.assertEqual(len(self.comments), 2)
        self.assertEqual(out["run_job"]["status"], "run_blocked")

    def test_share_action_needs_no_recipient_and_never_sends_a_message(self):
        self.complete_other_tasks(11005)
        out = self.execute()
        self.assertEqual(out["run_job"]["status"], "run_complete")
        self.assertEqual(len(self.shares), 2)
        self.assertEqual(set(self.shares[0]), {"request_id", "track_id"})
        self.assertFalse(hasattr(run, "DEFAULT_RECIPIENT"))

    def test_existing_share_action_record_excludes_that_song_across_scopes(self):
        self.complete_other_tasks(11005)
        record = {"format": "qishui_share_action_job_v1", "operation": "count_shared",
                  "track_id": "3", "status": "share_action_counter_increased"}
        qishui_jobs._write(self.root / ("f" * 64) / "share-action-v1"
                           / "share-action-job-old.json", record)
        self.execute()
        self.assertNotIn("3", {r["track_id"] for r in self.shares})

    def test_new_start_recovers_unsent_second_share_without_repeating_first(self):
        self.complete_other_tasks(11005)
        self.content["tracks"] = [self.tracks[2], self.tracks[0]]
        attempts = []

        def sharing(config, payload, **kwargs):
            attempts.append(dict(payload))
            if len(attempts) == 2:
                child = {"share_action_job": {"request_id": payload["request_id"],
                    "status": "share_action_blocked", "accepted": False, "ambiguous": False,
                    "observed_date": None, "message": "实时歌手资料未能核对，未提交动作。"},
                    "listed": {}}
            else:
                child = self.child("share", payload["request_id"])
                child["share_action_job"]["status"] = "share_action_counter_increased"
            qishui_jobs._write(self.root / qishui_jobs._scope(config) / "share-action-v1"
                / ("share-action-job-" + qishui_jobs._digest(payload["request_id"]) + ".json"),
                {**child["share_action_job"], "format": "qishui_share_action_job_v1",
                 "operation": "count_shared", "track_id": payload["track_id"],
                 "scope": qishui_jobs._scope(config)})
            return child

        self.share.side_effect = sharing
        first = self.execute()
        self.assertEqual(first["run_job"]["share_completed"], 1)
        self.assertEqual(first["run_job"]["status"], "run_blocked")
        self.assertIn("实时歌手资料", first["run_job"]["message"])
        second = self.execute(payload={**self.payload, "request_id": "offline-share-recovery-run"})
        self.assertEqual(second["run_job"]["status"], "run_complete")
        self.assertEqual([row["track_id"] for row in attempts], ["3", "1", "1"])
        self.assertEqual(self.counts[11005], 2)
        self.assertEqual(len(list(self.root.rglob("share-action-job-*.json"))), 3)

    def test_confirmed_previous_day_share_and_legacy_reservation_allow_daily_task(self):
        self.complete_other_tasks(11005)
        self.counts[11005] = 1
        self.content["tracks"] = [self.tracks[2]]
        identifier = "offline-previous-day-share"
        qishui_jobs._write(self.root / ("f" * 64) / "share-action-v1"
            / ("share-action-job-" + qishui_jobs._digest(identifier) + ".json"),
                {"format": "qishui_share_action_job_v1", "scope": "f" * 64,
                "operation": "count_shared", "request_id": identifier, "track_id": "3",
                "status": "share_action_counter_increased", "accepted": True, "ambiguous": False,
                "observed_date": (NOW - timedelta(days=1)).date().isoformat()})
        legacy = self.root / "runs-v1" / ("share-reserved-" + qishui_jobs._digest(["3"]) + ".json")
        qishui_jobs._write(legacy, {"request_id": identifier})
        out = self.execute()
        self.assertEqual(out["run_job"]["status"], "run_complete")
        self.assertEqual([row["track_id"] for row in self.shares], ["3"])
        self.assertEqual(qishui_jobs._read(legacy), {"request_id": identifier})

    def test_unknown_previous_day_share_is_not_repeated_by_new_start(self):
        self.complete_other_tasks(11005)
        self.content["tracks"] = [self.tracks[2]]
        qishui_jobs._write(self.root / ("f" * 64) / "share-action-v1"
            / "share-action-job-old.json", {"format": "qishui_share_action_job_v1",
                "operation": "count_shared", "track_id": "3",
                "status": "share_action_ambiguous", "accepted": False, "ambiguous": True,
                "observed_date": (NOW - timedelta(days=1)).date().isoformat()})
        self.assertEqual(self.execute()["run_job"]["status"], "run_blocked")
        self.share.assert_not_called()

    def test_legacy_share_reservation_requires_unique_canonical_owner(self):
        self.complete_other_tasks(11005)
        self.content["tracks"] = [self.tracks[2]]
        identifier = "offline-colliding-share-id"
        for scope in ("e" * 64, "f" * 64):
            qishui_jobs._write(self.root / scope / "share-action-v1"
                / ("share-action-job-" + qishui_jobs._digest(identifier) + ".json"),
                {"format": "qishui_share_action_job_v1", "operation": "count_shared",
                 "scope": scope, "request_id": identifier, "track_id": "3",
                 "status": "share_action_blocked", "accepted": False, "ambiguous": False})
        reservation = self.root / "runs-v1" / ("share-reserved-" + qishui_jobs._digest(["3"]) + ".json")
        qishui_jobs._write(reservation, {"request_id": identifier})
        self.assertEqual(self.execute()["run_job"]["status"], "run_blocked")
        self.share.assert_not_called()

    def test_share_reservation_without_matching_job_stays_blocked_across_days(self):
        self.complete_other_tasks(11005)
        self.content["tracks"] = [self.tracks[2]]
        previous = (NOW - timedelta(days=1)).date().isoformat()
        reservation = self.root / "runs-v1" / ("share-reserved-" + previous + "-"
                                               + qishui_jobs._digest(["3"]) + ".json")
        qishui_jobs._write(reservation, {"request_id": "offline-missing-child-job"})
        self.assertEqual(self.execute()["run_job"]["status"], "run_blocked")
        self.share.assert_not_called()

    def test_unconfirmed_child_stops_its_category_and_preserves_independent_tasks(self):
        def ambiguous(config, payload, **kwargs):
            self.comments.append(payload)
            return self.child("comment", payload["request_id"], delta=0, accepted=False, ambiguous=True)
        self.comment.side_effect = ambiguous
        out = self.execute()
        self.assertEqual(len(self.comments), 1)
        self.assertEqual(len(self.shares), 2)
        self.assertEqual(len(self.reports), 1)
        self.assertEqual(out["run_job"]["status"], "run_unconfirmed")

    def test_listening_http_report_failure_is_not_automatically_retried(self):
        self.complete_other_tasks(11003)
        self.report.side_effect = None
        self.report.return_value = {"ok": False, "reason": "上报未在限定时间内达到官方目标。"}
        out = self.execute()
        self.assertEqual(self.report.call_count, 1)
        self.assertIn("上报未在限定时间内达到官方目标。", out["run_job"]["message"])
        self.assertEqual(out["run_job"]["status"], "run_blocked")
        self.listen.assert_not_called()

    def test_listening_http_report_success_without_official_growth_is_unconfirmed(self):
        self.complete_other_tasks(11003)
        self.report.side_effect = None
        self.report.return_value = {"ok": True, "reason": "官方听歌计数已通过真实时长上报推进。"}
        out = self.execute()
        self.assertEqual(self.report.call_count, 1)
        self.assertEqual(out["run_job"]["status"], "run_unconfirmed")
        self.listen.assert_not_called()

    def test_missing_post_send_snapshot_is_unconfirmed_and_not_retried(self):
        self.complete_other_tasks(11004)
        def missing(config, payload, **kwargs):
            self.comments.append(payload)
            out = self.child("comment", payload["request_id"], delta=0)
            out["listed"] = {}
            return out
        self.comment.side_effect = missing
        out = self.execute()
        self.assertEqual(len(self.comments), 1)
        self.assertEqual(out["run_job"]["status"], "run_unconfirmed")

    def test_legacy_unresolved_listening_blocks_new_ids_even_in_another_scope(self):
        self.complete_other_tasks(11003)
        qishui_jobs._write(self.root / ("f" * 64) / "listening-v1" / "listening-job-old.json",
            {"track_id": "3", "observed_date": NOW.date().isoformat(), "accepted": True,
             "status": "listening_accepted", "task_counter_increased": None})
        out = self.execute()
        self.listen.assert_not_called()
        self.assertEqual(out["run_job"]["status"], "run_blocked")

    def test_switch_closure_stops_remaining_categories_and_is_forwarded_to_children(self):
        enabled = [True]
        original = self.comment_job
        def once(config, payload, **kwargs):
            value = original(config, payload, **kwargs)
            enabled[0] = False
            return value
        self.comment.side_effect = once
        out = self.execute(allowed=lambda: enabled[0])
        self.assertEqual(len(self.comments), 1)
        self.share.assert_not_called(); self.listen.assert_not_called()
        self.assertEqual(out["run_job"]["status"], "run_stopped")

    def test_off_switch_and_callback_exceptions_stop_before_authentication(self):
        self.config["qishui_execution_enabled"] = False
        self.assertEqual(self.execute()["run_job"]["status"], "run_stopped")
        self.config["qishui_execution_enabled"] = True
        out = self.execute(payload={**self.payload, "request_id": "offline-callback-error"},
                           allowed=Mock(side_effect=RuntimeError("private exception")))
        self.assertEqual(out["run_job"]["status"], "run_stopped")
        self.auth.assert_not_called()

    def test_comment_continues_when_a_confirmed_receipt_has_not_moved_the_counter(self):
        self.complete_other_tasks(11004)

        def lagging(config, payload, **kwargs):
            # The create receipt is accepted while the daily counter stays put,
            # exactly as the live service lags behind its own receipt.
            self.assertTrue(kwargs["execution_allowed"]())
            self.comments.append(dict(payload))
            return {"comment_job": {"request_id": payload["request_id"],
                    "status": "comment_accepted", "accepted": True, "ambiguous": False,
                    "counter_comparable": True, "task_counter_increased": False,
                    "observed_date": NOW.date().isoformat()}, "listed": self.listed()}

        self.comment.side_effect = lagging
        self.patched(run, "_wait", return_value=False)
        out = self.execute()
        self.assertEqual(len(self.comments), 4)
        self.assertEqual(len({row["track_id"] for row in self.comments}), 4)
        self.assertIn("延迟", out["run_job"]["message"])
        self.assertNotIn("尚未确认，已停止追加该项", out["run_job"]["message"])

    def test_unconfirmed_receipt_still_stops_the_category_immediately(self):
        self.complete_other_tasks(11004)

        def unaccepted(config, payload, **kwargs):
            self.comments.append(dict(payload))
            return {"comment_job": {"request_id": payload["request_id"],
                    "status": "comment_ambiguous", "accepted": False, "ambiguous": True,
                    "counter_comparable": True}, "listed": self.listed()}

        self.comment.side_effect = unaccepted
        out = self.execute()
        self.assertEqual(len(self.comments), 1)
        self.assertEqual(out["run_job"]["status"], "run_unconfirmed")

    def test_listening_http_report_counts_as_a_confirmed_receipt(self):
        self.complete_other_tasks(11003)

        def report(config, content, observe, session, *, stop=None, on_update=None, old_count=0):
            self.assertEqual(old_count, 0)
            self.counts[11003] = 1200
            observe(self.listed())
            on_update({"segments": 20, "reported_seconds": 1200, "completed": 1200})
            return {"ok": True, "reason": "官方听歌计数已通过真实时长上报推进。"}

        with patch.object(run, "_report_listening", side_effect=report):
            out = self.execute()
        self.listen.assert_not_called()
        self.assertEqual(out["run_job"]["status"], "run_complete")
        self.assertTrue(out["run_job"]["task_complete"])
        self.assertEqual(out["run_job"]["listening_seconds"], 1200)
        self.assertTrue(any("正在听歌上报" in item["run_job"].get("message", "")
                            for item in self.updates))

    def test_listening_fallback_failure_names_why_nothing_was_sent(self):
        self.complete_other_tasks(11003)
        with patch.object(run, "_report_listening",
                          return_value={"ok": False, "reason": "没有可用的授权抓包"}), \
                patch("modules.douyin_fans.qishui_client_player.ensure_device",
                      side_effect=AssertionError("HTTP report must not touch MuMu")) as device, \
                patch("modules.douyin_fans.qishui_client_player.play_until",
                      side_effect=AssertionError("HTTP report must not touch the client")) as player:
            out = self.execute()
        self.assertEqual(out["run_job"]["status"], "run_blocked")
        self.assertIn("听歌没有送出可计入的时长", out["run_job"]["message"])
        self.assertIn("没有可用的授权抓包", out["run_job"]["message"])
        self.assertNotIn("device_unavailable", out["run_job"]["message"])
        self.listen.assert_not_called()
        device.assert_not_called()
        player.assert_not_called()

    def test_listening_fallback_publishes_progress_and_stops_before_next_path(self):
        self.complete_other_tasks(11003)
        allowed = [True]
        seen = {}

        def report(config, content, observe, session, *, stop=None, on_update=None, old_count=0):
            self.counts[11003] = 300
            observe(self.listed())
            seen["stop"] = stop
            on_update({"segments": 1, "reported_seconds": 5, "completed": 300})
            self.assertFalse(stop())
            allowed[0] = False
            return {"ok": False, "reason": "已请求停止，听歌上报已安全中断。"}

        with patch.object(run, "_report_listening", side_effect=report):
            out = self.execute(allowed=lambda: allowed[0])
        self.listen.assert_not_called()
        self.assertEqual(out["run_job"]["status"], "run_stopped")
        self.assertIn("停止", out["run_job"]["message"])
        self.assertTrue(callable(seen["stop"]))
        self.assertTrue(seen["stop"]())
        self.assertTrue(any(item["run_job"].get("listening_seconds") == 300
                            for item in self.updates if item["run_job"].get("stage") == "listening"))

    def test_listening_report_budget_covers_official_credit_lag(self):
        captured = {}

        def report(config, session, *, tracks, counter, target, on_update=None,
                   max_seconds, segment_seconds, stop=None):
            captured["max_seconds"] = max_seconds
            captured["segment_seconds"] = segment_seconds
            return {"ok": False, "message": "尚未达标"}

        with patch.object(run.qishui_listening_report, "report_listening", side_effect=report):
            content = {**self.content, "tracks": [{**row, "duration_ms": 180000}
                                                  for row in self.content["tracks"]]}
            outcome = self.real_report_listening(self.config, content,
                lambda listed: {11004: (4, 4), 11005: (2, 2), 11003: (1185, 1200)},
                self.session, old_count=1185)
        self.assertFalse(outcome["ok"])
        self.assertEqual(captured["segment_seconds"], 60)
        self.assertGreaterEqual(captured["max_seconds"], 15 + 240)


class ListeningReportSettlementTests(unittest.TestCase):
    def test_report_loop_rechecks_official_counter_after_budget_expires(self):
        from modules.douyin_fans import qishui_listening_report as listening_report

        session = {"services": {qishui.API_HOST: {"headers": {"x-tt-token": "offline"}}}}
        tracks = [{"id": "1", "duration_ms": 180000}]
        with patch.object(listening_report, "load_reporting_context", return_value=object()):
            done = listening_report.report_listening({}, session, tracks=tracks,
                counter=lambda: (1200, 1200), target=1200, max_seconds=0)
            pending = listening_report.report_listening({}, session, tracks=tracks,
                counter=lambda: (1185, 1200), target=1200, max_seconds=0)
        self.assertTrue(done["ok"])
        self.assertEqual(done["completed"], 1200)
        self.assertFalse(pending["ok"])
        self.assertEqual(pending["completed"], 1185)
        self.assertIn("未在限定时间内达到官方目标", pending["message"])


class ListeningStopSmokeTests(unittest.TestCase):
    def test_client_playback_does_not_start_after_stop(self):
        from modules.douyin_fans import qishui_client_player as player

        def stop():
            return True

        with patch.object(player, "ensure_device") as ensure, \
                patch.object(player, "silence") as silence, \
                patch.object(player, "keep_playing", side_effect=AssertionError("no playback")):
            result = player.play_until("offline-serial", "artist", "1",
                                       lambda: (0, 1200), 1200, stop=stop)
        self.assertTrue(result["stopped"])
        self.assertFalse(result["ok"])
        ensure.assert_called_once()
        silence.assert_called_once()


if __name__ == "__main__":
    unittest.main()
