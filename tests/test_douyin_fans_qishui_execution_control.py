"""Offline execution-switch tests; no network, audio, or social actions."""
from copy import deepcopy
from pathlib import Path
import queue
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import core


WRITES = ("qishui-comment", "qishui-share-action", "qishui-share", "qishui-listen")
READS = ("refresh", "import-capture", "qishui-share-prepare",
         "qishui-comment-recheck", "qishui-share-action-recheck",
         "qishui-share-recheck", "qishui-listen-recheck")


class QishuiExecutionControlTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.patch_home = patch.object(core, "HOME", self.home)
        self.patch_home.start()
        self.addCleanup(self.patch_home.stop)
        self.session = self.home / "session.json"
        self.session.write_text("offline-session-content", encoding="utf-8")
        self.config = {**core.DEFAULT_CONFIG, "provider": "qishui", "circle_url": "",
                       "qishui_session_file": str(self.session),
                       "qishui_capture_file": str(self.home / "capture.zip")}
        self.persist()
        self.worker = Mock()
        self.worker.is_alive.return_value = True
        self.worker.jobs = queue.Queue()

    def persist(self, **changes):
        self.config.update(changes)
        core._write_json(self.home / "config.json", self.config)

    def pinned(self):
        return core._effective_config(core.load_config())

    def start(self, action):
        with (patch.object(core, "_WORKER", self.worker), patch.object(core, "_BUSY", False),
              patch("modules.douyin_fans.qishui_jobs.validate_comment_request", return_value={}),
              patch("modules.douyin_fans.qishui_share_jobs.validate_share_request", return_value={}),
              patch("modules.douyin_fans.qishui_share_action_jobs.validate_share_action_request", return_value={}),
              patch("modules.douyin_fans.qishui_listening_jobs.validate_listening_request", return_value={})):
            return core.start(action, payload={})

    def test_default_is_closed_and_only_literal_true_loads_enabled(self):
        self.assertIs(core.DEFAULT_CONFIG["qishui_execution_enabled"], False)
        for value in (False, None, "true", "false", 1, 0, [], {}):
            with self.subTest(value=value):
                self.persist(qishui_execution_enabled=value)
                self.assertIs(core.load_config()["qishui_execution_enabled"], False)
        self.persist(qishui_execution_enabled=True)
        self.assertIs(core.load_config()["qishui_execution_enabled"], True)

    def test_saving_requires_boolean_and_round_trips_boolean(self):
        for value in (None, "true", "false", 1, 0, [], {}):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "布尔值"):
                core.save_config({"qishui_execution_enabled": value})
        for value in (True, False):
            self.assertIs(core.save_config({"qishui_execution_enabled": value})["qishui_execution_enabled"], value)
            self.assertIs(core.load_config()["qishui_execution_enabled"], value)

    def test_busy_can_only_disable_via_switch_without_changing_other_fields(self):
        self.persist(qishui_execution_enabled=True, future_local_setting={"preserve": 1})
        before = deepcopy(self.config)
        with patch.object(core, "_BUSY", True):
            result = core.set_qishui_execution_enabled(False)
            with self.assertRaisesRegex(ValueError, "结束后"):
                core.set_qishui_execution_enabled(True)
            with self.assertRaisesRegex(ValueError, "结束后"):
                core.save_config({"qishui_execution_enabled": False, "qishui_artist_id": "99"})
        expected = {**before, "qishui_execution_enabled": False}
        self.assertEqual(core._read_json(self.home / "config.json", {}), expected)
        self.assertIs(result["enabled"], False)

    def test_disabling_stops_matching_playback_outside_the_core_lock(self):
        self.persist(qishui_execution_enabled=True)
        lock = threading.Lock()

        def stop(config):
            self.assertTrue(lock.acquire(blocking=False))
            lock.release()
            self.assertFalse(core.load_config()["qishui_execution_enabled"])
            self.assertEqual(config["_session_scope"], self.pinned()["_session_scope"])
            return {"stopped": 2}

        with (patch.object(core, "_LOCK", lock),
              patch("modules.douyin_fans.qishui_listening_jobs.stop_for_config", side_effect=stop)):
            result = core.set_qishui_execution_enabled(False)
        self.assertEqual(result["stopped"], 2)
        self.assertTrue(result["stop_confirmed"])
        self.assertNotIn("request_id", result)

    def test_stop_failure_keeps_execution_disabled_without_private_error(self):
        self.persist(qishui_execution_enabled=True)
        with patch("modules.douyin_fans.qishui_listening_jobs.stop_for_config",
                   side_effect=RuntimeError("PRIVATE_PLAYBACK_DETAILS")):
            result = core.set_qishui_execution_enabled(False)
        self.assertFalse(core.load_config()["qishui_execution_enabled"])
        self.assertFalse(result["stop_confirmed"])
        self.assertEqual(result["stopped"], 0)
        self.assertNotIn("PRIVATE_PLAYBACK_DETAILS", str(result))

    def test_douyin_mode_disable_does_not_read_accounts_or_stop_qishui(self):
        self.persist(provider="douyin", qishui_execution_enabled=True)
        with (patch.object(core, "shared_accounts", side_effect=AssertionError("Douyin read")),
              patch("modules.douyin_fans.qishui_listening_jobs.stop_for_config") as stop):
            result = core.set_qishui_execution_enabled(False)
        stop.assert_not_called()
        self.assertFalse(result["enabled"])

    def test_switch_setter_rejects_non_boolean_without_modification(self):
        before = (self.home / "config.json").read_bytes()
        for value in (None, "true", "false", 1, 0):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "布尔值"):
                core.set_qishui_execution_enabled(value)
        self.assertEqual(before, (self.home / "config.json").read_bytes())

    def test_state_exposes_current_switch_and_supported_capability(self):
        # The independent circle check-in reports its availability from the
        # shared Douyin login state; no account metadata is exposed here.
        for enabled in (False, True):
            core.set_qishui_execution_enabled(enabled)
            with patch.object(core, "shared_accounts", return_value={"active": "", "accounts": []}):
                state = core.state()
            self.assertIs(state["qishui"]["execution_enabled"], enabled)
            self.assertIs(state["qishui"]["capabilities"]["execution_control"], True)

    def test_new_writes_are_rejected_before_queue_when_disabled(self):
        for action in WRITES:
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, "执行开关已关闭"):
                self.start(action)
        self.assertTrue(self.worker.jobs.empty())

    def test_enabled_new_writes_are_queued_with_bound_switch_and_session(self):
        self.persist(qishui_execution_enabled=True)
        for action in WRITES:
            with self.subTest(action=action):
                self.assertTrue(self.start(action)["started"])
                selected_action, config, _ = self.worker.jobs.get_nowait()
                self.assertEqual(selected_action, action)
                self.assertIs(config["qishui_execution_enabled"], True)
                self.assertTrue(core.qishui_execution_allowed(config))

    def test_read_only_actions_can_queue_with_execution_disabled(self):
        for action in READS:
            with self.subTest(action=action):
                self.assertTrue(self.start(action)["started"])
                self.assertEqual(self.worker.jobs.get_nowait()[0], action)

    def test_switch_is_rechecked_inside_queue_lock(self):
        self.persist(qishui_execution_enabled=True)
        with patch.object(core, "qishui_execution_allowed", return_value=False):
            with self.assertRaisesRegex(ValueError, "未加入执行队列"):
                self.start("qishui-comment")
        self.assertTrue(self.worker.jobs.empty())

    def test_worker_does_not_start_queued_write_after_switch_is_closed(self):
        self.persist(qishui_execution_enabled=True)
        pinned = self.pinned()
        core.set_qishui_execution_enabled(False)
        worker = core.BrowserWorker()
        with patch.object(core, "_perform_qishui") as perform:
            for action in WRITES:
                with self.subTest(action=action):
                    self.assertEqual(worker._perform(None, action, pinned, {})["status"], "execution_disabled")
        perform.assert_not_called()

    def test_worker_read_only_routing_does_not_require_enabled_switch(self):
        worker = core.BrowserWorker()
        with patch.object(core, "_perform_qishui", return_value={"status": "read_only"}) as perform:
            for action in READS:
                self.assertEqual(worker._perform(None, action, self.pinned(), {})["status"], "read_only")
        self.assertEqual(perform.call_count, len(READS))

    def test_dispatch_callback_rejects_target_session_or_mode_drift(self):
        self.persist(qishui_execution_enabled=True)
        pinned = self.pinned()
        self.assertTrue(core.qishui_execution_allowed(pinned))
        for field, replacement in (("qishui_artist_id", "77"), ("qishui_anchor_uid", "88"),
                                   ("qishui_room_id", "99"), ("qishui_session_file", "other.json"),
                                   ("provider", "douyin")):
            previous = self.config[field]
            self.persist(**{field: replacement})
            self.assertFalse(core.qishui_execution_allowed(pinned))
            self.persist(**{field: previous})
        self.session.write_text("different-session", encoding="utf-8")
        self.assertFalse(core.qishui_execution_allowed(pinned))
        self.assertFalse(core.qishui_execution_allowed(None))

    def test_stop_does_not_depend_on_execution_switch(self):
        with patch("modules.douyin_fans.qishui_listening_jobs.request_stop", return_value={"ok": True}) as stop:
            self.assertEqual(core.stop_qishui_listening({"request_id": "explicit"}), {"ok": True})
        stop.assert_called_once_with({"request_id": "explicit"})


if __name__ == "__main__":
    unittest.main()
