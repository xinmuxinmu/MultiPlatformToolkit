"""Task-day evidence survives refreshes without becoming today's credit."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import (core, qishui_actions, qishui_jobs,
    qishui_listening_jobs, qishui_share_action_jobs, qishui_share_jobs)


NOW = datetime(2026, 11, 30, 10, 43, 20, tzinfo=timezone(timedelta(hours=8)))
YESTERDAY = NOW - timedelta(days=1)


class PublicJobDateTests(unittest.TestCase):
    def test_task_date_is_not_inferred_from_update_or_creation_time(self):
        for value in (None, "", "2026-11-29", "2026-12-01", "2026-02-30", "20261130",
                      "2026-11-30T10:00:00+08:00", 20261130):
            record = {"observed_date": value, "updated_at": NOW.isoformat(),
                      "created_at": NOW.isoformat(), "accepted": True, "task_complete": True}
            before = deepcopy(record)
            with self.subTest(value=value):
                public = qishui_jobs.public_job_dates(record, today=NOW.date().isoformat())
                self.assertTrue(public["historical"])
                self.assertFalse(public["task_date_is_today"])
                self.assertEqual(public["task_date_known"], value in ("2026-11-29", "2026-12-01"))
                self.assertTrue(public["accepted"])
                self.assertTrue(public["task_complete"])
                self.assertEqual(record, before)

    def test_today_job_remains_current(self):
        public = qishui_jobs.public_job_dates({"observed_date": "2026-11-30"}, today="2026-11-30")
        self.assertFalse(public["historical"])
        self.assertTrue(public["task_date_known"])
        self.assertTrue(public["task_date_is_today"])

    def test_fresh_snapshot_cannot_make_retained_jobs_current(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(core, "HOME", Path(folder)):
            config = {**core.DEFAULT_CONFIG, "provider": "qishui", "_session_scope": "a" * 64}
            previous_job = {"request_id": "offline-listening-historical",
                "observed_date": "2026-11-29", "updated_at": NOW.isoformat(),
                "status": "listening_not_needed", "accepted": False, "task_complete": True,
                "message": "官方今日听歌任务已经完成，没有重复播放或上报。"}
            snapshot = {"http_observed_date": "2026-11-30",
                "qishui": {"listening_job": previous_job, "share_action_job": {
                    "observed_date": "2026-11-29", "accepted": True},
                    "comment_job": {"observed_date": "2026-11-30", "accepted": True},
                    "share_job": {"updated_at": NOW.isoformat(), "accepted": True}},
                "last_result": {"status": "listening_not_needed",
                    "message": previous_job["message"], "listening_job": previous_job}}
            path = core._snapshot_path(config)
            core._write_json(path, snapshot)
            original = path.read_bytes()
            with (patch.object(core, "load_config", return_value=config),
                  patch.object(core, "datetime") as clock):
                clock.now.return_value = NOW
                state = core.state()
            self.assertFalse(state["qishui"]["historical"])
            self.assertFalse(state["qishui"]["comment_job"]["historical"])
            for key in ("listening_job", "share_action_job", "share_job"):
                self.assertTrue(state["qishui"][key]["historical"])
            self.assertTrue(state["last_result"]["historical"])
            self.assertTrue(state["last_result"]["listening_job"]["historical"])
            self.assertTrue(state["qishui"]["listening_job"]["task_complete"])
            self.assertEqual(path.read_bytes(), original)


class VerificationDateTests(unittest.TestCase):
    def record(self, total):
        return {"status": "accepted", "accepted": True, "ambiguous": False,
            "observed_date": "2026-11-29", "baseline_observed_at": YESTERDAY.isoformat(),
            "counter_before": {"completed_num": 0, "total_num": total},
            "counter_after": {"completed_num": 1, "total_num": total},
            "task_complete": False, "task_counter_increased": True, "message": "旧回执"}

    def page(self, code, total, *, completed=1):
        return {"ok": True, "observed_at": NOW.isoformat(), "observed_date": "2026-11-30",
            "tasks": [{"api_task_type": code,
                "progress": {"completed_num": completed, "total_num": total}}], "attempts": []}

    def test_cross_day_readback_never_attributes_today_to_old_action(self):
        cases = ((qishui_jobs, "_fetch_tasks", 11004, 4),
                 (qishui_share_jobs, "_tasks", 11005, 2),
                 (qishui_share_action_jobs, "_tasks", 11005, 2),
                 (qishui_listening_jobs, "_tasks", 11003, 1200))
        for module, name, code, total in cases:
            record = self.record(total)
            with (self.subTest(module=module.__name__), patch.object(module, name, return_value=self.page(code,total)),
                  patch.object(module, "_now", return_value=NOW)):
                module._verify(record, {}, {"services": {"webcast.amemv.com": {}}})
                self.assertTrue(record["accepted"])
                self.assertEqual(record["observed_date"], "2026-11-29")
                self.assertEqual(record["verification_observed_date"], "2026-11-30")
                self.assertFalse(record["counter_comparable"])
                for field in ("counter_after", "task_counter_increased", "task_complete"):
                    self.assertIsNone(record[field])
                self.assertIn("未作跨日计数比较", record["message"])
                self.assertIn("2026-11-29", record["message"])
                self.assertIn("2026-11-30", record["message"])

    def test_listening_total_change_is_not_a_valid_comparison(self):
        record = self.record(1200)
        record.update(observed_date="2026-11-30", baseline_observed_at=NOW.isoformat())
        with (patch.object(qishui_listening_jobs, "_now", return_value=NOW),
              patch.object(qishui_listening_jobs, "_tasks", return_value=self.page(11003, 600))):
            qishui_listening_jobs._verify(record, {}, {})
        self.assertIsNone(record["counter_after"])
        self.assertFalse(record["counter_comparable"])

    def test_cross_day_not_needed_does_not_keep_today_completion_message(self):
        record = self.record(1200)
        record.update(accepted=False, status="listening_not_needed", task_complete=True,
                      message="官方今日听歌任务已经完成，没有重复播放或上报。")
        with (patch.object(qishui_listening_jobs, "_now", return_value=NOW),
              patch.object(qishui_listening_jobs, "_tasks", return_value=self.page(11003,1200,completed=0))):
            qishui_listening_jobs._verify(record, {}, {})
        self.assertNotIn("今日听歌任务已经完成", record["message"])
        self.assertIn("没有再次播放或上报", record["message"])
        self.assertFalse(record["accepted"])
        self.assertIsNone(record["task_complete"])


class ActionResponseDiagnosticsTests(unittest.TestCase):
    def test_empty_body_and_invalid_json_have_distinct_diagnostics(self):
        for body, expected in ((b"", "empty"), (b"  \r\n", "empty"), (b"not-json", "invalid_json")):
            requests = []
            def handler(request):
                requests.append(request)
                return httpx.Response(200, content=body)
            with self.subTest(body=body):
                payload, attempt = qishui_actions._request("POST", "/luna/media_v2", {
                    "headers": {"x-tt-token": "offline-private-token"}, "cookies": [],
                    "common_params": {}}, body={"media": []}, transport=httpx.MockTransport(handler))
                self.assertIsNone(payload)
                self.assertEqual(attempt["body_kind"], expected)
                self.assertEqual(attempt["response_bytes"], len(body))
                self.assertEqual(len(requests), 1)
                self.assertNotIn("offline-private-token", json.dumps(attempt))


if __name__ == "__main__":
    unittest.main()
