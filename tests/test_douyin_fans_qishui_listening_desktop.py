"""Offline Qt checks for explicit, silent listening and immediate stop."""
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


def live_state():
    observed = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
    return {
        "config": {"provider": "qishui", "artist": "离线测试歌手", "circle_url": "",
                   "account_id": "", "qishui_session_file": "C:/offline/session.json",
                   "qishui_capture_file": "C:/offline/capture.zip", "qishui_artist_id": "123",
                   "qishui_anchor_uid": "456", "qishui_room_id": "0",
                   "qishui_execution_enabled": True},
        "running": False, "accounts": {"accounts": []}, "last_observed_at": observed,
        "http_probe": {},
        "tasks": [{"id": "listen", "title": "听歌20分钟", "kind": "playback",
                   "source": "official_http_snapshot", "historical": False, "stale": False,
                   "observed_at": observed, "progress": {"completed_num": 389, "total_num": 1200}}],
        "qishui": {"session_configured": True, "capabilities": {"report_fan_listening": True},
                    "execution_enabled": True,
                    "artist": {"id": "123", "name": "离线测试歌手"},
                    "tracks": [{"id": "7", "name": "测试歌曲一"}, {"id": "8", "name": "测试歌曲二"}],
                    "tracks_observed_at": observed, "tracks_stale": False,
                    "historical": False, "stale": False},
    }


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


