"""The combined entry dispatches existing guarded workflows and account state."""
import os
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtWidgets import QApplication, QMessageBox
from app.desktop.platform_tasks_page import PlatformTasksPage


class DeferredApi:
    def __init__(self):
        self.requests = []
        self.posts = []

    def get(self, path, callback=None, **kwargs):
        self.requests.append((path, callback, kwargs))

    def post(self, path, callback=None, **kwargs):
        self.posts.append((path, callback, kwargs))

    def complete_post(self, path, data=None):
        index = next(i for i, row in enumerate(self.posts) if row[0] == path)
        _, callback, kwargs = self.posts.pop(index)
        if callback:
            callback(deepcopy(data or {}))
        if kwargs.get("done"):
            kwargs["done"]()


class PlatformTasksPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = DeferredApi()
        self.page = PlatformTasksPage(self.api)
        self.addCleanup(self.page.deleteLater)

    def load(self):
        self.page.pages[0].loaded({"config": {"cookie_source": "manual", "cookie": "bili", "sign_enable": True}})
        self.page.pages[1].loaded({"config": {"sign_enable": True}, "app_logged_in": True})
        self.page.pages[2]._state_loaded({
            "config": {"provider": "douyin", "circle_url": "https://example.test/circle", "artist": "封茗囧菌"},
            "tasks": [], "accounts": {},
        }, True)
        self.page._update_controls()

    def test_three_existing_platforms_share_one_entry(self):
        self.assertEqual(self.page.platform_tabs.count(), 3)
        self.assertEqual([self.page.platform_tabs.tabText(i) for i in range(3)],
                         ["B站大会员", "小黑盒", "抖音粉丝团"])
        self.assertEqual([page.prefix for page in self.page.pages[:2]], ["/bili-vip", "/heybox"])

    def test_execution_waits_for_all_settings_to_load(self):
        self.page.on_activate()
        self.assertFalse(self.page.run_all_button.isEnabled())
        self.page.run_all()
        self.assertEqual(self.api.posts, [])
        self.assertIn("读取完成", self.page.batch_status.text())
        self.assertEqual({row[0] for row in self.api.requests},
                         {"/bili-vip/api/state", "/heybox/api/state", "/douyin-fans/api/state"})

    def test_unified_execution_reuses_save_and_fans_confirmation(self):
        self.load()
        with patch("app.desktop.fans_page.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes) as confirm:
            self.page.run_all_button.click()
        confirm.assert_called_once()
        self.assertEqual([row[0] for row in self.api.posts],
                         ["/bili-vip/api/save", "/heybox/api/save", "/douyin-fans/api/checkin"])
        self.assertTrue(self.page.has_pending_account_operation())
        self.assertFalse(self.page.run_all_button.isEnabled())
        self.api.complete_post("/bili-vip/api/save")
        self.api.complete_post("/heybox/api/save")
        paths = [row[0] for row in self.api.posts]
        self.assertIn("/bili-vip/api/run", paths)
        self.assertIn("/heybox/api/run", paths)
        self.assertFalse(any("qishui" in path for path in paths))

    def test_repeat_click_does_not_submit_duplicate_requests(self):
        self.load()
        with patch("app.desktop.fans_page.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
            self.page.run_all()
        count = len(self.api.posts)
        self.page.run_all()
        self.assertEqual(len(self.api.posts), count)
        self.assertIn("等待", self.page.batch_status.text())

    def test_declining_fans_checkin_does_not_run_other_fans_actions(self):
        self.load()
        with patch("app.desktop.fans_page.QMessageBox.question", return_value=QMessageBox.StandardButton.No):
            self.page.run_all()
        self.assertEqual([row[0] for row in self.api.posts], ["/bili-vip/api/save", "/heybox/api/save"])
        self.assertIn("抖音粉丝团", self.page.batch_status.text())
        self.assertIn("未启动", self.page.batch_status.text())

    def test_missing_heybox_login_is_reported_without_blocking_other_platforms(self):
        self.load()
        self.page.pages[1].state["app_logged_in"] = False
        with patch("app.desktop.fans_page.QMessageBox.question", return_value=QMessageBox.StandardButton.No):
            self.page.run_all()
        self.assertEqual([row[0] for row in self.api.posts], ["/bili-vip/api/save"])
        self.assertIn("小黑盒：请先", self.page.batch_status.text())
        self.assertNotIn("全部成功", self.page.batch_status.text())

    def test_account_refresh_is_proxied_and_temporarily_blocks_execution(self):
        self.load()
        self.page.refresh_accounts()
        self.assertFalse(self.page.run_all_button.isEnabled())
        self.page.run_all()
        self.assertEqual(self.api.posts, [])
        self.assertTrue(all(page._account_refresh_pending for page in self.page.pages[:2]))

    def test_existing_running_task_prevents_a_second_batch(self):
        self.load()
        self.page.pages[0].state["running"] = True
        self.page._update_controls()
        self.page.run_all()
        self.assertFalse(self.page.run_all_button.isEnabled())
        self.assertEqual(self.api.posts, [])
        self.assertIn("执行中", self.page.status.text())

    def test_refresh_and_poll_reach_all_inner_pages(self):
        for method in ("refresh_platform", "poll"):
            with self.subTest(method=method):
                with (patch.object(self.page.pages[0], method) as first,
                      patch.object(self.page.pages[1], method) as second,
                      patch.object(self.page.pages[2], method) as third):
                    getattr(self.page, "refresh_all" if method == "refresh_platform" else "poll")()
                    for called in (first, second, third):
                        called.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
