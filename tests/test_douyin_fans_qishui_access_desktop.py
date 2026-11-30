"""Offline Qt checks for explicit Qishui login access and execution control."""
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
from PySide6.QtWidgets import QApplication

from app.desktop.fans_page import FansPage


def state(*, enabled=False, running=False, provider="qishui", session=True):
    observed = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
    return {
        "config": {
            "provider": provider, "artist": "离线测试歌手",
            "circle_url": "" if provider == "qishui" else "https://www.douyin.com/",
            "account_id": "", "qishui_execution_enabled": enabled,
            "qishui_session_file": "C:/offline/session.json" if session else "",
            "qishui_capture_file": "C:/offline/capture.zip",
            "qishui_artist_id": "123", "qishui_anchor_uid": "456", "qishui_room_id": "0",
        },
        "running": running, "accounts": {"accounts": []}, "last_observed_at": observed,
        "http_probe": {},
        "tasks": [{"id": "listen", "title": "听歌20分钟", "kind": "playback",
                   "source": "official_http_snapshot", "observed_at": observed,
                   "historical": False, "stale": False,
                   "progress": {"completed_num": 0, "total_num": 1200}}],
        "qishui": {"session_configured": session, "execution_enabled": enabled,
                    "capabilities": {"report_fan_listening": True},
                    "tracks": [{"id": "7", "name": "离线歌曲"}],
                    "tracks_observed_at": observed, "tracks_stale": False,
                    "historical": False, "stale": False},
    }


class FakeApi:
    def __init__(self, value):
        self.value = deepcopy(value)
        self.calls = []
        self.reject_switch = False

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
        if path == "/douyin-fans/api/qishui-execution" and not self.reject_switch:
            self.value["config"]["qishui_execution_enabled"] = body["enabled"]
            self.value["qishui"]["execution_enabled"] = body["enabled"]
        if callback:
            callback({"ok": True})
        if done:
            done()


