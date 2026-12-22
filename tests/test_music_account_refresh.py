"""Account changes refresh music and embedded one-click check-in pages safely."""
import os
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication
from app.desktop import window as desktop
from app.desktop.music_signin_page import MusicSigninPage


class DeferredApi(QObject):
    error = Signal(str)

    def __init__(self, base_url="http://fake", parent=None):
        super().__init__(parent)
        self.base_url, self.headers = base_url, {}
        self.gets, self.posts = [], []

    def get(self, path, callback=None, **kwargs):
        self.gets.append({"path": path, "callback": callback, "error": kwargs.get("error")})

    def post(self, path, callback=None, **kwargs):
        self.posts.append({"path": path, "callback": callback, "body": deepcopy(kwargs.get("body")),
                           "error": kwargs.get("error")})

    def take_get(self, path):
        index = next(i for i, item in enumerate(self.gets) if item["path"] == path)
        return self.gets.pop(index)

    @staticmethod
    def deliver(request, data):
        if request["callback"]:
            request["callback"](deepcopy(data))


class MusicAccountRefreshTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = DeferredApi()
        self.page = MusicSigninPage(self.api)
        self.addCleanup(self.page.deleteLater)

    def answer_refresh(self, prefix, state, logs=None):
        self.api.deliver(self.api.take_get(prefix + "/api/state"), state)
        self.api.deliver(self.api.take_get(prefix + "/api/logs"), logs or {
            "logs": [], "summary": {}, "running": False,
        })

    def test_activation_loads_only_current_music_tab_and_refreshes_loaded_tabs(self):
        self.page.on_activate()
        self.assertEqual([item["path"] for item in self.api.gets], ["/qq/api/state"])
        self.answer_refresh("/qq", {"music": {"cookie": "old"}, "cached": {"nickname": "旧账号"}})
        self.assertIn("已登录：旧账号", self.page.pages[0].login_status.text())
        self.page.platform_tabs.setCurrentIndex(1)
        self.assertEqual([item["path"] for item in self.api.gets][-1], "/netease-fans/api/state")
        self.answer_refresh("/netease-fans", {"config": {"cookie": "old"}, "cached": {"group": {"name": "网易旧"}}})
        self.api.gets.clear()
        self.page.refresh_accounts()
        self.assertEqual(sorted(item["path"] for item in self.api.gets),
                         ["/netease-fans/api/state", "/qq/api/state"])
        self.answer_refresh("/qq", {"music": {"cookie": "new"}, "cached": {"nickname": "新账号"}})
        self.answer_refresh("/netease-fans", {"config": {"cookie": "new"}, "cached": {"group": {"name": "网易新"}}})
        self.assertIn("已登录：新账号", self.page.pages[0].login_status.text())
        self.assertIn("已保存登录态：网易新", self.page.pages[1].login_status.text())
        self.assertNotIn("/kugou/api/state", [item["path"] for item in self.api.gets])

    def test_login_or_running_marks_account_operation_pending(self):
        page = self.page.pages[0]
        page._login_open = True
        self.assertTrue(page.has_pending_account_operation())
        self.assertTrue(self.page.has_pending_account_operation())
        page._login_open = False
        page._running = True
        self.assertTrue(self.page.has_pending_account_operation())
        page._running = False
        page._starting = True
        self.assertTrue(self.page.has_pending_account_operation())
        page._starting = False
        self.assertFalse(self.page.has_pending_account_operation())

    def test_global_account_dialog_refreshes_hidden_music_and_embedded_signin(self):
        with (patch.object(desktop, "Api", DeferredApi),
              patch.object(desktop, "install_gui_gc", lambda _app: None)):
            window = desktop.DesktopWindow("http://fake")
        self.addCleanup(window.close)
        self.addCleanup(window.deleteLater)
        welfare_index = next(i for i, spec in enumerate(window.specs) if spec[0] == "福利签到")
        music_index = next(i for i, spec in enumerate(window.specs) if spec[0] == "音乐平台签到")
        window.select_page(welfare_index)
        welfare = window.pages.currentWidget()
        # 先让左侧平台列表加载完成（末尾才会出现微博超话 / 吾爱破解 / 百度贴吧），再选中微博超话
        DeferredApi.deliver(window.api.take_get("/welfare/api/state"), {
            "platform": "kkidc",
            "platforms": [{"id": "kkidc", "name": "白嫖服务器", "description": "kkidc 每日签到",
                           "ads_removed": [], "notes": []}],
            "fields": [], "config": {}, "cached": {}, "supports_status": True,
            "running": False, "done": False, "summary": {}, "seq": 0, "config_path": "x",
        })
        welfare.platform_list.setCurrentRow(welfare.platform_list.count() - 3)
        self.assertEqual(window.api.gets[-1]["path"], "/signin/api/state")
        window.select_page(music_index)
        self.assertEqual(window.api.gets[-1]["path"], "/qq/api/state")
        window.api.gets.clear()
        with patch("app.desktop.account_manager_dialog.AccountManagerDialog") as dialog:
            window.manage_accounts()
        dialog.return_value.exec.assert_called_once_with()
        self.assertEqual(sorted(item["path"] for item in window.api.gets),
                         ["/qq/api/state", "/signin/api/state"])

    def test_global_dialog_waits_for_hidden_music_start_then_recovers(self):
        with (patch.object(desktop, "Api", DeferredApi),
              patch.object(desktop, "install_gui_gc", lambda _app: None)):
            window = desktop.DesktopWindow("http://fake")
        self.addCleanup(window.close)
        self.addCleanup(window.deleteLater)
        music_index = next(i for i, spec in enumerate(window.specs) if spec[0] == "音乐平台签到")
        window.select_page(music_index)
        music = window.pages.currentWidget()
        music.pages[0]._starting = True
        window.select_page(0)
        with (patch("app.desktop.account_manager_dialog.AccountManagerDialog") as dialog,
              patch.object(window, "toast") as toast):
            window.manage_accounts()
            dialog.assert_not_called()
            toast.assert_called_with("正在保存或启动任务，请稍后再切换账号。")
            music.pages[0]._starting = False
            window.manage_accounts()
            dialog.return_value.exec.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()