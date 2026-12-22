"""Synthetic playback/job tests. No real sound, credentials or network."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import core, routes
from modules.douyin_fans import qishui_listening_jobs as jobs
from modules.douyin_fans import qishui_listening_audio as audio
from modules.douyin_fans import qishui_listening_media as media
from modules.douyin_fans import qishui_listening_telemetry as telemetry

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone(timedelta(hours=8)))
ARTIST, ANCHOR, TRACK = "12345", "54321", "424242"


def page(count=0, **changes):
    value = {"ok": True, "observed_at": NOW.isoformat(), "observed_date": NOW.date().isoformat(),
             "tasks": [{"api_task_type": 11003, "progress": {"completed_num": count, "total_num": 1200}}],
             "attempts": []}
    value.update(changes)
    return value


class ListeningJobTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="qishui-listening-offline-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = {"provider": "qishui", "_session_scope": "a" * 64, "qishui_artist_id": ARTIST,
                       "qishui_anchor_uid": ANCHOR, "qishui_room_id": "0",
                       "qishui_session_file": "offline-session", "qishui_capture_file": "offline-capture"}
        self.service = {"headers": {"x-tt-token": "private-offline-token"}, "cookies": [], "common_params": {}}
        self.session = {"scope": "a" * 64, "services": {jobs.qishui.API_HOST: self.service, jobs.qishui.TASK_HOST: self.service}}
        self.handle = Mock()
        self.handle.wait_started.return_value = {"started_at": NOW.timestamp()}
        self.result = {"complete": True, "started_at": NOW.timestamp(), "ended_at": NOW.timestamp() + 10,
                       "elapsed_seconds": 10.1, "rendered_seconds": 10.0, "muted": True, "volume": 0.0}
        self.handle.wait.return_value = self.result
        self.patched(jobs, "_now", return_value=NOW)
        self.load = self.patched(jobs.qishui, "load_session", return_value=self.session)
        self.tasks = self.patched(jobs.qishui_jobs, "_fetch_tasks", return_value=page())
        self.prepare = self.patched(media, "prepare_media", return_value={"pcm": b"synthetic",
            "duration_seconds": 10.0, "duration_ms": 10000, "is_preview": False})
        self.context = self.patched(telemetry, "load_context", return_value=object())
        self.start_audio = self.patched(audio, "start_playback", return_value=self.handle)
        self.action = self.patched(jobs.qishui_actions, "_request", return_value=({}, {}))
        receipt = {"accepted": True, "user_is_auth": 1, "user_is_login": 1, "http_status": 200}
        self.start_log = self.patched(telemetry, "send_start", return_value=receipt)
        self.finish_log = self.patched(telemetry, "send_finish", return_value=receipt)
        self.addCleanup(jobs._RUNNING.clear)

    def patched(self, obj, name, **options):
        manager = patch.object(obj, name, **options)
        result = manager.start()
        self.addCleanup(manager.stop)
        return result

    def payload(self, n=1):
        return {"request_id": "offline-listen-request-%04d" % n, "track_id": TRACK}

    def execute(self, value=None, *, recheck=False, config=None, **kwargs):
        return jobs.execute_listening(config or self.config, self.payload() if value is None else value,
                                      journal_root=self.root, recheck=recheck, **kwargs)

    def record(self):
        return json.loads(next(self.root.rglob("listening-job-*.json")).read_text(encoding="utf-8"))

    def test_real_measurement_only_and_receipt_is_not_task_credit(self):
        def finish(*args, **kwargs):
            self.assertTrue(self.record()["finish_dispatching"])
            self.assertTrue(self.record()["ambiguous"])
            return {"accepted": True, "user_is_auth": 1, "user_is_login": 1}
        self.finish_log.side_effect = finish
        out = self.execute()
        job = out["listening_job"]
        self.assertEqual(job["measured_seconds"], 10.0)
        self.assertTrue(job["audio_muted"])
        self.assertTrue(job["accepted"])
        self.assertFalse(job["task_complete"])
        self.assertFalse(out["result"]["verified"])
        self.finish_log.assert_called_once()
        self.assertEqual(self.finish_log.call_args.kwargs["measured_seconds"], 10.0)
        self.handle.stop.assert_called_once()
        for forbidden in ("private-offline-token", "pcm", "track_id", "scope", "start_receipt", "finish_receipt"):
            self.assertNotIn(forbidden, json.dumps(job))
        self.assertNotIn("private-offline-token", json.dumps(self.record()))

    def test_known_media_failures_explain_the_block_without_playback_or_events(self):
        for number, code in enumerate(("authorized_media_unavailable", "listening_capture_unavailable",
                                       "listening_media_target_unverified"), 1):
            self.prepare.side_effect = ValueError(code)
            with self.subTest(code=code):
                job = self.execute(self.payload(number))["listening_job"]
                self.assertEqual(job["status"], "listening_blocked")
                self.assertIn("未", job["message"])
                self.assertIn("播放", job["message"])
                self.assertNotIn(code, job["message"])
                self.assertFalse(job["accepted"])
        for fn in (self.start_audio, self.action, self.start_log, self.finish_log):
            fn.assert_not_called()

    def test_official_growth_and_completion_are_independent(self):
        self.tasks.side_effect = [page(1195), page(1200)]
        job = self.execute()["listening_job"]
        self.assertTrue(job["task_counter_increased"])
        self.assertTrue(job["task_complete"])
        self.assertEqual(job["status"], "listening_complete")

    def test_public_preview_provenance_keeps_full_duration_separate(self):
        self.prepare.return_value.update(source="official_public_preview", is_preview=True, duration_ms=180000)
        self.tasks.side_effect = [page(0), page(10)]
        job = self.execute()["listening_job"]
        self.assertTrue(self.prepare.call_args.kwargs["allow_public_preview"])
        self.assertEqual(job["media_source"], "official_public_preview")
        self.assertTrue(job["is_preview"])
        self.assertEqual(job["authorized_seconds"], 10.0)
        self.assertEqual(job["measured_seconds"], 10.0)
        self.assertFalse(job["task_complete"])
        self.assertEqual(self.finish_log.call_args.kwargs["duration_ms"], 180000)
        self.assertTrue(self.finish_log.call_args.kwargs["is_preview"])
        self.assertEqual(self.finish_log.call_args.kwargs["measured_seconds"], 10.0)

    def test_public_preview_cannot_claim_full_or_unbounded_playback(self):
        for n, changes in enumerate(({"is_preview": False}, {"duration_seconds": 91}), 1):
            self.prepare.return_value.update({"source": "official_public_preview", "is_preview": True,
                                               "duration_seconds": 10, **changes})
            job = self.execute(self.payload(n))["listening_job"]
            self.assertEqual(job["status"], "listening_blocked")
        self.start_audio.assert_not_called()
        self.start_log.assert_not_called()
        self.finish_log.assert_not_called()

    def test_completed_task_never_prepares_plays_or_sends(self):
        self.tasks.return_value = page(1200)
        self.assertEqual(self.execute()["listening_job"]["status"], "listening_not_needed")
        for fn in (self.prepare, self.start_audio, self.action, self.start_log, self.finish_log):
            fn.assert_not_called()

    def test_official_overshoot_is_complete_not_missing_progress(self):
        self.tasks.return_value = page(1224)
        self.assertEqual(self.execute()["listening_job"]["status"], "listening_not_needed")
        self.start_audio.assert_not_called()
        self.finish_log.assert_not_called()

    def test_duplicate_request_and_readonly_recheck_never_replay(self):
        self.execute()
        self.execute()
        self.tasks.return_value = page(10)
        out = self.execute({"request_id": self.payload()["request_id"]}, recheck=True)
        self.assertTrue(out["listening_job"]["task_counter_increased"])
        for fn in (self.prepare, self.start_audio, self.start_log, self.finish_log):
            fn.assert_called_once()

    def test_same_request_cannot_change_track(self):
        self.execute()
        with self.assertRaises(ValueError):
            self.execute({**self.payload(), "track_id": "99999"})
        self.start_audio.assert_called_once()

    def test_input_cannot_supply_duration_or_arbitrary_events(self):
        for field in ("duration", "measured_seconds", "url", "events", "volume"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.execute({**self.payload(), field: 10})
        self.load.assert_not_called()

    def test_unknown_recheck_is_readonly(self):
        with self.assertRaises(ValueError):
            self.execute({"request_id": self.payload()["request_id"]}, recheck=True)
        self.prepare.assert_not_called()
        self.start_log.assert_not_called()

    def test_invalid_stale_historical_duplicate_or_wrong_total_task_blocks(self):
        variants = [page(ok=False), page(tasks=[]), page(tasks=page()["tasks"] * 2),
                    page(observed_at="2026-11-28T12:00:00+08:00"), page(observed_at="2026-11-29T12:00:00"),
                    page(observed_date="2026-11-28"),
                    page(tasks=[{"api_task_type": 11003, "progress": {"completed_num": 0, "total_num": 600}}])]
        for n, variant in enumerate(variants, 1):
            self.tasks.return_value = variant
            self.assertEqual(self.execute(self.payload(n))["listening_job"]["status"], "listening_blocked")
        self.start_audio.assert_not_called()
        self.finish_log.assert_not_called()

    def test_session_drift_blocks_before_audio(self):
        self.load.side_effect = [self.session, ValueError("private-raw-error")]
        out = self.execute()
        self.assertNotIn("private-raw-error", json.dumps(out))
        self.start_audio.assert_not_called()

    def test_permission_or_mute_failure_sends_no_events(self):
        self.prepare.side_effect = ValueError("private-media-url-key")
        out = self.execute()
        self.assertNotIn("private-media-url-key", json.dumps(out))
        self.start_audio.assert_not_called()
        self.prepare.side_effect = None
        self.handle.wait_started.side_effect = RuntimeError("mute")
        self.execute(self.payload(2))
        self.action.assert_not_called()
        self.start_log.assert_not_called()
        self.finish_log.assert_not_called()

    def test_short_device_elapsed_or_unmuted_playback_never_reports_finish(self):
        for n, changes in enumerate(({"complete": False}, {"elapsed_seconds": 2}, {"rendered_seconds": 2},
                                     {"muted": False}, {"volume": .5}, {"ended_at": float("nan")}), 1):
            self.handle.wait.return_value = {**self.result, **changes}
            out = self.execute(self.payload(n))
            self.assertEqual(out["listening_job"]["status"], "listening_unconfirmed")
        self.finish_log.assert_not_called()

    def test_start_auth_failure_stops_without_finish(self):
        self.start_log.return_value = {"accepted": True, "user_is_auth": 0, "user_is_login": 1}
        self.execute()
        self.finish_log.assert_not_called()
        self.handle.stop.assert_called_once()

    def test_cancel_is_immediate_outside_busy_queue_and_does_not_report(self):
        def started(**kwargs):
            stopped = jobs.request_stop({"request_id": self.payload()["request_id"]})
            self.assertTrue(stopped["stopping"])
            return {"started_at": NOW.timestamp()}
        self.handle.wait_started.side_effect = started
        out = self.execute()
        self.assertEqual(out["listening_job"]["status"], "listening_cancelled")
        self.assertGreaterEqual(self.handle.stop.call_count, 1)
        self.start_log.assert_not_called()
        self.finish_log.assert_not_called()
        self.assertFalse(jobs._RUNNING)

    def test_ambiguous_finish_is_durable_and_never_retried(self):
        self.finish_log.side_effect = TimeoutError("private-request")
        self.assertEqual(self.execute()["listening_job"]["status"], "listening_ambiguous")
        self.assertTrue(self.record()["finish_dispatching"])
        self.execute()
        self.execute({"request_id": self.payload()["request_id"]}, recheck=True)
        self.finish_log.assert_called_once()
        self.start_audio.assert_called_once()

    def test_recheck_cross_date_cannot_compare_or_replay(self):
        self.execute()
        self.tasks.return_value = page(10, observed_date="2026-11-30", observed_at="2026-11-30T12:00:00+08:00")
        out = self.execute({"request_id": self.payload()["request_id"]}, recheck=True)
        self.assertIsNone(out["listening_job"]["task_counter_increased"])
        self.finish_log.assert_called_once()

    def test_second_active_job_blocks_before_playback(self):
        jobs._RUNNING["other-offline-request"] = {"scope": jobs._scope(self.config), "cancel": threading.Event()}
        self.assertEqual(self.execute()["listening_job"]["status"], "listening_blocked")
        self.start_audio.assert_not_called()

    def test_public_updates_do_not_contain_pcm_or_private_context(self):
        updates = []
        self.execute(on_update=updates.append)
        self.assertTrue(any(v["listening_job"]["status"] == "listening_playing" for v in updates))
        text = json.dumps(updates)
        for secret in ("private-offline-token", "synthetic", "start_receipt", "finish_receipt"):
            self.assertNotIn(secret, text)


class ListeningRouteTests(unittest.TestCase):
    def test_core_queues_pinned_listening_without_browser_initialization(self):
        config = {"provider": "qishui", "qishui_session_file": "offline", "qishui_capture_file": "offline-zip",
                  "qishui_artist_id": ARTIST, "qishui_anchor_uid": ANCHOR, "_session_scope": "a" * 64,
                  "qishui_execution_enabled": True, "qishui_room_id": "0"}
        worker = Mock()
        worker.is_alive.return_value = True
        value = {"request_id": "offline-listening-route", "track_id": TRACK}
        with patch.object(core, "load_config", return_value=config), \
             patch.object(core, "_effective_config", return_value=config), \
             patch("modules.douyin_fans.qishui.session_scope", return_value="a" * 64), \
             patch.object(core, "_snapshot_path", return_value=Path("offline-snapshot.json")), \
             patch.object(core, "_WORKER", worker), patch.object(core, "_BUSY", False), \
             patch.object(core, "_LAST_RESULT", None), patch.object(core, "_LAST_RESULT_SCOPE", None):
            self.assertTrue(core.start("qishui-listen", payload=value)["started"])
            worker.jobs.put.assert_called_once_with(("qishui-listen", config, value))

    def test_core_requires_capture_for_new_playback(self):
        config = {"provider": "qishui", "qishui_session_file": "offline", "qishui_capture_file": "",
                  "qishui_artist_id": ARTIST, "qishui_anchor_uid": ANCHOR, "qishui_execution_enabled": True}
        with patch.object(core, "load_config", return_value=config), \
             patch.object(core, "_effective_config", return_value=config), self.assertRaises(ValueError):
            core.start("qishui-listen", payload={"request_id": "offline-listening-route", "track_id": TRACK})

    def test_start_and_recheck_route_only_forward_exact_payload(self):
        value = {"request_id": "offline-listening-route", "track_id": TRACK}
        with patch.object(routes, "_start", return_value={"ok": True}) as start:
            routes.qishui_listen(value)
            start.assert_called_with("qishui-listen", payload=value)
            routes.qishui_listen_recheck({"request_id": value["request_id"]})
            start.assert_called_with("qishui-listen-recheck", payload={"request_id": value["request_id"]})

    def test_stop_route_never_enters_busy_queue(self):
        value = {"request_id": "offline-listening-route"}
        with patch.object(routes, "_start") as start, patch.object(core, "_BUSY", True), \
             patch.object(core, "stop_qishui_listening", return_value={"ok": True}) as stop:
            self.assertTrue(routes.qishui_listen_stop(value)["ok"])
            stop.assert_called_once_with(value)
            start.assert_not_called()

    def test_stop_rejects_extra_fields(self):
        with self.assertRaises(ValueError):
            jobs.request_stop({"request_id": "offline-listening-route", "duration": 100})


if __name__ == "__main__":
    unittest.main()
