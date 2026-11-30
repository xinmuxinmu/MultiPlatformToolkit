"""Offline core and route tests for one-shot Qishui comment execution."""
import builtins
import copy
from datetime import datetime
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
from modules.douyin_fans import core, qishui, qishui_actions, qishui_jobs, routes


def selected_config(**changes):
    return {**core.DEFAULT_CONFIG, "provider": "qishui", "circle_url": "",
            "account_id": "unused-douyin-account", "artist": "离线测试歌手",
            "qishui_session_file": "offline-session.json",
            "_session_scope": qishui.session_scope("offline-session.json"), "qishui_execution_enabled": True,
            "qishui_artist_id": "24680", "qishui_anchor_uid": "13579",
            "qishui_room_id": "0", **changes}


def comment_payload(**changes):
    return {"request_id": "offline_request_0001", "track_id": "987654321",
            "text": "离线测试评论，仅用于模拟。", **changes}


def task_reply(**changes):
    return {"ok": True, "tasks": [{"id": "comment", "title": "评论歌曲",
                "kind": "manual", "progress": {"completed_num": 1, "total_num": 4},
                "status": "进度 1 / 4", "source": "official_http_snapshot"}],
            "observed_at": "2026-11-29T10:00:00+08:00", "observed_date": "2026-11-29",
            "user_info": {"intimacy": 125}, "availability": "available",
            "attempts": [], "message": "离线任务观测。", **changes}


class QishuiExecutionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.worker = Mock()
        self.worker.is_alive.return_value = True
        self.worker.jobs = queue.Queue()
        for name, value in (("HOME", self.home), ("_WORKER", self.worker), ("_BUSY", False),
                            ("_LAST_RESULT", None), ("_LAST_RESULT_SCOPE", None)):
            context = patch.object(core, name, value)
            context.start()
            self.addCleanup(context.stop)
        core._write_json(self.home / "config.json", selected_config())
        # Falling through to actual network or Douyin context is a test failure.
        self.real_client = httpx.Client
        for target in ("httpx.Client", "modules.douyin_fans.core.shared_accounts",
                       "modules.douyin_fans.core._account_cookies",
                       "modules.douyin_fans.core.resolve_share_url"):
            context = patch(target, side_effect=AssertionError("unexpected live or Douyin operation"))
            context.start()
            self.addCleanup(context.stop)

    def start(self, action="qishui-comment", payload=None, config=None):
        with patch.object(core, "load_config", return_value=config or selected_config()):
            return core.start(action, payload=payload)

    def test_start_copies_payload_and_config_and_pins_session_before_queueing(self):
        session = self.home / "session.json"
        session.write_text("offline-session-a", encoding="utf-8")
        config = selected_config(qishui_session_file=str(session))
        config.pop("_session_scope")
        payload = comment_payload()
        with patch.object(core, "BrowserWorker", side_effect=AssertionError("new worker")):
            self.assertEqual(self.start(payload=payload, config=config),
                             {"ok": True, "started": True, "action": "qishui-comment"})
        action, queued, queued_payload = self.worker.jobs.get_nowait()
        self.assertEqual(action, "qishui-comment")
        self.assertEqual(queued["account_id"], "")
        self.assertTrue(queued["_account_resolved"])
        self.assertTrue(queued["_session_scope"])
        self.assertIsNot(queued, config)
        self.assertIsNot(queued_payload, payload)
        self.assertEqual(queued_payload, payload)
        original_path = core._snapshot_path(queued)
        payload["text"] = "调用方后续修改。"
        config["qishui_artist_id"] = "777"
        session.write_text("offline-session-b", encoding="utf-8")
        self.assertEqual(queued_payload["text"], comment_payload()["text"])
        self.assertEqual(queued["qishui_artist_id"], "24680")
        self.assertEqual(core._snapshot_path(queued), original_path)
        unpinned = {key: value for key, value in queued.items() if key != "_session_scope"}
        self.assertNotEqual(core._snapshot_path(unpinned), original_path)
        self.assertTrue(core._BUSY)

    def test_recheck_queues_only_the_request_identifier(self):
        payload = {"request_id": comment_payload()["request_id"]}
        self.assertTrue(self.start("qishui-comment-recheck", payload=payload)["started"])
        action, _, queued = self.worker.jobs.get_nowait()
        self.assertEqual(action, "qishui-comment-recheck")
        self.assertEqual(queued, payload)
        self.assertIsNot(queued, payload)
        self.assertIn("只读复查", core._LAST_RESULT["message"])

    def test_malformed_submissions_are_rejected_before_queue_or_busy_mutation(self):
        values = [None, [], "json", {}, {"request_id": "short"},
                  comment_payload(request_id="short"), comment_payload(track_id=123),
                  comment_payload(track_id="0"), comment_payload(track_id="１２３"),
                  comment_payload(text=" "), comment_payload(text="bad\x00text"),
                  comment_payload(text="x" * (qishui_actions.MAX_COMMENT_CHARS + 1)),
                  {**comment_payload(), "repeat": 4}]
        for value in values:
            with self.subTest(value=repr(value)[:80]), self.assertRaises(ValueError):
                self.start(payload=value)
            self.assertFalse(core._BUSY)
            self.assertIsNone(core._LAST_RESULT)
            self.assertTrue(self.worker.jobs.empty())

    def test_recheck_rejects_publish_fields_and_invalid_identifier(self):
        for value in (comment_payload(), {"request_id": "short"},
                      {"request_id": comment_payload()["request_id"], "text": "extra"}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.start("qishui-comment-recheck", payload=value)
        self.assertTrue(self.worker.jobs.empty())

    def test_wrong_provider_missing_session_or_invalid_target_never_queue(self):
        for config in (selected_config(provider="douyin", _account_resolved=True),
                       selected_config(qishui_session_file=""),
                       selected_config(qishui_artist_id="not-an-id"),
                       selected_config(qishui_anchor_uid="")):
            with self.subTest(config=config), self.assertRaises(ValueError):
                self.start(payload=comment_payload(), config=config)
            self.assertFalse(core._BUSY)
        self.assertTrue(self.worker.jobs.empty())

    def test_busy_rejection_preserves_prior_result_and_does_not_enqueue(self):
        prior = {"status": "running", "message": "既有离线作业"}
        core._BUSY = True
        core._LAST_RESULT = copy.deepcopy(prior)
        core._LAST_RESULT_SCOPE = "prior-scope"
        with self.assertRaises(ValueError):
            self.start(payload=comment_payload())
        self.assertEqual(core._LAST_RESULT, prior)
        self.assertEqual(core._LAST_RESULT_SCOPE, "prior-scope")
        self.assertTrue(core._BUSY)
        self.assertTrue(self.worker.jobs.empty())

    def test_worker_dispatches_comment_payload_without_ensuring_browser(self):
        worker = core.BrowserWorker()
        payload = comment_payload()
        with (patch.object(core, "_perform_qishui", return_value={"status": "offline"}) as perform,
              patch.object(worker, "_ensure_browser", side_effect=AssertionError("browser launch"))):
            result = worker._perform(None, "qishui-comment", selected_config(), payload)
        self.assertEqual(result, {"status": "offline"})
        perform.assert_called_once_with(selected_config(), "qishui-comment", payload=payload)

    def test_worker_loop_never_imports_playwright_for_qishui_comment(self):
        class EndLoop(BaseException):
            pass
        worker = core.BrowserWorker()
        worker.jobs = Mock()
        worker.jobs.get.side_effect = [("qishui-comment", selected_config(), comment_payload()), EndLoop()]
        original_import = builtins.__import__
        attempted_browser_imports = []
        def guarded_import(name, *args, **kwargs):
            if name.startswith("playwright"):
                attempted_browser_imports.append(name)
                raise AssertionError("browser initialization")
            return original_import(name, *args, **kwargs)
        result = {"status": "offline-observed", "verified": False}
        with (patch("builtins.__import__", side_effect=guarded_import),
              patch.object(core, "_perform_qishui", return_value=result) as perform,
              patch.object(worker, "_ensure_browser", side_effect=AssertionError("browser launch")),
              self.assertRaises(EndLoop)):
            worker.run()
        self.assertEqual(attempted_browser_imports, [])
        perform.assert_called_once()
        worker.jobs.task_done.assert_called_once()
        self.assertFalse(core._BUSY)
        self.assertEqual(core._LAST_RESULT, result)
        snapshot = core._read_json(core._snapshot_path(selected_config()), {})
        self.assertEqual(snapshot["last_result"], result)

    def test_real_adapters_submit_once_then_deduplicate_and_recheck_without_post(self):
        """Only the transport is replaced: session and all adapters are real."""
        session_file = self.home / "independent-session.json"
        api_token, task_token = "offline-api-token", "offline-task-token"
        api_cookie, task_cookie = "offline-api-cookie", "offline-task-cookie"
        receipt, response_token = "8000000000000000001", "offline-response-token"
        session_file.write_text(json.dumps({"format": "qishui_http_session_v1", "services": {
            "api3-lq.qishui.com": {"headers": {"x-tt-token": api_token}, "cookies": [
                {"name": "sessionid", "value": api_cookie, "domain": "api3-lq.qishui.com"}]},
            "webcast.amemv.com": {"headers": {"x-tt-token": task_token}, "cookies": [
                {"name": "sessionid", "value": task_cookie, "domain": "webcast.amemv.com"}]}}}),
            encoding="utf-8")
        config = selected_config(qishui_session_file=str(session_file))
        config.pop("_session_scope")
        config = core._effective_config(config)
        core._write_json(self.home / "config.json", config)
        now = datetime(2026, 11, 29, 10, 0, tzinfo=qishui_jobs._SHANGHAI)
        calls, task_reads = [], []
        payload = comment_payload()

        def handler(request):
            calls.append((request.method, request.url.host, request.url.path))
            self.assertEqual(request.url.scheme, "https")
            if request.url.host == "webcast.amemv.com":
                self.assertEqual(request.headers["x-tt-token"], task_token)
                self.assertIn(task_cookie, request.headers["cookie"])
                self.assertNotIn(api_cookie, request.headers["cookie"])
                self.assertEqual(request.method, "GET")
                self.assertEqual(request.url.path, "/webcast/fansclub/homepage/")
                self.assertEqual(request.url.params["source"], "12")
                self.assertEqual(request.url.params["object_id"], "24680")
                self.assertNotIn("fansclub_mode", request.url.params)
                task_reads.append(request)
                return httpx.Response(200, json={"status_code": 0,
                    "extra": {"now": int(now.timestamp() * 1000)}, "data": {
                        "extra": {"artist_id": "24680"}, "club_info": {"anchor_id": "13579"},
                        "user_task": {"items": [{"task_type": 11004,
                            "completed_num": 0 if len(task_reads) == 1 else 1, "total_num": 4}]}}})
            self.assertEqual(request.url.host, "api3-lq.qishui.com")
            self.assertEqual(request.headers["x-tt-token"], api_token)
            self.assertIn(api_cookie, request.headers["cookie"])
            self.assertNotIn(task_cookie, request.headers["cookie"])
            self.assertEqual(request.url.params["aid"], "8478")
            self.assertEqual(request.url.params["app_name"], "luna")
            self.assertEqual(request.url.params["device_platform"], "iphone")
            if request.url.path == "/luna/artists/24680/info":
                self.assertEqual(request.method, "GET")
                return httpx.Response(200, json={"artist_info": {"id": "24680", "name": "离线测试歌手",
                                                                      "user": {"id": "13579"}}})
            if request.url.path == "/luna/artists/24680/tracks":
                self.assertEqual(request.method, "POST")
                self.assertEqual(json.loads(request.content),
                                 {"count": 50, "cursor": "", "sort_type": 0, "passthrough": {}})
                return httpx.Response(200, json={"track_wrappers": [{"track": {
                    "id": payload["track_id"], "name": "离线测试曲目", "duration": 180000,
                    "artists": [{"id": "24680"}]}}]})
            if request.url.path == "/luna/comments/create":
                self.assertEqual(request.method, "POST")
                body = json.loads(request.content)
                self.assertEqual(body["text"], payload["text"])
                self.assertEqual(body["group_id"], payload["track_id"])
                self.assertEqual(body["ab_param"], '{"enable_sticker":0}')
                self.assertEqual(request.headers["content-type"], "application/json; encoding=utf-8")
                return httpx.Response(200, json={"created_comment": receipt,
                    "view_detail": {"count": "1", "is_show": True}, "comment_token": response_token})
            self.assertEqual(request.url.path, "/luna/comments")
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.params["group_id"], payload["track_id"])
            return httpx.Response(200, json={"comments": [{"id": receipt, "content": payload["text"]}],
                                                 "has_more": True})

        def offline_client(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            return self.real_client(*args, **kwargs)

        with (patch("httpx.Client", side_effect=offline_client), patch.object(qishui_jobs, "_now", return_value=now)):
            result = core._perform_qishui(config, "qishui-comment", payload=payload)
            self.assertEqual(len(calls), 6)
            self.assertEqual(result["status"], "comment_counter_increased")
            self.assertFalse(result["verified"])
            first_job = result["comment_job"]
            self.assertTrue(first_job["accepted"])
            self.assertTrue(first_job["visible"])
            self.assertTrue(first_job["task_counter_increased"])
            self.assertFalse(first_job["task_complete"])
            self.assertEqual(first_job["counter_before"], {"completed_num": 0, "total_num": 4})
            self.assertEqual(first_job["counter_after"], {"completed_num": 1, "total_num": 4})
            duplicate = core._perform_qishui(config, "qishui-comment", payload=payload)
            self.assertEqual(len(calls), 6, "same request must return its journal result without HTTP")
            self.assertEqual(duplicate["comment_job"], first_job)
            checked = core._perform_qishui(config, "qishui-comment-recheck",
                                          payload={"request_id": payload["request_id"]})
        self.assertEqual(len(calls), 8)
        self.assertEqual([method for method, _, _ in calls[6:]], ["GET", "GET"])
        self.assertEqual(sum(path == "/luna/comments/create" for _, _, path in calls), 1)
        self.assertTrue(checked["comment_job"]["visible"])
        snapshot = core._read_json(core._snapshot_path(config), {})
        self.assertEqual(snapshot["qishui"]["comment_job"], checked["comment_job"])
        self.assertEqual(snapshot["qishui"]["tracks"][0]["artist_ids"], ["24680"])
        self.assertFalse(snapshot["qishui"]["identity_verified"])
        public_json = json.dumps(snapshot, ensure_ascii=False)
        for private in (payload["text"], receipt, response_token, api_token, task_token, api_cookie, task_cookie):
            self.assertNotIn(private, public_json)

    def comment_outcome(self, **changes):
        record = {"request_id": comment_payload()["request_id"], "status": "observed",
                  "accepted": True, "ambiguous": False, "visible": True,
                  "task_counter_increased": True, "task_complete": False,
                  "counter_before": 0, "counter_after": 1,
                  "observed_date": "2026-11-29", "message": "离线模拟已回查。",
                  "created_at": "2026-11-29T10:00:00+08:00",
                  "updated_at": "2026-11-29T10:00:01+08:00",
                  "text": "PRIVATE_APPROVED_TEXT", "receipt_id": "PRIVATE_RECEIPT",
                  "track_id": "PRIVATE_JOB_TRACK", "scope": "PRIVATE_SCOPE",
                  "payload_hash": "PRIVATE_PAYLOAD_HASH"}
        return qishui_jobs._out(record, content=changes.get("content", {
            "artist": {"id": "24680", "name": "离线测试歌手"},
            "tracks": [{"id": "987654321", "name": "离线测试曲目"}],
            "artist_available": True, "tracks_available": True}),
            listed=changes.get("listed", task_reply()), attempts=changes.get("attempts", [
                {"method": "POST", "path": "/luna/comments/create", "status": 200}]))

    def test_comment_snapshot_and_public_state_exclude_private_journal_fields(self):
        config = selected_config()
        path = core._snapshot_path(config)
        core._write_json(path, {"qishui": {"capture": {"historical": True}},
                                "page": {"entry_type": "previous"}})
        outcome = self.comment_outcome()
        with patch("modules.douyin_fans.qishui_jobs.execute_comment", return_value=outcome) as execute:
            result = core._perform_qishui(config, "qishui-comment", payload=comment_payload())
        self.assertEqual(execute.call_args.args[0]["account_id"], "")
        self.assertEqual(execute.call_args.args[1], comment_payload())
        kwargs = dict(execute.call_args.kwargs)
        execution_allowed = kwargs.pop("execution_allowed")
        self.assertTrue(callable(execution_allowed))
        self.assertTrue(execution_allowed())
        self.assertEqual(kwargs, {"journal_root": self.home / "qishui_jobs", "recheck": False})
        self.assertFalse(result["verified"])
        snapshot = core._read_json(path, {})
        self.assertEqual(snapshot["qishui"]["comment_job"], outcome["comment_job"])
        self.assertEqual(snapshot["qishui"]["capture"], {"historical": True})
        self.assertEqual(snapshot["page"], {"entry_type": "previous"})
        self.assertEqual(snapshot["http_probe"]["credential_source"], "qishui_independent_session")
        self.assertFalse(snapshot["qishui"]["identity_verified"])
        with patch.object(core, "load_config", return_value=config):
            public = core.state()
        public_job = public["qishui"]["comment_job"]
        self.assertEqual({key: public_job[key] for key in outcome["comment_job"]}, outcome["comment_job"])
        self.assertEqual(set(public_job) - set(outcome["comment_job"]),
                         {"historical", "task_date_known", "task_date_is_today"})
        self.assertTrue(public_job["task_date_known"])
        self.assertEqual(public_job["historical"], not public_job["task_date_is_today"])
        serialized = json.dumps(public) + json.dumps(snapshot)
        for private in ("PRIVATE_APPROVED_TEXT", "PRIVATE_RECEIPT", "PRIVATE_JOB_TRACK",
                        "PRIVATE_SCOPE", "PRIVATE_PAYLOAD_HASH"):
            self.assertNotIn(private, serialized)

    def test_recheck_preserves_existing_observations_when_job_has_no_new_reads(self):
        config = selected_config()
        path = core._snapshot_path(config)
        old_tasks = task_reply()["tasks"]
        core._write_json(path, {"qishui": {"tracks": [{"id": "987654321"}], "intimacy": {"intimacy": 125}},
                                "tasks": old_tasks, "http_observed_date": "2026-11-29"})
        outcome = self.comment_outcome(content={}, listed={}, attempts=[])
        payload = {"request_id": comment_payload()["request_id"]}
        with patch("modules.douyin_fans.qishui_jobs.execute_comment", return_value=outcome) as execute:
            core._perform_qishui(config, "qishui-comment-recheck", payload=payload)
        self.assertTrue(execute.call_args.kwargs["recheck"])
        self.assertEqual(execute.call_args.args[1], payload)
        snapshot = core._read_json(path, {})
        self.assertEqual(snapshot["tasks"], old_tasks)
        self.assertEqual(snapshot["qishui"]["tracks"], [{"id": "987654321"}])
        self.assertEqual(snapshot["qishui"]["intimacy"], {"intimacy": 125})
        self.assertEqual(snapshot["qishui"]["comment_job"], outcome["comment_job"])

    def test_refresh_preserves_comment_job_during_success_and_failure(self):
        config = selected_config()
        path = core._snapshot_path(config)
        job = self.comment_outcome()["comment_job"]
        core._write_json(path, {"qishui": {"comment_job": job}, "tasks": task_reply()["tasks"]})
        service = {"headers": {}, "cookies": [], "common_params": {}}
        session = {"session_label": "离线会话", "services": {"webcast.amemv.com": service}}
        replies = [task_reply(), task_reply(ok=False, tasks=[], message="离线缺少列表")]
        for reply in replies:
            with (patch("modules.douyin_fans.qishui.load_session", return_value=session),
                  patch("modules.douyin_fans.qishui.fetch_content", return_value={}),
                  patch("modules.douyin_fans.fans_tasks.fetch_tasks", return_value=reply)):
                core._perform_qishui(config, "refresh")
            snapshot = core._read_json(path, {})
            self.assertEqual(snapshot["qishui"]["comment_job"], job)
            self.assertTrue(snapshot["qishui"]["capabilities"]["publish_comments"])
            self.assertTrue(snapshot["qishui"]["capabilities"]["send_share"])


class QishuiCommentRouteTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_submit_and_recheck_routes_dispatch_exact_payloads(self):
        cases = [("/douyin-fans/api/qishui-comment", "qishui-comment", comment_payload()),
                 ("/douyin-fans/api/qishui-comment/recheck", "qishui-comment-recheck",
                  {"request_id": comment_payload()["request_id"]})]
        for path, action, payload in cases:
            with self.subTest(path=path), patch.object(core, "start", return_value={"ok": True}) as start:
                response = self.client.post(path, json=payload)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"ok": True})
            start.assert_called_once_with(action, "", payload=payload)

    def test_validation_or_busy_error_is_an_http_400(self):
        for path in ("/douyin-fans/api/qishui-comment", "/douyin-fans/api/qishui-comment/recheck"):
            with self.subTest(path=path), patch.object(core, "start", side_effect=ValueError("离线请求无效")):
                response = self.client.post(path, json=comment_payload())
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json(), {"ok": False, "error": "离线请求无效"})

    def test_malformed_http_json_is_rejected_before_dispatch(self):
        for content in ("null", "[]", "not-json"):
            with self.subTest(content=content), patch.object(core, "start") as start:
                response = self.client.post("/douyin-fans/api/qishui-comment", content=content,
                                            headers={"Content-Type": "application/json"})
            self.assertEqual(response.status_code, 422)
            start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
