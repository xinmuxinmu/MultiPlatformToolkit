"""Shared signin batches expose their owners to each platform's refresh."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtWidgets import QApplication
from app.desktop.simple_platform_pages import SimpleApiTaskPage
from app.desktop.simple_task_pages import SigninSimplePage
from modules.signin import core, routes


class DeferredApi:
    def __init__(self):
        self.requests = []

    def get(self, path, callback=None, **kwargs):
        self.requests.append({"path": path, "callback": callback, **kwargs})

    def take(self, path):
        index = next(i for i, item in enumerate(self.requests) if item["path"] == path)
        return self.requests.pop(index)


class SigninTargetsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = DeferredApi()
        self.page = SigninSimplePage(self.api, target="tieba")
        self.addCleanup(self.page.deleteLater)

    def refresh(self, state, logs=None, error=None):
        self.page.refresh()
        self.api.take("/signin/api/state")["callback"]({
            "config": {"tieba": {"cookie": "test=fake"}}, **state})
        request = self.api.take("/signin/api/logs")
        if error:
            request["error"](error)
        else:
            request["callback"]({"logs": [], "summary": {}, **(logs or {})})

    def test_task_records_only_accepted_batch_and_copies_callers_targets(self):
        task = core.Task()
        self.assertEqual(task.targets, [])
        targets = ["weibo"]
        with patch.object(core.threading, "Thread") as thread:
            self.assertTrue(task.start(targets, {}))
            targets.append("tieba")
            self.assertEqual(task.targets, ["weibo"])
            self.assertEqual(thread.call_args.kwargs["args"][0], ["weibo"])
            self.assertFalse(task.start(["tieba"], {}))
            self.assertEqual(task.targets, ["weibo"])
            task.running = False
            self.assertTrue(task.start(["tieba"], {}))
            self.assertEqual(task.targets, ["tieba"])

    def test_both_routes_return_independent_target_snapshots(self):
        task = core.Task()
        task.running = True
        task.targets = ["weibo"]
        with patch.object(core, "TASK", task), patch.object(core, "load_config", return_value={}):
            state, logs = routes.state(), routes.logs()
        for response in (state, logs):
            self.assertTrue(response["running"])
            self.assertEqual(response["targets"], ["weibo"])
            response["targets"].append("tieba")
        self.assertEqual(task.targets, ["weibo"])

    def test_other_platforms_running_batch_does_not_make_tieba_busy(self):
        self.refresh({"running": True, "targets": ["weibo"]},
                     {"running": True, "targets": ["weibo"]})
        self.assertEqual(self.page.checkin_state(), "ready")
        self.assertFalse(self.page.checkin_busy())
        self.assertTrue(self.page.start_button.isEnabled())

    def test_latest_logs_determine_membership_and_completion(self):
        for state, logs, expected in (
            ({"running": True, "targets": ["weibo"]},
             {"running": True, "targets": ["tieba"]}, True),
            ({"running": True, "targets": ["tieba"]},
             {"running": True, "targets": ["weibo"]}, False),
            ({"running": True, "targets": ["tieba"]},
             {"running": False, "targets": ["tieba"]}, False),
        ):
            with self.subTest(state=state, logs=logs):
                self.refresh(state, logs)
                self.assertEqual(self.page.checkin_busy(), expected)

    def test_logs_failure_uses_state_membership(self):
        for targets, expected in ((["weibo"], False), (["tieba"], True)):
            with self.subTest(targets=targets):
                self.refresh({"running": True, "targets": targets}, error="模拟日志读取失败")
                self.assertEqual(self.page.checkin_busy(), expected)

    def test_legacy_signin_and_other_platform_running_protocols_remain_supported(self):
        self.refresh({"running": True}, {"running": True})
        self.assertTrue(self.page.checkin_busy())
        self.page.target = None
        self.refresh({"running": True, "targets": ["weibo"]},
                     {"running": True, "targets": ["weibo"]})
        self.assertTrue(self.page.checkin_busy())
        self.assertTrue(SimpleApiTaskPage._task_running(
            None, {"running": True}, {"running": False}))


if __name__ == "__main__":
    unittest.main()
