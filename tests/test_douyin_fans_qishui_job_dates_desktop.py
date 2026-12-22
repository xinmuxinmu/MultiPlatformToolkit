"""Offline Qt checks separating today's task counts from dated action evidence."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from app.desktop.fans_page import FansPage


ZONE = timezone(timedelta(hours=8))


def live_state():
    now = datetime.now(ZONE)
    tasks = []
    for name, task_type, completed, total in (("listen", 11003, 40, 1200),
                                               ("comment", 11004, 1, 4), ("share", 11005, 0, 2)):
        tasks.append({"id": name, "title": name, "api_task_type": task_type,
                      "kind": "playback" if name == "listen" else "manual",
                      "source": "official_http_snapshot", "historical": False, "stale": False,
                      "observed_date": now.date().isoformat(), "observed_at": now.isoformat(timespec="seconds"),
                      "status": f"进度 {completed} / {total}",
                      "progress": {"completed_num": completed, "total_num": total}})
    return {"config": {"provider": "qishui", "artist": "离线歌手", "circle_url": "", "account_id": "",
                        "qishui_session_file": "C:/offline/session.json", "qishui_capture_file": "C:/offline/capture.zip",
                        "qishui_artist_id": "123", "qishui_anchor_uid": "456", "qishui_room_id": "0",
                        "qishui_execution_enabled": True},
            "running": False, "accounts": {"accounts": []}, "http_probe": {}, "tasks": tasks,
            "last_observed_at": now.isoformat(timespec="seconds"),
            "qishui": {"session_configured": True, "execution_enabled": True,
                        "capabilities": {"report_fan_listening": True},
                        "historical": False, "stale": False, "tracks_stale": False,
                        "tracks_observed_at": now.isoformat(timespec="seconds"),
                        "tracks": [{"id": "7", "name": "离线曲目"}]}}


def action_job(name, day):
    total = {"comment": 4, "share": 2, "listening": 1200}[name]
    return {"request_id": name + "-offline-request-0001", "accepted": True, "ambiguous": False,
            "status": {"comment": "comment_counter_increased", "share": "share_action_counter_increased",
                       "listening": "listening_complete"}[name],
            "task_counter_increased": True, "task_complete": True,
            "counter_before": {"completed_num": total - 1, "total_num": total},
            "counter_after": {"completed_num": total, "total_num": total},
            "observed_date": day, "historical": day != datetime.now(ZONE).date().isoformat(),
            "task_date_known": day is not None, "task_date_is_today": day == datetime.now(ZONE).date().isoformat(),
            "message": "官方今日任务已完成，今天记录已确认。"}


class FakeApi:
    def __init__(self, value):
        self.value = deepcopy(value)
        self.calls = []

    def get(self, path, callback=None, *, done=None, **_):
        self.calls.append(("GET", path, None))
        if path != "/douyin-fans/api/state":
            raise AssertionError(path)
        if callback:
            callback(deepcopy(self.value))
        if done:
            done()

    def post(self, path, callback=None, *, body=None, done=None, **_):
        self.calls.append(("POST", path, deepcopy(body)))
        if callback:
            callback({"ok": True})
        if done:
            done()


class QishuiJobDatesDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = FakeApi(live_state())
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

    def test_expired_media_is_reported_without_becoming_listening_credit(self):
        value = live_state()
        value["qishui"]["listening_material"] = {"status": "expired",
            "checked_at": "2026-11-30T10:55:00+08:00", "valid_full_track_count": 0,
            "valid_preview_track_count": 0, "expired_track_count": 4,
            "latest_expiry_at": "2026-11-29T23:03:48+08:00"}
        self.load(value)
        text = self.page.qishui_listening_result.text()
        self.assertIn("今日官方听歌任务：40 / 1200 秒", text)
        self.assertIn("听歌授权已过期", text)
        self.assertIn("已过期 4 首", text)
        self.assertIn("2026-11-29T23:03:48+08:00", text)
        self.assertIn("素材状态不代表已听时长", text)
        self.assertIn("新播放可尝试实时官方试听", text)
        self.assertEqual(self.posts(), [])

    def test_public_preview_job_is_labelled_without_becoming_full_track_credit(self):
        value = live_state()
        value["qishui"]["listening_job"] = {
            "request_id": "preview-offline-request-0001", "status": "listening_accepted",
            "observed_date": datetime.now(ZONE).date().isoformat(),
            "media_source": "official_public_preview", "is_preview": True,
            "authorized_seconds": 60.0, "measured_seconds": 60.0, "audio_muted": True,
            "accepted": True, "task_complete": False}
        self.load(value)
        text = self.page.qishui_listening_result.text()
        self.assertIn("实时官方公开试听", text)
        self.assertIn("已核验实听：60.000 秒", text)
        self.assertIn("官方任务完成：尚未确认", text)
        self.assertEqual(self.posts(), [])

    def test_today_official_progress_is_displayed_first_without_an_action_job(self):
        for label, widget, expected in (("评论", self.page.qishui_comment_result, "1 / 4"),
                                         ("分享", self.page.qishui_share_result, "0 / 2"),
                                         ("听歌", self.page.qishui_listening_result, "40 / 1200 秒")):
            with self.subTest(label=label):
                self.assertTrue(widget.text().startswith("今日官方" + label + "任务：" + expected))
                self.assertIn("观测：", widget.text())
        self.assertEqual(self.posts(), [])

    def test_listening_can_exceed_target_while_comment_and_share_remain_bounded(self):
        value = live_state()
        value["tasks"][0]["progress"]["completed_num"] = 1224
        value["tasks"][1]["progress"]["completed_num"] = 5
        value["tasks"][2]["progress"]["completed_num"] = 3
        self.load(value)
        self.assertTrue(self.page.qishui_listening_result.text().startswith("今日官方听歌任务：1224 / 1200 秒"))
        self.assertTrue(self.page.qishui_comment_result.text().startswith("今日官方评论任务：尚未读取可确认的今日进度"))
        self.assertTrue(self.page.qishui_share_result.text().startswith("今日官方分享任务：尚未读取可确认的今日进度"))
        self.assertEqual(self.posts(), [])

    def test_yesterday_comment_and_share_are_dated_evidence_not_today_completion(self):
        value = live_state()
        yesterday = (datetime.now(ZONE) - timedelta(days=1)).date().isoformat()
        for name, key in (("comment", "comment_job"), ("share", "share_action_job")):
            value["qishui"][key] = action_job(name, yesterday)
        original = deepcopy(value)
        self.load(value)
        for label, widget, expected in (("评论", self.page.qishui_comment_result, "1 / 4"),
                                         ("分享", self.page.qishui_share_result, "0 / 2")):
            with self.subTest(label=label):
                text = widget.text()
                self.assertTrue(text.startswith("今日官方" + label + "任务：" + expected))
                self.assertIn("历史" + label + "动作记录（任务日期：" + yesterday, text)
                self.assertIn("不代表今日任务", text)
                self.assertIn("当日任务完成：是", text)
                self.assertIn("当日复查后：", text)
                self.assertIn("历史原说明（" + yesterday + "）：官方当日任务已完成", text)
                self.assertNotIn("官方今日任务已完成", text)
        self.assertEqual(value, original)
        self.assertEqual(self.page._qishui["share_action_job"], original["qishui"]["share_action_job"])
        self.assertEqual(self.posts(), [])

    def test_old_listening_message_uses_its_record_date_and_keeps_actual_receipt(self):
        value = live_state()
        yesterday = (datetime.now(ZONE) - timedelta(days=1)).date().isoformat()
        value["qishui"]["listening_job"] = action_job("listening", yesterday)
        value["qishui"]["listening_job"].update(audio_muted=True, measured_seconds=120.0)
        self.load(value)
        text = self.page.qishui_listening_result.text()
        self.assertTrue(text.startswith("今日官方听歌任务：40 / 1200 秒"))
        self.assertIn("历史听歌动作记录（任务日期：" + yesterday, text)
        self.assertIn("当日官方任务完成：是", text)
        self.assertIn("当日官方复查：1200 / 1200 秒", text)
        self.assertIn("上报回执：已确认", text)
        self.assertIn("已核验实听：120.000 秒", text)
        self.assertNotIn("官方今日任务已完成", text)
        self.assertNotIn("今天记录已确认", text)
        self.assertEqual(self.posts(), [])

    def test_unknown_or_invalid_job_dates_never_become_current_evidence(self):
        for day in (None, "", "invalid", "2026-02-30", "2026-11-30T01:00:00+08:00"):
            with self.subTest(day=day):
                value = live_state()
                value["qishui"]["comment_job"] = action_job("comment", day)
                value["qishui"]["comment_job"].pop("historical")
                value["qishui"]["comment_job"].pop("task_date_known")
                value["qishui"]["comment_job"].pop("task_date_is_today")
                self.load(value)
                text = self.page.qishui_comment_result.text()
                self.assertIn("历史评论动作记录（任务日期：日期未确认", text)
                self.assertIn("当日任务完成：是", text)
                self.assertNotIn("本次评论动作记录", text)
                self.assertNotIn("官方今日任务已完成", text)
        self.assertEqual(self.posts(), [])

    def test_historical_listening_last_result_is_dated_in_status_and_overview(self):
        value = live_state()
        yesterday = (datetime.now(ZONE) - timedelta(days=1)).date().isoformat()
        job = action_job("listening", yesterday)
        value["qishui"]["listening_job"] = deepcopy(job)
        value["last_result"] = {"status": "listening_complete", "verified": False,
                                "message": job["message"], "listening_job": deepcopy(job)}
        self.load(value)
        for text in (self.page.status.text(), self.page.execution_status.text(), self.page.details.toPlainText()):
            self.assertIn("历史原说明（" + yesterday + "）：官方当日任务已完成", text)
            self.assertNotIn("官方今日任务已完成", text)
            self.assertNotIn("今天记录已确认", text)
        self.assertEqual(self.page._qishui["listening_job"]["message"], job["message"])
        self.assertEqual(self.posts(), [])

    def test_current_job_is_separate_from_current_official_task_progress(self):
        value = live_state()
        today = datetime.now(ZONE).date().isoformat()
        value["qishui"]["comment_job"] = action_job("comment", today)
        self.load(value)
        text = self.page.qishui_comment_result.text()
        self.assertTrue(text.startswith("今日官方评论任务：1 / 4"))
        self.assertIn("本次评论动作记录（任务日期：" + today, text)
        self.assertIn("任务完成：是", text)
        self.assertIn("官方今日任务已完成", text)
        self.assertNotIn("历史评论动作记录", text)
        self.assertEqual(self.posts(), [])

    def test_only_one_today_unstale_official_task_with_strict_counts_is_displayed(self):
        yesterday = (datetime.now(ZONE) - timedelta(days=1)).date().isoformat()
        cases = [({"observed_date": yesterday}, None), ({"observed_date": None}, None),
                 ({"source": "capture_history"}, None), ({"source": "user_screenshot"}, None),
                 ({"historical": True}, None), ({"stale": True}, None),
                 ({"api_task_type": "11004"}, None), ({}, {"completed_num": True, "total_num": 4}),
                 ({}, {"completed_num": -1, "total_num": 4}), ({}, {"completed_num": 5, "total_num": 4}),
                 ({}, {"completed_num": 0, "total_num": 0}), ({}, [1, 4])]
        for changed, progress in cases:
            with self.subTest(changed=changed, progress=progress):
                value = live_state()
                value["tasks"][1].update(changed)
                if progress is not None:
                    value["tasks"][1]["progress"] = progress
                self.load(value)
                self.assertTrue(self.page.qishui_comment_result.text().startswith(
                    "今日官方评论任务：尚未读取可确认的今日进度"))
        value = live_state()
        value["tasks"].append(deepcopy(value["tasks"][1]))
        self.load(value)
        self.assertTrue(self.page.qishui_comment_result.text().startswith(
            "今日官方评论任务：尚未读取可确认的今日进度"))
        self.assertEqual(self.posts(), [])

    def test_backend_unknown_or_historical_flags_are_respected(self):
        today = datetime.now(ZONE).date().isoformat()
        for flag in ("historical", "task_date_known", "task_date_is_today"):
            with self.subTest(flag=flag):
                value = live_state()
                job = action_job("share", today)
                job[flag] = flag == "historical"
                value["qishui"]["share_action_job"] = job
                self.load(value)
                self.assertIn("历史分享动作记录", self.page.qishui_share_result.text())
        self.assertEqual(self.posts(), [])

    def test_local_comment_and_share_request_ids_keep_priority_over_older_public_jobs(self):
        value = live_state()
        today = datetime.now(ZONE).date().isoformat()
        value["qishui"]["comment_job"] = action_job("comment", today)
        value["qishui"]["share_action_job"] = action_job("share", today)
        self.load(value)
        new_comment, new_share = "new-comment-request-0002", "new-share-request-0002"
        self.page._comment_recheck_id = new_comment
        self.page._share_recheck_id = new_share
        self.page._state_loaded(deepcopy(value))
        self.assertIn("当前评论请求结果待同步", self.page.qishui_comment_result.text())
        self.assertIn("较早的评论动作记录", self.page.qishui_comment_result.text())
        self.assertIn("当前分享请求结果待同步", self.page.qishui_share_result.text())
        self.assertIn("较早的分享动作记录", self.page.qishui_share_result.text())
        self.assertEqual(self.page._comment_recheck_id, new_comment)
        self.assertEqual(self.page._share_recheck_id, new_share)
        self.assertEqual(self.posts(), [])
        self.page.recheck_qishui_comment()
        self.page.recheck_qishui_share()
        self.assertEqual(self.posts(), [
            ("POST", "/douyin-fans/api/qishui-comment/recheck", {"request_id": new_comment}),
            ("POST", "/douyin-fans/api/qishui-share-action/recheck", {"request_id": new_share})])
        for private in (new_comment, new_share, value["qishui"]["comment_job"]["request_id"],
                        value["qishui"]["share_action_job"]["request_id"]):
            self.assertNotIn(private, self.page.qishui_comment_result.text())
            self.assertNotIn(private, self.page.qishui_share_result.text())

    def test_missing_public_job_reports_pending_local_results_without_replacing_ids(self):
        value = live_state()
        self.page._comment_recheck_id = "pending-comment-request-001"
        self.page._share_recheck_id = "pending-share-request-001"
        self.page._state_loaded(value)
        self.assertIn("当前评论请求结果待同步", self.page.qishui_comment_result.text())
        self.assertIn("当前分享请求结果待同步", self.page.qishui_share_result.text())
        self.assertEqual(self.page._comment_recheck_id, "pending-comment-request-001")
        self.assertEqual(self.page._share_recheck_id, "pending-share-request-001")
        self.assertEqual(self.posts(), [])

    def test_older_listening_job_does_not_replace_local_recheck_or_active_stop_target(self):
        today = datetime.now(ZONE).date().isoformat()
        current = "current-listening-request-002"
        for old_status in ("listening_playing", "listening_complete"):
            for restore_from_active in (False, True):
                with self.subTest(old_status=old_status, restore_from_active=restore_from_active):
                    value = live_state()
                    value["qishui"]["listening_job"] = action_job("listening", today)
                    value["qishui"]["listening_job"]["status"] = old_status
                    self.load(value)
                    self.page._listening_request_id = current
                    self.page._listening_recheck_id = "" if restore_from_active else current
                    self.page._listening_active_id = current
                    self.page._state_loaded(deepcopy(value))
                    self.assertEqual(self.page._listening_request_id, current)
                    self.assertEqual(self.page._listening_recheck_id, current)
                    self.assertEqual(self.page._listening_active_id, current)
                    self.assertIn("当前听歌请求结果待同步", self.page.qishui_listening_result.text())
                    self.assertIn("较早的听歌动作记录", self.page.qishui_listening_result.text())
                    self.assertTrue(self.page.qishui_listening_stop.isEnabled())
                    self.assertEqual(self.posts(), [])
                    self.page.stop_qishui_listening()
                    self.page.recheck_qishui_listening()
                    self.assertEqual(self.posts(), [
                        ("POST", "/douyin-fans/api/qishui-listen/stop", {"request_id": current}),
                        ("POST", "/douyin-fans/api/qishui-listen/recheck", {"request_id": current})])
                    self.assertEqual(self.page._listening_active_id, current)


if __name__ == "__main__":
    unittest.main()
