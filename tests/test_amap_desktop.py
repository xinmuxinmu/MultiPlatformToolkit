"""Offline native-page coverage for Amap references and anonymous activity data."""
from copy import deepcopy
import os
from pathlib import Path
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QLabel, QPushButton
from app.desktop.amap_page import AmapPage


def state():
    return {
        "ok": True, "connection": {"label": "官方活动可读取", "message": "达人账号尚未登录。", "is_login": False},
        "tasks": [{"id": "review", "title": "写真实评价", "progress": None, "status": "未同步",
                   "reason": "截图参考次数 8；进度尚未核验。", "source": "screenshot_reference", "can_execute": False}],
        "activity": {"name": "官方活动", "observed_at": "2026-12-02T10:00:00+08:00",
                     "source": "official_http_snapshot", "is_login": False,
                     "task_data_available": False, "tasks": []},
        "integration": {"mode": "builtin", "capture_required": False,
                        "activity_name": "写评打车阶梯活动", "account_login_available": False},
        "capabilities": {"activity_read": True, "automatic_task_execution": False},
    }


class FakeApi:
    def __init__(self):
        self.value, self.calls, self.pending = state(), [], None
        self.defer, self.fail, self.raise_now = False, False, False

    def call(self, method, path, callback=None, *, body=None, done=None, error=None, **_):
        self.calls.append((method, path, deepcopy(body)))
        if self.raise_now:
            raise ValueError("private-secret-value")
        self.pending = (callback, done, error)
        if not self.defer:
            self.finish()

    def finish(self):
        callback, done, error = self.pending
        self.pending = None
        if self.fail:
            if error:
                error("private-secret-value")
        elif callback:
            callback(deepcopy(self.value))
        if done:
            done()

    def get(self, path, callback=None, **kwargs):
        self.call("GET", path, callback, **kwargs)

    def post(self, path, callback=None, **kwargs):
        self.call("POST", path, callback, **kwargs)


class AmapDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = FakeApi()
        self.page = AmapPage(self.api)

    def tearDown(self):
        self.page.close()
        self.page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def test_activation_and_local_refresh_only_read_local_state(self):
        self.assertEqual(self.api.calls, [])
        self.page.on_activate()
        self.page.refresh()
        self.assertEqual(self.api.calls, [("GET", "/amap/api/state", None)] * 2)

    def test_reference_progress_is_unknown_and_activity_is_separate(self):
        self.page.refresh()
        item = self.page.tasks.topLevelItem(0)
        self.assertEqual(item.text(1), "—（未同步）")
        self.assertEqual(item.text(3), "截图参考")
        self.assertNotIn("0 / 8", item.text(1))
        self.assertEqual(self.page.connection_label.text(), "账号状态：未登录")
        self.assertEqual(self.page.activity_name.text(), "官方活动")
        self.assertIn("官方活动接口记录", self.page.activity_source.text())
        self.assertIn("不代表账号登录", self.page.activity_notice.text())
        self.assertIn("匿名活动资料", self.page.activity_tasks_notice.text())
        self.assertTrue(self.page.activity_tasks.isHidden())
        self.assertFalse(any("执行" in b.text() for b in self.page.findChildren(QPushButton)))

    def test_ugc_activity_tasks_have_their_own_table_and_do_not_change_daren_login(self):
        self.api.value["activity"].update(is_login=True, task_data_available=True, tasks=[{
            "title": "独立活动评价", "progress": {"current": 1, "total": 2}, "status": "待完成",
            "source": "official_ugc_activity", "can_execute": False,
            "reason": "仅为当前 UGC 活动任务。",
        }])
        self.page.refresh()
        self.assertEqual(self.page.tasks.topLevelItemCount(), 1)
        self.assertEqual(self.page.tasks.topLevelItem(0).text(0), "写真实评价")
        self.assertEqual(self.page.tasks.topLevelItem(0).text(1), "—（未同步）")
        item = self.page.activity_tasks.topLevelItem(0)
        self.assertEqual(item.text(0), "独立活动评价")
        self.assertEqual(item.text(1), "1 / 2")
        self.assertEqual(item.text(3), "独立 UGC 活动任务")
        self.assertIn("不计入高德达人任务", self.page.activity_tasks_notice.text())
        self.assertEqual(self.page.connection_label.text(), "账号状态：未登录")

    def test_anonymous_activity_does_not_display_unavailable_task_progress(self):
        self.api.value["activity"]["tasks"] = [{"title": "不应显示", "progress": {"current": 8, "total": 8}}]
        self.page.refresh()
        self.assertEqual(self.page.activity_tasks.topLevelItemCount(), 0)
        self.assertTrue(self.page.activity_tasks.isHidden())
        self.assertEqual(self.page.tasks.topLevelItem(0).text(1), "—（未同步）")

    def test_stale_activity_and_error_are_visible_without_claiming_fresh_data(self):
        self.api.value["activity"].update(stale=True, error="读取官方活动失败，请稍后重试。")
        self.page.refresh_activity()
        self.assertEqual(self.page.activity_name.text(), "官方活动")
        self.assertFalse(self.page.activity_stale_notice.isHidden())
        self.assertIn("上次读取", self.page.activity_stale_notice.text())
        self.assertIn("当前状态未核验", self.page.activity_stale_notice.text())
        self.assertIn("读取官方活动失败", self.page.activity_stale_notice.text())
        self.assertIn("刷新未成功", self.page.status.text())
        self.assertEqual(self.page.tasks.topLevelItem(0).text(1), "—（未同步）")
        self.api.value["activity"].update(stale=False, error="")
        self.page.refresh()
        self.assertTrue(self.page.activity_stale_notice.isHidden())

    def test_refresh_http_error_marks_existing_activity_stale_immediately(self):
        self.page.refresh()
        observed = self.page.activity_observation.text()
        self.api.fail = True
        self.page.refresh_activity()
        self.assertTrue(self.page.state["activity"]["stale"])
        self.assertEqual(self.page.activity_name.text(), "官方活动")
        self.assertEqual(self.page.activity_observation.text(), observed)
        self.assertFalse(self.page.activity_stale_notice.isHidden())
        self.assertIn("本次刷新失败，保留上次读取记录。", self.page.activity_stale_notice.text())
        self.assertIn("刷新未成功", self.page.status.text())
        self.assertNotIn("private-secret", self.page.activity_stale_notice.text())
        self.assertNotIn("private-secret", self.page.status.text())
        self.assertEqual(self.page.connection_label.text(), "账号状态：未登录")
        self.assertFalse(self.page.busy)
        self.assertTrue(self.page.activity_refresh_button.isEnabled())

    def test_remote_text_labels_remain_plain_text(self):
        remote_text = "<b>远端内容</b>"
        self.api.value["activity"]["name"] = remote_text
        self.api.value["connection"]["message"] = remote_text
        self.page.refresh()
        self.assertEqual(self.page.activity_name.text(), remote_text)
        self.assertEqual(self.page.connection_message.text(), remote_text)
        for widget in (self.page.activity_name, self.page.activity_source,
                       self.page.activity_stale_notice, self.page.connection_label,
                       self.page.connection_message, self.page.status):
            self.assertEqual(widget.textFormat(), Qt.TextFormat.PlainText)

    def test_refresh_activity_uses_explicit_post_and_does_not_create_login(self):
        self.page.activity_refresh_button.click()
        self.assertEqual(self.api.calls, [("POST", "/amap/api/refresh", {})])
        self.assertEqual(self.page.connection_label.text(), "账号状态：未登录")
        self.assertEqual(self.page.tasks.topLevelItem(0).text(1), "—（未同步）")
        self.assertFalse(self.page.busy)

    def test_page_has_no_capture_import_or_unavailable_action(self):
        self.page.refresh()
        self.assertEqual([b.text() for b in self.page.findChildren(QPushButton)],
                         ["刷新本地状态", "刷新活动资料"])
        self.assertFalse(hasattr(self.page, "import_button"))
        self.assertFalse(hasattr(self.page, "import_capture"))
        self.assertFalse(any("抓包" in widget.text() for widget in self.page.findChildren(QLabel)))

    def test_clean_builtin_configuration_can_refresh_without_file_selection(self):
        activity = self.api.value.pop("activity")
        self.page.on_activate()
        self.assertEqual(self.api.calls, [("GET", "/amap/api/state", None)])
        self.assertEqual(self.page.activity_name.text(), "写评打车阶梯活动（尚未读取）")
        self.assertIn("无需额外配置", self.page.activity_tasks_notice.text())
        self.assertTrue(self.page.activity_refresh_button.isEnabled())
        self.api.value["activity"] = activity
        self.page.activity_refresh_button.click()
        self.assertEqual(self.api.calls[-1], ("POST", "/amap/api/refresh", {}))
        self.assertEqual(self.page.activity_name.text(), "官方活动")
        self.assertFalse(self.page.busy)

    def test_busy_prevents_duplicate_calls_and_releases_after_error(self):
        self.api.defer, self.api.fail = True, True
        self.page.refresh_activity()
        self.assertTrue(self.page.busy)
        self.assertFalse(self.page.activity_refresh_button.isEnabled())
        self.page.refresh()
        self.page.refresh_activity()
        self.assertEqual(len(self.api.calls), 1)
        self.api.finish()
        self.assertFalse(self.page.busy)
        self.assertTrue(self.page.activity_refresh_button.isEnabled())
        self.assertIn("请求失败", self.page.status.text())
        self.assertNotIn("private-secret", self.page.status.text())

    def test_synchronous_error_releases_busy_and_does_not_echo_exception(self):
        self.api.raise_now = True
        self.page.refresh()
        self.assertFalse(self.page.busy)
        self.assertTrue(self.page.local_refresh_button.isEnabled())
        self.assertNotIn("private-secret", self.page.status.text())

    def test_known_progress_is_displayed_without_inferring_completion(self):
        self.api.value["tasks"][0].update(progress={"current": 8, "total": 8}, status="历史记录未核验", source="history_snapshot")
        self.page.refresh()
        item = self.page.tasks.topLevelItem(0)
        self.assertEqual(item.text(1), "8 / 8")
        self.assertEqual(item.text(2), "历史记录未核验")
        self.assertEqual(item.text(3), "历史记录")


if __name__ == "__main__":
    unittest.main()
