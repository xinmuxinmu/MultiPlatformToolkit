"""Offline coverage for the combined task entry and right-hand fans log."""
from copy import deepcopy
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QMessageBox

from app.desktop.fans_page import FansPage
from app.desktop.log_view import RuntimeLog


def snapshot(provider="douyin"):
    return {
        "config": {"provider": provider, "artist": "测试歌手",
                   "circle_url": "https://www.douyin.com/", "account_id": "",
                   "qishui_session_file": "C:/offline/session.json",
                   "qishui_capture_file": "", "qishui_artist_id": "123",
                   "qishui_anchor_uid": "456", "qishui_room_id": "0"},
        "running": False, "accounts": {"accounts": []},
        "tasks": [], "qishui": {}, "http_probe": {},
    }


class FakeApi:
    def __init__(self, value):
        self.value = deepcopy(value)
        self.calls = []
        self.deferred = False
        self.requests = []

    def get(self, path, callback=None, *, done=None, **_):
        self.calls.append(("GET", path, None))
        if self.deferred:
            self.requests.append((callback, done))
            return
        if callback:
            callback(deepcopy(self.value))
        if done:
            done()

    def post(self, path, callback=None, *, body=None, done=None, **_):
        self.calls.append(("POST", path, deepcopy(body)))
        if self.deferred:
            self.requests.append((callback, done))
            return
        if path.endswith("/config"):
            self.value["config"].update(body)
        if callback:
            callback({"ok": True})
        if done:
            done()


class FansRuntimeWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = FakeApi(snapshot())
        self.page = FansPage(self.api)

    def tearDown(self):
        self.page.close()
        self.page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.application.processEvents()

    def test_combined_run_waits_for_actual_state_response(self):
        self.api.deferred = True
        self.page.on_activate()
        self.assertFalse(self.page.config_loaded)
        with patch("app.desktop.fans_page.QMessageBox.question") as question:
            self.assertFalse(self.page.run())
        question.assert_not_called()
        self.assertIn("正在读取", self.page.status.text())
        callback, _done = self.api.requests.pop()
        callback(deepcopy(self.api.value))
        self.assertTrue(self.page.config_loaded)

    def test_run_keeps_confirmation_and_reports_cancel(self):
        self.page.refresh()
        with patch("app.desktop.fans_page.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.No):
            self.assertFalse(self.page.run())
        self.assertIn("已取消", self.page.status.text())
        self.assertEqual([call for call in self.api.calls if call[0] == "POST"], [])

    def test_run_only_uses_existing_free_checkin_for_both_providers(self):
        for provider in ("douyin", "qishui"):
            with self.subTest(provider=provider):
                self.api.value = snapshot(provider)
                self.page.refresh()
                self.api.calls.clear()
                with patch("app.desktop.fans_page.QMessageBox.question",
                           return_value=QMessageBox.StandardButton.Yes) as question:
                    self.assertTrue(self.page.run())
                question.assert_called_once()
                posts = [call[1] for call in self.api.calls if call[0] == "POST"]
                self.assertEqual(posts, ["/douyin-fans/api/checkin"])

    def test_run_does_not_save_or_execute_unsaved_settings(self):
        self.page.refresh()
        self.page.artist.setText("未保存的目标")
        with patch("app.desktop.fans_page.QMessageBox.question") as question:
            self.assertFalse(self.page.run())
        question.assert_not_called()
        self.assertIn("未保存", self.page.status.text())
        self.assertFalse(any(call[0] == "POST" for call in self.api.calls))

    def test_save_stays_pending_until_saved_state_is_read_back(self):
        self.page.refresh()
        self.api.deferred = True
        self.page.save()
        self.assertTrue(self.page.has_pending_account_operation())
        callback, done = self.api.requests.pop(0)
        callback({"ok": True})
        done()
        self.assertTrue(self.page.has_pending_account_operation())
        callback, finish = self.api.requests.pop(0)
        callback(deepcopy(self.api.value))
        finish()
        finish()
        self.assertFalse(self.page.has_pending_account_operation())

    def test_action_stays_pending_through_last_state_readback(self):
        self.page.refresh()
        self.api.deferred = True
        self.assertTrue(self.page.action("refresh"))
        self.assertTrue(self.page.has_pending_account_operation())
        callback, done = self.api.requests.pop(0)
        callback({"ok": True})
        done()
        done()
        self.assertEqual(len(self.api.requests), 2)
        self.assertTrue(self.page.has_pending_account_operation())
        for callback, finish in self.api.requests:
            if callback:
                callback(deepcopy(self.api.value))
            if finish:
                finish()
        self.assertFalse(self.page.has_pending_account_operation())

    def test_refresh_accounts_preserves_unsaved_draft(self):
        self.page.refresh()
        self.page.artist.setText("未保存的目标")
        self.page.refresh_accounts()
        self.assertEqual(self.page.artist.text(), "未保存的目标")
        self.assertFalse(self.page._account_refresh_pending)

    def test_runtime_log_is_on_right_across_all_content_tabs(self):
        self.page.refresh()
        self.page.resize(1240, 820)
        self.page.show()
        self.application.processEvents()
        self.assertIsInstance(self.page.log, RuntimeLog)
        self.assertIs(self.page.log_tabs.currentWidget(), self.page.log)
        left = self.page.tabs.mapTo(self.page, self.page.tabs.rect().topRight()).x()
        right = self.page.log_tabs.mapTo(self.page, self.page.log_tabs.rect().topLeft()).x()
        self.assertGreater(right, left)
        for index in range(self.page.tabs.count()):
            if self.page.tabs.isTabVisible(index):
                self.page.tabs.setCurrentIndex(index)
                self.application.processEvents()
                self.assertTrue(self.page.log.isVisibleTo(self.page))

    def test_short_task_view_scrolls_without_compressing_actions_or_moving_log(self):
        self.page.refresh()
        self.page.resize(660, 320)
        self.page.show()
        self.application.processEvents()
        scroll = self.page.task_scroll
        self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
        self.assertGreater(scroll.widget().height(), scroll.viewport().height())
        for button in (self.page.qr_button, self.page.checkin_button,
                       self.page.refresh_button, self.page.more_button, self.page.open_button):
            card = button.parentWidget()
            self.assertLess(button.mapTo(card, button.rect().bottomRight()).y(), card.height())
        position = self.page.log.mapTo(self.page, self.page.log.rect().topLeft())
        scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
        self.application.processEvents()
        self.assertEqual(self.page.log.mapTo(self.page, self.page.log.rect().topLeft()), position)
        self.assertTrue(self.page.log.isVisibleTo(self.page))

    def test_logs_append_compactly_and_do_not_duplicate_unchanged_poll(self):
        self.page.refresh()
        self.page.log.clear()
        self.page._set_status("第一条\n\n  \n说明")
        self.page._set_status("第二条")
        self.page._set_status("第二条")
        text = self.page.log.toPlainText()
        self.assertNotIn("\n\n", text)
        self.assertLess(text.index("第一条"), text.index("第二条"))
        self.assertEqual(text.count("第二条"), 1)
        self.page.resize(1000, 600)
        self.page.show()
        for index in range(150):
            self.page._set_status("进度 " + str(index))
        self.application.processEvents()
        bar = self.page.log.verticalScrollBar()
        self.assertEqual(bar.value(), bar.maximum())

    def test_task_selection_keeps_runtime_log_intact(self):
        self.api.value["tasks"] = [{"id": "daily", "title": "每日签到",
                                     "kind": "checkin", "reason": "任务规则"}]
        self.page.refresh()
        previous = self.page.log.toPlainText()
        self.page.tasks.setCurrentItem(self.page.tasks.topLevelItem(0))
        self.assertEqual(self.page.log.toPlainText(), previous)
        self.assertIn("每日签到", self.page.details.toPlainText())
        self.assertNotIn("\n\n", self.page.details.toPlainText())


if __name__ == "__main__":
    unittest.main()
