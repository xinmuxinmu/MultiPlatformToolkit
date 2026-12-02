"""Offline default-run routing, explicit permission, progress and stop."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import queue
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import core, routes


PAYLOAD = {"request_id": "explicit-default-run-0001",
           "text": "只愿菌心似我心，定不负相思意！",
           "comment_track_id": "", "share_track_id": "", "listening_track_id": ""}


class QishuiRunRouteTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_start_forwards_the_explicit_displayed_preset(self):
        with patch.object(core, "start", return_value={"ok": True, "started": True}) as start:
            response = self.client.post("/douyin-fans/api/qishui-run", json=PAYLOAD)
        self.assertEqual(response.status_code, 200)
        start.assert_called_once_with("qishui-run", "", payload=PAYLOAD)

    def test_busy_or_invalid_start_returns_the_safe_error(self):
        with patch.object(core, "start", side_effect=ValueError("已有任务操作正在进行。")):
            response = self.client.post("/douyin-fans/api/qishui-run", json=PAYLOAD)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["ok"])

    def test_stop_only_accepts_empty_body_and_never_queues(self):
        with (patch.object(core, "stop_qishui_run", return_value={"ok": True}) as stop,
              patch.object(core, "start") as start):
            self.assertEqual(self.client.post("/douyin-fans/api/qishui-run/stop", json={}).status_code, 200)
            for value in ({"request_id": "other"}, {"url": "https://invalid.example"}):
                self.assertEqual(self.client.post("/douyin-fans/api/qishui-run/stop", json=value).status_code, 400)
        stop.assert_called_once_with()
        start.assert_not_called()


class QishuiRunCoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.worker = Mock()
        self.worker.is_alive.return_value = True
        self.worker.jobs = queue.Queue()
        self.addCleanup(patch.stopall)
        patch.object(core, "HOME", self.home).start()
        patch.object(core, "_WORKER", self.worker).start()
        patch.object(core, "_BUSY", False).start()
        patch.object(core, "_LAST_RESULT", None).start()
        patch.object(core, "_LAST_RESULT_SCOPE", None).start()
        session = self.home / "session.json"
        session.write_text("offline-bound-session", encoding="utf-8")
        self.config = {**core.DEFAULT_CONFIG, "provider": "qishui", "circle_url": "",
                       "qishui_session_file": str(session)}
        core._write_json(self.home / "config.json", self.config)

    def test_start_opens_execution_only_for_the_explicit_queued_run(self):
        self.assertFalse(core.load_config()["qishui_execution_enabled"])
        result = core.start("qishui-run", payload=PAYLOAD)
        self.assertTrue(result["started"])
        self.assertTrue(core.load_config()["qishui_execution_enabled"])
        action, config, payload = self.worker.jobs.get_nowait()
        self.assertEqual(action, "qishui-run")
        self.assertEqual(payload, PAYLOAD)
        self.assertTrue(core.qishui_execution_allowed(config))
        current = core.state()
        self.assertEqual(current["qishui"]["run_job"]["status"], "run_queued")
        self.assertEqual(current["qishui"]["run_job"]["request_id"], PAYLOAD["request_id"])

    def test_invalid_payload_never_opens_switch_or_queues(self):
        for body in ({}, {**PAYLOAD, "url": "https://invalid.example"},
                     {**PAYLOAD, "request_id": "short"},
                     {**PAYLOAD, "text": " "}):
            with self.subTest(body=body), self.assertRaises(ValueError):
                core.start("qishui-run", payload=body)
            self.assertFalse(core.load_config()["qishui_execution_enabled"])
        self.assertTrue(self.worker.jobs.empty())

    def test_queued_run_reads_running_progress_and_terminal_snapshot(self):
        core.start("qishui-run", payload=PAYLOAD)
        _, config, _ = self.worker.jobs.get_nowait()
        self.assertEqual(core.state()["qishui"]["run_job"]["status"], "run_queued")
        for status, completed, seconds in (("run_running", 2, 75),
                                            ("run_complete", 4, 1200)):
            with self.subTest(status=status):
                job = {"request_id": PAYLOAD["request_id"], "status": status,
                       "stage": "listening", "comment_completed": completed,
                       "listening_seconds": seconds, "message": status,
                       "observed_date": datetime.now(core._SHANGHAI).date().isoformat()}
                core._save_qishui_outcome(config, {
                    "result": {"status": status, "verified": False,
                               "message": status, "run_job": job},
                    "run_job": job, "content": {}, "listed": {}, "attempts": []})
                current = core.state()
                for found in (current["qishui"]["run_job"], current["last_result"]["run_job"]):
                    self.assertEqual(found["status"], status)
                    self.assertEqual(found["comment_completed"], completed)
                    self.assertEqual(found["listening_seconds"], seconds)
                self.assertEqual(current["last_result"]["message"], status)

    def test_new_queued_run_is_not_hidden_by_the_previous_run_snapshot(self):
        config = core._effective_config(core.load_config())
        old_job = {"request_id": "previous-default-run-0001", "status": "run_complete",
                   "observed_date": datetime.now(core._SHANGHAI).date().isoformat()}
        core._save_qishui_outcome(config, {
            "result": {"status": "run_complete", "message": "old", "run_job": old_job},
            "run_job": old_job, "content": {}, "listed": {}, "attempts": []})
        core.start("qishui-run", payload=PAYLOAD)
        current = core.state()
        for found in (current["qishui"]["run_job"], current["last_result"]["run_job"]):
            self.assertEqual(found["status"], "run_queued")
            self.assertEqual(found["request_id"], PAYLOAD["request_id"])

    def test_busy_start_does_not_open_switch(self):
        with patch.object(core, "_BUSY", True), self.assertRaisesRegex(ValueError, "已有任务"):
            core.start("qishui-run", payload=PAYLOAD)
        self.assertFalse(core.load_config()["qishui_execution_enabled"])
        self.assertTrue(self.worker.jobs.empty())

    def test_context_drift_before_queue_does_not_open_switch(self):
        original = core._effective_config
        count = 0

        def pin(config):
            nonlocal count
            count += 1
            value = original(config)
            if count == 2:
                value["_session_scope"] = "changed"
            return value

        with patch.object(core, "_effective_config", side_effect=pin), self.assertRaisesRegex(ValueError, "已变化"):
            core.start("qishui-run", payload=PAYLOAD)
        self.assertFalse(core.load_config()["qishui_execution_enabled"])
        self.assertTrue(self.worker.jobs.empty())

    def test_douyin_or_missing_session_cannot_start_or_open_switch(self):
        for change in ({"provider": "douyin"}, {"qishui_session_file": ""}):
            with self.subTest(change=change):
                core._write_json(self.home / "config.json", {**self.config, **change})
                with self.assertRaises(ValueError):
                    core.start("qishui-run", payload=PAYLOAD)
                self.assertFalse(core.load_config()["qishui_execution_enabled"])
        self.assertTrue(self.worker.jobs.empty())

    def test_worker_rechecks_switch_before_starting_the_run(self):
        pinned = core._effective_config(core.load_config())
        worker = core.BrowserWorker()
        with patch.object(core, "_perform_qishui") as perform:
            result = worker._perform(None, "qishui-run", pinned, PAYLOAD)
        self.assertEqual(result["status"], "execution_disabled")
        perform.assert_not_called()

    def test_stop_disables_all_following_steps_and_stops_audio_without_queue(self):
        core.set_qishui_execution_enabled(True)
        with patch("modules.douyin_fans.qishui_listening_jobs.stop_for_config", return_value={"stopped": 1}) as stop:
            result = core.stop_qishui_run()
        self.assertFalse(core.load_config()["qishui_execution_enabled"])
        self.assertEqual(result["stopped"], 1)
        self.assertTrue(result["stop_confirmed"])
        self.assertTrue(self.worker.jobs.empty())
        stop.assert_called_once()

    def test_stop_closes_stale_running_journal_after_restart(self):
        config = core._effective_config(core.load_config())
        stale = {"request_id": PAYLOAD["request_id"], "status": "run_running",
                 "stage": "listening", "active_listening_request_id": "run-old-listening",
                 "message": "已核对今日任务，正在依次执行尚未完成的免费任务。",
                 "observed_date": datetime.now(core._SHANGHAI).date().isoformat()}
        core._save_qishui_outcome(config, {
            "result": {"status": "run_running", "verified": False,
                       "message": stale["message"], "run_job": stale},
            "run_job": stale, "content": {}, "listed": {}, "attempts": []})
        self.assertEqual(core.state()["qishui"]["run_job"]["status"], "run_running")
        with patch("modules.douyin_fans.qishui_listening_jobs.stop_for_config",
                   return_value={"stopped": 0}):
            result = core.stop_qishui_run()
        self.assertEqual(result["run_job"]["status"], "run_stopped")
        current = core.state()
        for found in (current["qishui"]["run_job"], current["last_result"]["run_job"]):
            self.assertEqual(found["status"], "run_stopped")
            self.assertEqual(found["active_listening_request_id"], "")
        self.assertTrue(self.worker.jobs.empty())

    def test_run_progress_and_child_jobs_are_saved_to_the_current_snapshot(self):
        from modules.douyin_fans import qishui_run
        pinned = core._effective_config(core.load_config())
        now = datetime.now(timezone(timedelta(hours=8)))
        job = {"request_id": PAYLOAD["request_id"], "status": "run_complete",
               "stage": "complete", "message": "今日任务已复查。",
               "observed_date": now.date().isoformat()}
        outcome = {"result": {"status": "run_complete", "verified": False,
                              "message": job["message"], "run_job": job},
                   "run_job": job, "comment_job": {"status": "comment_accepted"},
                   "content": {}, "listed": {}, "attempts": []}

        def execute(config, payload, *, journal_root, on_update, execution_allowed):
            self.assertEqual(config, pinned)
            self.assertEqual(payload, PAYLOAD)
            self.assertEqual(journal_root, self.home / "qishui_jobs")
            self.assertFalse(execution_allowed())
            on_update(deepcopy(outcome))
            return deepcopy(outcome)

        with patch.object(qishui_run, "run", side_effect=execute):
            result = core._perform_qishui(pinned, "qishui-run", PAYLOAD)
        self.assertEqual(result["status"], "run_complete")
        observed = core.state()
        self.assertEqual(observed["qishui"]["run_job"]["request_id"], PAYLOAD["request_id"])
        self.assertEqual(observed["qishui"]["comment_job"]["status"], "comment_accepted")
        self.assertTrue(observed["qishui"]["capabilities"]["run_defaults"])
        self.assertTrue(observed["qishui"]["capabilities"]["run_stop"])


if __name__ == "__main__":
    unittest.main()
