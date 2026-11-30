"""HTTP contracts for the execution switch and credential connection UI."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import core, routes, qishui_login


class QishuiAccessRouteTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)

    def test_execution_endpoint_forwards_only_a_strict_boolean(self):
        with patch.object(core, "set_qishui_execution_enabled", return_value={"ok": True}) as setter:
            for value in (True, False):
                self.assertTrue(self.client.post("/douyin-fans/api/qishui-execution",
                                                json={"enabled": value}).json()["ok"])
                setter.assert_called_with(value)
            count = setter.call_count
            for body in ({}, {"enabled": 1}, {"enabled": "false"}, {"enabled": None},
                         {"enabled": True, "provider": "qishui"}):
                self.assertEqual(self.client.post("/douyin-fans/api/qishui-execution", json=body).status_code, 400)
            self.assertEqual(setter.call_count, count)

    def test_execution_busy_error_is_reported_without_queueing(self):
        with patch.object(core, "set_qishui_execution_enabled", side_effect=ValueError("正在执行任务。")), \
             patch.object(core, "start") as start:
            response = self.client.post("/douyin-fans/api/qishui-execution", json={"enabled": True})
            self.assertEqual(response.status_code, 400)
            self.assertFalse(response.json()["ok"])
            start.assert_not_called()

    def test_status_get_only_calls_the_local_connection_status(self):
        with patch.object(qishui_login, "status", return_value={"ok": True, "connected": False}) as status, \
             patch.object(qishui_login, "verify") as verify:
            response = self.client.get("/douyin-fans/api/qishui-login/status")
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.json()["connected"])
            status.assert_called_once_with()
            verify.assert_not_called()

    def test_connect_forwards_explicit_file_selection_without_task_execution(self):
        with patch.object(qishui_login, "connect", return_value={"ok": True}) as connect, \
             patch.object(core, "start") as start:
            for body in ({"session_file": "C:/offline/session.json"},
                         {"capture_file": "C:/offline/capture.zip"}):
                self.assertTrue(self.client.post("/douyin-fans/api/qishui-login/connect", json=body).json()["ok"])
                connect.assert_called_with(body)
            start.assert_not_called()

    def test_verify_and_disconnect_accept_only_an_empty_object(self):
        for action in ("verify", "disconnect"):
            with self.subTest(action=action), patch.object(qishui_login, action, return_value={"ok": True}) as operation:
                endpoint = "/douyin-fans/api/qishui-login/" + action
                self.assertTrue(self.client.post(endpoint, json={}).json()["ok"])
                operation.assert_called_once_with()
                self.assertEqual(self.client.post(endpoint, json={"url": "https://invalid.example"}).status_code, 400)
                operation.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
