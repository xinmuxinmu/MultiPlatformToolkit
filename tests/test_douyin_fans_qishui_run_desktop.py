"""Offline checks for explicit one-click Qishui presets and result feedback."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QLabel

from app.desktop.fans_page import FansPage
from test_douyin_fans_qishui_access_desktop import FakeApi, state

PREFIX = "/douyin-fans/api/qishui-run"
COMMENT = "只愿菌心似我心，定不负相思意！"


def run_state(*, tracks=None, **kwargs):
    value = state(**kwargs)
    value["qishui"]["tracks"] = deepcopy(tracks if tracks is not None else [])
    return value


class FakeRunApi(FakeApi):
    """Capture requests and deliver controlled local callbacks, with no sockets."""
    def __init__(self, value):
        super().__init__(value)
        self.hold = False
        self.error_text = None
        self.pending = []
        self.response = {"ok": True, "message": "已登记本次执行。"}
        self.get_error_text = None
        self.raise_get = False
        self.get_without_data = False

    def get(self, path, callback=None, *, done=None, error=None, **kwargs):
        if not (self.raise_get or self.get_error_text is not None or self.get_without_data):
            return super().get(path, callback, done=done, error=error, **kwargs)
        self.calls.append(("GET", path, None))
        if self.raise_get:
            raise RuntimeError("synthetic private transport detail")
        if self.get_error_text is not None and error:
            error(self.get_error_text)
        if done:
            done()

    def post(self, path, callback=None, *, body=None, done=None, error=None, **kwargs):
        if path not in {PREFIX, PREFIX + "/stop"}:
            return super().post(path, callback, body=body, done=done, error=error, **kwargs)
        self.calls.append(("POST", path, deepcopy(body)))
        request = (callback, done, error)
        if self.hold:
            self.pending.append(request)
        else:
            self.reply(request)

    def reply(self, request=None):
        callback, done, error = request or self.pending.pop(0)
        if self.error_text is not None:
            if error:
                error(self.error_text)
        elif callback:
            callback(deepcopy(self.response))
        if done:
            done()


class QishuiRunDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = FakeRunApi(run_state())
        self.page = FansPage(self.api)
        self.page.refresh()
        self.api.calls.clear()

    def tearDown(self):
        self.page.close()
        self.page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.application.processEvents()

    def load(self, value, *, load_config=False):
        self.api.value = deepcopy(value)
        self.page._state_loaded(deepcopy(value), load_config)
        self.api.calls.clear()

    def posts(self, suffix=""):
        return [row for row in self.api.calls if row[0] == "POST" and row[1] == PREFIX + suffix]

    def combos(self):
        return (self.page.qishui_comment_track, self.page.qishui_share_track,
                self.page.qishui_listening_track)

    def test_presets_are_visible_and_initialization_never_starts_tasks(self):
        self.assertEqual(self.page.qishui_comment_text.toPlainText(), COMMENT)
        self.assertEqual(self.page.qishui_run_start.text(), "开始")
        self.assertEqual(self.page.qishui_run_stop.text(), "停止")
        self.assertTrue(self.page.qishui_manual_button.isCheckable())
        self.assertFalse(self.page.qishui_manual_button.isChecked())
        self.assertTrue(all(combo.currentData() == "" for combo in self.combos()))
        self.assertEqual([row for row in self.api.calls if row[0] == "POST"], [])

    def test_current_catalogue_prefers_named_song_and_otherwise_first_valid_song(self):
        current = run_state(tracks=[{"id": "7", "name": "离线歌曲"},
                                    {"id": "8", "name": "心字拼图"}])
        self.load(current)
        self.assertTrue(all(combo.currentData() == "8" for combo in self.combos()))
        self.load(run_state(tracks=[{"id": "9", "name": "另一首离线歌曲"}]))
        self.assertTrue(all(combo.currentData() == "9" for combo in self.combos()))
        self.assertEqual(self.posts(), [])

    def test_user_song_choices_survive_read_only_state_refresh(self):
        current = run_state(tracks=[{"id": "7", "name": "离线歌曲"},
                                    {"id": "8", "name": "心字拼图"}])
        self.load(current)
        for combo in self.combos():
            combo.setCurrentIndex(combo.findData("7"))
        self.load(current)
        self.assertTrue(all(combo.currentData() == "7" for combo in self.combos()))
        self.assertEqual(self.posts(), [])

    def test_historical_or_stale_catalogue_uses_automatic_rule_not_old_track(self):
        for flag in ("historical", "stale", "tracks_stale"):
            with self.subTest(flag=flag):
                current = run_state(tracks=[{"id": "8", "name": "心字拼图"}])
                self.load(current)
                current["qishui"][flag] = True
                self.load(current)
                self.assertTrue(all(combo.currentData() == "" for combo in self.combos()))
        old = run_state(tracks=[{"id": "8", "name": "心字拼图"}])
        old["qishui"]["tracks_observed_at"] = (
            datetime.now(timezone(timedelta(hours=8))) - timedelta(days=1)).isoformat()
        self.load(old)
        self.assertTrue(all(combo.currentData() == "" for combo in self.combos()))
        self.assertEqual(self.posts(), [])

    def test_start_needs_no_manual_switch_or_catalogue_refresh(self):
        self.assertFalse(self.page.qishui_execution_toggle.isChecked())
        self.assertTrue(self.page.qishui_run_start.isEnabled())
        self.page.qishui_run_start.click()
        calls = self.posts()
        self.assertEqual(len(calls), 1)
        body = calls[0][2]
        self.assertEqual(set(body), {"request_id", "text",
                                     "comment_track_id", "share_track_id", "listening_track_id"})
        self.assertRegex(body["request_id"], r"^[A-Za-z0-9_-]{16,80}$")
        self.assertEqual(body["text"], COMMENT)
        self.assertEqual([body[key] for key in ("comment_track_id", "share_track_id",
                                                "listening_track_id")], ["", "", ""])
        self.assertEqual([row for row in self.api.calls if row[0] == "POST"
                          and row[1] == "/douyin-fans/api/qishui-execution"], [])

    def test_pending_start_is_not_dispatched_twice(self):
        self.api.hold = True
        self.page.start_qishui_run()
        self.page.start_qishui_run()
        self.assertEqual(len(self.posts()), 1)
        self.assertFalse(self.page.qishui_run_start.isEnabled())
        self.assertTrue(self.page.qishui_run_start.isHidden())
        self.assertFalse(self.page.qishui_run_stop.isHidden())
        self.api.reply()

    def test_post_and_state_transport_failures_allow_same_id_manual_retry_only(self):
        self.api.error_text = "synthetic private post detail"
        self.api.get_error_text = "synthetic private read detail"
        self.page.start_qishui_run()
        first = self.posts()[0][2]["request_id"]
        self.assertEqual(len(self.posts()), 1)
        self.assertFalse(self.page._running)
        self.assertFalse(self.page._run_start_pending)
        self.assertFalse(self.page._run_stop_pending)
        self.assertTrue(self.page.qishui_run_start.isEnabled())
        self.assertFalse(self.page.qishui_run_start.isHidden())
        self.assertFalse(self.page.qishui_run_stop.isHidden())
        self.assertTrue(self.page.qishui_run_stop.isEnabled())
        self.assertIn("尚未确认", self.page.execution_status.text())
        self.assertIn("同一请求", self.page.qishui_run_result.text())
        self.assertNotIn("private", self.page.execution_status.text())
        self.page.start_qishui_run()
        self.assertEqual(len(self.posts()), 2)
        self.assertEqual(self.posts()[-1][2]["request_id"], first)
        self.page.qishui_run_stop.click()
        self.assertEqual(self.posts("/stop"), [("POST", PREFIX + "/stop", {})])
        self.assertEqual(self.page._run_request_id, first)
        self.assertFalse(self.page.qishui_run_stop.isHidden())
        self.api.get_error_text = None
        self.load(run_state())
        self.assertTrue(self.page.qishui_run_stop.isHidden())

    def test_successful_post_with_missing_or_raising_state_read_keeps_retry_intent(self):
        for mode in ("get_without_data", "raise_get"):
            with self.subTest(mode=mode):
                setattr(self.api, mode, True)
                self.page.start_qishui_run()
                identifier = self.posts()[-1][2]["request_id"]
                count = len(self.posts())
                self.assertFalse(self.page._running)
                self.assertTrue(self.page.qishui_run_start.isEnabled())
                self.assertIn("尚未确认", self.page.execution_status.text())
                self.assertNotIn("private", self.page.execution_status.text())
                setattr(self.api, mode, False)
                self.page.start_qishui_run()
                self.assertEqual(len(self.posts()), count + 1)
                self.assertEqual(self.posts()[-1][2]["request_id"], identifier)

    def test_lost_stop_readback_preserves_known_running_state_and_stop_control(self):
        current = run_state(running=True, enabled=True)
        current["qishui"]["run_job"] = {"status": "run_running", "message": "正在执行。"}
        self.load(current)
        self.api.get_error_text = "synthetic private read detail"
        self.page.stop_qishui_run()
        self.assertTrue(self.page._running)
        self.assertFalse(self.page._run_stop_pending)
        self.assertTrue(self.page.qishui_run_stop.isEnabled())
        self.assertTrue(self.page.qishui_run_start.isHidden())
        self.assertIn("停止结果尚未确认", self.page.execution_status.text())
        self.assertEqual(self.posts("/stop"), [("POST", PREFIX + "/stop", {})])
        self.assertEqual(self.posts(), [])

    def test_login_saved_clears_prior_run_intent_and_opens_execution_without_post(self):
        self.api.error_text = "synthetic transport interruption"
        self.page.start_qishui_run()
        previous = self.posts()[-1][2]["request_id"]
        self.api.calls.clear()
        self.page.tabs.setCurrentIndex(self.page.task_tab)
        self.page._qishui_login_saved()
        self.assertEqual(self.page._run_request_id, "")
        self.assertIsNone(self.page._run_payload_signature)
        self.assertEqual(self.page.tabs.currentIndex(), self.page.qishui_execution_tab)
        self.assertEqual(self.posts(), [])
        self.page.start_qishui_run()
        self.assertNotEqual(self.posts()[-1][2]["request_id"], previous)

    def test_active_or_unrelated_result_reuses_id_and_confirmed_stop_allows_restart(self):
        self.page.start_qishui_run()
        first = self.posts()[-1][2]["request_id"]
        current = run_state(running=True, enabled=True)
        current["qishui"]["run_job"] = {"request_id": first, "status": "run_running"}
        self.load(current)
        self.api.get_error_text = "synthetic private read detail"
        self.page.stop_qishui_run()
        self.assertEqual(self.page._run_request_id, first)
        self.assertTrue(self.page._running)
        self.api.get_error_text = None
        for status, identifier in (("run_running", first),
                                   ("run_stopped", "different-run")):
            current = run_state()
            current["qishui"]["run_job"] = {"request_id": identifier, "status": status}
            self.load(current)
            self.page.start_qishui_run()
            self.assertEqual(self.posts()[-1][2]["request_id"], first)
        current["qishui"]["run_job"] = {"request_id": first, "status": "run_stopped"}
        self.api.value = deepcopy(current)
        self.page.stop_qishui_run()
        self.assertEqual(self.page._run_request_id, first)
        before = len(self.posts())
        self.page.start_qishui_run()
        self.assertEqual(len(self.posts()), before + 1)
        self.assertNotEqual(self.posts()[-1][2]["request_id"], first)

    def test_explicit_restart_after_each_observed_terminal_run_uses_a_new_request(self):
        self.page.start_qishui_run()
        first = self.posts()[-1][2]["request_id"]
        for status in ("run_blocked", "run_unconfirmed", "run_stopped", "run_complete"):
            with self.subTest(status=status):
                current = run_state()
                current["qishui"]["run_job"] = {"request_id": first, "status": status}
                self.load(current)
                self.page.start_qishui_run()
                next_id = self.posts()[-1][2]["request_id"]
                self.assertNotEqual(next_id, first)
                first = next_id

    def test_unknown_start_readback_does_not_restart_from_a_stale_terminal_record(self):
        self.page.start_qishui_run()
        first = self.posts()[-1][2]["request_id"]
        current = run_state()
        current["qishui"]["run_job"] = {"request_id": first, "status": "run_blocked"}
        self.load(current)
        self.page._run_start_unconfirmed = True
        self.api.get_error_text = "synthetic read interruption"
        self.page.start_qishui_run()
        self.assertEqual(self.posts()[-1][2]["request_id"], first)

    def test_start_explains_priority_and_rotation_while_single_action_is_one_song(self):
        labels = "\n".join(label.text() for label in self.page.qishui_access_card.findChildren(QLabel))
        self.assertIn("优先使用所选歌曲", labels)
        self.assertIn("轮换同歌手有效歌曲", labels)
        self.assertIn("单项操作只执行所选的一首", labels)
        self.assertIn("歌曲分享（2次）", labels)
        self.assertNotIn("nono", self.page.limitations.text())
        self.assertIn("歌曲分享任务", self.page.qishui_share_note.text())

    def test_lost_response_reuses_request_but_editing_preset_creates_new_intent(self):
        self.api.error_text = "synthetic transport interruption"
        self.page.start_qishui_run()
        first = self.posts()[-1][2]["request_id"]
        self.page.start_qishui_run()
        self.assertEqual(self.posts()[-1][2]["request_id"], first)
        self.page.qishui_comment_text.setPlainText(COMMENT + "♪")
        self.page.start_qishui_run()
        second = self.posts()[-1][2]["request_id"]
        self.assertNotEqual(second, first)
        self.page.qishui_comment_track.addItem("另一首明确歌曲", "9")
        self.page.qishui_comment_track.setCurrentIndex(
            self.page.qishui_comment_track.findData("9"))
        self.page.start_qishui_run()
        self.assertNotEqual(self.posts()[-1][2]["request_id"], second)
        self.load(run_state(tracks=[{"id": "7", "name": "离线歌曲"},
                                    {"id": "8", "name": "心字拼图"}]))
        for combo in self.combos():
            previous = self.posts()[-1][2]["request_id"] if self.posts() else None
            combo.setCurrentIndex(combo.findData("7"))
            self.page.start_qishui_run()
            current = self.posts()[-1][2]["request_id"]
            if previous is not None:
                self.assertNotEqual(current, previous)

    def test_stop_remains_available_while_run_is_busy(self):
        current = run_state(running=True, enabled=True)
        current["qishui"]["run_job"] = {"status": "run_running",
            "message": "正在按预设执行。"}
        self.load(current)
        self.assertTrue(self.page.qishui_run_stop.isEnabled())
        self.page.qishui_run_stop.click()
        self.assertEqual(self.posts("/stop"), [("POST", PREFIX + "/stop", {})])
        self.assertEqual(self.posts(), [])

    def test_start_guards_unsaved_missing_session_and_invalid_presets(self):
        self.page.artist.setText("未保存歌手")
        self.page.start_qishui_run()
        self.assertEqual(self.posts(), [])
        self.assertIn("保存", self.page.execution_status.text())
        for key, value in (("qishui_artist_id", "invalid"), ("qishui_anchor_uid", "")):
            current = run_state()
            current["config"][key] = value
            self.load(current, load_config=True)
            self.page.start_qishui_run()
            self.assertEqual(self.posts(), [])
        self.load(run_state(session=False), load_config=True)
        self.page.start_qishui_run()
        self.assertEqual(self.posts(), [])
        self.load(run_state(), load_config=True)
        for value in ("", "x" * 301):
            self.page.qishui_comment_text.setPlainText(value)
            self.page.start_qishui_run()
            self.assertEqual(self.posts(), [])
        self.page.qishui_comment_text.setPlainText(COMMENT)
        self.load(run_state(provider="douyin"), load_config=True)
        self.page.start_qishui_run()
        self.assertEqual(self.posts(), [])

    def test_failed_run_and_pc_only_login_keep_clear_unconfirmed_feedback(self):
        message = "当前仅完成PC登录，缺少原生任务会话，未发布、转发或播放。"
        current = run_state()
        current["qishui"].update(tasks_available=False,
            run_job={"status": "run_blocked", "message": message})
        self.load(current)
        self.assertIn(message, self.page.execution_status.text())
        self.assertEqual(self.posts(), [])


if __name__ == "__main__":
    unittest.main()
