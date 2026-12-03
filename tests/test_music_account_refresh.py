"""Changing shared accounts cannot save stale credentials from open task drafts."""
import os
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QPlainTextEdit, QScrollArea
from app.desktop.music_signin_page import MusicSigninPage
from app.desktop.task_page import TaskPage
from app.desktop import window as desktop


class DeferredApi(QObject):
    error = Signal(str)

    def __init__(self, base_url="http://fake", parent=None):
        super().__init__(parent)
        self.base_url, self.headers = base_url, {}
        self.requests, self.posts, self.post_requests = [], [], []

    def get(self, path, callback=None, **kwargs):
        self.requests.append((path, callback, kwargs.get("done")))

    def post(self, path, callback=None, **kwargs):
        self.posts.append((path, deepcopy(kwargs.get("body"))))
        self.post_requests.append((path, callback, kwargs.get("done")))

    def take_post(self, path):
        index = next(i for i, request in enumerate(self.post_requests) if request[0] == path)
        return self.post_requests.pop(index)

    def take(self, path):
        index = next(i for i, request in enumerate(self.requests) if request[0] == path)
        return self.requests.pop(index)

    def answer(self, path, data):
        request = self.take(path)
        self.deliver(request, data)

    @staticmethod
    def deliver(request, data):
        if request[1]:
            request[1](deepcopy(data))
        if request[2]:
            request[2]()


class MusicAccountRefreshTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = DeferredApi()
        self.page = MusicSigninPage(self.api)
        self.addCleanup(self.page.deleteLater)
        for page in self.page.pages:
            page.loaded(self.state(page.prefix, "old"))

    @staticmethod
    def state(prefix, suffix):
        config = {"cookie": "cookie-" + suffix}
        if prefix == "/qq":
            config.update(sign_enable=True, medal_selected_ids=[])
        elif prefix == "/netease-fans":
            config.update(collect_enable=True, device_id="device-" + suffix, mission_ids=[])
        else:
            config.update(listen_enable=True, token="token-" + suffix, userid="uid-" + suffix,
                          mid="mid-" + suffix, dfid="dfid-" + suffix, platform="standard",
                          web_cookie="web-" + suffix, concept_sign_userid="concept-uid-" + suffix,
                          concept_sign_token="concept-token-" + suffix,
                          concept_sign_thash="concept-thash-" + suffix)
        return {"music" if prefix == "/qq" else "config": config, "cached": {}, "running": False}

    @staticmethod
    def summary(suffix):
        return {"platforms": [
            {"id": key, "active_id": key + suffix, "accounts": [
                {"id": key + suffix, "name": label + suffix}]}
            for key, label in (("qq_music", "QQ账号"), ("netease_fans", "网易账号"), ("kugou", "酷狗账号"))
        ]}

    def change_drafts(self):
        for page, field in zip(self.page.pages, ("sign_enable", "collect_enable", "listen_enable")):
            page.settings.findChild(QCheckBox, "config_" + field).setChecked(False)
            self.assertTrue(page._dirty)

    def answer_refresh(self):
        for page in self.page.pages:
            self.api.answer(page.prefix + "/api/state", self.state(page.prefix, "new"))
        self.api.answer("/api/cookie-accounts", self.summary("新"))
        self.page._update_controls()

    def test_switch_refreshes_every_credential_and_preserves_task_drafts_before_saving(self):
        self.change_drafts()
        self.page.refresh_accounts()
        self.answer_refresh()
        for page, field in zip(self.page.pages, ("sign_enable", "collect_enable", "listen_enable")):
            with self.subTest(platform=page.prefix):
                config = page.current_config()
                expected = self.state(page.prefix, "new")["music" if page.prefix == "/qq" else "config"]
                for key, value in expected.items():
                    if isinstance(value, str):
                        self.assertEqual(config[key], value, key)
                self.assertFalse(config[field])
                page.save()
                payload = self.api.posts[-1][1]
                if page.prefix == "/qq":
                    payload = payload["music"]
                self.assertEqual(payload["cookie"], "cookie-new")

    def test_account_refresh_disables_single_and_unified_execution_until_loaded(self):
        self.page.refresh_accounts()
        self.assertFalse(self.page.run_all_button.isEnabled())
        for page in self.page.pages:
            self.assertFalse(page.run_button.isEnabled())
            self.assertFalse(page.save_button.isEnabled())
            page.logs_loaded({"running": False, "logs": [], "seq": 0})
            self.assertFalse(page.run_button.isEnabled())
            with self.assertRaisesRegex(ValueError, "当前账号"):
                page.current_config()
        self.page.run_all()
        self.assertEqual(self.api.posts, [])
        self.answer_refresh()
        self.assertTrue(self.page.run_all_button.isEnabled())
        self.assertEqual(self.page.status.text(), "三个平台已就绪。")

    def test_failed_account_read_stays_blocked_and_refresh_retries_local_state(self):
        page = self.page.pages[0]
        page.refresh_accounts()
        failed = self.api.take("/qq/api/state")
        failed[2]()
        self.assertTrue(page._account_refresh_pending)
        self.assertFalse(page.save_button.isEnabled())
        self.assertIn("读取失败", page.status.text())
        page.refresh_platform()
        self.assertEqual(self.api.posts, [])
        self.api.answer("/qq/api/state", self.state("/qq", "new"))
        self.assertFalse(page._account_refresh_pending)
        self.assertTrue(page.save_button.isEnabled())
        self.assertEqual(page.current_config()["cookie"], "cookie-new")

    def test_old_state_response_cannot_restore_previous_account_after_refresh(self):
        page = self.page.pages[0]
        page.refresh()
        stale = self.api.take("/qq/api/state")
        page.refresh_accounts()
        self.api.answer("/qq/api/state", self.state("/qq", "new"))
        DeferredApi.deliver(stale, self.state("/qq", "old"))
        self.assertEqual(page.current_config()["cookie"], "cookie-new")
        self.assertEqual(page.state["music"]["cookie"], "cookie-new")

    def test_invalid_advanced_draft_survives_credential_refresh(self):
        page = self.page.pages[1]
        state = self.state(page.prefix, "old")
        state["config"]["custom_list"] = [1, 2]
        page.loaded(state)
        draft = page.settings.advanced.findChild(QPlainTextEdit, "config_custom_list")
        draft.setPlainText("[unfinished")
        page.refresh_accounts()
        self.api.answer(page.prefix + "/api/state", self.state(page.prefix, "new"))
        self.assertEqual(draft.toPlainText(), "[unfinished")
        self.assertEqual(page.settings.config["cookie"], "cookie-new")
        with self.assertRaises(ValueError):
            page.current_config()

    def test_account_summary_shows_current_names_and_ignores_stale_metadata(self):
        self.page._refresh_account_summary()
        stale = self.api.take("/api/cookie-accounts")
        self.page._refresh_account_summary()
        self.api.answer("/api/cookie-accounts", self.summary("新"))
        DeferredApi.deliver(stale, self.summary("旧"))
        text = self.page.account_summary.text()
        for label in ("QQ账号新", "网易账号新", "酷狗账号新"):
            self.assertIn(label, text)
        self.assertNotIn("旧", text)
        self.assertNotIn("cookie", text)

    def test_unified_run_uses_new_credentials_for_all_platforms(self):
        self.change_drafts()
        self.page.refresh_accounts()
        self.answer_refresh()
        self.page.run_all()
        self.page._launch_timer.stop()
        self.assertEqual(len(self.api.posts), 3)
        for path, body in self.api.posts:
            config = body["music"] if path.startswith("/qq/") else body
            self.assertEqual(config["cookie"], "cookie-new")

    def test_small_music_page_scrolls_without_overlaying_notice_on_task_rows(self):
        self.page.resize(650, 430)
        self.page.platform_tabs.setCurrentIndex(2)
        self.page.show()
        self.addCleanup(self.page.close)
        self.application.processEvents()
        kugou = self.page.pages[2]
        scroll = kugou.findChild(QScrollArea, "taskOverviewScroll")
        self.assertIsNotNone(scroll)
        self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
        self.assertGreater(kugou.overview_notice.geometry().top(), kugou.missions.geometry().bottom())

    def test_concept_login_refreshes_draft_before_another_unified_save(self):
        self.change_drafts()
        page = self.page.pages[2]
        with patch("app.desktop.task_page.KugouLoginDialog.start"):
            page.kugou_login("concept_sign")
        dialog = page._dialogs[-1]
        self.addCleanup(dialog.close)
        dialog.saved.emit()
        self.assertTrue(page._account_refresh_pending)
        self.api.answer("/kugou/api/state", self.state("/kugou", "new"))
        self.assertEqual(page.current_config()["concept_sign_userid"], "concept-uid-new")
        self.assertEqual(page.current_config()["concept_sign_thash"], "concept-thash-new")
        self.assertFalse(page.current_config()["listen_enable"])
        self.application.processEvents()
        self.assertTrue(any(request[0] == "/api/cookie-accounts" for request in self.api.requests))

    def test_account_refresh_preserves_unsaved_bili_login_source_choice(self):
        page = TaskPage(self.api, "/bili-vip", "B站大会员")
        self.addCleanup(page.deleteLater)
        state = {"config": {"cookie_source": "bili_chat", "cookie": "cookie-old"}}
        page.loaded(state)
        source = page.settings.findChild(QComboBox, "config_cookie_source")
        source.setCurrentIndex(source.findData("account_center"))
        page.refresh_accounts()
        state["config"]["cookie"] = "cookie-new"
        self.api.answer("/bili-vip/api/state", state)
        self.assertEqual(page.current_config()["cookie_source"], "account_center")
        self.assertEqual(page.current_config()["cookie"], "cookie-new")

    def test_global_account_dialog_refreshes_loaded_music_and_hidden_task_pages(self):
        with (patch.object(desktop, "Api", DeferredApi),
              patch.object(desktop, "install_gui_gc", lambda _app: None)):
            window = desktop.DesktopWindow("http://fake")
        self.addCleanup(window.close)
        self.addCleanup(window.deleteLater)
        signin_index = next(i for i, spec in enumerate(window.specs) if spec[0] == "一键签到")
        music_index = next(i for i, spec in enumerate(window.specs) if spec[0] == "音乐平台签到")
        window.select_page(signin_index)
        signin = window.pages.currentWidget()
        window.select_page(music_index)
        music = window.pages.currentWidget()
        window.api.requests.clear()
        with patch("app.desktop.account_manager_dialog.AccountManagerDialog") as dialog:
            window.manage_accounts()
        dialog.return_value.exec.assert_called_once_with()
        self.assertTrue(signin._account_refresh_pending)
        self.assertTrue(all(page._account_refresh_pending for page in music.pages))
        self.assertEqual(sorted(request[0] for request in window.api.requests), sorted([
            "/signin/api/state", "/qq/api/state", "/netease-fans/api/state", "/kugou/api/state",
            "/api/cookie-accounts",
        ]))

    def test_save_failure_releases_pending_guard_and_retry_tracks_again(self):
        page = self.page.pages[0]
        for _attempt in range(2):
            page.save()
            self.assertTrue(page.has_pending_account_operation())
            self.assertTrue(self.page.has_pending_account_operation())
            failed = self.api.take_post("/qq/api/save")
            failed[2]()
            self.assertFalse(page.has_pending_account_operation())
            self.assertFalse(self.page.has_pending_account_operation())
            self.assertTrue(page.save_button.isEnabled())
            self.assertIn("保存未完成", page.status.text())

    def test_save_done_does_not_release_guard_while_run_request_awaits_acceptance(self):
        page = self.page.pages[0]
        page.run()
        save = self.api.take_post("/qq/api/save")
        self.assertEqual(page._pending_account_operations, 1)
        save[1]({"ok": True})
        self.assertEqual(page._pending_account_operations, 2)
        start = self.api.take_post("/qq/api/run")
        save[2]()
        self.assertTrue(page.has_pending_account_operation())
        with patch.object(page, "_run_started"):
            start[1]({"ok": True})
        self.assertFalse(page.has_pending_account_operation())
        start[2]()
        self.assertEqual(page._pending_account_operations, 0)

    def test_run_accepted_before_save_done_keeps_save_guard_until_finished(self):
        page = self.page.pages[0]
        page.run()
        save = self.api.take_post("/qq/api/save")
        save[1]({"ok": True})
        start = self.api.take_post("/qq/api/run")
        with patch.object(page, "_run_started"):
            start[1]({"ok": True})
        start[2]()
        self.assertTrue(page.has_pending_account_operation())
        save[2]()
        self.assertFalse(page.has_pending_account_operation())

    def test_start_failure_releases_guard_and_restores_execution_control(self):
        page = self.page.pages[0]
        page.run()
        save = self.api.take_post("/qq/api/save")
        save[1]({"ok": True})
        save[2]()
        self.assertTrue(page.has_pending_account_operation())
        failed = self.api.take_post("/qq/api/run")
        failed[2]()
        self.assertFalse(page.has_pending_account_operation())
        self.assertTrue(page.run_button.isEnabled())
        self.assertIn("未启动", page.status.text())

    def test_guard_only_tracks_shared_cookie_task_pages(self):
        for prefix in ("/qq", "/netease-fans", "/kugou", "/bili-vip", "/signin", "/heybox", "/ai-checkin"):
            with self.subTest(platform=prefix):
                page = TaskPage(self.api, prefix, prefix)
                self.addCleanup(page.deleteLater)
                page.loaded({"music" if prefix == "/qq" else "config": {}})
                page.save()
                self.assertEqual(page.has_pending_account_operation(), prefix != "/ai-checkin")
                pending = self.api.take_post(prefix + "/api/save")
                pending[2]()
                self.assertFalse(page.has_pending_account_operation())

    def test_global_dialog_waits_for_hidden_music_save_and_start_then_recovers(self):
        with (patch.object(desktop, "Api", DeferredApi),
              patch.object(desktop, "install_gui_gc", lambda _app: None)):
            window = desktop.DesktopWindow("http://fake")
        self.addCleanup(window.close)
        self.addCleanup(window.deleteLater)
        music_index = next(i for i, spec in enumerate(window.specs) if spec[0] == "音乐平台签到")
        window.select_page(music_index)
        music = window.pages.currentWidget()
        task = music.pages[0]
        task.loaded(self.state("/qq", "old"))
        window.select_page(0)
        task.run()
        save = window.api.take_post("/qq/api/save")
        with (patch("app.desktop.account_manager_dialog.AccountManagerDialog") as dialog,
              patch.object(window, "toast") as toast):
            window.manage_accounts()
            dialog.assert_not_called()
            toast.assert_called_with("正在保存或启动任务，请稍后再切换账号。")
            save[1]({"ok": True})
            save[2]()
            start = window.api.take_post("/qq/api/run")
            window.manage_accounts()
            dialog.assert_not_called()
            start[2]()
            window.manage_accounts()
            dialog.return_value.exec.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
