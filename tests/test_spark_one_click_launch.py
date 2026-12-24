"""火花续期一键启动：必须先打开浏览器，浏览器就绪后再提交全部续期任务。"""
import copy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication

from app import task_switches
from app.desktop.service_pages import SparkPage


class RecordingApi(QObject):
    """记录请求与回调，由测试手动控制响应时机。"""

    def __init__(self):
        super().__init__()
        self.calls = []

    def get(self, path, callback=None, **kwargs):
        self.calls.append({"method": "GET", "path": path, "body": None,
                           "params": copy.deepcopy(kwargs.get("params")),
                           "callback": callback, "kwargs": kwargs})

    def post(self, path, callback=None, **kwargs):
        self.calls.append({"method": "POST", "path": path, "body": copy.deepcopy(kwargs.get("body")),
                           "params": None, "callback": callback, "kwargs": kwargs})

    def find(self, method, path):
        return [call for call in self.calls if call["method"] == method and call["path"] == path]


class SparkOneClickLaunchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="task_switches_")
        self.addCleanup(tmp.cleanup)
        patcher = patch.object(task_switches, "SWITCHES_PATH", Path(tmp.name) / "task_switches.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.api = RecordingApi()
        self.page = SparkPage(self.api)
        self.addCleanup(self.page.deleteLater)
        self.page._accounts_loaded({"code": 200, "data": {
            "accounts": [{"id": "a1", "name": "主号", "has_cookies": True, "is_active": True}],
            "active_id": "a1", "login_pending": False}})
        self.page._tasks_loaded({"code": 200, "data": {"tasks": [
            {"task_id": "t1", "name": "小明", "time": "08:00", "msg": "早", "send_type": "text"},
            {"task_id": "t2", "name": "小红", "time": "09:00", "msg": "早", "send_type": "text"},
        ]}})

    @staticmethod
    def finish(call, data=None, error=None):
        if error is not None:
            callback = call["kwargs"].get("error")
            if callback:
                callback(error)
        elif call["callback"]:
            call["callback"](data)
        done = call["kwargs"].get("done")
        if done:
            done()

    def start(self):
        result = self.page.start_checkin(["spark"])
        init = self.api.find("GET", "/spark/Api/Init")[-1]
        return result, init

    def test_browser_must_open_before_all_renewals_are_submitted(self):
        result, init = self.start()
        self.assertEqual(result, {"started": [], "pending": ["spark"]})
        self.assertEqual(init["params"], {"account_id": "a1"})
        self.assertFalse(self.api.find("POST", "/spark/Time/runBatch"))
        self.assertEqual(self.page.checkin_start_status(["spark"])["spark"]["state"], "pending")
        self.assertTrue(self.page.checkin_busy())
        self.assertFalse(self.page.run_button.isEnabled())
        # 浏览器尚未就绪时重复启动不会再次发起初始化
        self.assertEqual(self.page.start_checkin(["spark"]), {"started": []})
        self.assertEqual(len(self.api.find("GET", "/spark/Api/Init")), 1)

        self.finish(init, {"code": 200, "data": "Edge 初始化成功，已恢复账号登录态",
                           "initialized": True, "logged_in": True, "account_id": "a1"})
        batch = self.api.find("POST", "/spark/Time/runBatch")
        self.assertEqual(len(batch), 1)
        self.assertEqual(batch[0]["body"], {"task_ids": ["t1", "t2"]})
        self.assertEqual(self.page._selected_tasks(False), ["t1", "t2"])
        # runBatch 尚未确认时仍保持等待，不能提前报告已启动
        self.assertEqual(self.page.checkin_start_status(["spark"])["spark"]["state"], "pending")

        self.finish(batch[0], {"code": 200, "data": "已开始发送，共 2 个任务", "job_id": "job1"})
        self.assertEqual(self.page.checkin_start_status(["spark"])["spark"]["state"], "started")
        self.assertTrue(self.page.checkin_busy())

    def test_browser_initialization_error_never_submits_renewals(self):
        _, init = self.start()
        self.finish(init, error="浏览器驱动启动失败：测试")
        self.assertFalse(self.api.find("POST", "/spark/Time/runBatch"))
        status = self.page.checkin_start_status(["spark"])["spark"]
        self.assertEqual(status["state"], "failed")
        self.assertIn("浏览器驱动启动失败", status["error"])
        self.assertFalse(self.page.checkin_busy())
        self.assertIn("一键签到启动失败", self.page.status.text())
        self.assertTrue(self.page.run_button.isEnabled())
        # 失败后允许再次发起
        result, _ = self.start()
        self.assertEqual(result, {"started": [], "pending": ["spark"]})
        self.assertEqual(len(self.api.find("GET", "/spark/Api/Init")), 2)

    def test_unlogged_in_browser_does_not_submit_renewals(self):
        _, init = self.start()
        self.finish(init, {"code": 200, "data": "Edge 初始化成功，尚未登录，请点「登录账号」完成登录",
                           "initialized": True, "logged_in": False, "account_id": "a1"})
        self.assertFalse(self.api.find("POST", "/spark/Time/runBatch"))
        status = self.page.checkin_start_status(["spark"])["spark"]
        self.assertEqual(status["state"], "failed")
        self.assertIn("登录", status["error"])
        self.assertFalse(self.page.checkin_busy())

    def test_malformed_initialization_response_does_not_submit_renewals(self):
        for payload in ({"code": 200, "data": "ok"}, {"code": 200}, [], None):
            with self.subTest(payload=payload):
                _, init = self.start()
                self.finish(init, payload)
                self.assertFalse(self.api.find("POST", "/spark/Time/runBatch"))
                status = self.page.checkin_start_status(["spark"])["spark"]
                self.assertEqual(status["state"], "failed")
                self.assertFalse(self.page.checkin_busy())

    def test_run_batch_error_marks_launch_failed_without_reporting_started(self):
        _, init = self.start()
        self.finish(init, {"code": 200, "data": "Edge 初始化成功，已恢复账号登录态",
                           "initialized": True, "logged_in": True, "account_id": "a1"})
        batch = self.api.find("POST", "/spark/Time/runBatch")
        self.assertEqual(len(batch), 1)
        self.finish(batch[0], error="自动任务已暂停，请点击火花页面的「恢复自动任务」后再执行")
        status = self.page.checkin_start_status(["spark"])["spark"]
        self.assertEqual(status["state"], "failed")
        self.assertIn("自动任务已暂停", status["error"])
        self.assertFalse(self.page.checkin_busy())
        self.assertFalse(self.page._send_running)
        self.assertIn("一键签到启动失败", self.page.status.text())

    def test_manual_run_is_blocked_while_one_click_opens_browser(self):
        self.start()
        self.page.run_task()
        self.assertFalse(self.api.find("POST", "/spark/Time/runBatch"))


if __name__ == "__main__":
    unittest.main()