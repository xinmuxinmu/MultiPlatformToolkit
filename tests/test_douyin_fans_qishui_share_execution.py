"""Offline API/worker and real-adapter integration for explicitly selected shares."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import queue
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import core, qishui, qishui_share_jobs, routes

NOW = datetime.now(timezone(timedelta(hours=8))).replace(microsecond=0)
ARTIST, ANCHOR, TRACK, CONVERSATION = "24680", "13579", "428642", "7000000000000000001"
API_TOKEN, TASK_TOKEN = "offline-share-api-token", "offline-share-task-token"


def config(**changes):
    return {**core.DEFAULT_CONFIG, "provider": "qishui", "account_id": "", "circle_url": "",
            "qishui_session_file": "offline-session.json",
            "_session_scope": qishui.session_scope("offline-session.json"), "qishui_execution_enabled": True,
            "qishui_artist_id": ARTIST, "qishui_anchor_uid": ANCHOR, **changes}


def payload(**changes):
    return {"request_id": "offline-share-request-0001", "selection_id": "b" * 32,
            "track_id": TRACK, "recipient_key": "c" * 32, **changes}


class QishuiShareExecutionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="qishui-share-integration-")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.worker = Mock()
        self.worker.is_alive.return_value = True
        self.worker.jobs = queue.Queue()
        self.real_client = httpx.Client
        for name, value in (("HOME", self.home), ("_WORKER", self.worker), ("_BUSY", False),
                            ("_LAST_RESULT", None), ("_LAST_RESULT_SCOPE", None)):
            manager = patch.object(core, name, value)
            manager.start()
            self.addCleanup(manager.stop)
        core._write_json(self.home / "config.json", config())
        for name in ("shared_accounts", "_account_cookies", "resolve_share_url"):
            manager = patch.object(core, name, side_effect=AssertionError("Douyin/browser operation"))
            manager.start()
            self.addCleanup(manager.stop)
        self.network = patch("httpx.Client", side_effect=AssertionError("unexpected real HTTP"))
        self.network.start()
        self.addCleanup(self.network.stop)

    def start(self, action, body=None, selected=None):
        with patch.object(core, "load_config", return_value=selected or config()):
            return core.start(action, payload=body)

    def test_prepare_queues_a_read_job_without_a_payload_or_browser(self):
        self.assertTrue(self.start("qishui-share-prepare")["started"])
        action, selected, body = self.worker.jobs.get_nowait()
        self.assertEqual(action, "qishui-share-prepare")
        self.assertEqual(body, "")
        self.assertEqual(selected["_session_scope"], qishui.session_scope("offline-session.json"))
        self.assertEqual(selected["account_id"], "")

    def test_share_payload_is_copied_and_bound_to_the_queued_session(self):
        body, selected = payload(), config()
        self.start("qishui-share", body, selected)
        action, pinned, queued = self.worker.jobs.get_nowait()
        body["track_id"] = "999"
        selected["qishui_anchor_uid"] = "999"
        self.assertEqual(action, "qishui-share")
        self.assertEqual(queued, payload())
        self.assertEqual(pinned["qishui_anchor_uid"], ANCHOR)

    def test_malformed_or_unselected_recipients_never_queue(self):
        values = [None, {}, [], payload(recipient_key=""), payload(selection_id="../unsafe"),
                  payload(track_id=123), payload(track_id="１２３"), payload(request_id="short"),
                  {**payload(), "conversation_id": CONVERSATION}, {**payload(), "user_ids": ["1"]}]
        for value in values:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.start("qishui-share", value)
        self.assertFalse(core._BUSY)
        self.assertTrue(self.worker.jobs.empty())

    def test_recheck_only_accepts_the_existing_request_identifier(self):
        body = {"request_id": payload()["request_id"]}
        self.start("qishui-share-recheck", body)
        action, _, queued = self.worker.jobs.get_nowait()
        self.assertEqual(action, "qishui-share-recheck")
        self.assertEqual(queued, body)
        core._BUSY = False
        with self.assertRaises(ValueError):
            self.start("qishui-share-recheck", payload())

    def test_wrong_provider_missing_session_or_busy_never_queue(self):
        for selected in (config(provider="douyin", _account_resolved=True),
                         config(qishui_session_file=""), config(qishui_anchor_uid="")):
            with self.subTest(selected=selected), self.assertRaises(ValueError):
                self.start("qishui-share", payload(), selected)
        core._BUSY = True
        with self.assertRaises(ValueError):
            self.start("qishui-share", payload())
        self.assertTrue(self.worker.jobs.empty())

    def test_worker_dispatch_keeps_share_jobs_on_the_http_path(self):
        worker = core.BrowserWorker()
        with (patch.object(core, "_perform_qishui", return_value={"status": "offline"}) as perform,
              patch.object(worker, "_ensure_browser", side_effect=AssertionError("browser"))):
            result = worker._perform(None, "qishui-share", config(), payload())
        self.assertEqual(result["status"], "offline")
        perform.assert_called_once_with(config(), "qishui-share", payload=payload())

    def test_real_adapters_prepare_send_once_and_recheck_without_private_snapshot_data(self):
        file = self.home / "session.json"
        file.write_text(json.dumps({"format": "qishui_http_session_v1", "services": {
            "api3-lq.qishui.com": {"headers": {"x-tt-token": API_TOKEN}, "cookies": [
                {"name": "sessionid", "value": "offline-api-cookie", "domain": "api3-lq.qishui.com"}]},
            "webcast.amemv.com": {"headers": {"x-tt-token": TASK_TOKEN}, "cookies": [
                {"name": "sessionid", "value": "offline-task-cookie", "domain": "webcast.amemv.com"}]}}}), encoding="utf-8")
        selected = config(qishui_session_file=str(file))
        selected.pop("_session_scope")
        selected = core._effective_config(selected)
        core._write_json(self.home / "config.json", selected)
        calls, sends = [], []
        track = {"id": TRACK, "name": "离线合成歌曲", "duration": 200000,
                 "artists": [{"id": ARTIST, "name": "离线合成歌手"}]}
        def handler(request):
            path, host = request.url.path, request.url.host
            calls.append((request.method, host, path))
            if host == "webcast.amemv.com":
                self.assertEqual(request.headers["x-tt-token"], TASK_TOKEN)
                self.assertIn("offline-task-cookie", request.headers["cookie"])
                self.assertNotIn("offline-api-cookie", request.headers["cookie"])
                self.assertEqual(request.method, "GET")
                self.assertEqual(request.url.params["source"], "12")
                return httpx.Response(200, json={"status_code": 0, "extra": {"now": int(NOW.timestamp() * 1000)},
                    "data": {"extra": {"artist_id": ARTIST}, "club_info": {"anchor_id": ANCHOR},
                        "user_task": {"items": [{"task_type": 11005, "completed_num": len(sends), "total_num": 2}]}}})
            self.assertEqual(host, "api3-lq.qishui.com")
            self.assertEqual(request.headers["x-tt-token"], API_TOKEN)
            self.assertIn("offline-api-cookie", request.headers["cookie"])
            self.assertNotIn("offline-task-cookie", request.headers["cookie"])
            if path == f"/luna/artists/{ARTIST}/info":
                return httpx.Response(200, json={"artist_info": {"id": ARTIST, "name": "离线合成歌手",
                    "user": {"id": ANCHOR}}})
            if path == f"/luna/artists/{ARTIST}/tracks":
                return httpx.Response(200, json={"track_wrappers": [{"track": track}]})
            body = json.loads(request.content)
            if path == "/luna/share/user_list":
                self.assertEqual(body, {"scene": "share", "count": 25})
                return httpx.Response(200, json={"status_info": {}, "user_list": [
                    {"conversation_brief": {"type": 2, "short_id": int(CONVERSATION), "id": CONVERSATION,
                                                "name": "离线明确接收会话"}}]})
            if path == "/luna/media_v2":
                self.assertEqual(body, {"scene": "comment_page_trackable", "scene_name": "",
                    "media": [{"type": "track", "id": TRACK}], "queue_type": ""})
                return httpx.Response(200, json={"media": [{"id": TRACK, "type": "track",
                    "entity": {"track_wrapper": {"track": track}}}]})
            if path == "/luna/im/send":
                self.assertEqual(body["conv_short_ids"], [CONVERSATION])
                self.assertEqual(body["user_ids"], [])
                self.assertEqual(body["scene"], "share")
                self.assertEqual(body["awe_type"], 8700)
                self.assertEqual(body["msg_type"], 87)
                card = json.loads(body["content"])
                self.assertEqual(card["music_id"], TRACK)
                self.assertEqual(card["music_name"], track["name"])
                self.assertEqual(card["music_author_name"], track["name"])
                self.assertEqual(card["music_cover"], {"width": 0, "data_size": 0, "url_list": [""], "height": 0})
                sends.append(True)
                return httpx.Response(200, json={"status_info": {}, "success_uids": [],
                    "success_conv_short_ids": [CONVERSATION]})
            raise AssertionError("Unapproved endpoint: " + path)
        def client(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            return self.real_client(*args, **kwargs)
        with (patch("httpx.Client", side_effect=client),
              patch.object(qishui_share_jobs, "_now", return_value=NOW)):
            prepared_result = core._perform_qishui(selected, "qishui-share-prepare")
            self.assertEqual(prepared_result["status"], "share_prepared")
            self.assertEqual(sends, [])
            snapshot = core._read_json(core._snapshot_path(selected), {})
            prepared = snapshot["qishui"]["share_prepare"]
            self.assertTrue(prepared["available"])
            self.assertEqual(len(calls), 4)
            request = payload(selection_id=prepared["selection_id"],
                              recipient_key=prepared["recipients"][0]["key"])
            sent = core._perform_qishui(selected, "qishui-share", request)
            self.assertTrue(sent["share_job"]["accepted"])
            self.assertTrue(sent["share_job"]["task_counter_increased"])
            self.assertFalse(sent["verified"])
            self.assertFalse(sent["share_job"]["task_complete"])
            count = len(calls)
            self.assertEqual(len(sends), 1)
            core._perform_qishui(selected, "qishui-share", request)
            self.assertEqual(len(calls), count)
            core._perform_qishui(selected, "qishui-share-recheck", {"request_id": request["request_id"]})
            self.assertEqual(calls[count:], [("GET", "webcast.amemv.com", "/webcast/fansclub/homepage/")])
        snapshot = core._read_json(core._snapshot_path(selected), {})
        rendered = json.dumps(snapshot, ensure_ascii=False)
        for private in (API_TOKEN, TASK_TOKEN, "offline-api-cookie", "offline-task-cookie",
                        CONVERSATION, "conv_short_ids", "music_cover", "recipient_key"):
            self.assertNotIn(private, rendered)
        self.assertTrue(snapshot["qishui"]["capabilities"]["send_share"])
        for file in (self.home / "qishui_jobs").rglob("share-job-*.json"):
            private_record = file.read_text(encoding="utf-8")
            self.assertNotIn(CONVERSATION, private_record)
            self.assertNotIn("music_cover", private_record)

    def test_routes_dispatch_prepare_submit_and_read_only_recheck(self):
        app = FastAPI()
        app.include_router(routes.router)
        with TestClient(app) as client, patch.object(core, "start", return_value={"ok": True, "started": True}) as start:
            self.assertEqual(client.post("/douyin-fans/api/qishui-share/prepare").status_code, 200)
            start.assert_called_with("qishui-share-prepare", "")
            self.assertEqual(client.post("/douyin-fans/api/qishui-share", json=payload()).status_code, 200)
            start.assert_called_with("qishui-share", "", payload=payload())
            body = {"request_id": payload()["request_id"]}
            self.assertEqual(client.post("/douyin-fans/api/qishui-share/recheck", json=body).status_code, 200)
            start.assert_called_with("qishui-share-recheck", "", payload=body)

    def test_route_validation_error_is_a_safe_400_response(self):
        app = FastAPI()
        app.include_router(routes.router)
        with TestClient(app) as client, patch.object(core, "start", side_effect=ValueError("请明确选择接收对象。")):
            response = client.post("/douyin-fans/api/qishui-share", json=payload())
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"ok": False, "error": "请明确选择接收对象。"})


if __name__ == "__main__":
    unittest.main()