class QishuiListeningDesktopTests(unittest.TestCase):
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

    def choose(self, identifier="7"):
        self.page.qishui_listening_track.setCurrentIndex(
            self.page.qishui_listening_track.findData(identifier))

    def posts(self):
        return [call for call in self.api.calls if call[0] == "POST"]

    def test_card_prefills_live_song_without_starting_automatically(self):
        self.assertTrue(self.page.qishui_execution_scroll.isAncestorOf(self.page.qishui_listening_card))
        self.assertFalse(self.page.tabs.widget(0).isAncestorOf(self.page.qishui_listening_card))
        self.assertEqual(self.page.qishui_listening_track.currentData(), "7")
        self.assertTrue(self.page.qishui_listening_submit.isEnabled())
        self.assertTrue(self.page.qishui_listening_submit.isHidden())
        self.assertFalse(self.page.qishui_listening_stop.isEnabled())
        self.assertIn("固定静音", self.page.qishui_listening_note.text())
        self.assertEqual(self.posts(), [])
        self.page.qishui_listening_track.setCurrentIndex(0)
        self.assertFalse(self.page.qishui_listening_submit.isEnabled())
        self.page.submit_qishui_listening()
        self.assertEqual(self.posts(), [])

    def test_start_sends_only_request_id_and_explicit_track(self):
        self.choose()
        self.assertTrue(self.page.qishui_listening_submit.isEnabled())
        self.page.qishui_listening_submit.click()
        posts = self.posts()
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0][1], "/douyin-fans/api/qishui-listen")
        self.assertEqual(set(posts[0][2]), {"request_id", "track_id"})
        self.assertEqual(posts[0][2]["track_id"], "7")
        self.assertRegex(posts[0][2]["request_id"], r"^[A-Za-z0-9_-]{16,80}$")
        self.assertTrue(self.page.qishui_listening_stop.isEnabled())

    def test_repeated_start_reuses_intent_until_song_changes(self):
        self.choose()
        self.page.submit_qishui_listening()
        original = self.posts()[-1][2]["request_id"]
        self.page.submit_qishui_listening()
        self.assertEqual(self.posts()[-1][2]["request_id"], original)
        self.choose("8")
        self.page.submit_qishui_listening()
        self.assertNotEqual(self.posts()[-1][2]["request_id"], original)

    def test_stop_bypasses_busy_unsaved_and_provider_guards(self):
        self.choose()
        self.page.submit_qishui_listening()
        request_id = self.posts()[-1][2]["request_id"]
        self.page._running = True
        self.page.qishui_session_file.setText("C:/changed-unsaved.json")
        self.page.provider.setCurrentIndex(self.page.provider.findData("douyin"))
        self.page._update_provider_ui()
        self.assertTrue(self.page.qishui_listening_stop.isEnabled())
        self.assertTrue(self.page.tabs.isTabVisible(self.page.qishui_execution_tab))
        self.api.calls.clear()
        self.page.qishui_listening_stop.click()
        self.assertEqual(self.posts(), [("POST", "/douyin-fans/api/qishui-listen/stop",
                                         {"request_id": request_id})])

    def test_restore_running_job_can_stop_without_manually_selecting_song(self):
        value = live_state()
        value["running"] = True
        value["qishui"]["listening_job"] = {"request_id": "restored_listen_123",
                                                   "status": "listening_playing", "audio_muted": True}
        self.load(value)
        self.assertEqual(self.page.qishui_listening_track.currentData(), "7")
        self.assertFalse(self.page.qishui_listening_submit.isEnabled())
        self.assertTrue(self.page.qishui_listening_stop.isEnabled())
        self.page.qishui_listening_stop.click()
        self.assertEqual(self.posts()[0][2], {"request_id": "restored_listen_123"})

    def test_recheck_sends_only_original_id_and_never_replays(self):
        value = live_state()
        value["qishui"]["listening_job"] = {"request_id": "ambiguous_listen_123",
                                                   "status": "listening_ambiguous",
                                                   "accepted": False, "ambiguous": True}
        self.load(value)
        self.assertTrue(self.page.qishui_listening_recheck.isEnabled())
        self.assertFalse(self.page.qishui_listening_stop.isEnabled())
        self.page.qishui_listening_recheck.click()
        self.assertEqual(self.posts(), [("POST", "/douyin-fans/api/qishui-listen/recheck",
                                         {"request_id": "ambiguous_listen_123"})])

    def test_gates_unavailable_configuration_and_invalid_observations(self):
        variants = []
        for field in ("qishui_session_file", "qishui_capture_file", "qishui_artist_id", "qishui_anchor_uid"):
            value = live_state()
            value["config"][field] = ""
            if field == "qishui_session_file":
                value["qishui"]["session_configured"] = False
            variants.append(value)
        for change in ({"historical": True}, {"stale": True}, {"tracks_stale": True},
                       {"capabilities": {"report_fan_listening": False}}):
            value = live_state()
            value["qishui"].update(change)
            variants.append(value)
        for timestamp in ("", "2020-01-01T00:00:00+08:00", "invalid", "2026-11-29T00:00:00"):
            value = live_state()
            value["qishui"]["tracks_observed_at"] = timestamp
            variants.append(value)
        value = live_state()
        value["tasks"] = []
        variants.append(value)
        value = live_state()
        value["tasks"][0]["progress"]["completed_num"] = 1200
        variants.append(value)
        for index, value in enumerate(variants):
            with self.subTest(index=index):
                self.load(value)
                self.choose()
                self.assertFalse(self.page.qishui_listening_submit.isEnabled())
                self.page.submit_qishui_listening()
                self.assertEqual(self.posts(), [])

    def test_expired_task_observation_blocks_even_current_catalog(self):
        value = live_state()
        value["tasks"][0]["observed_at"] = (datetime.now(timezone(timedelta(hours=8)))
                                                         - timedelta(minutes=6)).isoformat()
        self.load(value)
        self.choose()
        self.assertFalse(self.page.qishui_listening_submit.isEnabled())

    def test_official_progress_above_target_is_complete_and_prevents_start(self):
        value = live_state()
        value["tasks"][0]["progress"] = {"completed_num": 1224, "total_num": 1200}
        self.load(value)
        self.choose()
        self.assertFalse(self.page.qishui_listening_submit.isEnabled())
        self.assertIn("任务已满", self.page.qishui_listening_submit.toolTip())
        self.page.submit_qishui_listening()
        self.assertEqual(self.posts(), [])

    def test_unsaved_configuration_and_busy_block_start(self):
        self.choose()
        self.page.artist.setText("未保存歌手")
        self.assertFalse(self.page.qishui_listening_submit.isEnabled())
        self.page.submit_qishui_listening()
        self.assertEqual(self.posts(), [])
        value = live_state()
        value["running"] = True
        self.load(value)
        self.choose()
        self.assertFalse(self.page.qishui_listening_submit.isEnabled())

    def test_catalog_observation_change_resets_intent_then_prefills_live_song(self):
        self.choose()
        self.page.submit_qishui_listening()
        original = self.page._listening_request_id
        value = live_state()
        value["qishui"]["tracks"][0]["name"] = "新的曲目资料"
        self.load(value)
        self.assertEqual(self.page.qishui_listening_track.currentData(), "7")
        self.assertEqual(self.page._listening_request_id, "")
        self.assertEqual(self.posts(), [])
        self.choose()
        self.page.submit_qishui_listening()
        self.assertNotEqual(self.page._listening_request_id, original)

    def test_official_completion_is_separate_from_audio_and_receipt(self):
        value = live_state()
        value["qishui"]["listening_job"] = {"request_id": "finished_listen_123",
            "status": "listening_accepted", "audio_muted": True, "elapsed_seconds": 224.2,
            "rendered_seconds": 223.915, "measured_seconds": 223.915, "accepted": True,
            "task_complete": False, "counter_before": {"completed_num": 389, "total_num": 1200},
            "counter_after": {"completed_num": 389, "total_num": 1200}}
        self.load(value)
        result = self.page.qishui_listening_result.text()
        self.assertIn("设备播放：223.915 秒", result)
        self.assertIn("上报回执：已确认", result)
        self.assertIn("官方任务完成：尚未确认", result)
        self.assertIn("官方复查：389 / 1200 秒", result)
        self.assertFalse(self.page.qishui_listening_stop.isEnabled())

    def test_saved_capture_or_artist_change_resets_intent(self):
        for field, replacement in (("qishui_capture_file", "C:/offline/new-capture.zip"),
                                   ("artist", "更新的歌手名称")):
            with self.subTest(field=field):
                self.load(live_state())
                self.choose()
                self.page.submit_qishui_listening()
                previous = self.page._listening_request_id
                value = live_state()
                value["config"][field] = replacement
                self.load(value)
                self.assertEqual(self.page._listening_request_id, "")
                self.assertEqual(self.page.qishui_listening_track.currentData(), "7")
                self.assertEqual(self.posts(), [])
                self.choose()
                self.page.submit_qishui_listening()
                self.assertNotEqual(self.page._listening_request_id, previous)


if __name__ == "__main__":
    unittest.main()
