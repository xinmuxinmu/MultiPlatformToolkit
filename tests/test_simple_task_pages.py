"""Three-step one-click check-in page, its login dialog and music browser login."""
import asyncio
import os
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QPushButton
from app.desktop.simple_task_pages import (
    MusicBrowserLoginDialog, SigninLoginDialog, SigninSimplePage,
)
from modules.douyin_accounts import routes as douyin_routes


class DeferredApi(QObject):
    error = Signal(str)

    def __init__(self):
        super().__init__()
        self.base_url = "http://fake"
        self.headers = {}
        self.gets = []
        self.posts = []

    def get(self, path, callback=None, **kwargs):
        self.gets.append({"path": path, "callback": callback, "error": kwargs.get("error"),
                          "done": kwargs.get("done")})

    def post(self, path, callback=None, **kwargs):
        self.posts.append({"path": path, "callback": callback, "body": kwargs.get("body"),
                           "error": kwargs.get("error"), "done": kwargs.get("done")})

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


class SimpleTaskPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = DeferredApi()

    def test_signin_page_shows_login_state_and_runs_all_default_targets(self):
        page = SigninSimplePage(self.api)
        self.addCleanup(page.deleteLater)
        self.assertEqual(self.api.gets, [])
        page.on_activate()
        self.assertEqual([item["path"] for item in self.api.gets], ["/signin/api/state"])
        self.api.deliver(self.api.take_get("/signin/api/state"), {
            "config": {"weibo": {"cookie": "weibo-cookie"}, "pojie": {}, "tieba": {"cookie": "tieba-cookie"}},
            "running": False,
        })
        self.api.deliver(self.api.take_get("/signin/api/logs"), {"logs": [], "summary": {}, "running": False})
        status = page.login_status.text()
        self.assertIn("微博超话：已配置登录态", status)
        self.assertIn("吾爱破解：使用浏览器登录态", status)
        self.assertIn("百度贴吧：已配置登录态", status)

        page.start()
        run = self.api.take_post("/signin/api/run")
        self.assertEqual(run["body"], {"targets": ["weibo", "pojie", "tieba"]})
        self.api.deliver(run, {"ok": True})
        page.poll()
        self.api.deliver(self.api.take_get("/signin/api/state"), {
            "config": {"weibo": {"cookie": "weibo-cookie"}, "pojie": {}, "tieba": {"cookie": "tieba-cookie"}},
            "running": False,
        })
        self.api.deliver(self.api.take_get("/signin/api/logs"), {
            "running": False,
            "summary": {
                "weibo": {"ok": 1, "already": 2, "fail": 0, "cost": 1.2},
                "pojie": {"error": "吾爱破解登录态已失效"},
                "tieba": {"ok": 0, "already": 0, "fail": 1, "cost": 0.8},
            },
            "logs": [{"l": "error", "t": "12:00:02", "m": "贴吧签到失败：HTTP 403"}],
        })
        text = page.result_view.toPlainText()
        self.assertIn("微博超话：成功 1，已签 2", text)
        self.assertIn("吾爱破解：失败 — 吾爱破解登录态已失效", text)
        self.assertIn("百度贴吧：失败 1", text)
        self.assertIn("贴吧签到失败：HTTP 403", text)

    def test_signin_start_failure_shows_specific_reason(self):
        page = SigninSimplePage(self.api)
        self.addCleanup(page.deleteLater)
        page.start()
        run = self.api.take_post("/signin/api/run")
        self.api.deliver(run, {"ok": False, "error": "没有选中任何平台"})
        self.assertEqual(page.result_view.toPlainText(), "启动失败：没有选中任何平台")
        self.assertTrue(page.start_button.isEnabled())

    def test_signin_new_run_ignores_old_refresh_and_resets_previous_logs(self):
        page = SigninSimplePage(self.api)
        self.addCleanup(page.deleteLater)
        page.on_activate()
        self.api.deliver(self.api.take_get("/signin/api/state"), {"config": {}, "running": False})
        self.api.deliver(self.api.take_get("/signin/api/logs"), {
            "summary": {"weibo": {"ok": 1}}, "running": False,
            "logs": [{"id": 1, "l": "success", "m": "旧签到记录"}],
        })
        page.refresh()
        old_state = self.api.take_get("/signin/api/state")
        page.start()
        self.api.deliver(old_state, {"config": {}, "running": False})
        self.assertEqual(self.api.gets, [])
        self.api.deliver(self.api.take_post("/signin/api/run"), {"ok": True})
        self.assertEqual(page._last_logs, [])
        self.api.deliver(self.api.take_get("/signin/api/state"), {"config": {}, "running": False})
        self.api.deliver(self.api.take_get("/signin/api/logs"), {
            "summary": {"weibo": {"ok": 1}}, "running": False,
            "logs": [{"id": 1, "l": "success", "m": "新签到记录"}],
        })
        self.assertIn("新签到记录", page.result_view.toPlainText())
        self.assertNotIn("旧签到记录", page.result_view.toPlainText())

    def test_signin_login_dialog_has_three_platform_tabs_and_no_import_mode(self):
        saved = []
        dialog = SigninLoginDialog(self.api, on_saved=lambda label, msg: saved.append((label, msg)))
        self.addCleanup(dialog.close)
        self.addCleanup(dialog.deleteLater)
        self.assertEqual([dialog.tabs.tabText(i) for i in range(dialog.tabs.count())],
                         ["微博超话", "吾爱破解", "百度贴吧"])
        texts = [button.text() for button in dialog.findChildren(QPushButton)]
        for forbidden in ("导入", "设置", "保存", "包"):
            self.assertFalse(any(forbidden in text for text in texts), texts)

        panel = dialog.weibo_panel
        panel.start()
        request = self.api.take_post("/signin/api/weibo-qr-login")
        self.api.deliver(request, {"ok": True, "error": ""})
        panel._poll_status()
        status = self.api.take_get("/signin/api/weibo-qr-status")
        self.api.deliver(status, {"stage": "waiting", "msg": "请用微博 App 扫码并确认。", "qr": ""})
        self.assertEqual(panel.status.text(), "请用微博 App 扫码并确认。")
        self.assertFalse(panel.action_button.isEnabled())
        panel._poll_status()
        status = self.api.take_get("/signin/api/weibo-qr-status")
        self.api.deliver(status, {"stage": "success", "msg": "登录成功，Cookie 已自动保存"})
        self.assertTrue(dialog.saved)
        self.assertIn("微博超话：登录成功，Cookie 已自动保存", dialog.message)
        self.assertEqual(dialog.tabs.tabText(0), "微博超话（已登录）")
        self.assertEqual(saved[-1][0], "微博超话")
        panel.stop()

    def test_weibo_mobile_qr_uses_http_routes_and_marks_saved_after_verification(self):
        dialog = SigninLoginDialog(self.api)
        self.addCleanup(dialog.close)
        self.addCleanup(dialog.deleteLater)
        panel = dialog.weibo_panel
        panel.start_mobile()
        self.api.deliver(self.api.take_post("/signin/api/weibo-m-qr-login"), {"ok": True})
        for stage in ("waiting", "confirm", "verifying"):
            panel._poll_status()
            self.api.deliver(self.api.take_get("/signin/api/weibo-m-qr-status"),
                             {"stage": stage, "msg": "任务中心扫码中", "qr": ""})
            self.assertFalse(dialog.saved)
            self.assertFalse(panel.mobile_button.isEnabled())
            self.assertTrue(panel.cancel_button.isEnabled())
        panel._poll_status()
        self.api.deliver(self.api.take_get("/signin/api/weibo-m-qr-status"),
                         {"stage": "success", "msg": "任务中心 Cookie 已核验并保存", "qr": ""})
        self.assertTrue(dialog.saved)
        self.assertTrue(panel.mobile_button.isEnabled())
        self.assertFalse(panel.cancel_button.isEnabled())
        self.assertFalse(any(item["path"] == "/signin/api/weibo-qr-login" for item in self.api.posts))

    def test_weibo_mobile_cancel_discards_stale_poll_response(self):
        dialog = SigninLoginDialog(self.api)
        self.addCleanup(dialog.close)
        self.addCleanup(dialog.deleteLater)
        panel = dialog.weibo_panel
        panel.start_mobile()
        self.api.deliver(self.api.take_post("/signin/api/weibo-m-qr-login"), {"ok": True})
        panel._poll_status()
        stale = self.api.take_get("/signin/api/weibo-m-qr-status")
        panel._cancel_mobile()
        self.api.take_post("/signin/api/weibo-m-qr-cancel")
        self.api.deliver(stale, {"stage": "success", "msg": "旧请求", "qr": ""})
        self.assertFalse(dialog.saved)
        self.assertIn("已取消", panel.status.text())
        self.assertTrue(panel.mobile_button.isEnabled())
        self.assertFalse(panel.timer.isActive())

    def test_tieba_login_panel_auto_grabs_saved_session(self):
        dialog = SigninLoginDialog(self.api)
        self.addCleanup(dialog.close)
        self.addCleanup(dialog.deleteLater)
        panel = dialog.tieba_panel
        panel.start()
        self.api.deliver(self.api.take_post("/signin/api/tieba-login"),
                         {"ok": True, "error": "", "note": ""})
        panel._poll_status()
        status = self.api.take_get("/signin/api/tieba-login-status")
        self.api.deliver(status, {"stage": "waiting", "msg": "在弹出的窗口里登录贴吧，登完回到这里点一下按钮"})
        grab = self.api.take_post("/signin/api/tieba-login-grab")
        self.api.deliver(grab, {"stage": "success", "msg": "登录成功（贴吧测试号），已经自动填好"})
        self.assertTrue(dialog.saved)
        self.assertIn("百度贴吧：登录成功（贴吧测试号），已经自动填好", dialog.message)
        self.assertEqual(dialog.tabs.tabText(2), "百度贴吧（已登录）")
        panel.stop()

    def test_pojie_login_panel_shows_concrete_browser_open_failure(self):
        dialog = SigninLoginDialog(self.api)
        self.addCleanup(dialog.close)
        self.addCleanup(dialog.deleteLater)
        panel = dialog.pojie_panel
        panel.start()
        self.api.deliver(self.api.take_post("/signin/api/pojie-login"),
                         {"ok": False, "error": "没找到 Chrome 或 Edge"})
        self.assertEqual(panel.status.text(), "打开登录窗口失败：没找到 Chrome 或 Edge")
        self.assertTrue(panel.action_button.isEnabled())
        self.assertFalse(dialog.saved)

    def test_music_browser_login_dialog_grabs_saved_login_automatically(self):
        dialog = MusicBrowserLoginDialog(self.api, "/qq", "QQ 音乐")
        self.addCleanup(dialog.close)
        self.addCleanup(dialog.deleteLater)
        dialog.begin()
        request = self.api.take_post("/qq/api/login")
        self.assertEqual(request["body"], {})
        self.api.deliver(request, {"ok": True, "note": ""})
        dialog._poll_status()
        status = self.api.take_get("/qq/api/login-status")
        self.api.deliver(status, {"stage": "waiting", "msg": "请在弹出的窗口里登录QQ 音乐"})
        grab = self.api.take_post("/qq/api/login-grab")
        self.api.deliver(grab, {"stage": "success", "msg": "登录成功（测试号），已经自动填好"})
        self.assertTrue(dialog.saved)
        self.assertEqual(dialog.message, "登录成功（测试号），已经自动填好")
        self.assertEqual(dialog.result(), 1)

    def test_music_browser_login_dialog_shows_specific_browser_missing_error(self):
        dialog = MusicBrowserLoginDialog(self.api, "/netease-fans", "网易云音乐")
        self.addCleanup(dialog.close)
        self.addCleanup(dialog.deleteLater)
        dialog.begin()
        request = self.api.take_post("/netease-fans/api/login")
        self.api.deliver(request, {"ok": False, "error": "没找到 Chrome 或 Edge"})
        self.assertFalse(dialog.saved)
        self.assertEqual(dialog.message, "打开登录窗口失败：没找到 Chrome 或 Edge")
        self.assertTrue(dialog.retry_button.isEnabled())

    def test_douyin_browser_login_reports_missing_system_browser_without_playwright_crash(self):
        original = dict(douyin_routes._browser_login_state)
        self.addCleanup(lambda: douyin_routes._browser_login_state.update(original))

        async def run():
            with (patch("modules.signin.core.find_browser", return_value=None),
                  patch.object(douyin_routes._accts, "clear_pending")):
                await douyin_routes._browser_login_flow()

        asyncio.run(run())
        self.assertEqual(douyin_routes._browser_login_state["status"], "failed")
        self.assertIn("没找到 Chrome 或 Edge", douyin_routes._browser_login_state["message"])

    def test_douyin_browser_login_uses_installed_chrome_or_edge_executable(self):
        original = dict(douyin_routes._browser_login_state)
        self.addCleanup(lambda: douyin_routes._browser_login_state.update(original))
        calls = []

        class FakePage:
            async def goto(self, *args, **kwargs):
                return None

        class FakeContext:
            pages = [FakePage()]

            async def add_init_script(self, *args, **kwargs):
                return None

            async def cookies(self, *args, **kwargs):
                return [{"name": "sessionid", "value": "test-session"}]

            async def close(self):
                return None

        class FakeChromium:
            async def launch_persistent_context(self, *args, **kwargs):
                calls.append((args, kwargs))
                return FakeContext()

        class FakePlaywright:
            chromium = FakeChromium()

            async def stop(self):
                return None

        class Starter:
            async def start(self):
                return FakePlaywright()

        async def run():
            with tempfile.TemporaryDirectory() as tmp:
                with (patch("playwright.async_api.async_playwright", lambda: Starter()),
                      patch("modules.signin.core.find_browser", return_value=r"C:\Chrome\chrome.exe"),
                      patch.object(douyin_routes._accts, "pending_profile_dir", return_value=tmp),
                      patch.object(douyin_routes._accts, "clear_pending"),
                      patch.object(douyin_routes._accts, "fetch_self_info", AsyncMock(return_value={"uid": "1"})),
                      patch.object(douyin_routes._accts, "finalize_account_from_pending",
                                   return_value={"id": "acc-1"}),
                      patch.object(douyin_routes._accts, "display_name", return_value="测试账号"),
                      patch.object(douyin_routes.asyncio, "sleep", AsyncMock())):
                    await douyin_routes._browser_login_flow()

        asyncio.run(run())
        self.assertEqual(calls[0][1]["executable_path"], r"C:\Chrome\chrome.exe")
        self.assertEqual(douyin_routes._browser_login_state["status"], "done")
        self.assertEqual(douyin_routes._browser_login_state["message"], "已添加账号：测试账号")

    def test_signin_single_platform_page_only_shows_and_runs_its_target(self):
        page = SigninSimplePage(self.api, target="weibo")
        self.addCleanup(page.deleteLater)
        page.on_activate()
        self.api.deliver(self.api.take_get("/signin/api/state"), {
            "config": {"weibo": {"cookie": "c"}, "tieba": {"cookie": "t"}}, "running": False})
        self.api.deliver(self.api.take_get("/signin/api/logs"), {"logs": [], "summary": {}, "running": False})
        self.assertEqual(page.login_status.text(), "已配置登录态")

        self.assertTrue(page.start())
        run = self.api.take_post("/signin/api/run")
        self.assertEqual(run["body"], {"targets": ["weibo"]})
        self.api.deliver(run, {"ok": True})
        page.poll()
        self.api.deliver(self.api.take_get("/signin/api/state"), {"config": {}, "running": False})
        self.api.deliver(self.api.take_get("/signin/api/logs"), {
            "running": False,
            "summary": {"weibo": {"ok": 1, "already": 0, "fail": 0},
                        "tieba": {"error": "贴吧登录态失效"}},
            "logs": [{"l": "error", "p": "tieba", "t": "12:00:01", "m": "贴吧签到失败：HTTP 403"},
                     {"l": "info", "p": "weibo", "t": "12:00:00", "m": "微博超话签到完成"}],
        })
        text = page.result_view.toPlainText()
        self.assertIn("微博超话：成功 1", text)
        self.assertNotIn("百度贴吧", text)
        self.assertNotIn("贴吧签到失败", text)

    def test_signin_login_dialog_opens_initial_platform_tab(self):
        dialog = SigninLoginDialog(self.api, initial="pojie")
        self.addCleanup(dialog.close)
        self.addCleanup(dialog.deleteLater)
        self.assertEqual([dialog.tabs.tabText(i) for i in range(dialog.tabs.count())],
                         ["微博超话", "吾爱破解", "百度贴吧"])
        self.assertEqual(dialog.tabs.currentIndex(), 1)

    def test_music_page_switches_gate_one_click_run_and_persist(self):
        import json
        from app import task_switches
        from app.desktop.simple_task_pages import MusicSigninPage

        tmp = tempfile.TemporaryDirectory(prefix="task_switches_music_")
        self.addCleanup(tmp.cleanup)
        switch_path = Path(tmp.name) / "task_switches.json"
        with patch.object(task_switches, "SWITCHES_PATH", switch_path):
            page = MusicSigninPage(self.api)
            self.addCleanup(page.deleteLater)
            for key, inner in zip(("qq", "netease", "kugou"), page.pages):
                self.assertIsNotNone(inner.task_switch)
                self.assertEqual((inner.task_switch.group, inner.task_switch.key), ("music", key))
                self.assertIs(inner.layout().itemAt(0).widget(), inner.task_switch)  # 左上角第一个控件
                self.assertTrue(inner.task_switch.isChecked())
            page.pages[0].task_switch.switch.setChecked(False)
            self.assertEqual(page.pages[0].task_switch.label.text(), "一键执行：关闭")
            self.assertEqual(json.loads(switch_path.read_text("utf-8")), {"music": {"qq": False}})
            self.assertIn("已关闭跳过：QQ 音乐", page.run_bar.label.text())

            page.run_all_button.click()
            self.assertEqual([item["path"] for item in self.api.posts],
                             ["/netease-fans/api/run", "/kugou/api/run"])
            self.assertIn("执行中：网易云音乐、酷狗音乐", page.run_bar.label.text())
            self.assertIn("已关闭跳过：QQ 音乐", page.run_bar.label.text())
            # 关掉的任务仍可单独启动
            self.api.posts.clear()
            self.assertTrue(page.pages[0].start())
            self.assertEqual([item["path"] for item in self.api.posts], ["/qq/api/run"])


if __name__ == "__main__":
    unittest.main()
