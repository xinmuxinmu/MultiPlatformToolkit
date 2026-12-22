"""Offline Qt coverage for Qishui configuration, action gates and history labels."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

from app.desktop.fans_page import FansPage


def state(provider="qishui", *, session=True, capture=True):
    return {
        "config": {
            "provider": provider, "artist": "测试歌手",
            "circle_url": "" if provider == "qishui" else "https://www.douyin.com/",
            "account_id": "" if provider == "qishui" else "test-douyin",
            "qishui_session_file": "C:/offline/qishui-session.json" if session else "",
            "qishui_capture_file": "C:/offline/capture.zip" if capture else "",
            "qishui_artist_id": "123456", "qishui_anchor_uid": "789012",
            "qishui_room_id": "0",
            "qishui_execution_enabled": True,
        },
        "running": False,
        "accounts": ({"active": "qishui-one", "current_id": "qishui-one",
                       "accounts": [{"id": "qishui-one", "name": "汽水个人号",
                                      "active": True, "identity_verified": False},
                                     {"id": "qishui-two", "name": "汽水备用号",
                                      "active": False, "identity_verified": False}]}
                      if provider == "qishui" else
                      {"accounts": [{"id": "test-douyin", "name": "测试抖音账号"}]}),
        "tasks": [], "last_observed_at": None, "http_probe": {},
        "qishui": {"session_configured": session, "session_label": "测试本地会话",
                    "execution_enabled": True,
                    "artist": {"id": "123456", "name": "测试歌手"},
                    "tracks": [], "intimacy": {}, "capture": {}},
    }


def task(task_id="listen", *, historical=False, can_open=True):
    return {
        "id": task_id, "title": "听TA的歌20分钟", "kind": "playback",
        "source": "capture_history" if historical else "official_http_snapshot",
        "historical": historical, "observed_at": "2026-11-28T23:07:15+08:00",
        "status": "进度 650 / 1200", "reference": "50亲密度/5分钟",
        "progress": {"completed_num": 650, "total_num": 1200},
        "observed_text": "官方返回的任务记录", "reason": "以官方任务进度为准",
        "can_open_entry": can_open,
    }


def comment_state():
    value = state()
    observed = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
    value["last_observed_at"] = observed
    value["qishui"].update(tracks=[{"id": "7", "name": "测试歌曲一"},
                                      {"id": "8", "name": "测试歌曲二"}],
                              tracks_stale=False, tracks_observed_at=observed, historical=False, stale=False)
    return value


def share_state():
    return comment_state()

class FakeApi:
    def __init__(self, value):
        self.value = deepcopy(value)
        self.calls = []

    def get(self, path, callback=None, *, done=None, **_):
        self.calls.append(("GET", path, None))
        if path != "/douyin-fans/api/state":
            raise AssertionError("Unexpected request: " + path)
        if callback:
            callback(deepcopy(self.value))
        if done:
            done()

    def post(self, path, callback=None, *, body=None, done=None, **_):
        self.calls.append(("POST", path, deepcopy(body)))
        if path == "/douyin-fans/api/config":
            self.value["config"].update(body)
        if callback:
            callback({"ok": True})
        if done:
            done()


class DouyinFansDesktopTests(unittest.TestCase):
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

    def posts(self):
        return [call for call in self.api.calls if call[0] == "POST"]

    def draft(self, text=" 本人输入的测试评论。 ", track_id="7"):
        self.page.qishui_comment_track.setCurrentIndex(self.page.qishui_comment_track.findData(track_id))
        self.page.qishui_comment_text.setPlainText(text)

    def share_selection(self, track_id="7"):
        self.page.qishui_share_track.setCurrentIndex(self.page.qishui_share_track.findData(track_id))

    def test_qishui_hides_douyin_configuration_and_keeps_checkin_open(self):
        self.assertTrue(self.page.circle_url.isHidden())
        self.assertTrue(self.page.accounts.isHidden())
        self.assertEqual(self.page.accounts.count(), 1)
        self.assertTrue(self.page.qr_button.isEnabled())
        # The daily check-in must stay available even with no legacy binding.
        self.assertTrue(self.page.checkin_button.isEnabled())
        self.assertFalse(self.page.open_button.isEnabled())
        self.assertFalse(self.page.manual_button.isEnabled())
        self.assertTrue(self.page.refresh_button.isEnabled())
        self.assertTrue(self.page.import_button.isEnabled())
        self.assertTrue(self.page.more_button.menu().actions()[0].isEnabled())
        self.assertTrue(all(not item.isEnabled() for item in self.page.more_button.menu().actions()[1:]))

    def test_qishui_refresh_needs_no_douyin_account_or_circle_url(self):
        with patch.object(self.page.accounts, "currentData", side_effect=AssertionError("Douyin account read")):
            self.page.action("refresh")
        self.assertEqual(self.posts(), [("POST", "/douyin-fans/api/refresh", None)])

    def test_qishui_circle_checkin_uses_existing_binding_without_music_session_or_switch(self):
        value = state(session=False)
        value["config"]["qishui_execution_enabled"] = False
        value["qishui"]["execution_enabled"] = False
        value["circle_checkin"] = {"available": True, "message": "已找到原粉丝圈绑定会话。"}
        self.load(value)
        self.assertEqual(self.page.checkin_button.text(), "签到")
        self.assertTrue(self.page.checkin_button.isEnabled())
        self.assertFalse(self.page.qishui_execution_toggle.isChecked())
        with patch.object(self.page.accounts, "currentData", side_effect=AssertionError("Douyin account read")), \
                patch("app.desktop.fans_page.QMessageBox.question",
                      return_value=QMessageBox.StandardButton.Yes) as confirmation:
            self.page.checkin_button.click()
        self.assertEqual(self.posts(), [("POST", "/douyin-fans/api/checkin", None)])
        message = confirmation.call_args.args[2]
        for text in ("抖音账号登录态", "已绑定的原生粉丝圈会话", "抖音聊天模块当前登录的抖音账号",
                     "汽水扫码会话与其独立", "不自动入圈",
                     "只复查圈子资料和日历", "不代表汽水任务 9997 奖励已确认"):
            self.assertIn(text, message)
        self.assertIn("圈子认证单独核对", self.page.config_note.text())

    def test_qishui_checkin_stays_open_and_reports_reason_when_binding_unavailable(self):
        for available in (False, None, "true", 1):
            with self.subTest(available=available):
                value = state()
                value["circle_checkin"] = {"available": available,
                                           "message": "原粉丝圈会话不可用，请重新核对绑定。"}
                self.load(value)
                self.assertTrue(self.page.checkin_button.isEnabled())
                self.assertIn("签到常开", self.page.checkin_button.toolTip())
                self.assertIn("原粉丝圈会话不可用", self.page.checkin_button.toolTip())
                with patch("app.desktop.fans_page.QMessageBox.question",
                           return_value=QMessageBox.StandardButton.Yes) as confirmation:
                    self.page.checkin_button.click()
                confirmation.assert_called_once()
                self.assertIn("不会提交签到", confirmation.call_args.args[2])
                self.assertEqual(self.posts(), [("POST", "/douyin-fans/api/checkin", None)])

    def test_qishui_circle_checkin_blocks_busy_and_unsaved_settings_and_honors_cancel(self):
        value = state(session=False)
        value["circle_checkin"] = {"available": True}
        value["running"] = True
        self.load(value)
        with patch("app.desktop.fans_page.QMessageBox.question") as confirmation:
            self.page.checkin()
        self.assertFalse(self.page.checkin_button.isEnabled())
        confirmation.assert_not_called()
        self.assertEqual(self.posts(), [])
        value["running"] = False
        self.load(value)
        self.assertTrue(self.page.checkin_button.isEnabled())
        self.page.artist.setText("未保存的歌手")
        self.assertFalse(self.page.checkin_button.isEnabled())
        with patch("app.desktop.fans_page.QMessageBox.question") as confirmation:
            self.page.checkin()
        confirmation.assert_not_called()
        self.assertIn("请先保存设置", self.page.status.text())
        self.assertEqual(self.posts(), [])
        self.load(value)
        with patch("app.desktop.fans_page.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.No) as confirmation:
            self.page.checkin()
        confirmation.assert_called_once()
        self.assertEqual(self.posts(), [])

    def test_qishui_circle_diagnostics_show_separately_in_overview_and_task_details(self):
        value = state()
        checkin_task = task("heat_checkin")
        checkin_task.update(kind="checkin", title="团热度打卡签到", status="进度 0 / 1",
                            progress={"completed_num": 0, "total_num": 1})
        value["tasks"] = [checkin_task]
        value["http_probe"] = {"checked_at": "2026-11-30T00:10:04+08:00", "attempts": [{
            "endpoint": "https://webcast.amemv.com/webcast/fansclub/homepage/",
            "http_status": 200, "message": "已读取音乐任务。"}]}
        value["circle_checkin"] = {
            "available": True, "message": "已找到原粉丝圈绑定会话。",
            "checked_at": "2026-11-30T00:20:00+08:00", "observed_date": "2026-11-30",
            "result": {"status": "success", "verified": True, "message": "圈子资料与日历已确认今日签到。"},
            "probe": {"account_id": "private-circle-account", "headers": {"cookie": "private-circle-cookie"},
                      "attempts": [{"method": "POST", "endpoint": "https://fandom.starplaylet.com/ent/fandom/join/?token=private-circle-query#private-circle-fragment",
                                    "http_status": 200, "body_kind": "json", "business_code": 0,
                                    "raw_body": "private-circle-body", "message": "圈子签到请求已返回。"}]}}
        self.load(value)
        for selected in (False, True):
            with self.subTest(selected=selected):
                if selected:
                    self.page.tasks.setCurrentItem(self.page.tasks.topLevelItem(0))
                details = self.page.details.toPlainText()
                for text in ("最近刷新：2026-11-30T00:10:04+08:00", "粉丝圈独立签到", "此前已绑定的原粉丝圈会话",
                             "签到检查：2026-11-30T00:20:00+08:00",
                             "圈子签到核实：今日已确认", "圈子资料与日历已确认今日签到。",
                             "不代表汽水任务 9997 奖励已确认"):
                    self.assertIn(text, details)
                self.assertLess(details.index("最近刷新："), details.index("粉丝圈独立签到"))
                self.assertNotIn("HTTP 200", details)
                self.assertNotIn("https://", details)
                for private in ("private-circle-account", "private-circle-cookie", "private-circle-query",
                                "private-circle-fragment", "private-circle-body"):
                    self.assertNotIn(private, details)
        self.assertIn("进度 0 / 1", self.page.tasks.topLevelItem(0).text(1))
        self.assertEqual(self.page._tasks["heat_checkin"]["progress"]["completed_num"], 0)
        self.assertEqual(self.posts(), [])

    def test_qishui_shared_douyin_circle_source_is_labelled_in_details(self):
        value = state()
        value["circle_checkin"] = {"available": True, "source": "shared_account_session",
            "message": "使用抖音聊天模块当前登录的抖音账号会话。",
            "checked_at": "2026-12-22T00:30:00+08:00", "observed_date": "2026-12-22",
            "result": {"status": "already", "verified": True,
                       "message": "官方圈子资料及今日日历均确认已签到。"}}
        self.load(value)
        details = self.page.details.toPlainText()
        self.assertIn("会话来源：抖音聊天模块当前登录的抖音账号；与汽水扫码会话独立。", details)
        self.assertNotIn("此前已绑定的原粉丝圈会话", details)

    def test_qishui_historical_circle_result_never_displays_today_as_confirmed(self):
        value = state()
        value["circle_checkin"] = {"available": True, "historical": True,
            "checked_at": "2026-11-29T10:00:00+08:00", "observed_date": "2026-11-29",
            "result": {"status": "success", "verified": True, "message": "上次圈子签到已确认。"}}
        self.load(value)
        details = self.page.details.toPlainText()
        self.assertIn("历史圈子记录，不能确认今日签到", details)
        self.assertIn("圈子签到核实：待复查", details)
        self.assertNotIn("圈子签到核实：今日已确认", details)
        self.assertEqual(self.posts(), [])

    def test_capture_import_needs_no_session_and_sends_no_request_body(self):
        self.load(state(session=False))
        self.page.import_button.click()
        self.assertEqual(self.posts(), [("POST", "/douyin-fans/api/import-capture", None)])
        self.page.action("refresh")
        self.assertEqual(len(self.posts()), 1)
        self.assertIn("独立会话文件", self.page.status.text())

    def test_missing_capture_file_stops_before_request(self):
        self.load(state(capture=False))
        self.page.action("import-capture")
        self.assertEqual(self.posts(), [])
        self.assertIn("抓包文件", self.page.status.text())

    def test_qishui_login_uses_own_dialog_and_unsupported_generic_actions_are_gated(self):
        with patch("app.desktop.fans_page.open_douyin_qr_login") as login, \
                patch("app.desktop.fans_page.open_qishui_login") as qishui_login, \
                patch("app.desktop.fans_page.QMessageBox.question",
                      return_value=QMessageBox.StandardButton.No) as confirmation:
            self.page.qr_login()
            # The daily check-in is always available, but still asks first.
            self.page.checkin()
            for name in ("login", "open", "resolve", "open-task"):
                self.page.action(name)
        login.assert_not_called()
        qishui_login.assert_called_once_with(self.api, self.page, self.page._qishui_login_saved)
        self.assertEqual(confirmation.call_count, 1)
        self.assertEqual(self.posts(), [])

    def test_unsaved_settings_block_all_actions_without_a_confirmation_dialog(self):
        for field in ("artist", "qishui_session_file", "qishui_capture_file",
                      "qishui_artist_id", "qishui_anchor_uid", "qishui_room_id"):
            with self.subTest(field=field):
                self.load(state())
                getattr(self.page, field).setText("changed")
                self.page.action("refresh")
                self.page.action("import-capture")
                self.assertEqual(self.posts(), [])
                self.assertIn("请先保存设置", self.page.status.text())
        self.load(state("douyin"))
        self.page.circle_url.setText("https://www.douyin.com/changed")
        with patch("app.desktop.fans_page.open_douyin_qr_login") as login:
            self.page.qr_login()
        login.assert_not_called()
        self.page.action("open")
        self.assertEqual(self.posts(), [])

    def test_saving_qishui_fields_does_not_read_or_send_douyin_account(self):
        self.page.qishui_artist_id.setText("654321")
        with patch.object(self.page.accounts, "currentData", side_effect=AssertionError("Douyin account read")):
            self.page.save()
        method, path, body = self.posts()[0]
        self.assertEqual((method, path), ("POST", "/douyin-fans/api/config"))
        self.assertEqual(body["provider"], "qishui")
        self.assertEqual(body["qishui_artist_id"], "654321")
        self.assertEqual(body["qishui_room_id"], "0")
        self.assertNotIn("account_id", body)
        self.assertNotIn("circle_url", body)
        self.assertTrue(self.page._configuration_saved())

    def test_capture_history_and_details_never_claim_current_completion_or_identity(self):
        value = state()
        value["tasks"] = [task(historical=True)]
        value["last_observed_at"] = "2026-11-28T23:07:15+08:00"
        value["http_probe"] = {"checked_at": "2026-11-29T10:00:00+08:00",
                               "account_id": "unrelated-douyin", "authenticated": True}
        value["qishui"]["tracks"] = [{"id": "7", "name": "测试歌曲", "duration_ms": 210000}]
        value["qishui"]["capture"] = {"summary": {"task_snapshots": 12}}
        self.load(value)
        row = self.page.tasks.topLevelItem(0)
        self.assertIn("抓包历史", row.text(1))
        self.assertIn("非今日状态", row.text(1))
        self.assertIn("不代表今日任务状态", self.page.status.text())
        self.assertNotIn("最近同步", self.page.status.text())
        self.page.tasks.setCurrentItem(row)
        details = self.page.details.toPlainText()
        for expected in ("来源：抓包历史", "2026-11-28T23:07:15+08:00", "任务规则：50亲密度/5分钟",
                         "任务进度：650 / 1200", "接口记录：", "提醒：",
                         "登录状态尚未确认", "可选歌曲：1 首"):
            self.assertIn(expected, details)
        for hidden in ("测试本地会话", "抓包摘要", "task_snapshots", "duration_ms"):
            self.assertNotIn(hidden, details)
        self.assertNotIn("截图参考：", details)
        self.assertNotIn("网页显示：", details)
        self.assertNotIn("unrelated-douyin", details)
        self.assertNotIn("HTTP 已认证", self.page.entry_note.text())
        self.assertFalse(self.page.manual_button.isEnabled())

    def test_running_state_disables_actions_for_current_records(self):
        value = state()
        value.update(running=True, tasks=[task()], last_observed_at="2026-11-29T10:00:00+08:00")
        self.load(value)
        self.assertIn("正在读取", self.page.status.text())
        self.assertFalse(self.page.refresh_button.isEnabled())
        self.assertFalse(self.page.import_button.isEnabled())
        self.assertFalse(self.page.provider.isEnabled())
        self.page.action("refresh")
        self.assertEqual(self.posts(), [])

    def test_capture_debug_summary_is_hidden_but_history_and_listen_unit_remain(self):
        value = state()
        value["tasks"] = [task(historical=True)]
        value["qishui"]["capture"] = {"records": {"task_snapshots": 12, "duplicates": 36},
                                          "message": "仅为历史证据"}
        self.load(value)
        row = self.page.tasks.topLevelItem(0)
        self.page.tasks.setCurrentItem(row)
        self.assertIn("单位：秒", row.text(1))
        details = self.page.details.toPlainText()
        self.assertIn("进度单位：秒", details)
        self.assertNotIn("task_snapshots", details)
        self.assertNotIn("duplicates", details)
        self.assertIn("历史记录，不代表今日任务状态", details)

    def test_qishui_http_debug_is_hidden_but_failure_reason_remains(self):
        value = state()
        value["tasks"] = [task()]
        value["http_probe"] = {
            "checked_at": "2026-11-29T10:00:00+08:00",
            "account_id": "private-account", "headers": {"cookie": "private-cookie"},
            "message": "歌曲目录未能实时核对，相关新任务执行暂不可用。",
            "attempts": [{
                "method": "POST",
                "endpoint": "https://api3-lq.qishui.com/luna/artists/123456/tracks?token=private-query#private-fragment",
                "http_status": 200, "body_kind": "empty", "response_bytes": 0,
                "headers": {"set-cookie": "private-response-cookie"},
                "raw_body": "private-response-body",
                "message": "内容响应为空，未采用。"}]}
        self.load(value)
        self.page.tasks.setCurrentItem(self.page.tasks.topLevelItem(0))
        details = self.page.details.toPlainText()
        self.assertNotIn("HTTP 200", details)
        self.assertNotIn("正文 0 字节", details)
        self.assertNotIn("https://api3-lq.qishui.com", details)
        self.assertIn("歌曲目录未能实时核对", details)
        for private in ("private-account", "private-cookie", "private-query",
                        "private-fragment", "private-response-cookie", "private-response-body"):
            self.assertNotIn(private, details)
        self.assertEqual(self.posts(), [])

    def test_http_body_byte_label_requires_nonnegative_strict_integer(self):
        for byte_count, expected in ((0, True), (17, True), (-1, False),
                                     (True, False), (False, False), (1.0, False),
                                     ("0", False), (None, False)):
            with self.subTest(response_bytes=byte_count):
                value = state("douyin")
                value["http_probe"] = {"attempts": [{
                    "endpoint": "https://api3-lq.qishui.com/luna/artists/123456/tracks",
                    "http_status": 200, "body_kind": "empty",
                    "response_bytes": byte_count}]}
                self.load(value)
                details = self.page.details.toPlainText()
                self.assertEqual(" · 正文 " in details, expected)
                if expected:
                    self.assertIn("正文 " + str(byte_count) + " 字节", details)
                self.assertEqual(self.posts(), [])

    def test_public_catalogue_details_identify_partial_list_without_playback_permission(self):
        value = state()
        value["qishui"].update(
            tracks=[{"id": "7", "name": "公开实时曲目"}],
            tracks_source="official_public_share", catalogue_complete=False)
        self.load(value)
        details = self.page.details.toPlainText()
        self.assertIn("曲目来源：官方公开分享页（实时部分列表）；不代表完整目录或播放权限。", details)
        self.assertIn("可选歌曲：1 首", details)
        self.assertNotIn("公开实时曲目", details)
        self.assertEqual(self.posts(), [])

    def test_removing_selected_task_replaces_old_details_with_overview(self):
        value = state()
        value["tasks"] = [task(historical=True)]
        self.load(value)
        self.page.tasks.setCurrentItem(self.page.tasks.topLevelItem(0))
        self.assertIn("任务进度：", self.page.details.toPlainText())
        self.page._state_loaded(state())
        self.assertIn("汽水音乐 · 独立会话", self.page.details.toPlainText())
        self.assertNotIn("任务进度：", self.page.details.toPlainText())

    def test_douyin_default_and_official_entry_behavior_remain_available(self):
        value = state("douyin")
        value["config"].pop("provider")
        value["tasks"] = [task("discussion")]
        self.load(value)
        self.assertEqual(self.page.provider.currentData(), "douyin")
        self.assertFalse(self.page.accounts.isHidden())
        self.assertTrue(self.page.qr_button.isEnabled())
        self.assertTrue(self.page.checkin_button.isEnabled())
        self.assertFalse(self.page.import_button.isEnabled())
        self.page.tasks.setCurrentItem(self.page.tasks.topLevelItem(0))
        self.assertTrue(self.page.manual_button.isEnabled())
        self.page.open_task()
        self.assertEqual(self.posts(), [("POST", "/douyin-fans/api/open-task", {"task_id": "discussion"})])

    def test_file_picker_changes_only_the_selected_local_path(self):
        with patch("app.desktop.fans_page.QFileDialog.getOpenFileName",
                   return_value=("C:/offline/another-capture.zip", "")):
            self.page._choose_file("qishui_capture_file")
        self.assertEqual(self.page.qishui_capture_file.text(), "C:/offline/another-capture.zip")
        self.assertEqual(self.page.qishui_session_file.text(), "C:/offline/qishui-session.json")
        self.assertFalse(self.page._configuration_saved())
        self.assertEqual(self.api.calls, [])

    def test_comment_presets_need_submit_and_manual_empty_track_or_text_still_blocks(self):
        self.load(comment_state())
        self.assertFalse(self.page.qishui_comment_card.isHidden())
        self.assertEqual(self.page.qishui_comment_track.currentData(), "7")
        self.assertEqual(self.page.qishui_comment_text.toPlainText(), "只愿菌心似我心，定不负相思意！")
        self.assertTrue(self.page.qishui_comment_submit.isEnabled())
        self.assertTrue(self.page.qishui_comment_submit.isHidden())
        self.assertEqual(self.posts(), [])
        self.page.qishui_comment_track.setCurrentIndex(0)
        self.assertFalse(self.page.qishui_comment_submit.isEnabled())
        self.page.submit_qishui_comment()
        self.assertEqual(self.posts(), [])
        self.page.qishui_comment_track.setCurrentIndex(self.page.qishui_comment_track.findData("7"))
        self.page.qishui_comment_text.clear()
        self.assertFalse(self.page.qishui_comment_submit.isEnabled())
        self.page.submit_qishui_comment()
        self.assertEqual(self.posts(), [])
        self.draft()
        self.assertTrue(self.page.qishui_comment_submit.isEnabled())
        self.assertEqual(self.posts(), [])
        self.assertIn("执行页点开始", self.page.limitations.text())
        self.assertIn("nono 转发", self.page.limitations.text())
        with patch("app.desktop.fans_page.QMessageBox.question") as confirmation:
            self.page.qishui_comment_submit.click()
        confirmation.assert_not_called()
        method, path, payload = self.posts()[0]
        self.assertEqual((method, path), ("POST", "/douyin-fans/api/qishui-comment"))
        self.assertEqual(set(payload), {"request_id", "track_id", "text"})
        self.assertRegex(payload["request_id"], r"^[a-f0-9]{32}$")
        self.assertEqual(payload["track_id"], "7")
        self.assertEqual(payload["text"], " 本人输入的测试评论。 ")

    def test_comment_repeated_click_reuses_id_until_draft_or_track_changes(self):
        self.load(comment_state())
        self.draft()
        self.page.submit_qishui_comment()
        first = self.posts()[-1][2]["request_id"]
        self.page.submit_qishui_comment()
        self.assertEqual(self.posts()[-1][2]["request_id"], first)
        self.page.qishui_comment_text.setPlainText("已修改的本人评论。")
        self.page.submit_qishui_comment()
        second = self.posts()[-1][2]["request_id"]
        self.assertNotEqual(first, second)
        self.page.qishui_comment_track.setCurrentIndex(self.page.qishui_comment_track.findData("8"))
        self.page.submit_qishui_comment()
        self.assertNotEqual(second, self.posts()[-1][2]["request_id"])
        self.assertEqual(self.posts()[-1][2]["track_id"], "8")

    def test_comment_recheck_only_sends_request_id_even_after_draft_changes(self):
        self.load(comment_state())
        self.draft()
        self.page.submit_qishui_comment()
        identifier = self.posts()[0][2]["request_id"]
        self.page.qishui_comment_text.setPlainText("未提交的新草稿。")
        self.api.calls.clear()
        self.page.qishui_comment_recheck.click()
        self.assertEqual(self.posts(), [("POST", "/douyin-fans/api/qishui-comment/recheck",
                                         {"request_id": identifier})])

    def test_comment_submission_blocks_missing_session_stale_history_and_busy_state(self):
        cases = []
        for key in ("historical", "stale", "tracks_stale"):
            value = comment_state()
            value["qishui"][key] = True
            cases.append((key, value))
        for label, date in (("missing_timestamp", ""), ("historical_timestamp", "2020-01-01T10:00:00+08:00"),
                            ("no_timezone", "2026-11-29T10:00:00")):
            value = comment_state()
            value["qishui"]["tracks_observed_at"] = date
            cases.append((label, value))
        value = comment_state()
        value["tasks"] = [task(historical=True)]
        cases.append(("capture_history", value))
        value = comment_state()
        value["qishui"]["session_configured"] = False
        cases.append(("unconfigured_session", value))
        value = comment_state()
        value["config"]["qishui_session_file"] = ""
        cases.append(("missing_session", value))
        value = comment_state()
        value["running"] = True
        cases.append(("busy", value))
        for label, value in cases:
            with self.subTest(case=label):
                self.load(value)
                self.draft()
                if label in {"historical", "stale", "tracks_stale", "missing_timestamp",
                             "historical_timestamp", "no_timezone", "capture_history"}:
                    self.assertEqual(self.page.qishui_comment_track.count(), 1)
                self.assertFalse(self.page.qishui_comment_submit.isEnabled())
                self.page.submit_qishui_comment()
                self.assertEqual(self.posts(), [])
        self.load(comment_state())
        self.draft()
        self.page.qishui_artist_id.setText("654321")
        self.assertFalse(self.page.qishui_comment_submit.isEnabled())
        self.page.submit_qishui_comment()
        self.assertEqual(self.posts(), [])
        self.assertIn("请先保存设置", self.page.status.text())

    def test_comment_text_bound_is_enforced_before_request(self):
        self.load(comment_state())
        for text in ("", " \n\t", "测" * 301):
            self.draft(text)
            self.assertFalse(self.page.qishui_comment_submit.isEnabled())
            self.page.submit_qishui_comment()
            self.assertEqual(self.posts(), [])
        self.draft("测" * 300)
        self.assertTrue(self.page.qishui_comment_submit.isEnabled())
        self.assertEqual(self.page.qishui_comment_count.text(), "300 / 300 字")

    def test_comment_controls_are_hidden_and_direct_calls_blocked_in_douyin_mode(self):
        value = comment_state()
        value["config"] = state("douyin")["config"]
        value["qishui"]["comment_job"] = {"request_id": "a" * 32}
        self.load(value)
        self.draft()
        self.assertTrue(self.page.qishui_comment_card.isHidden())
        self.assertFalse(self.page.qishui_comment_submit.isEnabled())
        self.assertFalse(self.page.qishui_comment_recheck.isEnabled())
        self.page.submit_qishui_comment()
        self.page.recheck_qishui_comment()
        self.assertEqual(self.posts(), [])

    def test_comment_job_restores_only_read_only_id_and_shows_safe_separate_results(self):
        value = state()
        value["qishui"]["comment_job"] = {
            "request_id": "b" * 32, "status": "comment_accepted", "accepted": True,
            "visible": None, "task_counter_increased": False, "task_complete": False,
            "counter_before": {"completed_num": 2, "total_num": 4},
            "counter_after": {"completed_num": 2, "total_num": 4},
            "observed_date": "2026-11-29", "message": "尚待官方任务计数核对。",
            "text": "不得恢复的历史评论文本", "receipt_id": "private-receipt",
        }
        self.load(value)
        self.assertEqual(self.page.qishui_comment_text.toPlainText(), "只愿菌心似我心，定不负相思意！")
        self.assertNotEqual(self.page.qishui_comment_text.toPlainText(), value["qishui"]["comment_job"]["text"])
        self.assertEqual(self.page._comment_request_id, "")
        self.assertFalse(self.page.qishui_comment_submit.isEnabled())
        self.assertTrue(self.page.qishui_comment_recheck.isEnabled())
        result = self.page.qishui_comment_result.text()
        for expected in ("处理状态：已取得提交回执", "提交回执：已确认", "评论可见：未确认",
                         "任务计数增加：尚未增加", "任务完成：否", "提交前：2 / 4",
                         "复查后：2 / 4", "任务日期：2026-11-29", "尚待官方任务计数核对"):
            self.assertIn(expected, result)
        for private in ("不得恢复的历史评论文本", "private-receipt", "b" * 32):
            self.assertNotIn(private, result)
            self.assertNotIn(private, self.page.details.toPlainText())
        self.page.recheck_qishui_comment()
        self.assertEqual(self.posts(), [("POST", "/douyin-fans/api/qishui-comment/recheck",
                                         {"request_id": "b" * 32})])

    def test_comment_recheck_requires_saved_session_and_is_blocked_while_busy(self):
        value = state()
        self.load(value)
        self.assertFalse(self.page.qishui_comment_recheck.isEnabled())
        self.page.recheck_qishui_comment()
        self.assertEqual(self.posts(), [])
        value["qishui"]["comment_job"] = {"request_id": "c" * 32}
        for label in ("busy", "session", "unsaved"):
            with self.subTest(case=label):
                candidate = deepcopy(value)
                candidate["running"] = label == "busy"
                candidate["qishui"]["session_configured"] = label != "session"
                self.load(candidate)
                if label == "unsaved":
                    self.page.qishui_session_file.setText("C:/offline/changed.json")
                self.assertFalse(self.page.qishui_comment_recheck.isEnabled())
                self.page.recheck_qishui_comment()
                self.assertEqual(self.posts(), [])

    def test_comment_pending_local_id_survives_an_older_public_job(self):
        value = comment_state()
        value["qishui"]["comment_job"] = {"request_id": "e" * 32, "status": "comment_accepted"}
        self.load(value)
        self.draft()
        self.page.submit_qishui_comment()
        identifier = self.posts()[0][2]["request_id"]
        self.assertNotEqual(identifier, "e" * 32)
        self.api.calls.clear()
        self.page.recheck_qishui_comment()
        self.assertEqual(self.posts(), [("POST", "/douyin-fans/api/qishui-comment/recheck",
                                         {"request_id": identifier})])

    def test_changing_saved_session_scope_discards_local_recheck_id(self):
        self.load(comment_state())
        self.draft()
        self.page.submit_qishui_comment()
        value = comment_state()
        value["config"]["qishui_session_file"] = "C:/offline/other-session.json"
        self.load(value)
        self.assertEqual(self.page._comment_request_id, "")
        self.assertEqual(self.page._comment_recheck_id, "")
        self.assertFalse(self.page.qishui_comment_recheck.isEnabled())

    def test_qishui_execution_uses_a_separate_scrollable_tab(self):
        self.assertEqual(self.page.tabs.tabText(self.page.qishui_execution_tab), "执行")
        self.assertTrue(self.page.tabs.isTabVisible(self.page.qishui_execution_tab))
        self.assertTrue(self.page.qishui_execution_scroll.widgetResizable())
        self.assertTrue(self.page.qishui_execution_scroll.widget().isAncestorOf(self.page.qishui_comment_card))
        self.assertTrue(self.page.qishui_execution_scroll.widget().isAncestorOf(self.page.qishui_share_card))
        self.assertFalse(self.page.tabs.widget(0).isAncestorOf(self.page.qishui_comment_card))
        self.load(state("douyin"))
        self.assertFalse(self.page.tabs.isTabVisible(self.page.qishui_execution_tab))
        self.assertTrue(self.page.qishui_share_card.isHidden())

    def test_qishui_accounts_are_selectable_and_added_from_execution_page(self):
        self.assertEqual(self.page.qishui_account_selector.count(), 2)
        self.assertEqual(self.page.qishui_account_selector.currentData(), "qishui-one")
        self.assertEqual(self.page.qishui_account_selector.currentText(), "汽水个人号（当前）")
        self.assertTrue(self.page.qishui_account_add.isEnabled())
        self.page.qishui_account_selector.setCurrentIndex(1)
        self.assertTrue(self.page.qishui_account_activate.isEnabled())
        self.page.activate_qishui_account()
        self.assertEqual(self.posts(), [("POST", "/douyin-fans/api/qishui-accounts/select",
                                         {"id": "qishui-two"})])
        self.load(state("douyin"))
        self.assertTrue(self.page.qishui_accounts_card.isHidden())

    def test_share_refresh_only_reads_state_and_has_no_recipient_field(self):
        value = share_state()
        value["tasks"] = [task(historical=True)]
        value["qishui"]["historical"] = True
        self.load(value)
        self.assertFalse(hasattr(self.page, "qishui_share_prepare"))
        self.assertFalse(hasattr(self.page, "qishui_share_recipient"))
        self.assertEqual(self.page.qishui_share_track.currentData(), "")
        with patch("app.desktop.fans_page.QMessageBox.question") as confirmation:
            self.page.refresh_button.click()
        confirmation.assert_not_called()
        self.assertEqual(self.posts(), [("POST", "/douyin-fans/api/refresh", None)])
        self.assertEqual(self.page.qishui_share_track.currentData(), "")

    def test_single_share_preset_needs_click_and_empty_track_blocks_action(self):
        self.load(share_state())
        self.assertEqual(self.page.qishui_share_track.currentData(), "7")
        self.assertEqual(self.posts(), [])
        self.page.qishui_share_track.setCurrentIndex(0)
        self.assertFalse(self.page.qishui_share_submit.isEnabled())
        self.page.submit_qishui_share()
        self.assertEqual(self.posts(), [])
        self.share_selection()
        self.assertTrue(self.page.qishui_share_submit.isEnabled())
        with patch("app.desktop.fans_page.QMessageBox.question") as confirmation:
            self.page.qishui_share_submit.click()
        confirmation.assert_not_called()
        self.assertEqual(len(self.posts()), 1)
        method, path, payload = self.posts()[0]
        self.assertEqual((method, path), ("POST", "/douyin-fans/api/qishui-share-action"))
        self.assertRegex(payload["request_id"], r"^[a-f0-9]{32}$")
        self.assertEqual(payload, {"request_id": payload["request_id"], "track_id": "7"})
        for field in ("recipient_key", "conversation_id", "selection_id", "user_ids", "conv_short_ids"):
            self.assertNotIn(field, payload)

    def test_share_request_id_is_stable_until_track_or_catalogue_changes(self):
        value = share_state()
        self.load(value)
        self.share_selection()
        self.page.submit_qishui_share()
        first = self.posts()[-1][2]["request_id"]
        self.page.submit_qishui_share()
        self.assertEqual(self.posts()[-1][2]["request_id"], first)
        self.share_selection(track_id="8")
        self.page.submit_qishui_share()
        second = self.posts()[-1][2]["request_id"]
        self.assertNotEqual(first, second)
        self.load(value)
        self.assertEqual(self.page.qishui_share_track.currentData(), "8")
        self.page.submit_qishui_share()
        self.assertEqual(self.posts()[-1][2]["request_id"], second)
        value["qishui"]["tracks_observed_at"] = (datetime.now(timezone(timedelta(hours=8)))
            + timedelta(seconds=1)).isoformat(timespec="seconds")
        self.load(value)
        self.assertEqual(self.page.qishui_share_track.currentData(), "7")
        self.assertEqual(self.page._share_request_id, "")
        self.assertTrue(self.page.qishui_share_submit.isEnabled())
        self.assertEqual(self.posts(), [])
        self.share_selection(track_id="8")
        self.page.submit_qishui_share()
        self.assertNotEqual(second, self.posts()[-1][2]["request_id"])

    def test_share_historical_stale_invalid_date_and_busy_records_block_action(self):
        cases = []
        for field in ("historical", "stale", "tracks_stale"):
            value = share_state()
            value["qishui"][field] = True
            cases.append((field, value))
        for date in ("2020-01-01T10:05:00+08:00", "2026-11-29T10:05:00", "invalid"):
            value = share_state()
            value["qishui"]["tracks_observed_at"] = date
            cases.append((date, value))
        value = share_state()
        value["tasks"] = [task(historical=True)]
        cases.append(("capture_history", value))
        value = share_state()
        value["running"] = True
        cases.append(("busy", value))
        for label, value in cases:
            with self.subTest(case=label):
                self.load(value)
                self.share_selection()
                self.assertFalse(self.page.qishui_share_submit.isEnabled())
                self.page.submit_qishui_share()
                self.assertEqual(self.posts(), [])

    def test_share_catalogue_is_rechecked_at_click_and_poll(self):
        self.load(share_state())
        self.share_selection()
        self.assertTrue(self.page.qishui_share_submit.isEnabled())
        self.page._qishui["tracks_stale"] = True
        self.page.poll()
        self.assertFalse(self.page.qishui_share_submit.isEnabled())
        self.assertIn("刷新", self.page.qishui_share_note.text())
        self.page.submit_qishui_share()
        self.assertEqual(self.api.calls, [])
        self.assertIn("刷新", self.page.execution_status.text())

    def test_share_rejects_track_not_in_current_live_catalogue(self):
        self.load(share_state())
        self.share_selection()
        self.page.qishui_share_track.addItem("未列入本次歌曲", "999")
        self.page.qishui_share_track.setCurrentIndex(self.page.qishui_share_track.count() - 1)
        self.assertFalse(self.page.qishui_share_submit.isEnabled())
        self.page.submit_qishui_share()
        self.assertEqual(self.posts(), [])

    def test_share_refresh_submit_and_recheck_require_saved_session_and_qishui_mode(self):
        cases = []
        value = share_state()
        value["config"]["qishui_session_file"] = ""
        cases.append(("missing_session", value))
        value = share_state()
        value["qishui"]["session_configured"] = False
        cases.append(("unconfigured_session", value))
        value = share_state()
        value["running"] = True
        cases.append(("busy", value))
        value = share_state()
        value["config"] = state("douyin")["config"]
        cases.append(("douyin", value))
        cases.append(("unsaved", share_state()))
        for label, value in cases:
            with self.subTest(case=label):
                value["qishui"]["share_action_job"] = {"request_id": "f" * 32}
                self.load(value)
                self.share_selection()
                if label == "unsaved":
                    self.page.qishui_session_file.setText("C:/offline/other-session.json")
                for button in (self.page.qishui_share_submit, self.page.qishui_share_recheck):
                    self.assertFalse(button.isEnabled())
                self.page.prepare_qishui_share()
                self.page.submit_qishui_share()
                self.page.recheck_qishui_share()
                self.assertEqual(self.posts(), [])

    def test_share_restart_restores_only_action_recheck_and_separates_task_credit(self):
        value = state()
        value["qishui"]["historical"] = True
        value["qishui"]["share_action_job"] = {
            "request_id": "g" * 32, "status": "share_action_accepted", "accepted": True, "ambiguous": False,
            "task_counter_increased": False, "task_complete": False,
            "counter_before": {"completed_num": 1, "total_num": 2},
            "counter_after": {"completed_num": 1, "total_num": 2},
            "observed_date": "2026-11-29", "message": "尚待同日任务计数确认。",
            "conv_short_ids": ["private-conversation"], "card": {"name": "private-card"},
            "receipt": "private-receipt", "recipient_key": "private-recipient-key",
        }
        self.load(value)
        self.assertEqual(self.page._share_request_id, "")
        self.assertEqual(self.page.qishui_share_track.currentData(), "")
        self.assertFalse(self.page.qishui_share_submit.isEnabled())
        self.assertTrue(self.page.qishui_share_recheck.isEnabled())
        result = self.page.qishui_share_result.text()
        for expected in ("接口已返回动作回执", "动作回执：已确认", "任务计数增加：尚未增加", "任务完成：否",
                         "动作前：1 / 2", "复查后：1 / 2", "任务日期：2026-11-29", "尚待同日任务计数确认"):
            self.assertIn(expected, result)
        for private in ("private-conversation", "private-card", "private-receipt", "private-recipient-key", "g" * 32):
            self.assertNotIn(private, result)
            self.assertNotIn(private, self.page.details.toPlainText())
        self.page.recheck_qishui_share()
        self.assertEqual(self.posts(), [("POST", "/douyin-fans/api/qishui-share-action/recheck", {"request_id": "g" * 32})])

    def test_share_action_ignores_legacy_conversation_state(self):
        value = share_state()
        value["qishui"]["share_prepare"] = {"available": True, "selection_id": "a" * 32,
            "recipients": [{"key": "b" * 32, "label": "legacy-recipient"}],
            "tracks": [{"id": "999", "name": "legacy-track"}]}
        value["qishui"]["share_job"] = {"request_id": "c" * 32, "status": "share_accepted"}
        self.load(value)
        self.assertEqual(self.page._share_recheck_id, "")
        self.assertFalse(self.page.qishui_share_recheck.isEnabled())
        self.assertEqual(self.page.qishui_share_track.findData("999"), -1)
        self.assertNotIn("legacy-recipient", self.page.qishui_share_note.text())
        self.share_selection()
        self.page.submit_qishui_share()
        self.assertEqual(self.posts()[0][1], "/douyin-fans/api/qishui-share-action")
        self.assertEqual(set(self.posts()[0][2]), {"request_id", "track_id"})

    def test_share_recheck_keeps_local_intent_after_track_change_or_older_public_state(self):
        value = share_state()
        value["qishui"]["share_action_job"] = {"request_id": "h" * 32}
        self.load(value)
        self.share_selection()
        self.page.submit_qishui_share()
        identifier = self.posts()[0][2]["request_id"]
        self.assertNotEqual(identifier, "h" * 32)
        self.share_selection(track_id="8")
        self.api.calls.clear()
        self.page.recheck_qishui_share()
        self.assertEqual(self.posts(), [("POST", "/douyin-fans/api/qishui-share-action/recheck", {"request_id": identifier})])

    def test_saved_session_scope_change_clears_share_intent_then_prefills_live_song(self):
        self.load(share_state())
        self.share_selection()
        self.page.submit_qishui_share()
        value = share_state()
        value["config"]["qishui_session_file"] = "C:/offline/other-session.json"
        self.load(value)
        self.assertEqual(self.page._share_request_id, "")
        self.assertEqual(self.page._share_recheck_id, "")
        self.assertEqual(self.page.qishui_share_track.currentData(), "7")
        self.assertFalse(self.page.qishui_share_recheck.isEnabled())
        self.assertEqual(self.posts(), [])

    def test_share_busy_state_disables_song_and_all_action_controls(self):
        value = share_state()
        value["running"] = True
        value["qishui"]["share_action_job"] = {"request_id": "i" * 32}
        self.load(value)
        self.assertFalse(self.page.qishui_share_track.isEnabled())
        for button in (self.page.qishui_share_submit, self.page.qishui_share_recheck):
            self.assertFalse(button.isEnabled())

    def test_qishui_tabs_and_daily_toolbar_show_only_primary_actions(self):
        self.assertEqual([self.page.tabs.tabText(i) for i in range(self.page.tabs.count())],
                         ["任务", "执行", "设置"])
        task_page = self.page.tabs.widget(self.page.task_tab)
        visible = [button.text() for button in task_page.findChildren(QPushButton)
                   if button.isVisibleTo(task_page)]
        self.assertEqual(visible, ["登录", "签到", "刷新任务"])
        for button in (self.page.more_button, self.page.open_button, self.page.manual_button):
            self.assertTrue(button.isHidden())
        self.assertFalse(hasattr(self.page, "qishui_login_button"))
        self.assertFalse(hasattr(self.page, "qishui_share_prepare"))
        self.assertEqual(self.page.qishui_comment_submit.text(), "发布评论")
        self.assertEqual(self.page.qishui_share_submit.text(), "记录分享")
        self.assertEqual(self.page.qishui_listening_submit.text(), "开始听歌")
        self.assertEqual(self.posts(), [])

    def test_advanced_settings_are_collapsed_and_keep_existing_configuration(self):
        before = self.page._form_config()
        self.assertTrue(self.page.qishui_advanced.isHidden())
        self.assertFalse(self.page.qishui_advanced_button.isChecked())
        for field in (self.page.qishui_session_file, self.page.qishui_capture_file,
                      self.page.qishui_artist_id, self.page.qishui_anchor_uid, self.page.qishui_room_id):
            self.assertTrue(self.page.qishui_advanced.isAncestorOf(field))
            self.assertFalse(field.isVisibleTo(self.page.tabs.widget(self.page.settings_tab)))
        self.page.qishui_advanced_button.click()
        self.assertFalse(self.page.qishui_advanced.isHidden())
        self.assertTrue(self.page.qishui_session_file.isVisibleTo(self.page.qishui_advanced))
        self.page.qishui_advanced_button.click()
        self.assertTrue(self.page.qishui_advanced.isHidden())
        self.assertEqual(self.page._form_config(), before)
        self.assertTrue(self.page._configuration_saved())
        self.assertEqual(self.api.calls, [])

    def test_history_import_is_available_only_in_advanced_settings(self):
        self.assertTrue(self.page.qishui_advanced.isAncestorOf(self.page.import_button))
        self.assertEqual(self.page.import_button.text(), "导入任务记录")
        self.assertFalse(self.page.import_button.isVisibleTo(self.page.tabs.widget(self.page.settings_tab)))
        self.page.qishui_advanced_button.click()
        self.assertTrue(self.page.import_button.isVisibleTo(self.page.qishui_advanced))
        self.page.import_button.click()
        self.assertEqual(self.posts(), [("POST", "/douyin-fans/api/import-capture", None)])

    def test_result_update_buttons_appear_only_for_existing_requests(self):
        buttons = (self.page.qishui_comment_recheck, self.page.qishui_share_recheck,
                   self.page.qishui_listening_recheck)
        self.assertTrue(all(button.isHidden() for button in buttons))
        value = comment_state()
        value["config"]["qishui_execution_enabled"] = False
        value["qishui"].update(execution_enabled=False,
            comment_job={"request_id": "c" * 32, "status": "comment_ambiguous"},
            share_action_job={"request_id": "d" * 32, "status": "share_action_ambiguous"},
            listening_job={"request_id": "e" * 32, "status": "listening_ambiguous"})
        self.load(value)
        for button in buttons:
            self.assertFalse(button.isHidden())
            self.assertTrue(button.isEnabled())
            self.assertEqual(button.text(), "更新结果")
        self.assertFalse(self.page.qishui_execution_toggle.isChecked())
        self.assertEqual(self.posts(), [])

    def test_stop_is_hidden_until_playing_and_stays_available_after_platform_switch(self):
        self.assertTrue(self.page.qishui_listening_stop.isHidden())
        value = comment_state()
        value["qishui"]["listening_job"] = {"request_id": "f" * 32, "status": "listening_playing"}
        self.load(value)
        self.assertFalse(self.page.qishui_listening_stop.isHidden())
        self.assertTrue(self.page.qishui_listening_stop.isEnabled())
        self.page.provider.setCurrentIndex(self.page.provider.findData("douyin"))
        self.assertFalse(self.page.qishui_listening_stop.isHidden())
        self.assertTrue(self.page.qishui_listening_stop.isEnabled())
        self.assertTrue(self.page.tabs.isTabVisible(self.page.qishui_execution_tab))
        self.assertEqual(self.posts(), [])

    def test_qishui_details_keep_compact_intimacy_and_failure_without_debug_data(self):
        value = state()
        value["qishui"].update(intimacy={"intimacy": 57206, "level": 11,
            "increased_intimacy_today": 60, "next_level_intimacy": 68900},
            observed_at="2026-11-30T16:00:00+08:00",
            tracks=[{"id": "7", "name": "不展示的曲目名"}],
            capture={"summary": {"debug_count": 12}})
        value["http_probe"] = {"checked_at": "2026-11-30T16:00:00+08:00",
            "message": "登录已过期，请重新登录。",
            "attempts": [{"endpoint": "https://api.qishui.com/private-debug", "http_status": 200}]}
        self.load(value)
        details = self.page.details.toPlainText()
        for text in ("亲密度：57206 · 等级：11 · 今日增加：60", "2026-11-30T16:00:00+08:00",
                     "登录已过期，请重新登录"):
            self.assertIn(text, details)
        for text in ("increased_intimacy_today", "next_level_intimacy", "debug_count",
                     "private-debug", "不展示的曲目名", "HTTP 200"):
            self.assertNotIn(text, details)

    def test_douyin_tabs_and_primary_entries_keep_original_behavior(self):
        self.load(state("douyin"))
        self.assertEqual(self.page.tabs.tabText(self.page.task_tab), "粉丝任务")
        self.assertEqual(self.page.tabs.tabText(self.page.settings_tab), "圈子设置")
        self.assertFalse(self.page.more_button.isHidden())
        self.assertFalse(self.page.open_button.isHidden())
        self.assertFalse(self.page.manual_button.isHidden())
        self.assertEqual(self.page.qr_button.text(), "扫码登录")
        self.assertEqual(self.page.checkin_button.text(), "HTTP 免费签到")
        self.assertTrue(self.page.qishui_advanced_button.isHidden())


if __name__ == "__main__":
    unittest.main()