class QishuiAccessDesktopTests(unittest.TestCase):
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
        return [row for row in self.api.calls if row[0] == "POST"]

    def choose(self):
        self.page.qishui_comment_track.setCurrentIndex(self.page.qishui_comment_track.findData("7"))
        self.page.qishui_comment_text.setPlainText("本人本次输入的离线测试评论。")
        self.page.qishui_share_track.setCurrentIndex(self.page.qishui_share_track.findData("7"))
        self.page.qishui_listening_track.setCurrentIndex(self.page.qishui_listening_track.findData("7"))

    def test_login_entry_is_available_without_a_preexisting_session(self):
        self.load(state(session=False))
        self.assertTrue(self.page.qr_button.isEnabled())
        self.assertEqual(self.page.qr_button.text(), "登录")
        with (patch("app.desktop.fans_page.open_qishui_login") as login,
              patch("app.desktop.fans_page.open_douyin_qr_login") as douyin):
            self.page.qr_button.click()
        login.assert_called_once_with(self.api, self.page, self.page._qishui_login_saved)
        douyin.assert_not_called()
        self.assertEqual(self.posts(), [])

    def test_execution_tab_uses_the_single_login_entry_on_task_page(self):
        self.assertTrue(self.page.qishui_execution_scroll.isAncestorOf(self.page.qishui_access_card))
        self.assertFalse(hasattr(self.page, "qishui_login_button"))
        with patch("app.desktop.fans_page.open_qishui_login") as login:
            self.page.qr_button.click()
        login.assert_called_once()

    def test_login_connection_callback_reads_back_saved_configuration(self):
        self.page._qishui_login_saved({"connected": True})
        self.assertEqual(self.api.calls, [("GET", "/douyin-fans/api/state", None)])

    def test_login_refuses_unsaved_configuration_and_busy_state(self):
        with patch("app.desktop.fans_page.open_qishui_login") as login:
            self.page.artist.setText("未保存修改")
            self.page.qr_login()
            self.assertIn("保存设置", self.page.status.text())
            self.load(state(running=True))
            self.page.qr_login()
        login.assert_not_called()

    def test_douyin_qr_login_keeps_its_original_handler(self):
        self.load(state(provider="douyin"))
        self.assertEqual(self.page.qr_button.text(), "扫码登录")
        with (patch("app.desktop.fans_page.open_qishui_login") as qishui,
              patch("app.desktop.fans_page.open_douyin_qr_login") as douyin):
            self.page.qr_button.click()
        qishui.assert_not_called()
        douyin.assert_called_once()

    def test_closed_switch_blocks_only_new_submissions(self):
        self.choose()
        self.assertFalse(self.page.qishui_comment_submit.isEnabled())
        self.assertFalse(self.page.qishui_share_submit.isEnabled())
        self.assertFalse(self.page.qishui_listening_submit.isEnabled())
        self.page.submit_qishui_comment()
        self.page.submit_qishui_share()
        self.page.submit_qishui_listening()
        self.assertEqual(self.posts(), [])
        self.assertIn("执行开关已关闭", self.page.status.text())
        self.assertTrue(self.page.refresh_button.isEnabled())
        self.assertFalse(hasattr(self.page, "qishui_share_prepare"))

    def test_switch_persists_and_reads_back_without_executing_tasks(self):
        self.page.qishui_execution_toggle.click()
        self.assertEqual(self.posts(), [("POST", "/douyin-fans/api/qishui-execution", {"enabled": True})])
        self.assertTrue(self.page.qishui_execution_toggle.isChecked())
        self.assertTrue(self.page._qishui_execution_enabled())
        self.assertFalse(self.page._execution_switch_pending)
        self.assertIn(("GET", "/douyin-fans/api/state", None), self.api.calls)
        self.assertTrue(self.page.qishui_comment_submit.isEnabled())
        self.assertTrue(self.page.qishui_comment_submit.isHidden())

    def test_switch_failure_restores_authoritative_false_state(self):
        self.api.reject_switch = True
        self.page.qishui_execution_toggle.click()
        self.assertFalse(self.page.qishui_execution_toggle.isChecked())
        self.assertFalse(self.page._qishui_execution_enabled())
        self.assertFalse(self.page._execution_switch_pending)

    def test_enabled_switch_prefills_defaults_but_still_requires_explicit_submission(self):
        self.load(state(enabled=True))
        self.assertTrue(self.page.qishui_comment_submit.isEnabled())
        self.assertTrue(self.page.qishui_comment_submit.isHidden())
        self.assertFalse(self.page.qishui_manual_button.isChecked())
        self.assertEqual(self.posts(), [])
        self.choose()
        self.assertTrue(self.page.qishui_comment_submit.isEnabled())
        self.assertTrue(self.page.qishui_share_submit.isEnabled())
        self.assertTrue(self.page.qishui_listening_submit.isEnabled())
        self.assertEqual(self.posts(), [])
        self.page.submit_qishui_share()
        self.assertEqual(self.posts()[0][1], "/douyin-fans/api/qishui-share-action")
        self.assertEqual(set(self.posts()[0][2]), {"request_id", "track_id"})

    def test_switch_can_close_while_running_but_cannot_enable_while_running(self):
        self.load(state(enabled=True, running=True))
        self.assertTrue(self.page.qishui_execution_toggle.isEnabled())
        self.page.qishui_execution_toggle.click()
        self.assertEqual(self.posts(), [("POST", "/douyin-fans/api/qishui-execution", {"enabled": False})])
        self.assertFalse(self.page.qishui_execution_toggle.isEnabled())
        self.page._set_qishui_execution(True)
        self.assertEqual(len(self.posts()), 1)

    def test_disabled_switch_keeps_rechecks_and_stop_available(self):
        value = state()
        value["qishui"].update(
            comment_job={"request_id": "comment-request-12345"},
            share_action_job={"request_id": "share-request-123456"},
            listening_job={"request_id": "listen-request-12345", "status": "listening_playing"})
        self.load(value)
        self.assertTrue(self.page.qishui_comment_recheck.isEnabled())
        self.assertTrue(self.page.qishui_share_recheck.isEnabled())
        self.assertTrue(self.page.qishui_listening_recheck.isEnabled())
        self.assertTrue(self.page.qishui_listening_stop.isEnabled())
        self.page.qishui_listening_stop.click()
        self.assertEqual(self.posts()[0][1], "/douyin-fans/api/qishui-listen/stop")

    def test_non_boolean_or_explicit_false_server_value_never_enables_execution(self):
        for value in ("true", 1, None, False):
            with self.subTest(value=value):
                reply = state(enabled=True)
                reply["qishui"]["execution_enabled"] = value
                self.load(reply)
                self.assertFalse(self.page._qishui_execution_enabled())
                self.assertFalse(self.page.qishui_execution_toggle.isChecked())


if __name__ == "__main__":
    unittest.main()
