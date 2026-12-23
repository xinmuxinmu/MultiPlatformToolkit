"""Paused Spark jobs can be resumed from their native page without sending."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtWidgets import QApplication

from app.desktop.service_pages import SparkPage


class SparkResumeDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = Mock()
        self.api.headers = {}
        self.page = SparkPage(self.api)
        self.addCleanup(self.page.deleteLater)

    @staticmethod
    def finish(request, data=None, error=None):
        args, kwargs = request
        if error is not None:
            kwargs["error"](error)
        elif len(args) > 1 and args[1] is not None:
            args[1](data)
        if kwargs.get("done"):
            kwargs["done"]()

    def load_risk(self, paused=True, reason="连续失败，最近错误 status_code=8610"):
        self.page.refresh_risk_status()
        request = self.api.get.call_args
        self.assertEqual(request.args[0], "/spark/Api/GetRiskStatus")
        self.finish(request, {"code": 200, "data": {"paused": paused, "pause_reason": reason}})

    def test_recovery_entry_is_visible_but_does_not_resume_unknown_or_active_state(self):
        self.page.resize(880, 560)
        self.page.show()
        self.application.processEvents()
        self.assertTrue(self.page.resume_button.isVisible())
        self.assertEqual(self.page.resume_button.text(), "恢复自动任务")
        self.assertFalse(self.page.resume_button.isEnabled())
        self.page.resume_risk()
        self.api.post.assert_not_called()

        self.load_risk(paused=False, reason="")
        self.assertFalse(self.page.resume_button.isEnabled())
        self.page.resume_risk()
        self.api.post.assert_not_called()
        self.page.close()

    def test_refresh_reads_pause_reason_and_keeps_entry_visible_on_every_tab(self):
        self.page.refresh()
        requests = [request for request in self.api.get.call_args_list
                    if request.args[0] == "/spark/Api/GetRiskStatus"]
        self.assertEqual(len(requests), 1)
        self.assertTrue(requests[0].kwargs.get("quiet"))
        self.finish(requests[0], {"code": 200, "data": {
            "paused": True, "pause_reason": "连续失败 8 次，最近错误 status_code=8610"}})
        self.assertIn("8610", self.page.risk_status.text())
        self.assertTrue(self.page.resume_button.isEnabled())
        self.page.resize(880, 560)
        self.page.show()
        for index in range(self.page.tabs.count()):
            self.page.tabs.setCurrentIndex(index)
            self.application.processEvents()
            self.assertTrue(self.page.resume_button.isVisible())
        self.api.post.assert_not_called()
        self.page.close()

    def test_resume_only_resets_pause_and_preserves_selected_tasks(self):
        self.page._tasks_loaded({"data": {"tasks": [
            {"task_id": "first", "name": "甲"},
            {"task_id": "second", "name": "乙"}]}})
        self.page.tasks.topLevelItem(1).setSelected(False)
        selected = self.page._selected_tasks(False)
        self.load_risk()
        self.api.reset_mock()

        self.page.resume_button.click()
        self.assertFalse(self.page.resume_button.isEnabled())
        self.page.resume_risk()
        self.api.post.assert_called_once()
        request = self.api.post.call_args
        self.assertEqual(request.args[0], "/spark/Api/ResumeRisk")
        self.finish(request, {"code": 200, "data": "风控状态已恢复，自动任务可继续运行"})
        risk_requests = [entry for entry in self.api.get.call_args_list
                         if entry.args[0] == "/spark/Api/GetRiskStatus"]
        self.assertEqual(len(risk_requests), 1)
        self.finish(risk_requests[0], {"code": 200, "data": {"paused": False, "pause_reason": ""}})
        self.assertFalse(self.page.resume_button.isEnabled())
        self.assertEqual(self.page._selected_tasks(False), selected)
        self.assertEqual([entry.args[0] for entry in self.api.post.call_args_list],
                         ["/spark/Api/ResumeRisk"])
        self.assertFalse(self.page._send_running)

    def test_failed_resume_keeps_pause_and_allows_retry(self):
        self.load_risk()
        self.page.resume_risk()
        self.finish(self.api.post.call_args, error="恢复失败：服务连接中断")
        self.assertTrue(self.page._risk_paused)
        self.assertTrue(self.page.resume_button.isEnabled())
        text = self.page.risk_status.text() + self.page.status.text()
        self.assertIn("服务连接中断", text)
        self.page.resume_risk()
        self.assertEqual(self.api.post.call_count, 2)

    def test_pause_status_request_does_not_overlap_or_claim_success_on_error(self):
        self.page.refresh_risk_status()
        request = self.api.get.call_args
        self.page.refresh_risk_status()
        self.api.get.assert_called_once()
        self.finish(request, error="读取失败：服务不可用")
        self.assertIsNone(self.page._risk_paused)
        self.assertFalse(self.page.resume_button.isEnabled())
        self.assertIn("服务不可用", self.page.risk_status.text())
        self.api.post.assert_not_called()
        self.page.refresh_risk_status()
        self.assertEqual(self.api.get.call_count, 2)

    def test_malformed_status_never_enables_resume_or_claims_active_state(self):
        for payload in ({}, {"paused": "false"}, {"paused": 1}, [], None):
            with self.subTest(payload=payload):
                self.load_risk()
                self.assertTrue(self.page.resume_button.isEnabled())
                self.page.refresh_risk_status()
                self.finish(self.api.get.call_args, {"code": 200, "data": payload})
                self.assertIsNone(self.page._risk_paused)
                self.assertFalse(self.page.resume_button.isEnabled())
                self.assertIn("响应格式无效", self.page.risk_status.text())
                self.page.resume_risk()
                self.api.post.assert_not_called()

    def test_resume_is_blocked_during_browser_batch_or_send_work(self):
        self.load_risk()
        for flag in ("_browser_busy", "_batch_busy", "_send_running"):
            with self.subTest(flag=flag):
                setattr(self.page, flag, True)
                self.page._set_browser_busy(self.page._browser_busy)
                self.assertFalse(self.page.resume_button.isEnabled())
                self.page.resume_risk()
                self.api.post.assert_not_called()
                setattr(self.page, flag, False)
                self.page._set_browser_busy(False)

    def test_send_error_and_batch_completion_refresh_pause_status(self):
        with patch.object(self.page, "refresh_risk_status") as refresh_risk:
            self.page._send_error("自动任务已暂停")
            refresh_risk.assert_called_once()
            refresh_risk.reset_mock()
            self.page._send_running = True
            self.page._progress_loaded({"data": {"running": False, "total": 1, "done": 1}})
            refresh_risk.assert_called_once()

    def test_poll_reads_pause_status_without_resuming_or_sending(self):
        self.page._loaded = True
        self.page._poll_at = 0
        self.page.poll()
        paths = [entry.args[0] for entry in self.api.get.call_args_list]
        self.assertIn("/spark/Api/GetRiskStatus", paths)
        self.assertIn("/spark/Time/progress", paths)
        self.api.post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
