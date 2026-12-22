"""Revocation during preflight and playback; no real network or audio."""
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import qishui, qishui_jobs as comments
from modules.douyin_fans import qishui_share_action_jobs as actions
from modules.douyin_fans import qishui_share_jobs as shares
from modules.douyin_fans import qishui_listening_jobs as listening
from modules.douyin_fans import qishui_listening_audio as audio
from modules.douyin_fans import qishui_listening_media as media
from modules.douyin_fans import qishui_listening_telemetry as telemetry

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone(timedelta(hours=8)))


class DispatchControlTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="qishui-revocation-offline-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.patch = lambda obj, name, **kw: stack.enter_context(patch.object(obj, name, **kw))
        self.config = {"provider": "qishui", "_session_scope": "a" * 64,
                       "qishui_artist_id": "12345", "qishui_anchor_uid": "54321",
                       "qishui_room_id": "0", "qishui_session_file": "offline",
                       "qishui_capture_file": "offline"}
        service = {"headers": {}, "cookies": [], "common_params": {}}
        self.session = {"scope": "a" * 64,
                        "services": {qishui.API_HOST: service, qishui.TASK_HOST: service}}
        content = {"artist": {"id": "12345", "anchor_uid": "54321"},
                   "tracks": [{"id": "424242", "artist_ids": ["12345"]}]}
        tasks = {"ok": True, "observed_at": NOW.isoformat(), "observed_date": NOW.date().isoformat(),
                 "tasks": [{"api_task_type": kind, "progress": {"completed_num": 0, "total_num": total}}
                           for kind, total in ((11003, 1200), (11004, 4), (11005, 2))]}
        for module in (comments, actions, shares, listening):
            self.patch(module, "_now", return_value=NOW)
        self.patch(qishui, "load_session", return_value=self.session)
        self.patch(qishui, "fetch_content_with_fallback", return_value=content)
        self.tasks = self.patch(comments, "_fetch_tasks", return_value=tasks)
        self.comment = self.patch(comments.qishui_actions, "submit_comment")
        self.share_action = self.patch(actions.qishui_share_action, "submit_share_action")
        self.share = self.patch(shares.qishui_share, "submit_share")
        self.patch(shares, "_selection", return_value={"conversation_id": "999",
                    "label_hash": comments._digest("offline self")})
        self.patch(shares.qishui_share, "fetch_recipients", return_value={"available": True,
                    "candidates": [{"conversation_id": "999", "label": "offline self"}]})
        self.patch(shares.qishui_share, "fetch_share_track", return_value={"available": True,
                    "track": content["tracks"][0], "card": {}})
        self.patch(shares.qishui_share, "validate_share")
        self.prepare = self.patch(media, "prepare_media", return_value={"pcm": b"synthetic",
                    "duration_seconds": 10.0, "duration_ms": 10000, "is_preview": False})
        self.patch(telemetry, "load_context", return_value=object())
        self.handle = Mock()
        self.handle.wait_started.return_value = {"started_at": NOW.timestamp()}
        self.start_audio = self.patch(audio, "start_playback", return_value=self.handle)
        self.play_action = self.patch(comments.qishui_actions, "_request")
        receipt = {"accepted": True, "user_is_auth": 1, "user_is_login": 1}
        self.start_log = self.patch(telemetry, "send_start", return_value=receipt)
        self.finish_log = self.patch(telemetry, "send_finish", return_value=receipt)
        self.addCleanup(listening._RUNNING.clear)

    def intent(self, suffix="00"):
        return {"request_id": "offline-revoke-intent-" + suffix, "track_id": "424242"}

    def test_social_writes_recheck_switch_after_preflight_and_at_dispatch(self):
        operations = (
            (comments.execute_comment, {"text": "用户明确提供的离线测试文字"}, self.comment, "comment_job"),
            (actions.execute_share_action, {}, self.share_action, "share_action_job"),
            (shares.execute_share, {"selection_id": "b" * 32, "recipient_key": "c" * 32},
             self.share, "share_job"))
        for number, (execute, extra, submit, field) in enumerate(operations):
            for stage, decisions in (("preflight", [True, False]), ("dispatch", [True, True, False])):
                with self.subTest(operation=field, stage=stage):
                    root = self.root / field / stage
                    gate = Mock(side_effect=decisions)
                    out = execute(self.config, {**self.intent(str(number) + stage), **extra},
                                  journal_root=root, execution_allowed=gate)
                    submit.assert_not_called()
                    self.assertTrue(out[field]["status"].endswith("blocked"))
                    self.assertFalse(out[field]["accepted"])
                    self.assertFalse(out[field]["ambiguous"])
                    self.assertEqual(gate.call_count, len(decisions))
                    if stage == "preflight":
                        self.assertEqual(list(root.rglob("reserved-*")), [])

    def test_callback_failure_is_closed_and_does_not_expose_exception(self):
        gate = Mock(side_effect=RuntimeError("private callback diagnostic"))
        out = actions.execute_share_action(self.config, self.intent(), journal_root=self.root,
                                           execution_allowed=gate)
        self.assertEqual(out["share_action_job"]["status"], "share_action_blocked")
        self.assertNotIn("private callback diagnostic", str(out))
        self.share_action.assert_not_called()
        self.tasks.assert_not_called()

    def test_switch_closed_during_media_preparation_never_starts_audio(self):
        enabled = [True]
        prepared = self.prepare.return_value
        def prepare(*args, **kwargs):
            enabled[0] = False
            return prepared
        self.prepare.side_effect = prepare
        out = listening.execute_listening(self.config, self.intent(), journal_root=self.root,
                                         execution_allowed=lambda: enabled[0])
        self.assertEqual(out["listening_job"]["status"], "listening_cancelled")
        for fn in (self.start_audio, self.play_action, self.start_log, self.finish_log):
            fn.assert_not_called()

    def test_switch_close_cancels_waiting_audio_and_never_reports_finish(self):
        waiting = threading.Event()
        stopped = threading.Event()
        result = []
        self.handle.stop.side_effect = stopped.set
        def wait(*, cancel_event, timeout):
            waiting.set()
            if not cancel_event.wait(2):
                raise AssertionError("cancel did not reach the running handle")
            return {"complete": False}
        self.handle.wait.side_effect = wait
        def run():
            result.append(listening.execute_listening(self.config, self.intent(), journal_root=self.root,
                                                      execution_allowed=lambda: True))
        worker = threading.Thread(target=run)
        worker.start()
        try:
            self.assertTrue(waiting.wait(2))
            self.assertEqual(listening.stop_for_config(self.config), {"stopped": 1})
            self.assertTrue(stopped.wait(1))
        finally:
            listening.stop_for_config(self.config)
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(result[0]["listening_job"]["status"], "listening_cancelled")
        self.finish_log.assert_not_called()

    def test_stop_only_affects_the_matching_connection_scope(self):
        current, other = threading.Event(), threading.Event()
        handles = [Mock(), Mock()]
        listening._RUNNING.update({"local-current": {"scope": listening._scope(self.config),
            "cancel": current, "handle": handles[0]}, "local-other": {"scope": "other",
            "cancel": other, "handle": handles[1]}})
        self.assertEqual(listening.stop_for_config(self.config), {"stopped": 1})
        self.assertTrue(current.is_set())
        self.assertFalse(other.is_set())
        handles[0].stop.assert_called_once()
        handles[1].stop.assert_not_called()


if __name__ == "__main__":
    unittest.main()
