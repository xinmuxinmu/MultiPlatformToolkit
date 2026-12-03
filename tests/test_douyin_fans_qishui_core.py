"""Offline integration tests for independent Qishui state and worker routing."""
import copy
import json
from pathlib import Path
import queue
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import core


def config(**overrides):
    return {**core.DEFAULT_CONFIG, "provider": "qishui", "circle_url": "", "account_id": "",
            "qishui_session_file": "offline-session.json", "_session_scope": "offline-scope",
            **overrides}


def task(completed=223):
    return {"id": "listen", "title": "听TA的歌20分钟", "kind": "playback",
            "progress": {"completed_num": completed, "total_num": 1200},
            "status": f"进度 {completed} / 1200", "source": "official_http_snapshot"}


def task_response(**changes):
    return {"ok": True, "tasks": [task()], "observed_at": "2026-11-29T10:00:00+08:00",
            "observed_date": "2026-11-29", "user_info": {"intimacy": 120},
            "availability": "available", "attempts": [], "message": "已读取官方任务。", **changes}


class QishuiCoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = patch.object(core, "HOME", Path(self.temporary.name))
        self.home.start()
        self.addCleanup(self.home.stop)
        self.service = {"headers": {"x-tt-token": "offline-token"}, "cookies": [], "common_params": {}}
        self.session = {"session_label": "汽水独立本机会话",
                        "services": {"webcast.amemv.com": self.service}}

    def refresh(self, reply, selected=None, content=None):
        with (patch("modules.douyin_fans.qishui.load_session", return_value=self.session),
              patch("modules.douyin_fans.qishui.fetch_content", return_value=content or {}),
              patch("modules.douyin_fans.fans_tasks.fetch_tasks", return_value=reply) as fetch,
              patch.object(core, "shared_accounts", side_effect=AssertionError("Douyin account read")),
              patch.object(core, "resolve_share_url", side_effect=AssertionError("share HTTP")),
              patch.object(core, "_account_cookies", side_effect=AssertionError("Douyin cookie read"))):
            result = core._perform_qishui(selected or config(), "refresh")
        return result, fetch

    def read_snapshot(self, selected=None):
        return core._read_json(core._snapshot_path(selected or config()), {})

    def test_refresh_uses_independent_context_and_deduplicates_music_row(self):
        result, fetch = self.refresh(task_response())
        self.assertFalse(result["verified"])
        self.assertEqual(result["status"], "qishui_observed")
        self.assertEqual(fetch.call_args.kwargs["app_context"], "qishui")
        self.assertEqual(fetch.call_args.args[0], {"artist_id": config()["qishui_artist_id"],
                         "anchor_uid": config()["qishui_anchor_uid"], "room_id": "0"})
        snapshot = self.read_snapshot()
        self.assertEqual(sum(t["id"] == "listen" for t in snapshot["tasks"]), 1)
        self.assertEqual(snapshot["qishui"]["intimacy"], {"intimacy": 120})
        self.assertFalse(snapshot["qishui"]["identity_verified"])
        self.assertTrue(snapshot["qishui"]["capabilities"]["report_fan_listening"])
        self.assertNotIn("offline-token", json.dumps(snapshot))

    def test_real_session_loader_and_http_adapters_share_only_their_own_host_credentials(self):
        selected = config()
        selected.pop("_session_scope")
        file = Path(self.temporary.name) / "session.json"
        selected["qishui_session_file"] = str(file)
        file.write_text(json.dumps({"format": "qishui_http_session_v1", "services": {
            "api3-lq.qishui.com": {"headers": {"x-tt-token": "offline-api-token"},
                "cookies": [{"name": "sessionid", "value": "offline-api-cookie", "domain": ".qishui.com"}]},
            "webcast.amemv.com": {"headers": {"x-tt-token": "offline-task-token", "User-Agent": "offline-agent"},
                "cookies": [{"name": "sessionid", "value": "offline-task-cookie", "domain": "amemv.com"}]}}}))
        requests, jars = [], {}
        def handler(request):
            requests.append((request.method, request.url.host, request.url.path))
            if request.url.host == "webcast.amemv.com":
                self.assertEqual(request.headers["x-tt-token"], "offline-task-token")
                self.assertEqual(request.headers["cookie"], "sessionid=offline-task-cookie")
                self.assertEqual(request.headers.get_list("user-agent"), ["offline-agent"])
                self.assertEqual(request.url.params["source"], "12")
                self.assertNotIn("fansclub_mode", request.url.params)
                return httpx.Response(200, json={"status_code": 0, "extra": {"now": 1795878435834},
                    "data": {"extra": {"artist_id": selected["qishui_artist_id"]},
                             "club_info": {"anchor_id": selected["qishui_anchor_uid"]},
                             "user_task": {"items": [{"task_type": 11003, "completed_num": 650,
                                                       "total_num": 1200}]}}})
            self.assertEqual(request.headers["x-tt-token"], "offline-api-token")
            self.assertEqual(request.headers["cookie"], "sessionid=offline-api-cookie")
            if request.method == "GET":
                return httpx.Response(200, json={"status_code": 0, "artist_info": {
                    "id": selected["qishui_artist_id"], "name": "测试歌手",
                    "user": {"id": selected["qishui_anchor_uid"]}}})
            self.assertTrue(request.url.path.endswith("/tracks"))
            return httpx.Response(200, json={"status_info": {}, "track_wrappers": [{"track": {
                "id": "123456789", "name": "测试曲目", "duration": 203618,
                "artists": [{"id": selected["qishui_artist_id"]}]}}]})
        client = httpx.Client
        def offline_client(*args, **kwargs):
            host = httpx.URL(kwargs.get("base_url", "https://webcast.amemv.com")).host
            jars[host] = [(cookie.name, cookie.domain) for cookie in kwargs["cookies"].jar]
            kwargs["transport"] = httpx.MockTransport(handler)
            return client(*args, **kwargs)
        with (patch("httpx.Client", side_effect=offline_client),
              patch.object(core, "shared_accounts", side_effect=AssertionError("Douyin read"))):
            result = core._perform_qishui(selected, "refresh")
        self.assertEqual(result["status"], "qishui_observed")
        self.assertEqual(len(requests), 3)
        self.assertEqual(jars, {"api3-lq.qishui.com": [("sessionid", ".qishui.com")],
                                "webcast.amemv.com": [("sessionid", "amemv.com")]})
        snapshot = self.read_snapshot(selected)
        self.assertEqual(snapshot["qishui"]["tracks"][0]["duration_ms"], 203618)
        self.assertEqual(next(t for t in snapshot["tasks"] if t["id"] == "listen")["progress"]["completed_num"], 650)
        self.assertEqual(snapshot["http_observed_date"], "2026-11-28")
        self.assertNotIn("offline-api-token", json.dumps(snapshot))
        self.assertNotIn("offline-task-token", json.dumps(snapshot))
        self.assertNotIn("offline-api-cookie", json.dumps(snapshot))
        self.assertNotIn("offline-task-cookie", json.dumps(snapshot))

    def test_missing_tasks_keep_prior_counter_and_time_without_zeroing(self):
        self.refresh(task_response())
        self.refresh(task_response(ok=False, tasks=[], availability="missing", user_info={},
                                   observed_at=None, observed_date=None, message="缺少列表"))
        snapshot = self.read_snapshot()
        listen = next(t for t in snapshot["tasks"] if t["id"] == "listen")
        self.assertEqual(listen["progress"], {"completed_num": 223, "total_num": 1200})
        self.assertEqual(listen["observed_at"], "2026-11-29T10:00:00+08:00")
        self.assertTrue(listen["stale"])
        self.assertIn("上次接口记录", listen["status"])
        self.assertEqual(snapshot["qishui"]["intimacy"], {"intimacy": 120})
        self.assertFalse(snapshot["http_probe"]["task_list_available"])

    def test_explicit_empty_list_replaces_old_tasks_with_unsynced_references(self):
        self.refresh(task_response())
        self.refresh(task_response(tasks=[]))
        listen = next(t for t in self.read_snapshot()["tasks"] if t["id"] == "listen")
        self.assertIsNone(listen["progress"])
        self.assertEqual(listen["source"], "user_screenshot")
        self.assertTrue(self.read_snapshot()["http_probe"]["task_list_available"])

    def test_refresh_keeps_media_expiry_separate_from_today_task_progress(self):
        summary = {"status": "expired", "checked_at": "2026-11-30T10:55:00+08:00",
                   "valid_full_track_count": 0, "valid_preview_track_count": 0,
                   "expired_track_count": 4, "latest_expiry_at": "2026-11-29T23:03:48+08:00"}
        with patch("modules.douyin_fans.qishui_listening_media.inspect_capture_authorization",
                   return_value=summary) as inspect:
            result, fetch = self.refresh(task_response())
        inspect.assert_called_once()
        fetch.assert_called_once()
        snapshot = self.read_snapshot()
        self.assertEqual(snapshot["qishui"]["listening_material"], summary)
        self.assertEqual(next(t for t in snapshot["tasks"] if t["id"] == "listen")["progress"],
                         {"completed_num": 223, "total_num": 1200})
        self.assertIn("听歌授权素材已过期", result["message"])
        self.assertFalse(result["verified"])

    def test_server_date_absence_never_becomes_a_today_confirmation(self):
        self.refresh(task_response(observed_date=None, observed_at=None))
        with (patch.object(core, "load_config", return_value=config()),
              patch.object(core, "shared_accounts", side_effect=AssertionError("Douyin read"))):
            state = core.state()
        self.assertEqual(state["accounts"]["active"], state["accounts"]["current_id"])
        self.assertEqual(len(state["accounts"]["accounts"]), 1)
        self.assertEqual(state["accounts"]["accounts"][0]["name"], "已有汽水会话")
        self.assertFalse(state["accounts"]["accounts"][0]["identity_verified"])
        listen = next(t for t in state["tasks"] if t["id"] == "listen")
        self.assertIn("服务端日期未确认", listen["status"])
        self.assertIsNone(state["last_observed_at"])

    def test_target_mismatch_stops_task_request(self):
        result, fetch = self.refresh(task_response(), content={"artist": {"id": config()["qishui_artist_id"],
                                                   "anchor_uid": "999999"}})
        fetch.assert_not_called()
        self.assertEqual(result["status"], "qishui_unconfirmed")
        self.assertIn("不一致", result["message"])

    def test_capture_import_is_offline_and_always_historical(self):
        report = {"ok": True, "historical": True, "message": "历史抓包",
                  "target": {"artist_id": config()["qishui_artist_id"]}, "tracks": [],
                  "latest_snapshot": {"tasks": [task(650)], "intimacy": {"intimacy": 56577},
                      "observed_at": "2026-11-28T23:07:15+08:00", "observed_date": "2026-11-28"}}
        with (patch("modules.douyin_fans.qishui_capture.analyze_capture", return_value=report),
              patch("modules.douyin_fans.qishui.load_session", side_effect=AssertionError("session read")),
              patch("httpx.Client", side_effect=AssertionError("network"))):
            result = core._perform_qishui(config(qishui_session_file=""), "import-capture")
        snapshot = self.read_snapshot(config(qishui_session_file=""))
        listen = next(t for t in snapshot["tasks"] if t["id"] == "listen")
        self.assertTrue(result["historical"])
        self.assertFalse(result["verified"])
        self.assertEqual(listen["source"], "capture_history")
        self.assertFalse(listen["can_open_entry"])
        self.assertEqual(listen["observed_date"], "2026-11-28")
        self.assertIsNone(snapshot["http_observed_date"])

    def test_capture_import_does_not_replace_live_tasks(self):
        self.refresh(task_response())
        before = self.read_snapshot()
        report = {"ok": True, "message": "历史抓包", "latest_snapshot": {"tasks": [task(650)]}}
        with patch("modules.douyin_fans.qishui_capture.analyze_capture", return_value=report):
            core._perform_qishui(config(), "import-capture")
        after = self.read_snapshot()
        self.assertEqual(after["tasks"], before["tasks"])
        self.assertEqual(after["qishui"]["intimacy"], before["qishui"]["intimacy"])
        self.assertEqual(after["qishui"]["capture"], report)

    def test_capture_import_preserves_explicit_live_empty_list_even_after_a_failed_refresh(self):
        self.refresh(task_response(tasks=[]))
        self.refresh(task_response(ok=False, tasks=[], message="本次缺少列表"))
        before = self.read_snapshot()
        report = {"ok": True, "message": "历史抓包", "latest_snapshot": {
            "tasks": [task(650)], "observed_at": "2026-11-28T23:07:15+08:00",
            "observed_date": "2026-11-28", "intimacy": {"intimacy": 56577}}}
        with patch("modules.douyin_fans.qishui_capture.analyze_capture", return_value=report):
            core._perform_qishui(config(), "import-capture")
        after = self.read_snapshot()
        self.assertEqual(after["tasks"], before["tasks"])
        self.assertEqual(after["observed_at"], before["observed_at"])
        self.assertEqual(after["qishui"]["intimacy"], {"intimacy": 120})

    def test_content_failure_is_stale_but_explicit_empty_page_clears_old_tracks(self):
        content = {"tracks": [{"id": "123", "name": "测试曲目", "duration_ms": 200000}],
                   "tracks_available": True}
        self.refresh(task_response(), content=content)
        before = self.read_snapshot()["qishui"]
        self.refresh(task_response(), content={"tracks": [], "tracks_available": False})
        after = self.read_snapshot()["qishui"]
        self.assertEqual(after["tracks"], before["tracks"])
        self.assertEqual(after["tracks_observed_at"], before["tracks_observed_at"])
        self.assertTrue(after["tracks_stale"])
        self.assertFalse(after["stale"])
        self.refresh(task_response(), content={"tracks": [], "tracks_available": True})
        after = self.read_snapshot()["qishui"]
        self.assertEqual(after["tracks"], [])
        self.assertFalse(after["tracks_stale"])

    def test_empty_catalogue_warns_without_discarding_fresh_tasks_or_previous_tracks(self):
        artist = {"id": config()["qishui_artist_id"],
                  "anchor_uid": config()["qishui_anchor_uid"], "name": "测试歌手"}
        content = {"artist": artist, "artist_available": True,
                   "tracks": [{"id": "123", "name": "上次曲目"}],
                   "tracks_available": True}
        self.refresh(task_response(), content=content)
        previous = self.read_snapshot()
        previous["qishui"]["tracks_observed_at"] = "2026-11-29T09:00:00+08:00"
        core._write_json(core._snapshot_path(config()), previous)
        observed = "2026-11-29T10:05:00+08:00"
        result, _ = self.refresh(task_response(
            tasks=[task(778)], observed_at=observed), content={
                "artist": artist, "artist_available": True,
                "tracks": [], "tracks_available": False,
                "attempts": [{"method": "POST", "body_kind": "empty",
                              "http_status": 200, "response_bytes": 0}]})
        snapshot = self.read_snapshot()
        listen = next(row for row in snapshot["tasks"] if row["id"] == "listen")
        self.assertEqual(listen["progress"]["completed_num"], 778)
        self.assertEqual(listen["observed_at"], observed)
        self.assertFalse(listen.get("stale", False))
        self.assertEqual(snapshot["qishui"]["tracks"], content["tracks"])
        self.assertEqual(snapshot["qishui"]["tracks_observed_at"],
                         "2026-11-29T09:00:00+08:00")
        self.assertTrue(snapshot["qishui"]["tracks_stale"])
        self.assertFalse(snapshot["qishui"]["artist_stale"])
        self.assertFalse(snapshot["qishui"]["stale"])
        self.assertTrue(snapshot["http_probe"]["task_list_available"])
        self.assertEqual(snapshot["http_probe"]["attempts"][0]["response_bytes"], 0)
        self.assertIn("歌曲目录未能实时核对", result["message"])
        self.assertIn("相关新任务执行暂不可用", result["message"])
        self.assertNotIn("歌手资料未能实时核对", result["message"])
        self.assertEqual(snapshot["http_probe"]["message"], result["message"])
        self.assertEqual(snapshot["last_result"], result)

    def test_missing_content_warning_clears_when_live_content_recovers(self):
        result, _ = self.refresh(task_response(), content={
            "artist_available": False, "tracks_available": False})
        self.assertIn("歌手资料、歌曲目录未能实时核对", result["message"])
        self.assertTrue(self.read_snapshot()["qishui"]["artist_stale"])
        self.assertTrue(self.read_snapshot()["qishui"]["tracks_stale"])
        result, _ = self.refresh(task_response(tasks=[task(1001)]), content={
            "artist": {"id": config()["qishui_artist_id"],
                       "anchor_uid": config()["qishui_anchor_uid"]},
            "artist_available": True, "tracks": [], "tracks_available": True})
        snapshot = self.read_snapshot()
        self.assertEqual(result["message"], "已读取官方任务。")
        self.assertEqual(snapshot["http_probe"]["message"], result["message"])
        self.assertNotIn("暂不可用", json.dumps(snapshot, ensure_ascii=False))
        self.assertFalse(snapshot["qishui"]["artist_stale"])
        self.assertFalse(snapshot["qishui"]["tracks_stale"])
        self.assertEqual(snapshot["qishui"]["tracks"], [])
        listen = next(row for row in snapshot["tasks"] if row["id"] == "listen")
        self.assertEqual(listen["progress"]["completed_num"], 1001)

    def test_public_catalogue_refresh_retains_its_source_and_time_on_failure(self):
        content = {"artist": {"id": config()["qishui_artist_id"],
                              "anchor_uid": config()["qishui_anchor_uid"]},
                   "artist_available": True, "tracks": [{"id": "123", "name": "公开实时曲目"}],
                   "tracks_available": True, "tracks_source": "official_public_share",
                   "source": "official_public_share", "catalogue_complete": False}
        self.refresh(task_response(), content=content)
        snapshot = self.read_snapshot()
        self.assertEqual(snapshot["qishui"]["tracks_source"], "official_public_share")
        self.assertFalse(snapshot["qishui"]["catalogue_complete"])
        snapshot["qishui"]["tracks_observed_at"] = "2026-11-29T09:00:00+08:00"
        core._write_json(core._snapshot_path(config()), snapshot)
        self.refresh(task_response(tasks=[task(778)]), content={
            "artist_available": False, "tracks_available": False})
        after = self.read_snapshot()["qishui"]
        self.assertEqual(after["tracks"], content["tracks"])
        self.assertEqual(after["tracks_source"], "official_public_share")
        self.assertEqual(after["tracks_observed_at"], "2026-11-29T09:00:00+08:00")
        self.assertFalse(after["catalogue_complete"])
        self.assertTrue(after["tracks_stale"])

    def test_action_outcome_saves_public_catalogue_source_without_claiming_completeness(self):
        content = {"artist": {"id": config()["qishui_artist_id"],
                              "anchor_uid": config()["qishui_anchor_uid"]},
                   "artist_available": True, "tracks": [{"id": "123", "name": "公开实时曲目"}],
                   "tracks_available": True, "tracks_source": "official_public_share",
                   "source": "official_public_share", "catalogue_complete": False}
        outcome = {"content": content, "listed": task_response(tasks=[task(1001)]),
                   "attempts": [], "result": {"status": "offline_rechecked",
                        "verified": False, "message": "只读复查。"}}
        self.assertEqual(core._save_qishui_outcome(config(), outcome), outcome["result"])
        after = self.read_snapshot()["qishui"]
        self.assertEqual(after["tracks"], content["tracks"])
        self.assertEqual(after["tracks_source"], "official_public_share")
        self.assertFalse(after["catalogue_complete"])
        self.assertFalse(after["tracks_stale"])
        self.assertTrue(after["tracks_observed_at"])

    def test_snapshot_isolated_by_session_contents_artist_and_anchor(self):
        file = Path(self.temporary.name) / "session.json"
        file.write_text("offline-session-a")
        selected = config(qishui_session_file=str(file))
        selected.pop("_session_scope")
        first = core._snapshot_path(selected)
        file.write_text("offline-session-b")
        self.assertNotEqual(first, core._snapshot_path(selected))
        self.assertNotEqual(core._snapshot_path(selected), core._snapshot_path({**selected, "qishui_artist_id": "777"}))
        self.assertNotEqual(core._snapshot_path(selected), core._snapshot_path({**selected, "qishui_anchor_uid": "777"}))

    def test_ambiguous_capture_keeps_previous_tasks(self):
        self.refresh(task_response())
        before = self.read_snapshot()["tasks"]
        report = {"ok": True, "message": "同时间快照冲突", "latest_snapshot": None,
                  "latest_snapshot_status": "ambiguous"}
        with patch("modules.douyin_fans.qishui_capture.analyze_capture", return_value=report):
            core._perform_qishui(config(), "import-capture")
        self.assertEqual(self.read_snapshot()["tasks"], before)

    def test_queued_session_drift_does_not_read_the_new_sessions_state(self):
        file = Path(self.temporary.name) / "session.json"
        file.write_text("session-a")
        selected = config(qishui_session_file=str(file))
        selected.pop("_session_scope")
        pinned = core._effective_config(selected)
        original_path = core._snapshot_path(pinned)
        file.write_text("session-b")
        self.assertEqual(original_path, core._snapshot_path(pinned))
        with patch("modules.douyin_fans.fans_tasks.fetch_tasks") as fetch:
            result = core._perform_qishui(pinned, "refresh")
        fetch.assert_not_called()
        self.assertIn("会话文件已变化", result["message"])

    def test_qishui_start_queues_http_job_with_no_circle_or_douyin_account(self):
        worker = Mock()
        worker.is_alive.return_value = True
        worker.jobs = queue.Queue()
        with (patch.object(core, "load_config", return_value=config()),
              patch.object(core, "shared_accounts", side_effect=AssertionError("Douyin read")),
              patch.object(core, "_WORKER", worker), patch.object(core, "_BUSY", False),
              patch.object(core, "_LAST_RESULT", None), patch.object(core, "_LAST_RESULT_SCOPE", None)):
            self.assertTrue(core.start("refresh")["started"])
        action, queued, _ = worker.jobs.get_nowait()
        self.assertEqual(action, "refresh")
        self.assertEqual(queued["account_id"], "")
        for invalid in ("login", "open", "open-task", "resolve"):
            with patch.object(core, "load_config", return_value=config()), self.assertRaises(ValueError):
                core.start(invalid)
        # The daily check-in stays available even without a legacy circle
        # binding; the worker reports the reason instead of blocking startup.
        with (patch.object(core, "load_config", return_value=config()),
              patch.object(core, "_WORKER", worker), patch.object(core, "_BUSY", False),
              patch.object(core, "_LAST_RESULT", None), patch.object(core, "_LAST_RESULT_SCOPE", None)):
            self.assertTrue(core.start("checkin")["started"])
        action, queued, _ = worker.jobs.get_nowait()
        self.assertEqual(action, "checkin")
        self.assertIn("_circle_checkin_unavailable", queued)

    def test_worker_routes_qishui_without_ensuring_a_browser(self):
        worker = core.BrowserWorker()
        with (patch.object(core, "_perform_qishui", return_value={"status": "offline"}) as perform,
              patch.object(worker, "_ensure_browser", side_effect=AssertionError("browser"))):
            self.assertEqual(worker._perform(None, "refresh", config(), ""), {"status": "offline"})
        perform.assert_called_once()

    def test_saving_qishui_does_not_require_douyin_accounts(self):
        with patch.object(core, "shared_accounts", side_effect=AssertionError("Douyin read")):
            saved = core.save_config({"provider": "qishui", "account_id": "", "circle_url": "",
                                      "qishui_artist_id": "12345", "qishui_anchor_uid": "123"})
        self.assertEqual(saved["provider"], "qishui")
        with self.assertRaises(ValueError):
            core.save_config({"qishui_artist_id": "https://example.test/"})
        core.save_config({"qishui_artist_id": "", "qishui_anchor_uid": ""})
        saved = core.load_config()
        self.assertEqual(saved["qishui_artist_id"], "")
        self.assertEqual(saved["qishui_anchor_uid"], "")


if __name__ == "__main__":
    unittest.main()
