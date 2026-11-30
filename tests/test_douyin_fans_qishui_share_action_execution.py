"""Offline worker, route and snapshot coverage for share actions only."""
from copy import deepcopy
from pathlib import Path
import queue
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import core, qishui, qishui_share_action_jobs, routes


def config(**changes):
    return {**core.DEFAULT_CONFIG, "provider": "qishui", "account_id": "unused-douyin-account",
            "qishui_session_file": "offline-session.json",
            "_session_scope": qishui.session_scope("offline-session.json"), "qishui_execution_enabled": True,
            "qishui_artist_id": "12345", "qishui_anchor_uid": "67890", **changes}


def payload(**changes):
    return {"request_id": "offline-share-action-0001", "track_id": "24680", **changes}


class ShareActionExecutionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="qishui-action-execution-")
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.worker = Mock()
        self.worker.is_alive.return_value = True
        self.worker.jobs = queue.Queue()
        for name, value in (("HOME", self.home), ("_WORKER", self.worker), ("_BUSY", False),
                            ("_LAST_RESULT", None), ("_LAST_RESULT_SCOPE", None)):
            manager = patch.object(core, name, value)
            manager.start()
            self.addCleanup(manager.stop)
        core._write_json(self.home / "config.json", config())
        for name in ("shared_accounts", "_account_cookies", "resolve_share_url"):
            manager = patch.object(core, name, side_effect=AssertionError("Unexpected Douyin/browser use"))
            manager.start()
            self.addCleanup(manager.stop)

    def start(self, action="qishui-share-action", body=None, selected=None):
        with patch.object(core, "load_config", return_value=selected or config()):
            return core.start(action, payload=body)

    def test_start_copies_only_track_intent_and_pins_the_local_session(self):
        file = self.home / "session.json"
        file.write_text("offline-initial-session", encoding="utf-8")
        selected = config(qishui_session_file=str(file))
        selected.pop("_session_scope")
        body = payload()
        self.assertTrue(self.start(body=body, selected=selected)["started"])
        action, pinned, queued = self.worker.jobs.get_nowait()
        body["track_id"] = "999"
        selected["qishui_anchor_uid"] = "999"
        self.assertEqual(action, "qishui-share-action")
        self.assertEqual(queued, payload())
        self.assertEqual(pinned["qishui_anchor_uid"], "67890")
        self.assertEqual(pinned["account_id"], "")
        self.assertTrue(pinned["_session_scope"])
        path = core._snapshot_path(pinned)
        file.write_text("offline-other-session", encoding="utf-8")
        unpinned = {key: value for key, value in pinned.items() if key != "_session_scope"}
        self.assertNotEqual(path, core._snapshot_path(unpinned))
        self.assertTrue(core._BUSY)

    def test_recheck_accepts_only_the_existing_request_id(self):
        body = {"request_id": payload()["request_id"]}
        self.start("qishui-share-action-recheck", body)
        action, _, queued = self.worker.jobs.get_nowait()
        self.assertEqual(action, "qishui-share-action-recheck")
        self.assertEqual(queued, body)
        self.assertIn("只读复查", core._LAST_RESULT["message"])
        core._BUSY = False
        with self.assertRaises(ValueError):
            self.start("qishui-share-action-recheck", payload())
        self.assertFalse(core._BUSY)

    def test_recipients_and_malformed_payloads_never_queue(self):
        invalid = [None, {}, [], payload(track_id=123), payload(track_id="0"),
                   payload(track_id="１２３"), payload(request_id="short"),
                   {**payload(), "recipient_key": "b" * 32},
                   {**payload(), "conv_short_ids": ["999"]},
                   {**payload(), "selection_id": "c" * 32}]
        for body in invalid:
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.start(body=body)
            self.assertFalse(core._BUSY)
            self.assertTrue(self.worker.jobs.empty())

    def test_wrong_provider_missing_session_invalid_target_and_busy_are_blocked(self):
        for selected in (config(provider="douyin", _account_resolved=True),
                         config(qishui_session_file=""), config(qishui_artist_id="invalid"),
                         config(qishui_anchor_uid="")):
            with self.subTest(selected=selected), self.assertRaises(ValueError):
                self.start(body=payload(), selected=selected)
        core._BUSY = True
        prior = {"status": "running", "message": "Existing operation"}
        core._LAST_RESULT = deepcopy(prior)
        with self.assertRaises(ValueError):
            self.start(body=payload())
        self.assertEqual(core._LAST_RESULT, prior)
        self.assertTrue(self.worker.jobs.empty())

    def test_worker_keeps_new_action_and_recheck_on_the_http_path(self):
        worker = core.BrowserWorker()
        for action, body in (("qishui-share-action", payload()),
                             ("qishui-share-action-recheck", {"request_id": payload()["request_id"]})):
            with (self.subTest(action=action),
                    patch.object(core, "_perform_qishui", return_value={"status": "offline"}) as perform,
                    patch.object(worker, "_ensure_browser", side_effect=AssertionError("Browser use"))):
                self.assertEqual(worker._perform(None, action, config(), body), {"status": "offline"})
                perform.assert_called_once_with(config(), action, payload=body)

    def test_action_snapshot_is_separate_from_the_legacy_conversation_job(self):
        selected = config()
        legacy = {"request_id": "legacy-conversation-id", "status": "share_accepted"}
        core._write_json(core._snapshot_path(selected), {"qishui": {"share_job": legacy}})
        job = {"request_id": payload()["request_id"], "status": "share_action_counter_increased",
               "accepted": True, "ambiguous": False, "task_counter_increased": True, "task_complete": True,
               "counter_before": {"completed_num": 1, "total_num": 2},
               "counter_after": {"completed_num": 2, "total_num": 2}}
        outcome = {"result": {"status": job["status"], "verified": False, "message": "Offline task observation"},
                   "share_action_job": job, "content": {}, "listed": {}, "attempts": []}
        with patch.object(qishui_share_action_jobs, "execute_share_action", return_value=outcome) as execute:
            result = core._perform_qishui(selected, "qishui-share-action", payload())
        self.assertEqual(execute.call_count, 1)
        self.assertEqual(execute.call_args.args, (core._effective_config(selected), payload()))
        kwargs = dict(execute.call_args.kwargs)
        execution_allowed = kwargs.pop("execution_allowed")
        self.assertTrue(callable(execution_allowed))
        self.assertTrue(execution_allowed())
        self.assertEqual(kwargs, {"journal_root": self.home / "qishui_jobs", "recheck": False})
        self.assertFalse(result["verified"])
        snapshot = core._read_json(core._snapshot_path(selected), {})
        self.assertEqual(snapshot["qishui"]["share_action_job"], job)
        self.assertEqual(snapshot["qishui"]["share_job"], legacy)
        for key in ("share_action", "report_share_action", "share_action_recheck"):
            self.assertTrue(snapshot["qishui"]["capabilities"][key])
        with patch.object(qishui_share_action_jobs, "execute_share_action", return_value=outcome) as execute:
            core._perform_qishui(selected, "qishui-share-action-recheck", {"request_id": payload()["request_id"]})
        self.assertTrue(execute.call_args.kwargs["recheck"])

    def test_action_routes_queue_only_the_new_protocol(self):
        app = FastAPI()
        app.include_router(routes.router)
        with patch.object(core, "load_config", return_value=config()), TestClient(app) as client:
            response = client.post("/douyin-fans/api/qishui-share-action", json=payload())
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self.worker.jobs.get_nowait()[0], "qishui-share-action")
            core._BUSY = False
            response = client.post("/douyin-fans/api/qishui-share-action/recheck",
                                   json={"request_id": payload()["request_id"]})
            self.assertEqual(response.status_code, 200)
            action, _, body = self.worker.jobs.get_nowait()
            self.assertEqual(action, "qishui-share-action-recheck")
            self.assertEqual(body, {"request_id": payload()["request_id"]})
            core._BUSY = False
            response = client.post("/douyin-fans/api/qishui-share-action",
                                   json={**payload(), "recipient_key": "a" * 32})
            self.assertEqual(response.status_code, 400)
            self.assertTrue(self.worker.jobs.empty())
            self.assertFalse(core._BUSY)


if __name__ == "__main__":
    unittest.main()
