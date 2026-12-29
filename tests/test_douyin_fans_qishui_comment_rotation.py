"""Daily comments through both real journals, with only offline service doubles."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import qishui, qishui_jobs as jobs, qishui_run as run


class DailyCommentTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="daily-comments-")))
        self.now = datetime(2026, 12, 29, 0, 12, tzinfo=timezone(timedelta(hours=8)))
        self.config = {"provider": "qishui", "qishui_execution_enabled": True,
                       "_session_scope": "a" * 64, "qishui_session_file": "offline.json",
                       "qishui_artist_id": "123", "qishui_anchor_uid": "456"}
        self.payload = {"text": run.DEFAULT_COMMENT, "comment_track_id": "",
                        "share_track_id": "", "listening_track_id": ""}
        self.tracks = [{"id": str(i), "name": run.PREFERRED_TRACK if i == 3 else str(i),
                        "artist_ids": ["123"]} for i in range(1, 7)]
        self.content = {"artist": {"id": "123", "anchor_uid": "456"}, "tracks": self.tracks}
        self.count = 0
        self.credit = True
        self.sent = []
        self.enterContext(patch("httpx.Client", side_effect=AssertionError("unexpected network")))
        for module in (jobs, run):
            self.enterContext(patch.object(module, "_now", side_effect=lambda: self.now))
        self.enterContext(patch.object(run, "_wait", return_value=False))
        self.enterContext(patch.object(qishui, "load_session", return_value={
            "services": {qishui.API_HOST: {}, qishui.TASK_HOST: {}}}))
        self.enterContext(patch.object(run.qishui_login, "_check", return_value={
            "connected": True, "api_available": True, "tasks_available": True}))
        self.catalogue = self.enterContext(patch.object(qishui, "fetch_content_with_fallback",
                                                        return_value=self.content))
        self.enterContext(patch.object(jobs, "_fetch_tasks", side_effect=self.tasks))
        self.submit = self.enterContext(patch.object(jobs.qishui_actions, "submit_comment",
                                                     side_effect=self.create))
        self.enterContext(patch.object(jobs.qishui_actions, "readback_comment", return_value={}))
        self.share = self.enterContext(patch.object(run.qishui_share_action_jobs, "execute_share_action"))
        self.listen = self.enterContext(patch.object(run, "_report_listening"))

    @property
    def day(self):
        return self.now.date().isoformat()

    def tasks(self, *_):
        return {"ok": True, "observed_date": self.day, "observed_at": self.now.isoformat(),
                "tasks": [{"api_task_type": task, "progress": {"completed_num": done, "total_num": total}}
                          for task, done, total in ((11004, self.count, 4), (11005, 2, 2), (11003, 1203, 1200))]}

    def create(self, *, track_id, text, service):
        self.sent.append((self.day, track_id, text))
        if self.credit:
            self.count += 1
        return {"accepted": True, "ambiguous": False, "receipt_id": str(81000000000 + len(self.sent))}

    def execute(self, number, **changes):
        payload = {**self.payload, "request_id": f"daily-offline-run-{number}", **changes}
        return run.run(self.config, payload, journal_root=self.root)["run_job"]

    def tomorrow(self, completed=0):
        self.now += timedelta(days=1)
        self.count = completed

    def legacy(self, track="3", *, scope=None, **changes):
        scope = scope or jobs._scope(self.config)
        identifier = "offline-legacy-comment-" + track
        fingerprint = jobs._digest([track, self.payload["text"]])
        record = {"request_id": identifier, "track_id": track, "scope": scope,
                  "payload_hash": fingerprint, "status": "comment_accepted", "accepted": True,
                  "ambiguous": False, "receipt_id": "91000000001", "observed_date": "2026-12-20",
                  "task_counter_increased": False, **changes}
        jobs._write(self.root / scope / ("job-" + jobs._digest(identifier) + ".json"), record)
        for folder, prefix in ((scope, "reserved-"), ("runs-v1", "comment-reserved-")):
            jobs._write(self.root / folder / (prefix + fingerprint + ".json"), {"request_id": identifier})

    def test_rotation_prefers_unused_then_oldest_last_receipt_and_preserves_manual_guard(self):
        for number, expected in enumerate((("3", "1", "2", "4"), ("5", "6", "3", "1"), ("2", "4", "3", "1"))):
            with self.subTest(day=self.day):
                job = self.execute(number)
                self.assertEqual(job["status"], "run_complete", job)
                self.assertEqual(job["steps_completed"], 4)
                self.assertEqual(self.sent[-4:], [(self.day, track, run.DEFAULT_COMMENT) for track in expected])
                self.assertEqual(job["listening_seconds"], 1203)
                self.tomorrow()
        self.assertEqual(self.execute(0)["observed_date"], "2026-12-29")
        manual = jobs.execute_comment(self.config, {"request_id": "manual-after-daily-run",
            "track_id": "3", "text": run.DEFAULT_COMMENT}, journal_root=self.root)
        self.assertEqual(manual["comment_job"]["status"], "comment_blocked")
        self.assertEqual(len(self.sent), 12)
        self.share.assert_not_called()
        self.listen.assert_not_called()
        self.assertNotIn(run.DEFAULT_COMMENT, "".join(p.read_text(encoding="utf-8") for p in self.root.rglob("*.json")))

    def test_mixed_legacy_page_skips_ambiguous_and_unowned_and_recovers_unsent(self):
        self.legacy("1", scope="b" * 64, observed_date="2026-11-29", status="comment_counter_increased")
        self.legacy("2", status="comment_blocked", accepted=False, observed_date=None, receipt_id=None)
        self.legacy("3", observed_date="2026-12-28")
        self.legacy("4", status="comment_ambiguous", accepted=False, ambiguous=True, receipt_id=None)
        self.legacy("5")
        next(p for p in self.root.rglob("job-*.json") if jobs._read(p)["track_id"] == "5").unlink()
        original = {p: p.read_bytes() for p in self.root.rglob("*.json")}
        self.assertEqual(self.execute(1)["status"], "run_complete")
        self.assertEqual([track for _, track, _ in self.sent], ["2", "6", "1", "3"])
        self.assertTrue(all(p.read_bytes() == data for p, data in original.items()))
        self.count = 0
        self.config["_session_scope"] = "c" * 64
        self.assertEqual(self.execute(2)["status"], "run_blocked")
        self.assertEqual(len(self.sent), 4)

    def test_same_day_new_request_cannot_repeat_even_after_session_change_or_counter_reset(self):
        self.count = 3
        self.tracks[:] = [self.tracks[2]]
        self.assertEqual(self.execute(1)["status"], "run_complete")
        self.count = 3
        self.config["_session_scope"] = "c" * 64
        self.assertEqual(self.execute(2)["status"], "run_blocked")
        self.tomorrow(3)
        self.assertEqual(self.execute(3)["status"], "run_complete")
        self.assertEqual(self.submit.call_count, 2)

    def test_newer_timeout_keeps_older_confirmed_track_blocked_across_dates(self):
        self.count = 3
        self.tracks[:] = [self.tracks[2]]
        self.legacy()
        self.submit.side_effect = TimeoutError("offline")
        self.assertEqual(self.execute(1)["status"], "run_unconfirmed")
        self.tomorrow(3)
        self.assertEqual(self.execute(2)["status"], "run_blocked")
        self.submit.assert_called_once()

    def test_same_day_preflight_failure_can_be_rechecked_by_new_start_only(self):
        self.count = 3
        self.tracks[:] = [self.tracks[2]]
        self.catalogue.side_effect = [self.content, {**self.content, "tracks": []}]
        first = self.execute(1)
        self.assertEqual(first["status"], "run_blocked")
        self.assertIn("未提交", first["message"])
        self.catalogue.side_effect = None
        self.assertEqual(self.execute(1), first)
        self.submit.assert_not_called()
        self.assertEqual(self.execute(2)["status"], "run_complete")
        self.submit.assert_called_once()

    def test_missing_song_before_dispatch_can_use_verified_intersection_without_extra_posts(self):
        self.legacy("3", status="comment_blocked", accepted=False, observed_date=None, receipt_id=None)
        for track in ("1", "2", "4", "5", "6"):
            self.legacy(track)
        changed = {**self.content, "tracks_available": True,
                   "tracks": [row for row in self.tracks if row["id"] not in ("2", "3")]}
        self.catalogue.side_effect = [self.content, changed] + [self.content] * 4
        self.assertEqual(self.execute(1)["status"], "run_complete")
        self.assertEqual([track for _, track, _ in self.sent], ["1", "4", "5", "6"])
        self.assertEqual(len(list(self.root.glob("*/job-*.json"))), 6 + 1 + 4)

    def test_unverified_page_or_changed_artist_does_not_trigger_reselection(self):
        partial = {**self.content, "tracks": self.tracks[:2], "tracks_available": True}
        for number, changed in enumerate(({**partial, "tracks_available": False},
                                          {**partial, "artist": {"id": "123", "anchor_uid": "999"}})):
            with self.subTest(number=number):
                self.catalogue.side_effect = [self.content, changed]
                self.assertEqual(self.execute(number)["status"], "run_blocked")
        self.assertEqual(self.catalogue.call_count, 4)
        self.submit.assert_not_called()

    def test_delayed_credit_cannot_consume_more_than_the_remaining_comment_budget(self):
        self.count = 3
        self.credit = False
        job = self.execute(1)
        self.assertFalse(job["task_complete"])
        self.assertEqual(job["comment_completed"], 3)
        self.assertEqual(job["status"], "run_unconfirmed")
        again = self.execute(2)
        self.assertEqual(again["status"], "run_unconfirmed")
        self.assertIn("创建回执", again["message"])
        self.assertEqual(again["comment_completed"], 3)
        self.count = 4
        self.assertEqual(self.execute(3)["status"], "run_complete")
        self.submit.assert_called_once()

    def test_four_receipts_at_zero_stop_new_starts_until_counter_refresh_or_new_day(self):
        self.credit = False
        for number in (1, 2):
            job = self.execute(number)
            self.assertEqual(job["status"], "run_unconfirmed")
            self.assertEqual(job["comment_completed"], 0)
            self.assertEqual(self.submit.call_count, 4)
        self.tomorrow()
        self.credit = True
        self.assertEqual(self.execute(3)["status"], "run_complete")
        self.assertEqual(self.submit.call_count, 8)

    def test_invalid_receipt_date_status_or_owner_never_releases_a_legacy_claim(self):
        self.tracks[:] = [self.tracks[2]]
        for number, changes in enumerate((
            {"receipt_id": None}, {"receipt_id": "0"}, {"observed_date": self.day},
            {"observed_date": "2026-02-30"}, {"observed_date": "2027-01-01"}, {"observed_date": None},
            {"ambiguous": True}, {"accepted": False}, {"status": "comment_dispatching"},
            {"track_id": "4"}, {"payload_hash": "c" * 64}, {"request_id": "unmatched-identifier"},
        )):
            with self.subTest(changes=changes):
                self.legacy(**changes)
                self.assertEqual(self.execute(number)["status"], "run_blocked")
        self.submit.assert_not_called()

    def test_unscoped_legacy_marker_must_have_a_unique_owner(self):
        self.tracks[:] = [self.tracks[2]]
        self.legacy(scope="a" * 64)
        self.legacy(scope="b" * 64)
        self.assertEqual(self.execute(1)["status"], "run_blocked")
        self.submit.assert_not_called()

    def test_missing_or_wrong_day_parent_claim_does_not_enable_daily_reuse(self):
        self.legacy()
        for number, day in enumerate((self.day, "2026-12-28")):
            payload = {"request_id": "offline-invalid-claim-" + str(number),
                       "track_id": "3", "text": run.DEFAULT_COMMENT}
            out = jobs.execute_comment(self.config, payload, journal_root=self.root, run_date=day)
            self.assertEqual(out["comment_job"]["status"], "comment_blocked")
        self.submit.assert_not_called()

    def test_midnight_during_child_preflight_stops_without_posting_on_the_new_day(self):
        self.count = 3
        self.tracks[:] = [self.tracks[2]]

        def cross_midnight(*args, **kwargs):
            if kwargs.get("track_id"):
                self.tomorrow(3)
            return self.content

        self.catalogue.side_effect = cross_midnight
        first = self.execute(1)
        self.assertEqual(first["status"], "run_stopped")
        self.assertIn("日期", first["message"])
        self.submit.assert_not_called()
        self.catalogue.side_effect = None
        self.assertEqual(self.execute(2)["status"], "run_complete")
        self.submit.assert_called_once()

    def test_midnight_at_dispatch_keeps_pending_comment_unsent(self):
        self.count = 3
        write = jobs._write

        def cross_midnight(path, record, **kwargs):
            write(path, record, **kwargs)
            if record.get("status") == "comment_dispatching":
                self.tomorrow(3)

        with patch.object(jobs, "_write", side_effect=cross_midnight):
            self.assertEqual(self.execute(1)["status"], "run_stopped")
        self.submit.assert_not_called()
        self.assertEqual(self.execute(2)["status"], "run_complete")
        self.submit.assert_called_once()

    def test_interrupted_dated_claim_without_a_child_blocks_only_that_song(self):
        self.count = 3
        self.legacy()
        with patch.object(jobs, "execute_comment", side_effect=OSError("offline interruption")):
            self.assertEqual(self.execute(1, comment_track_id="1")["status"], "run_blocked")
        self.tomorrow(3)
        self.tracks[:] = [self.tracks[0], self.tracks[2]]
        self.assertEqual(self.execute(2)["status"], "run_complete")
        self.assertEqual(self.sent, [(self.day, "3", run.DEFAULT_COMMENT)])

    def test_different_text_has_its_own_history_and_is_preserved_verbatim(self):
        self.count = 3
        self.tracks[:] = [self.tracks[2]]
        self.legacy(observed_date=self.day)
        text = "这次明确填写的另一段评论。"
        self.assertEqual(self.execute(1, text=text)["status"], "run_complete")
        self.assertEqual(self.sent, [(self.day, "3", text)])
        self.assertNotIn(text, "".join(p.read_text(encoding="utf-8") for p in self.root.rglob("*.json")))


if __name__ == "__main__":
    unittest.main()
