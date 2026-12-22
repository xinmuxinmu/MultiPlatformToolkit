"""Offline native-page coverage for Amap references and anonymous activity data."""
from copy import deepcopy
import os
from pathlib import Path
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTime
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton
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
        "capabilities": {"activity_read": True, "account_login": True,
                         "automatic_task_execution": False, "reward_check_available": False},
        "automation": {"running": False, "settings": {"enabled": False, "time": "09:30"},
                       "message": "尚未执行任务。", "logs": [], "results": []},
        "accounts": {"active_id": "", "accounts": []},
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
        self.assertEqual(self.page.connection_label.text(), "高德网页登录：未登录")
        self.assertEqual(self.page.activity_name.text(), "官方活动")
        self.assertIn("官方活动接口记录", self.page.activity_source.text())
        self.assertIn("领取当前官方活动", self.page.activity_notice.text())
        self.assertIn("匿名活动资料", self.page.activity_tasks_notice.text())
        self.assertTrue(self.page.activity_tasks.isHidden())
        self.assertFalse(self.page.run_button.isEnabled())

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
        self.assertEqual(item.text(3), "官方写评活动任务")
        self.assertIn("写真实评价 领10元打车券", self.page.activity_tasks_notice.text())
        self.assertEqual(self.page.connection_label.text(), "高德网页登录：未登录")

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
        self.assertEqual(self.page.connection_label.text(), "高德网页登录：未登录")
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
        self.assertEqual(self.page.connection_label.text(), "高德网页登录：未登录")
        self.assertEqual(self.page.tasks.topLevelItem(0).text(1), "—（未同步）")
        self.assertFalse(self.page.busy)

    def test_page_has_direct_login_actions_and_no_capture_import(self):
        self.page.refresh()
        buttons = [b.text() for b in self.page.findChildren(QPushButton)]
        for expected in ("扫码登录", "校验登录", "刷新任务", "检查并领取奖励", "退出登录", "保存自动化"):
            self.assertIn(expected, buttons)
        self.assertTrue(self.page.login_button.isEnabled())
        self.assertFalse(self.page.run_button.isEnabled())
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

    def test_login_check_and_logout_use_explicit_empty_post(self):
        self.page.check_login_button.click()
        self.page.logout_button.click()
        self.assertEqual(self.api.calls, [("POST", "/amap/api/login/check", {}),
                                         ("POST", "/amap/api/logout", {})])

    def test_accounts_show_only_masked_identity_and_support_switch_and_remove(self):
        from unittest.mock import patch

        active = "a" * 64
        other = "b" * 64
        self.api.value["accounts"] = {"active_id": active, "accounts": [
            {"id": active, "name": "张***", "masked_id": "****4321", "active": True},
            {"id": other, "name": "李***", "masked_id": "****9876", "active": False},
        ]}
        self.page.refresh()
        self.assertEqual(self.page.account_list.topLevelItemCount(), 2)
        self.assertEqual(self.page.account_list.topLevelItem(0).text(0), "张***")
        self.assertEqual(self.page.account_list.topLevelItem(0).text(1), "****4321")
        visible = " ".join(widget.text() for widget in self.page.findChildren(QLabel))
        self.assertNotIn(active, visible)
        self.assertNotIn(other, visible)
        self.page.account_list.setCurrentItem(self.page.account_list.topLevelItem(1))
        self.assertTrue(self.page.switch_account_button.isEnabled())
        self.page.switch_account_button.click()
        self.assertEqual(self.api.calls[-1],
                         ("POST", f"/amap/api/accounts/{other}/active", {}))
        self.page.account_list.setCurrentItem(self.page.account_list.topLevelItem(1))
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.page.remove_account_button.click()
        self.assertEqual(self.api.calls[-1],
                         ("DELETE", f"/amap/api/accounts/{other}", None))

    def test_web_login_does_not_imply_daren_task_access_or_execution(self):
        self.api.value["connection"].update(is_login=True, message="网页登录成功，达人任务尚未接通。")
        self.api.value["profile"] = {"nickname": "测试高德账号", "uid": "private-uid", "cookie": "private-cookie"}
        self.page.refresh()
        self.assertEqual(self.page.connection_label.text(), "高德网页登录：已登录")
        self.assertIn("达人任务尚未接通", self.page.connection_message.text())
        self.assertEqual(self.page.profile_label.text(), "当前账号：测试高德账号")
        self.assertFalse(self.page.run_button.isEnabled())
        self.assertEqual(self.page.tasks.topLevelItem(0).text(1), "—（未同步）")
        visible = " ".join(widget.text() for widget in self.page.findChildren(QLabel))
        self.assertNotIn("private-", visible)

    def test_reward_check_requires_explicit_capability_and_tracks_background_results(self):
        self.page.refresh()
        self.page.run_tasks()
        self.assertEqual(len(self.api.calls), 1)
        self.api.value["capabilities"]["reward_check_available"] = True
        self.page.refresh()
        self.api.value["automation"].update(running=True, message="正在核验可领奖励",
            logs=[{"time": "09:30:00", "message": "已查询官方活动", "cookie": "private-cookie"}],
            results=[{"title": "当前活动奖励", "status": "待核验", "message": "等待官方回读"}])
        self.page.run_button.click()
        self.assertEqual(self.api.calls[-1], ("POST", "/amap/api/run", {}))
        self.assertFalse(self.page.run_button.isEnabled())
        self.assertEqual(self.page.run_button.text(), "执行中…")
        self.assertTrue(self.page.poll_timer.isActive())
        self.assertIn("已查询官方活动", self.page.run_log.toPlainText())
        self.assertNotIn("private-cookie", self.page.run_log.toPlainText())
        self.assertEqual(self.page.results.topLevelItem(0).text(1), "待核验")
        self.api.value["automation"].update(running=False, message="本次已结束，有任务待核验。")
        self.page._poll_running()
        self.assertFalse(self.page.poll_timer.isActive())
        self.assertTrue(self.page.run_button.isEnabled())
        self.assertNotIn("全部完成", self.page.run_message.text())

    def test_saved_login_can_check_zero_progress_without_claimable_reward(self):
        self.api.value["capabilities"]["reward_check_available"] = True
        self.api.value["activity"].update(is_login=True, task_data_available=True, tasks=[{
            "title": "独立活动评价", "progress": {"current": 0, "total": 8},
            "status": "待完成", "source": "official_ugc_activity", "can_execute": False}])
        self.page.refresh()
        self.assertFalse(self.api.value["capabilities"]["automatic_task_execution"])
        self.assertTrue(self.page.run_button.isEnabled())
        self.assertEqual(self.page.run_button.text(), "检查并领取奖励")
        self.assertEqual(self.page.activity_tasks.topLevelItem(0).text(1), "0 / 8")
        self.page.run_button.click()
        self.assertEqual(self.api.calls[-1], ("POST", "/amap/api/run", {}))
        self.assertEqual(self.page.tasks.topLevelItem(0).text(2), "未同步")

    def test_claimable_reward_alone_does_not_grant_reward_check_access(self):
        self.api.value["capabilities"]["automatic_task_execution"] = True
        self.api.value["capabilities"].pop("reward_check_available")
        self.page.refresh()
        self.assertFalse(self.page.run_button.isEnabled())
        self.page.run_tasks()
        self.assertEqual(self.api.calls, [("GET", "/amap/api/state", None)])

    def test_reward_automation_labels_keep_daren_scope_explicit(self):
        self.page.refresh()
        self.assertEqual(self.page.schedule_enabled.text(), "每天自动检查并领取已达标奖励")
        self.assertIn("已达标奖励", self.page.schedule_notice.text())
        self.assertIn("其余五项尚未取得官方个人进度", self.page.task_notice.text())
        self.assertIn("自动写评价尚未支持", self.page.activity_notice.text())
        self.assertNotIn("车牌", " ".join(widget.text() for widget in self.page.findChildren(QLabel)))

    def test_synced_review_task_displays_official_progress_and_source(self):
        self.api.value["tasks"][0].update(
            progress={"current": 0, "total": 8}, status="进行中", source="official_activity",
            reason="已匹配官方写评活动的任务名称；仅同步个人进度，自动写评价尚未支持。")
        self.page.refresh()
        item = self.page.tasks.topLevelItem(0)
        self.assertEqual(item.text(1), "0 / 8")
        self.assertEqual(item.text(2), "进行中")
        self.assertEqual(item.text(3), "官方写评活动")

    def test_automation_defaults_and_explicit_save_preserve_unsaved_edits(self):
        self.page.refresh()
        self.assertFalse(self.page.schedule_enabled.isChecked())
        self.assertEqual(self.page.schedule_time.time().toString("HH:mm"), "09:30")
        self.page.schedule_enabled.setChecked(True)
        self.page.schedule_time.setTime(QTime(10, 15))
        self.page.refresh()
        self.assertTrue(self.page.schedule_enabled.isChecked())
        self.assertEqual(self.page.schedule_time.time(), QTime(10, 15))
        self.api.value["automation"]["settings"] = {"enabled": True, "time": "10:15"}
        self.page.schedule_save_button.click()
        self.assertEqual(self.api.calls[-1], ("POST", "/amap/api/automation", {"enabled": True, "time": "10:15"}))
        self.assertFalse(self.page._schedule_dirty)
        self.assertIn("北京时间", self.page.schedule_notice.text())

    def test_unknown_permissions_never_enable_execution(self):
        self.api.value.pop("capabilities")
        self.api.value.pop("automation")
        self.page.refresh()
        self.assertTrue(self.page.login_button.isEnabled())
        self.assertFalse(self.page.run_button.isEnabled())
        self.assertFalse(self.page.schedule_enabled.isChecked())

    def test_unknown_nested_shapes_are_ignored_and_do_not_enable_execution(self):
        self.api.value.update(connection="unknown", capabilities="unknown",
                              activity=[], automation={"settings": "unknown"}, tasks="unknown")
        self.page.refresh()
        self.assertFalse(self.page.run_button.isEnabled())
        self.assertFalse(self.page.schedule_enabled.isChecked())
        self.assertEqual(self.page.connection_label.text(), "高德网页登录：未登录")

    def test_close_discards_late_state_callback_and_stops_polling(self):
        self.api.defer = True
        self.page.refresh_activity()
        previous = self.page.connection_label.text()
        self.page.close()
        self.api.value["connection"]["is_login"] = True
        self.api.finish()
        self.assertEqual(self.page.connection_label.text(), previous)
        self.assertFalse(self.page.poll_timer.isActive())
        self.assertFalse(self.page.busy)

    def test_login_dialog_connected_refreshes_tasks_without_locally_faking_login(self):
        from unittest.mock import patch
        self.page.refresh()
        with patch("app.desktop.amap_page.AmapLoginDialog.start") as start, \
                patch("app.desktop.amap_page.AmapLoginDialog.open"):
            self.page.open_login()
            dialog = self.page._login_dialog
            start.assert_called_once_with()
            dialog.connected.emit()
            self.assertEqual(self.api.calls[-1], ("POST", "/amap/api/refresh", {}))
            self.assertEqual(self.page.connection_label.text(), "高德网页登录：未登录")
            dialog.reject()


if __name__ == "__main__":
    unittest.main()
