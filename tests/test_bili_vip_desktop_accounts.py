"""Desktop Bili VIP tasks can follow or pin a Bilibili login account."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtWidgets import QApplication, QComboBox
from app.desktop.task_page import TaskPage


class BiliVipDesktopAccountTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = Mock()
        self.page = TaskPage(self.api, "/bili-vip", "B站大会员")
        self.addCleanup(self.page.deleteLater)

    @staticmethod
    def state():
        return {
            "config": {"cookie_source": "bili_chat", "bili_chat_account": ""},
            "accounts": [
                {"id": "bili-active", "name": "工作账号", "nickname": "小明",
                 "uid": "1001", "active": True},
                {"id": "bili-other", "name": "备用账号", "nickname": "小红",
                 "uid": "1002", "active": False},
            ],
            "cached": {"nickname": "小明", "tasks": []},
            "running": False,
        }

    def test_active_and_specific_accounts_are_visible_and_saved(self):
        self.page.loaded(self.state())
        selector = self.page.bili_account_selector
        self.assertEqual(selector.currentData(), "")
        self.assertIn("小明", selector.itemText(0))
        self.assertIn("当前", selector.itemText(1))
        self.assertIn("UID 1002", selector.itemText(2))

        selector.setCurrentIndex(2)
        self.assertIn("大会员任务使用：小红", self.page.account_login.text())
        self.assertIn("尚未保存", self.page.account_login.text())
        self.page.save()

        self.api.post.assert_called_once()
        self.assertEqual(self.api.post.call_args.kwargs["body"]["bili_chat_account"],
                         "bili-other")

    def test_unsaved_account_selection_survives_state_refresh(self):
        state = self.state()
        self.page.loaded(state)
        self.page.bili_account_selector.setCurrentIndex(2)
        self.page.loaded(self.state())
        self.assertEqual(self.page.bili_account_selector.currentData(), "bili-other")

    def test_account_center_source_shows_managed_current_account(self):
        state = self.state()
        state["config"] = {"cookie_source": "account_center",
                             "bili_chat_account": "bili-other"}
        state["accounts"] = []
        state["managed_accounts"] = {
            "active_id": "managed-bili",
            "accounts": [{"id": "managed-bili", "name": "账号库主账号",
                            "active": True}],
        }

        self.page.loaded(state)

        self.assertEqual(self.page.account_name.text(), "账号库主账号")
        self.assertIn("账号管理中的当前账号：账号库主账号", self.page.account_login.text())
        self.assertFalse(self.page.bili_account_selector.isEnabled())
        source = self.page.settings.findChild(QComboBox, "config_cookie_source")
        self.assertIsNotNone(source)
        self.assertEqual(source.currentData(), "account_center")
        self.assertNotEqual(source.findData("account_center"), -1)

    def test_saving_other_source_preserves_chat_account_selection(self):
        state = self.state()
        state["config"] = {"cookie_source": "account_center",
                             "bili_chat_account": "bili-other"}
        state["accounts"] = []
        state["managed_accounts"] = {"active_id": "managed-bili",
                                        "accounts": [{"id": "managed-bili",
                                                         "name": "账号库主账号",
                                                         "active": True}]}
        self.page.loaded(state)

        self.page.save()

        self.assertEqual(self.api.post.call_args.kwargs["body"]["bili_chat_account"],
                         "bili-other")


if __name__ == "__main__":
    unittest.main()
