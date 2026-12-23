"""Offline checks for explicit restarts through the compact fan-task page."""
from copy import deepcopy
import os
from pathlib import Path
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtWidgets import QApplication
from app.desktop.simple_platform_pages import DouyinFansSimplePage
from test_platform_tasks_page import DeferredApi


PREFIX = "/douyin-fans/api"


def state(*, running=False):
    return {"config": {"provider": "qishui"}, "running": running,
        "qishui": {"session_configured": True,
            "connection": {"stage": "configured", "session_configured": True}},
        "circle_checkin": {}, "last_result": {}, "http_probe": {}}


class QishuiCompactRestartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = DeferredApi()
        self.page = DouyinFansSimplePage(self.api)
        self.page._known_provider = "qishui"
        self.addCleanup(self.page.deleteLater)
        self.page._apply_state(state())

    def start_to_music(self):
        self.assertTrue(self.page.start())
        self.api.complete_post(PREFIX + "/checkin", {"ok": True, "started": True})
        self.api.complete_get(PREFIX + "/state", deepcopy(self.page._state))
        return self.api.posts[-1]["kwargs"]["body"]["request_id"]

    def finish(self, request_id, status, *, running=False):
        value = state(running=running)
        value["qishui"]["run_job"] = {"request_id": request_id, "status": status,
            "share_completed": 1, "share_total": 2, "task_complete": False}
        self.page._apply_state(value)

    def test_explicit_start_after_observed_terminal_run_rechecks_remaining_tasks(self):
        current_id = self.start_to_music()
        for status in ("run_blocked", "run_unconfirmed", "run_stopped", "run_complete"):
            with self.subTest(status=status):
                self.api.complete_post(PREFIX + "/qishui-run", {"ok": True, "started": True})
                self.api.gets.clear()
                self.finish(current_id, status)
                self.assertIn("1/2", self.page.result_view.toPlainText())
                next_id = self.start_to_music()
                self.assertNotEqual(next_id, current_id)
                current_id = next_id

    def test_lost_start_response_reuses_the_original_request(self):
        current_id = self.start_to_music()
        self.api.fail_post(PREFIX + "/qishui-run", "synthetic lost response")
        self.assertEqual(self.start_to_music(), current_id)

    def test_unrelated_terminal_result_cannot_replace_unknown_request(self):
        current_id = self.start_to_music()
        self.api.fail_post(PREFIX + "/qishui-run", "synthetic lost response")
        self.finish("different-terminal-request", "run_blocked")
        self.assertEqual(self.start_to_music(), current_id)

    def test_active_run_blocks_another_start(self):
        current_id = self.start_to_music()
        self.api.complete_post(PREFIX + "/qishui-run", {"ok": True, "started": True})
        self.api.gets.clear()
        self.finish(current_id, "run_running", running=True)
        before = len(self.api.posts)
        self.assertFalse(self.page.start())
        self.assertEqual(len(self.api.posts), before)
        self.assertEqual(self.page._run_request_id, current_id)


if __name__ == "__main__":
    unittest.main()
