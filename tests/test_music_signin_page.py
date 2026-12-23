"""Music platform pages expose only login, start and a concrete result."""
import os
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QPushButton
from app.desktop.music_signin_page import MusicSigninPage
from app.desktop.simple_task_pages import _format_music_result


class DeferredApi(QObject):
    error = Signal(str)

    def __init__(self):
        super().__init__()
        self.base_url = "http://fake"
        self.headers = {}
        self.gets = []
        self.posts = []

    def get(self, path, callback=None, **kwargs):
        self.gets.append({"path": path, "callback": callback, "error": kwargs.get("error")})

    def post(self, path, callback=None, **kwargs):
        self.posts.append({"path": path, "callback": callback, "body": kwargs.get("body"),
                           "error": kwargs.get("error")})

    def take_get(self, path):
        index = next(i for i, item in enumerate(self.gets) if item["path"] == path)
        return self.gets.pop(index)

    def take_post(self, path):
        index = next(i for i, item in enumerate(self.posts) if item["path"] == path)
        return self.posts.pop(index)

    @staticmethod
    def deliver(request, data):
        if request["callback"]:
            request["callback"](deepcopy(data))


class MusicSigninPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = DeferredApi()
        self.page = MusicSigninPage(self.api)
        self.addCleanup(self.page.deleteLater)

    def test_platforms_are_available_as_clear_inner_tabs(self):
        self.assertEqual([page.prefix for page in self.page.pages],
                         ["/qq", "/netease-fans", "/kugou"])
        self.assertEqual(self.page.platform_tabs.count(), 3)
        self.assertEqual([self.page.platform_tabs.tabText(index) for index in range(3)],
                         ["QQ 音乐", "网易云音乐", "酷狗音乐"])
        self.assertEqual(self.api.gets, [])
        self.assertEqual(self.api.posts, [])

    def test_each_platform_has_only_login_start_and_result_without_import_or_settings(self):
        for page in self.page.pages:
            with self.subTest(platform=page.prefix):
                self.assertTrue(page.login_button.isEnabled())
                self.assertTrue(page.start_button.isEnabled())
                self.assertEqual(page.result_view.toPlainText()[:5], "尚未启动。")
                labels = [button.text() for button in page.findChildren(QPushButton)]
                self.assertIn("登录", labels)
                self.assertIn("启动", labels)
                for forbidden in ("导入", "设置", "保存", "刷新", "包"):
                    self.assertFalse(any(forbidden in text for text in labels), labels)

    def test_activation_refreshes_only_the_current_tab_until_switching(self):
        self.page.on_activate()
        self.assertEqual([item["path"] for item in self.api.gets], ["/qq/api/state"])
        self.api.deliver(self.api.take_get("/qq/api/state"), {
            "music": {"cookie": "cookie-qq"}, "cached": {"nickname": "测试号"}, "running": False,
        })
        self.api.deliver(self.api.take_get("/qq/api/logs"), {"logs": [], "summary": {}, "running": False})
        self.assertIn("已登录：测试号", self.page.pages[0].login_status.text())

        self.page.platform_tabs.setCurrentIndex(1)
        self.assertEqual([item["path"] for item in self.api.gets], ["/netease-fans/api/state"])
        self.api.gets.clear()
        self.page.platform_tabs.setCurrentIndex(2)
        self.assertEqual([item["path"] for item in self.api.gets], ["/kugou/api/state"])

    def test_qq_start_posts_run_and_shows_concrete_result_details(self):
        page = self.page.pages[0]
        page.on_activate()
        self.api.deliver(self.api.take_get("/qq/api/state"), {
            "music": {"cookie": "cookie-qq"}, "cached": {},
        })
        self.api.deliver(self.api.take_get("/qq/api/logs"), {"logs": [], "summary": {}, "running": False})
        page.start()
        run = self.api.take_post("/qq/api/run")
        self.assertEqual(run["body"], None)
        self.api.deliver(run, {"ok": True})
        self.assertIn("正在执行", page.result_view.toPlainText())
        page.poll()
        self.api.deliver(self.api.take_get("/qq/api/state"), {
            "music": {"cookie": "cookie-qq"}, "cached": {},
        })
        self.api.deliver(self.api.take_get("/qq/api/logs"), {
            "running": False,
            "summary": {"music": {"done": 2, "fail": 1, "skipped": 0},
                        "medal": {"done": 1, "fail": 0, "skipped": 0}},
            "logs": [{"l": "warn", "t": "12:00:01", "m": "看视频任务失败：服务端返回 20555"}],
        })
        text = page.result_view.toPlainText()
        self.assertIn("部分失败", text)
        self.assertIn("成功 3", text)
        self.assertIn("失败 1", text)
        self.assertIn("看视频任务失败：服务端返回 20555", text)

    def test_start_failure_shows_specific_reason(self):
        page = self.page.pages[0]
        page.start()
        run = self.api.take_post("/qq/api/run")
        self.api.deliver(run, {"ok": False, "error": "QQ 音乐登录态已失效，请重新登录"})
        self.assertEqual(page.result_view.toPlainText(), "启动失败：QQ 音乐登录态已失效，请重新登录")
        self.assertTrue(page.start_button.isEnabled())

    def test_login_uses_browser_dialog_for_qq_and_kugou_qr_without_import_mode(self):
        opened = []

        class FakeBrowserDialog:
            def __init__(self, api, prefix, name, parent=None):
                self.prefix = prefix
                self.name = name
                self.saved = True
                self.message = "登录成功（测试号）"

            def begin(self):
                opened.append((self.prefix, "begin"))

            def exec(self):
                opened.append((self.prefix, "exec"))
                return 1

        page = self.page.pages[0]
        with patch("app.desktop.simple_task_pages.MusicBrowserLoginDialog", FakeBrowserDialog):
            page.login()
        self.assertEqual(opened, [("/qq", "begin"), ("/qq", "exec")])
        self.assertIn("登录成功：登录成功（测试号）", page.result_view.toPlainText())
        self.assertEqual([item["path"] for item in self.api.gets], ["/qq/api/state"])

        class FakeKugouDialog(QObject):
            saved = Signal()
            unverified = Signal(str)

            def __init__(self, api, platform="standard", parent=None):
                super().__init__()
                self.platform = platform
                self.started = False
                self.executed = False

            def start(self):
                self.started = True

            def exec(self):
                self.executed = True
                self.saved.emit()
                return 1

        kugou = self.page.pages[2]
        self.api.gets.clear()
        with patch("app.desktop.simple_task_pages.KugouLoginDialog", FakeKugouDialog):
            kugou.login()
        self.assertIn("登录成功：酷狗登录态已保存。", kugou.result_view.toPlainText())
        self.assertEqual([item["path"] for item in self.api.gets], ["/kugou/api/state"])

    def test_top_run_all_starts_all_music_tabs_and_tracks_progress(self):
        self.assertEqual(self.page.run_all_button.text(), "一键执行任务")
        self.assertEqual(self.page.run_all_button.property("variant"), "primary")
        self.assertEqual(self.api.posts, [])
        self.assertTrue(self.page.run_all_button.isEnabled())

        self.page.run_all_button.click()
        self.assertEqual([item["path"] for item in self.api.posts],
                         ["/qq/api/run", "/netease-fans/api/run", "/kugou/api/run"])
        self.assertIn("执行中：QQ 音乐、网易云音乐、酷狗音乐", self.page.run_bar.label.text())
        self.assertFalse(self.page.run_all_button.isEnabled())

        # 运行中再点不会重复提交
        self.assertFalse(self.page.run_all())
        self.assertEqual(len(self.api.posts), 3)

        for prefix in ("/qq", "/netease-fans", "/kugou"):
            self.api.deliver(self.api.take_post(prefix + "/api/run"), {"ok": True})
        self.assertEqual(sorted(item["path"] for item in self.api.gets),
                         ["/kugou/api/state", "/netease-fans/api/state", "/qq/api/state"])
        for prefix in ("/qq", "/netease-fans", "/kugou"):
            self.api.deliver(self.api.take_get(prefix + "/api/state"), {})
            self.api.deliver(self.api.take_get(prefix + "/api/logs"), {"logs": [], "summary": {}, "running": False})
        self.page.poll()
        self.assertTrue(self.page.run_all_button.isEnabled())
        self.assertIn("本轮一键执行已结束：QQ 音乐、网易云音乐、酷狗音乐", self.page.run_bar.label.text())

    def test_music_result_formatter_reports_qq_counts_and_error_logs(self):
        text = _format_music_result(
            "/qq", {"music": {"done": 2, "fail": 1, "skipped": 1}},
            [{"l": "error", "t": "12:00:00", "m": "听歌任务：登录态失效"}])
        self.assertIn("部分失败：成功 2，跳过 1，失败 1", text)
        self.assertIn("本次日志：", text)
        self.assertIn("听歌任务：登录态失效", text)

    def test_music_result_keeps_successes_and_more_than_twelve_errors(self):
        entries = [{"id": 1, "l": "success", "m": "摇钱树签到到账"}]
        entries += [{"id": i + 1, "l": "warn", "m": f"待处理任务 {i:02d}"}
                    for i in range(1, 16)]
        text = _format_music_result("/qq", {"done": 1, "fail": 15}, entries)
        self.assertIn("失败 15", text)
        for entry in entries:
            self.assertEqual(text.count(entry["m"]), 1)


if __name__ == "__main__":
    unittest.main()
