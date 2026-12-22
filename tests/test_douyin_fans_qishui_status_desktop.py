"""Offline regressions for current task access versus retained task records."""
from copy import deepcopy
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from app.desktop.fans_page import FansPage
from test_douyin_fans_qishui_access_desktop import FakeApi, state

OLD = "2026-11-30T13:54:00+08:00"
NEW = "2026-11-30T17:07:00+08:00"


class QishuiStatusDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = FakeApi(state())
        self.page = FansPage(self.api)
        self.page.refresh()
        self.api.calls.clear()

    def tearDown(self):
        self.page.close()
        self.page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.application.processEvents()

    def load(self, value):
        self.api.value = deepcopy(value)
        self.page._state_loaded(deepcopy(value), True)
        self.api.calls.clear()

    def failed_state(self, status="login_required", message="官方任务接口已明确返回未登录。"):
        value = state()
        value["last_observed_at"] = OLD
        value["http_probe"] = {"checked_at": NEW, "message": message}
        value["qishui"].update(observed_at=OLD, stale=True,
            task_access={"status": status, "checked_at": NEW, "message": message})
        return value

    def test_latest_failure_precedes_old_success_and_old_action_records(self):
        value = self.failed_state()
        value["last_result"] = {"message": "旧评论回执尚未确认。",
            "comment_job": {"status": "comment_ambiguous", "observed_date": "2026-11-30"}}
        value["qishui"]["run_job"] = {"message": "旧执行已停止。",
            "status": "run_stopped", "observed_date": "2026-11-30"}
        self.load(value)
        for text in (self.page.status.text(), self.page.execution_status.text()):
            self.assertTrue(text.startswith("最近任务检查：" + NEW))
            self.assertIn("任务未登录", text)
            self.assertIn("上次成功读取：" + OLD, text)
            self.assertIn("上次操作记录：", text)
            self.assertIn("上次执行记录：", text)
            self.assertLess(text.index(NEW), text.index(OLD))
            self.assertNotIn("最近同步：", text)
        self.assertTrue(self.page.qishui_run_result.text().startswith("最近任务检查：" + NEW))
        self.assertTrue(self.page.qishui_run_start.isEnabled())
        self.assertEqual(self.api.calls, [])

    def test_failed_access_keeps_old_completed_numeric_record_and_its_time(self):
        value = self.failed_state()
        value["tasks"][0].update(status="已完成", observed_at=OLD,
            progress={"completed_num": 1200, "total_num": 1200})
        self.load(value)
        row = self.page.tasks.topLevelItem(0)
        self.assertIn("已完成", row.text(1))
        self.assertIn("1200 / 1200", row.text(1))
        self.assertIn("上次记录", row.text(1))
        self.assertIn(OLD, row.toolTip(1))
        self.page.tasks.setCurrentItem(row)
        details = self.page.details.toPlainText()
        self.assertIn("任务进度：1200 / 1200", details)
        self.assertIn("上次记录时间：" + OLD, details)
        self.assertIn("当前状态待复查", details)

    def test_legacy_network_failure_stays_unconfirmed_without_inventing_logout(self):
        value = self.failed_state(message="网络请求超时，本次未取得官方响应。")
        value["qishui"].pop("task_access")
        self.load(value)
        for text in (self.page.status.text(), self.page.details.toPlainText()):
            self.assertIn(NEW, text)
            self.assertIn("尚未确认", text)
            self.assertIn("网络请求超时", text)
            self.assertNotIn("任务未登录", text)
            self.assertNotIn("会话已过期", text)
        self.assertTrue(self.page.qishui_run_start.isEnabled())

    def test_new_access_status_is_authoritative_over_stale_probe_text(self):
        value = self.failed_state()
        value["qishui"]["task_access"] = {"status": "unconfirmed", "checked_at": NEW,
            "message": "任务状态暂时无法确认。"}
        self.load(value)
        self.assertIn("任务状态尚未确认", self.page.execution_status.text())
        self.assertNotIn("任务未登录", self.page.execution_status.text())

    def test_session_configuration_is_not_shown_as_a_confirmed_login(self):
        self.load(state())
        details = self.page.details.toPlainText()
        self.assertIn("账号连接：已配置，登录状态尚未确认", details)
        self.assertIn("任务状态：尚未确认", details)
        self.assertNotIn("账号已连接", details)

    def test_pc_connection_and_task_login_are_distinct_in_details(self):
        value = self.failed_state(status="pc_only", message="PC扫码尚未接通原生任务。")
        value["qishui"]["connection"] = {"stage": "pc_connected",
            "session_kind": "pc", "connected": True, "tasks_available": False,
            "checked_at": NEW}
        self.load(value)
        details = self.page.details.toPlainText()
        self.assertIn("账号连接：PC账号已连接", details)
        self.assertIn("任务状态：仅PC账号已连接，原生任务不可用", details)
        self.assertNotIn("原生任务可用", self.page.execution_status.text())
        self.assertTrue(self.page.qishui_run_start.isEnabled())

    def test_run_feedback_is_cleared_when_job_disappears_or_scope_changes(self):
        value = state()
        value["qishui"]["run_job"] = {"message": "旧执行说明。"}
        self.load(value)
        self.assertIn("旧执行说明", self.page.qishui_run_result.text())
        self.load(state())
        self.assertEqual(self.page.qishui_run_result.text(), "")
        self.load(value)
        changed = state()
        changed["config"]["qishui_session_file"] = "C:/offline/another.json"
        self.load(changed)
        self.assertEqual(self.page.qishui_run_result.text(), "")

    def test_login_callback_uses_pc_receipt_until_async_state_reports_task_failure(self):
        pending = []
        def defer(path, callback=None, **kwargs):
            pending.append((callback, kwargs))
        with patch.object(self.api, "get", side_effect=defer):
            self.page._qishui_login_saved({"connected": True, "stage": "pc_connected",
                "tasks_available": False})
        self.assertIn("PC账号已连接", self.page.execution_status.text())
        self.assertIn("原生任务尚未接通", self.page.execution_status.text())
        current = self.failed_state()
        pending[0][0](current)
        self.assertTrue(self.page.execution_status.text().startswith("最近任务检查：" + NEW))
        self.assertIn("任务未登录", self.page.execution_status.text())
        self.assertNotIn("原生任务会话已通过检查", self.page.execution_status.text())

    def test_login_callback_reads_native_access_from_saved_state(self):
        value = state()
        value["qishui"].update(connection={"connected": True, "stage": "connected",
            "tasks_available": True, "session_kind": "native", "checked_at": NEW},
            task_access={"status": "available", "checked_at": NEW, "message": "已读取今日任务。"})
        self.api.value = value
        self.page._qishui_login_saved({"stage": "success", "session_saved": True})
        self.assertIn("原生任务可用", self.page.execution_status.text())
        self.assertIn(NEW, self.page.execution_status.text())
        self.assertIn("账号连接：原生账号会话已连接", self.page.details.toPlainText())
        self.assertEqual([row for row in self.api.calls if row[0] == "POST"], [])

    def test_failed_login_readback_never_claims_a_verified_native_session(self):
        with patch.object(self.api, "get", side_effect=RuntimeError("private transport detail")):
            self.page._qishui_login_saved({"stage": "success", "session_saved": True})
        self.assertIn("任务状态读取未确认", self.page.execution_status.text())
        self.assertNotIn("原生任务会话已通过检查", self.page.execution_status.text())
        self.assertNotIn("private", self.page.execution_status.text())


if __name__ == "__main__":
    unittest.main()
