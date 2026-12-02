"""Amap local state, serialization and public route boundary checks."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.amap import core, routes
from modules.amap.activity import AmapError, builtin_context, normalize_activity

SECRET = "test-private-session-token-device-coordinate"


class AmapCoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "state"
        self.client = Mock()
        self.client.read.return_value = normalize_activity({"actName": "公开测试活动", "isLogin": False})
        self.service = core.AmapService(self.home, client=self.client)

    def test_refresh_persists_snapshot_and_restart_does_not_requery_or_change_daren(self):
        initial = self.service.state()
        value = self.service.refresh()
        self.client.read.assert_called_once_with(builtin_context())
        self.assertEqual(value["tasks"], initial["tasks"])
        self.assertFalse(value["connection"]["is_login"])
        self.assertEqual(value["activity"]["name"], "公开测试活动")
        restarted = core.AmapService(self.home, client=self.client)
        self.assertEqual(restarted.state(), value)
        self.assertEqual(self.client.read.call_count, 1)

    def test_ugc_login_is_not_a_daren_connection(self):
        self.client.read.return_value = normalize_activity({
            "isLogin": True, "actData": {"common": {"roundList": [{"stepList": [
                {"stepName": "独立活动", "status": 1, "finishedNum": 1, "totalNeedNum": 1}]}]}}})
        value = self.service.refresh()
        self.assertTrue(value["activity"]["is_login"])
        self.assertFalse(value["connection"]["is_login"])
        self.assertTrue(all(item["progress"] is None for item in value["tasks"]))
        self.assertFalse(value["capabilities"]["automatic_task_execution"])

    def test_failure_retains_observation_and_is_sanitized_then_recovers(self):
        previous = self.service.refresh()["activity"]
        self.client.read.side_effect = AmapError(SECRET)
        with self.assertRaises(core.ActivityReadError) as error:
            self.service.refresh()
        self.assertNotIn(SECRET, str(error.exception))
        current = self.service.state()["activity"]
        self.assertTrue(current["stale"])
        self.assertEqual(current["observed_at"], previous["observed_at"])
        self.assertEqual(current["name"], previous["name"])
        self.assertNotIn(SECRET, self.service.path.read_text(encoding="utf-8"))
        self.client.read.side_effect = None
        self.assertFalse(self.service.refresh()["activity"]["stale"])

    def test_failed_first_read_creates_no_activity_or_capture_requirement(self):
        self.client.read.side_effect = AmapError(SECRET)
        with self.assertRaises(core.ActivityReadError):
            self.service.refresh()
        self.assertEqual(self.service.state()["activity"], {})
        self.client.read.assert_called_once_with(builtin_context())
        self.assertTrue(self.service.state()["capabilities"]["activity_read"])
        self.assertFalse(self.service.path.exists())

    def test_operations_serialize_during_real_inflight_refresh(self):
        started, release = threading.Event(), threading.Event()
        snapshot = deepcopy(self.client.read.return_value)
        def waiting(_context):
            started.set()
            if not release.wait(3):
                raise RuntimeError("test release timeout")
            return snapshot
        self.client.read.side_effect = waiting
        errors = []
        def refresh():
            try:
                self.service.refresh()
            except Exception as error:
                errors.append(error)
        worker = threading.Thread(target=refresh)
        worker.start()
        try:
            self.assertTrue(started.wait(3))
            with self.assertRaises(core.BusyError):
                self.service.refresh()
            self.assertTrue(self.service.state()["ok"])
        finally:
            release.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(self.service.state()["activity"], snapshot)

    def test_failed_atomic_replace_keeps_original_and_cleans_temp(self):
        self.service.refresh()
        previous = self.service.path.read_bytes()
        with patch.object(core.os, "replace", side_effect=OSError(SECRET)):
            with self.assertRaises(AmapError) as error:
                self.service.refresh()
        self.assertNotIn(SECRET, str(error.exception))
        self.assertEqual(self.service.path.read_bytes(), previous)
        self.assertEqual(list(self.home.glob(".amap-*.tmp")), [])

    def test_corrupt_or_unsupported_state_reports_fixed_message(self):
        self.home.mkdir()
        for value in (SECRET, "[]", '{}', '{"version":true}',
                      '{"version":99}', '{"version":2,"activity":[]}'):
            self.service.path.write_text(value, encoding="utf-8")
            with self.assertRaises(AmapError) as error:
                self.service.state()
            self.assertNotIn(SECRET, str(error.exception))

    def test_state_size_limit_is_applied_before_deserialization(self):
        self.home.mkdir()
        self.service.path.write_text(json.dumps({"version": 2, "activity": {"x": SECRET}}), encoding="utf-8")
        with patch.object(core, "MAX_STATE_BYTES", 16):
            with self.assertRaises(AmapError) as error:
                self.service.state()
        self.assertNotIn(SECRET, str(error.exception))


class AmapRouteTests(unittest.TestCase):
    def setUp(self):
        self.service = Mock()
        self.service.state.return_value = {"ok": True, "activity": {}}
        self.service.refresh.return_value = {"ok": True, "activity": {"name": "活动"}}
        self.patcher = patch.object(core, "SERVICE", self.service)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_state_and_explicit_refresh_only(self):
        self.assertEqual(self.client.get("/amap/api/state").json(), self.service.state.return_value)
        self.service.refresh.assert_not_called()
        self.assertEqual(self.client.post("/amap/api/refresh", json={}).status_code, 200)
        self.service.refresh.assert_called_once_with()
        self.assertEqual(self.client.post("/amap/api/run", json={}).status_code, 404)

    def test_non_object_or_missing_body_never_refreshes(self):
        for body in ([], None, "text", 7, False):
            with self.subTest(body=body):
                response = self.client.post("/amap/api/refresh", json=body)
                self.assertGreaterEqual(response.status_code, 400)
        self.assertGreaterEqual(self.client.post("/amap/api/refresh").status_code, 400)
        self.service.refresh.assert_not_called()

    def test_fixed_errors_and_busy_status(self):
        for error, status in ((core.BusyError("正在处理"), 409),
                              (core.ActivityReadError("读取失败"), 502),
                              (AmapError("配置无效"), 400), (RuntimeError(SECRET), 500)):
            self.service.refresh.side_effect = error
            result = self.client.post("/amap/api/refresh", json={})
            self.assertEqual(result.status_code, status)
            self.assertNotIn(SECRET, result.text)


if __name__ == "__main__":
    unittest.main()
