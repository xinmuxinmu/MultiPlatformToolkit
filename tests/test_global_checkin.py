"""侧栏「一键签到」与剩余任务的一键执行开关（火花续期 / StarSky / AI 工具签到 / 高德地图）。"""
import copy
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Signal
from PySide6.QtWidgets import QApplication

from app import task_switches, ui_settings
from app.desktop import window as desktop
from app.desktop.global_checkin import CheckinTask


class DeferredApi(QObject):
    """记录请求；由测试手动决定何时回包，用于验证加载中 / 同步完成的流程。"""

    error = Signal(str)

    def __init__(self):
        super().__init__()
        self.calls = []
        self.pending = []
        self.handler = None

    def get(self, path, callback=None, params=None, **kwargs):
        self._request("GET", path, None, params, callback, kwargs)

    def post(self, path, callback=None, body=None, **kwargs):
        self._request("POST", path, body, None, callback, kwargs)

    def _request(self, method, path, body, params, callback, kwargs):
        self.calls.append((method, path, copy.deepcopy(body), copy.deepcopy(params)))
        entry = {"method": method, "path": path, "body": body, "params": params,
                 "callback": callback, "done": kwargs.get("done"), "error": kwargs.get("error")}
        if self.handler is not None:
            result = self.handler(method, path, body, params)
            if result is not None:
                if callback:
                    callback(result)
                if entry["done"]:
                    entry["done"]()
                return
            self.pending.append(entry)
            return
        self.pending.append(entry)

    def paths(self, method=None, path=None):
        return [c for c in self.calls if (method is None or c[0] == method) and (path is None or c[1] == path)]


class ImmediateApi(DeferredApi):
    """测试用同步接口：handler 返回 dict 即立即回调。"""

    def __init__(self, handler):
        super().__init__()
        self.handler = handler

    def _request(self, method, path, body, params, callback, kwargs):
        self.calls.append((method, path, copy.deepcopy(body), copy.deepcopy(params)))
        result = self.handler(method, path, body, params)
        if result is None:
            return
        if callback:
            callback(result)
        done = kwargs.get("done")
        if done:
            done()


class TaskSwitchBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="task_switches_")
        self.addCleanup(tmp.cleanup)
        self.switch_path = Path(tmp.name) / "task_switches.json"
        patcher = patch.object(task_switches, "SWITCHES_PATH", self.switch_path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def saved_switches(self):
        return json.loads(self.switch_path.read_text("utf-8"))


class RemainingSwitchTests(TaskSwitchBase):
    """火花续期 / StarSky / AI 工具签到 / 高德地图 左上角的开关与一键签到约定。"""

    def test_task_switch_bar_sits_at_top_left_for_each_page(self):
        from app.desktop.amap_page import AmapPage
        from app.desktop.service_pages import SparkPage, StarskyPage
        from app.desktop.task_page import TaskPage

        cases = [
            (SparkPage(Mock()), "spark", "spark"),
            (StarskyPage(Mock()), "starsky", "starsky"),
            (TaskPage(Mock(), "/ai-checkin", "AI 工具签到"), "ai_checkin", "ai_checkin"),
            (AmapPage(Mock()), "amap", "amap"),
        ]
        for page, group, key in cases:
            with self.subTest(group=group):
                bar = page.task_switch
                self.assertIsNotNone(bar)
                self.assertEqual((bar.group, bar.key), (group, key))
                self.assertEqual(bar.label.text(), "一键执行：开启")
                self.assertTrue(bar.isChecked())
                self.assertTrue(page.batch_enabled())
                self.assertIs(page.layout().itemAt(0).widget(), bar)  # 任务左上角
                bar.switch.setChecked(False)
                self.assertEqual(bar.label.text(), "一键执行：关闭")
                self.assertFalse(page.batch_enabled())
                self.assertIs(self.saved_switches()[group][key], False)
                page.deleteLater()

    def test_spark_tasks_default_to_all_selected_and_switch_controls_checkin(self):
        from app.desktop.service_pages import SparkPage

        api = Mock()
        page = SparkPage(api)
        page._accounts_loaded({"code": 200, "data": {
            "accounts": [{"id": "a1", "name": "主号", "has_cookies": True, "is_active": True}],
            "active_id": "a1", "login_pending": False}})
        self.assertEqual(page.checkin_state(), "loading")
        page._tasks_loaded({"code": 200, "data": {"tasks": [
            {"task_id": "t1", "name": "小明", "time": "08:00", "msg": "早", "send_type": "text"},
            {"task_id": "t2", "name": "小红", "time": "09:00", "msg": "早", "send_type": "text"},
        ]}})
        # 续火花默认全选
        self.assertEqual(page._selected_tasks(False), ["t1", "t2"])
        self.assertEqual(page.task_selected_count.text(), "已选 2 项")
        self.assertTrue(page.run_button.isEnabled())
        self.assertEqual(page.checkin_state(), "ready")

        # 用户手动清空后，加载刷新仍保留用户选择
        page.select_tasks("clear")
        self.assertEqual(page._selected_tasks(False), [])
        page._tasks_loaded({"code": 200, "data": {"tasks": [
            {"task_id": "t1", "name": "小明", "time": "08:00"},
            {"task_id": "t2", "name": "小红", "time": "09:00"},
        ]}})
        self.assertEqual(page._selected_tasks(False), [])

        # 一键签到：先打开浏览器，浏览器就绪前不提交续期任务，也不改动当前勾选
        result = page.start_checkin(["spark"])
        self.assertEqual(result, {"started": [], "pending": ["spark"]})
        self.assertEqual(page._selected_tasks(False), [])
        self.assertTrue(page.checkin_busy())
        self.assertEqual(page.checkin_start_status(["spark"])["spark"]["state"], "pending")
        self.assertEqual(page.start_checkin(["spark"]), {"started": []})
        init_request = api.get.call_args
        self.assertEqual(init_request.args[0], "/spark/Api/Init")
        self.assertEqual(init_request.kwargs["params"], {"account_id": "a1"})
        self.assertTrue(init_request.kwargs.get("quiet"))
        api.post.assert_not_called()

        # 浏览器已打开且已登录：再全选提交全部续期任务
        init_request.args[1]({"code": 200, "data": "Edge 初始化成功，已恢复账号登录态",
                              "initialized": True, "logged_in": True, "account_id": "a1"})
        self.assertEqual(page._selected_tasks(False), ["t1", "t2"])
        self.assertEqual(page.checkin_start_status(["spark"])["spark"]["state"], "pending")
        path, callback = api.post.call_args[0][:2]
        self.assertEqual(path, "/spark/Time/runBatch")
        self.assertEqual(api.post.call_args[1]["body"], {"task_ids": ["t1", "t2"]})
        callback({"code": 200, "data": "已开始发送，共 2 个任务", "job_id": "job1"})
        self.assertEqual(page.checkin_start_status(["spark"])["spark"]["state"], "started")
        page.deleteLater()

    def test_spark_without_cookie_or_tasks_is_unconfigured(self):
        from app.desktop.service_pages import SparkPage

        page = SparkPage(Mock())
        page._accounts_loaded({"code": 200, "data": {
            "accounts": [{"id": "a1", "name": "主号", "has_cookies": False, "is_active": True}],
            "active_id": "a1"}})
        page._tasks_loaded({"code": 200, "data": {"tasks": [{"task_id": "t1", "name": "小明"}]}})
        self.assertEqual(page.checkin_state(), "unconfigured")
        self.assertEqual(page.start_checkin(["spark"]), {"started": []})

        page._accounts_loaded({"code": 200, "data": {
            "accounts": [{"id": "a1", "name": "主号", "has_cookies": True, "is_active": True}],
            "active_id": "a1"}})
        page._tasks_loaded({"code": 200, "data": {"tasks": []}})
        self.assertEqual(page.checkin_state(), "unconfigured")
        page.deleteLater()

    def test_starsky_checkin_uses_configured_account_or_executable_without_dialog(self):
        from app.desktop.service_pages import StarskyPage

        api = Mock()
        page = StarskyPage(api)
        self.assertEqual(page.checkin_state(), "loading")
        page._status_loaded({"exe_exists": False, "accounts": {"active_id": "", "accounts": []},
                             "state": {"running": False}, "config": {}, "task": {}})
        self.assertEqual(page.checkin_state(), "unconfigured")
        self.assertEqual(page.start_checkin(["starsky"]), {"started": []})
        self.assertFalse(api.post.called)

        page._status_loaded({"exe_exists": True, "accounts": {"active_id": "", "accounts": []},
                             "state": {"running": False}, "config": {}, "task": {}})
        self.assertEqual(page.checkin_state(), "ready")
        with patch("app.desktop.service_pages._confirm", side_effect=AssertionError("不能弹确认框")):
            self.assertEqual(page.start_checkin(["starsky"]), {"started": ["starsky"]})
        self.assertTrue(page.checkin_busy())
        self.assertEqual(api.post.call_args[0][0], "/starsky/api/run")
        # 重复点击不会再次提交
        self.assertEqual(page.start_checkin(["starsky"]), {"started": []})
        page.deleteLater()

    def test_ai_checkin_starts_without_dialog_and_respects_switch_state(self):
        from app.desktop.task_page import TaskPage

        api = Mock()
        page = TaskPage(api, "/ai-checkin", "AI 工具签到")
        state = {"config": {"platforms": {"trae": True, "qoder": False}}, "running": False}
        page.loaded(copy.deepcopy(state))
        self.assertEqual(page.checkin_state(), "ready")
        with patch("app.desktop.task_page.QMessageBox.information",
                   side_effect=AssertionError("不能弹提示框")), \
                patch("app.desktop.task_page.QMessageBox.warning",
                      side_effect=AssertionError("不能弹警告框")):
            self.assertEqual(page.start_checkin(["ai_checkin"]), {"started": ["ai_checkin"]})
        self.assertTrue(page.checkin_busy())
        save_path = api.post.call_args_list[0][0][0]
        self.assertEqual(save_path, "/ai-checkin/api/save")

        # 保存完成后自动提交已启用平台
        saved_cb = api.post.call_args_list[0][0][1]
        saved_cb({"ok": True})
        run_call = api.post.call_args_list[1]
        self.assertEqual(run_call[0][0], "/ai-checkin/api/run")
        self.assertEqual(run_call[1]["body"], {"targets": ["trae"], "dry": False})

        # 未启用任何平台：不可参与一键签到
        page.loaded({"config": {"platforms": {"trae": False}}, "running": False})
        self.assertEqual(page.checkin_state(), "unconfigured")
        self.assertEqual(page.start_checkin(["ai_checkin"]), {"started": []})
        page.deleteLater()

    def test_welfare_platforms_report_configured_and_running_flags(self):
        from modules.welfare import core

        items = core.platforms()
        self.assertTrue(items)
        for item in items:
            self.assertIn("configured", item)
            self.assertIsInstance(item["configured"], bool)
            self.assertIn("running", item)
            self.assertIsInstance(item["running"], bool)

    def test_amap_checkin_requires_saved_login_and_submits_reward_check(self):
        from app.desktop.amap_page import AmapPage

        api = Mock()
        page = AmapPage(api)
        self.assertEqual(page.checkin_state(), "loading")
        page._state_loaded({"connection": {"is_login": False}, "capabilities": {"reward_check_available": False},
                            "automation": {"running": False}})
        self.assertEqual(page.checkin_state(), "unconfigured")
        self.assertEqual(page.start_checkin(["amap"]), {"started": []})

        page._state_loaded({"connection": {"is_login": True}, "capabilities": {"reward_check_available": True},
                            "automation": {"running": False}})
        self.assertEqual(page.checkin_state(), "ready")
        self.assertEqual(page.start_checkin(["amap"]), {"started": ["amap"]})
        self.assertTrue(page.checkin_busy())
        self.assertEqual(api.post.call_args[0][0], "/amap/api/run")
        page.deleteLater()


class FakeApiIo(DeferredApi):
    """桌面端集成测试：按路径返回固定数据，带按键开关模拟「运行中」。"""

    def __init__(self, *, running=False, configured=None):
        super().__init__()
        self.running = running
        self.configured = configured or {}

    def _request(self, method, path, body, params, callback, kwargs):
        self.calls.append((method, path, copy.deepcopy(body), copy.deepcopy(params)))
        result = self.respond(method, path, body, params)
        if result is None:
            return
        if callback:
            callback(result)
        done = kwargs.get("done")
        if done:
            done()

    def respond(self, method, path, body, params):
        run = self.running
        if method == "GET":
            if path == "/spark/Api/Account/List":
                return {"code": 200, "data": {
                    "accounts": [{"id": "sp1", "name": "火花主号", "has_cookies": True, "is_active": True}],
                    "active_id": "sp1", "login_pending": False}}
            if path == "/spark/Api/Init":
                return {"code": 200, "data": "Edge 初始化成功，已恢复账号登录态",
                        "initialized": True, "logged_in": True, "account_id": "sp1"}
            if path == "/spark/Time/getlist":
                return {"code": 200, "data": {"tasks": [
                    {"task_id": "st1", "name": "小明", "time": "08:00", "msg": "早", "send_type": "text"},
                    {"task_id": "st2", "name": "小红", "time": "09:00", "msg": "早", "send_type": "text"},
                ]}}
            if path == "/spark/Time/progress":
                return {"code": 200, "data": {"running": run}}
            if path == "/qq/api/state":
                return {"music": {"cookie": "qq=1"}, "running": False}
            if path == "/netease-fans/api/state":
                return {"config": {"token": "nt=1"}, "running": False}
            if path == "/kugou/api/state":
                return {"config": {"cookie": "kg=1"}, "running": False}
            if path == "/bili-vip/api/state":
                return {"config": {"cookie_source": "manual"}, "running": False}
            if path == "/heybox/api/state":
                return {"app_logged_in": True, "running": False}
            if path == "/douyin-fans/api/state":
                if self.configured.get("douyin") is False:
                    return {"shared_accounts": {"active": "", "accounts": []},
                            "qishui": {"connection": {"session_configured": False, "stage": "disconnected"}},
                            "running": False}
                return {"shared_accounts": {"active": "dy1", "accounts": [{"id": "dy1", "name": "抖音号"}]},
                        "qishui": {"connection": {"session_configured": False, "stage": "disconnected"}},
                        "running": False}
            if path == "/ai-checkin/api/state":
                if self.configured.get("ai_checkin") is False:
                    return {"config": {"platforms": {"trae": False}}, "running": False}
                return {"config": {"platforms": {"trae": True}}, "running": False}
            if path == "/starsky/api/status":
                if self.configured.get("starsky") is False:
                    return {"exe_exists": False, "accounts": {"active_id": "", "accounts": []},
                            "state": {"running": False}, "config": {}, "task": {}}
                return {"exe_exists": True, "accounts": {"active_id": "sk1", "accounts": [{"id": "sk1", "name": "主号"}]},
                        "state": {"running": False}, "config": {"签到方式": "api"}, "task": {}}
            if path == "/amap/api/state":
                ready = self.configured.get("amap") is not False
                return {"connection": {"is_login": ready},
                        "capabilities": {"reward_check_available": ready},
                        "automation": {"running": run}}
            if path == "/welfare/api/state":
                platforms = [
                    {"id": "kkidc", "name": "白嫖服务器", "configured": True, "running": False,
                     "description": "", "ads_removed": [], "notes": [], "fields": []},
                    {"id": "gpt456", "name": "GPT 中转站", "configured": False, "running": False,
                     "description": "", "ads_removed": [], "notes": [], "fields": []},
                ]
                return {"platforms": platforms, "platform": "kkidc", "fields": [], "config": {},
                        "login": {}, "cached": {}, "summary": {}, "running": False, "seq": 0}
            if path == "/welfare/api/logs":
                return {"logs": [], "running": False, "done": True, "seq": 0, "summary": {}}
            if path == "/signin/api/state":
                return {"config": {"weibo": {"cookie": "wb=1"}, "tieba": {"cookie": ""}}, "running": False}
            if path == "/signin/api/logs":
                return {"logs": [], "summary": {}, "running": False}
            if path.endswith("/api/logs"):
                return {"logs": [], "summary": {}, "running": run, "done": False, "seq": 0}
            return None
        if method == "POST":
            if path == "/douyin-fans/api/config":
                return {"ok": True}
            if path == "/douyin-fans/api/checkin":
                return {"ok": True}
            if path == "/douyin-fans/api/qishui-run":
                return {"ok": True}
            if path == "/ai-checkin/api/save":
                return {"ok": True}
            if path == "/starsky/api/run":
                return {"ok": True}
            if path == "/amap/api/run":
                return {"connection": {"is_login": True}, "capabilities": {"reward_check_available": False},
                        "automation": {"running": True}}
            if path == "/welfare/api/run-all":
                return {"ok": True, "started": ["kkidc"], "skipped": [], "running": []}
            if path.startswith("/spark/Time/"):
                return {"code": 200, "data": "已开始"}
            if path.endswith("/api/run") or path == "/signin/api/run":
                return {"ok": True}
            return {"ok": True}
        return None


class DelayedSparkInitApi(FakeApiIo):
    """挂起火花浏览器初始化请求，模拟浏览器尚未打开。"""

    def __init__(self):
        super().__init__()
        self.spark_init = None

    def _request(self, method, path, body, params, callback, kwargs):
        if method == "GET" and path == "/spark/Api/Init":
            self.calls.append((method, path, copy.deepcopy(body), copy.deepcopy(params)))
            self.spark_init = (callback, kwargs.get("done"), kwargs.get("error"))
            return
        super()._request(method, path, body, params, callback, kwargs)

    def release_spark_init(self, data=None, error=None):
        callback, done, error_callback = self.spark_init
        self.spark_init = None
        if error is not None:
            if error_callback:
                error_callback(error)
        else:
            callback(data)
        if done:
            done()


class SidebarOneClickTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="task_switches_")
        self.addCleanup(tmp.cleanup)
        self.switch_path = Path(tmp.name) / "task_switches.json"
        patcher = patch.object(task_switches, "SWITCHES_PATH", self.switch_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.settings = {"theme": "dark", "headless": False, "lang": "zh"}
        patcher = patch.object(desktop, "load_settings", lambda: dict(self.settings))
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(desktop, "install_gui_gc", lambda app: None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_window(self, api):
        api.base_url = "http://127.0.0.1:9"
        api.headers = {}
        patcher = patch.object(desktop, "Api", lambda base_url, parent=None: api)
        patcher.start()
        self.addCleanup(patcher.stop)
        window = desktop.DesktopWindow("http://127.0.0.1:9")
        self.addCleanup(self.cleanup_window, window)
        return window

    def cleanup_window(self, window):
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.application.processEvents()

    def page_index(self, window, name):
        return next(i for i, spec in enumerate(window.specs) if spec[0] == name)

    def test_midnight_schedule_once_per_beijing_day_across_restart(self):
        settings_path = self.switch_path.with_name("ui_settings.json")
        with patch.object(ui_settings, "SETTINGS_FILE", settings_path), \
                patch.object(desktop, "load_settings", ui_settings.load_settings), \
                patch.dict(os.environ, APP_DISABLE_SCHEDULES="0"), patch.object(desktop, "datetime") as clock:
            utc = datetime(2026, 12, 30, 15, 59, 59, tzinfo=timezone.utc)
            clock.now.side_effect = lambda zone: utc.astimezone(zone)
            window = self.make_window(FakeApiIo())
            start = window.global_checkin.start = Mock(return_value=True)
            self.assertTrue(window.side.midnight_checkin.isChecked())
            window.poll()
            start.assert_not_called()
            utc += timedelta(seconds=1)
            with patch.dict(os.environ, APP_DISABLE_SCHEDULES="1"):
                window.poll()
            start.assert_not_called()
            window.poll()
            window.poll()
            start.assert_called_once_with(background_only=True)
            self.assertEqual(ui_settings.load_settings()["last_midnight_checkin"], "2026-12-31")
            window = self.make_window(FakeApiIo())
            start = window.global_checkin.start = Mock(return_value=True)
            window.poll()
            utc += timedelta(days=1)
            window.side.midnight_checkin.setChecked(False)
            self.assertFalse(ui_settings.load_settings()["midnight_checkin"])
            window.poll()
            utc += timedelta(minutes=1)
            window.side.midnight_checkin.setChecked(True)
            window.poll()
            start.assert_not_called()
            utc += timedelta(days=1, minutes=-1)
            window.poll()
            start.assert_called_once_with(background_only=True)

    def test_midnight_uses_switches_and_skips_interactive_tasks(self):
        api = FakeApiIo()
        window = self.make_window(api)
        task_switches.set_task_enabled("music", "kugou", False)
        self.assertTrue(window.global_checkin.start(background_only=True))
        paths = [call[1] for call in api.calls]
        self.assertIn("/qq/api/run", paths)
        self.assertNotIn("/kugou/api/run", paths)
        self.assertNotIn("/spark/Api/Init", paths)
        self.assertNotIn("/spark/Time/runBatch", paths)
        self.assertEqual([call[2] for call in api.calls if call[1] == "/signin/api/run"],
                         [{"targets": ["weibo"]}])

    def test_sidebar_button_sits_under_search_in_header_and_disabled_before_ready(self):
        api = FakeApiIo()
        window = self.make_window(api)
        button = window.side.one_click_button
        self.assertEqual(button.text(), "一键签到")
        self.assertTrue(window.side.header.isAncestorOf(button))
        header_layout = window.side.header.layout()
        order = {}
        for i in range(header_layout.count()):
            item = header_layout.itemAt(i)
            widgets = []
            if item.widget() is not None:
                widgets = [item.widget()]
            elif item.layout() is not None:
                layout = item.layout()
                widgets = [layout.itemAt(j).widget() for j in range(layout.count()) if layout.itemAt(j).widget()]
            for widget in widgets:
                if widget is window.side.search:
                    order["search"] = i
                if widget is button:
                    order["button"] = i
        self.assertIn("search", order)
        self.assertIn("button", order)
        self.assertLess(order["search"], order["button"])
        # 一键签到按钮不是侧栏导航项，导航搜索结果仍只列出福利签到
        window.side.filter("一键签到")
        visible = [b.text() for _, b in window.side.buttons if not b.isHidden()]
        self.assertEqual(visible, ["福利签到"])
        self.assertTrue(button.isEnabled())

        # 服务尚未就绪时禁用，就绪后恢复
        api2 = FakeApiIo()
        api2.base_url = "http://127.0.0.1:9"
        api2.headers = {}
        patcher = patch.object(desktop, "Api", lambda base_url, parent=None: api2)
        patcher.start()
        self.addCleanup(patcher.stop)
        pending_window = desktop.DesktopWindow("http://127.0.0.1:9", service=Mock())
        self.addCleanup(self.cleanup_window, pending_window)
        self.assertFalse(pending_window.side.one_click_button.isEnabled())

    def test_click_runs_every_configured_and_enabled_task_including_spark_and_starsky(self):
        api = FakeApiIo()
        window = self.make_window(api)
        # 关掉酷狗音乐开关：一键签到应跳过它
        task_switches.set_task_enabled("music", "kugou", False)
        api.calls.clear()
        window.side.one_click_button.click()

        # 一键签到按需创建所有任务页，但不切换当前页面
        self.assertEqual(window.pages.currentIndex(), 0)
        for name in ("火花续期", "音乐平台签到", "平台任务", "AI 工具签到", "StarSky", "高德地图", "福利签到"):
            self.assertIn(self.page_index(window, name), window._loaded_pages, name)

        def bodies(path):
            return [call[2] for call in api.calls if call[0] == "POST" and call[1] == path]

        # 火花续期：默认全选并提交全部任务
        spark = window._loaded_pages[self.page_index(window, "火花续期")]
        self.assertEqual(bodies("/spark/Time/runBatch"), [{"task_ids": ["st1", "st2"]}])
        self.assertEqual(spark._selected_tasks(False), ["st1", "st2"])
        # 音乐：酷狗开关关闭被跳过
        self.assertEqual(len(bodies("/qq/api/run")), 1)
        self.assertEqual(len(bodies("/netease-fans/api/run")), 1)
        self.assertEqual(bodies("/kugou/api/run"), [])
        # 平台任务（含抖音粉丝团）
        self.assertEqual(len(bodies("/bili-vip/api/run")), 1)
        self.assertEqual(len(bodies("/heybox/api/run")), 1)
        self.assertEqual(len(bodies("/douyin-fans/api/checkin")), 1)
        # AI 工具签到：保存后启动已启用平台
        self.assertEqual(len(bodies("/ai-checkin/api/save")), 1)
        self.assertEqual(bodies("/ai-checkin/api/run"), [{"targets": ["trae"], "dry": False}])
        # StarSky 与高德地图
        self.assertEqual(len(bodies("/starsky/api/run")), 1)
        self.assertEqual(len(bodies("/amap/api/run")), 1)
        # 福利平台：只提交已配置的 kkidc；签到页签：已配置微博 + 吾爱（贴吧未配置跳过）
        self.assertEqual(bodies("/welfare/api/run-all"), [{"platforms": ["kkidc"]}])
        signin = [call[2] for call in api.calls if call[0] == "POST" and call[1] == "/signin/api/run"]
        self.assertEqual(signin, [{"targets": ["weibo", "pojie"]}])

        text = window.toast_label.text()
        self.assertTrue(text.startswith("一键签到：已启动："), text)
        for name in ("续火花", "QQ 音乐", "网易云音乐", "B站大会员", "小黑盒", "抖音粉丝团",
                     "AI 工具签到", "StarSky", "高德地图", "白嫖服务器", "微博超话", "吾爱破解"):
            self.assertIn(name, text)
        self.assertIn("未完成配置，已跳过：GPT 中转站、百度贴吧", text)
        self.assertIn("开关已关闭，已跳过：酷狗音乐", text)
        self.assertEqual(window.side.one_click_button.text(), "一键签到")
        self.assertTrue(window.side.one_click_button.isEnabled())

    def test_spark_one_click_opens_browser_before_starting_all_renewals(self):
        api = DelayedSparkInitApi()
        window = self.make_window(api)
        api.calls.clear()
        window.side.one_click_button.click()

        spark = window._loaded_pages[self.page_index(window, "火花续期")]
        self.assertIsNotNone(api.spark_init)
        init_calls = [call for call in api.calls if call[:2] == ("GET", "/spark/Api/Init")]
        self.assertEqual(len(init_calls), 1)
        self.assertEqual(init_calls[0][3], {"account_id": "sp1"})
        # 浏览器尚未打开：不提交续期任务，一键签到等待后台确认
        self.assertEqual([call for call in api.calls
                          if call[:2] == ("POST", "/spark/Time/runBatch")], [])
        self.assertEqual(spark.checkin_start_status(["spark"])["spark"]["state"], "pending")
        self.assertTrue(spark.checkin_busy())
        self.assertIn("等待后台确认：续火花", window.toast_label.text())

        api.release_spark_init(data={"code": 200, "data": "Edge 初始化成功，已恢复账号登录态",
                                     "initialized": True, "logged_in": True, "account_id": "sp1"})
        paths = [(call[0], call[1]) for call in api.calls]
        self.assertLess(paths.index(("GET", "/spark/Api/Init")),
                        paths.index(("POST", "/spark/Time/runBatch")))
        batches = [call[2] for call in api.calls if call[:2] == ("POST", "/spark/Time/runBatch")]
        self.assertEqual(batches, [{"task_ids": ["st1", "st2"]}])
        self.assertEqual(spark._selected_tasks(False), ["st1", "st2"])
        self.assertEqual(spark.checkin_start_status(["spark"])["spark"]["state"], "started")
        window.global_checkin._tick()
        self.assertIn("已启动：", window.toast_label.text())
        self.assertIn("续火花", window.toast_label.text())
        window.global_checkin.stop()

    def test_spark_one_click_browser_failure_never_starts_renewals(self):
        api = DelayedSparkInitApi()
        window = self.make_window(api)
        api.calls.clear()
        window.side.one_click_button.click()
        api.release_spark_init(error="浏览器驱动启动失败：测试")
        self.assertEqual([call for call in api.calls
                          if call[:2] == ("POST", "/spark/Time/runBatch")], [])
        spark = window._loaded_pages[self.page_index(window, "火花续期")]
        status = spark.checkin_start_status(["spark"])["spark"]
        self.assertEqual(status["state"], "failed")
        self.assertIn("浏览器驱动启动失败", status["error"])
        self.assertFalse(spark.checkin_busy())
        window.global_checkin._tick()
        self.assertIn("启动失败", window.toast_label.text())
        self.assertIn("续火花", window.toast_label.text())
        window.global_checkin.stop()

    def test_loading_states_wait_before_dispatch_and_unconfigured_pages_are_skipped(self):
        api = DeferredApi()
        api.handler = None
        window = self.make_window(api)
        api.calls.clear()
        auto = FakeApiIo(configured={"starsky": False, "amap": False, "douyin": False, "ai_checkin": False})
        api.handler = auto.respond
        # 手动接管星火与高德的状态请求，稍后再回包
        held = []
        original = api._request

        def deferring(method, path, body, params, callback, kwargs):
            if method == "GET" and path in ("/spark/Api/Account/List", "/spark/Time/getlist", "/amap/api/state"):
                api.calls.append((method, path, copy.deepcopy(body), copy.deepcopy(params)))
                held.append((path, callback, kwargs.get("done")))
                return
            original(method, path, body, params, callback, kwargs)

        api._request = deferring
        window.side.one_click_button.click()
        # 状态未读完：按钮显示检查中并禁用，未启动任何任务
        self.assertEqual(window.side.one_click_button.text(), "一键签到 · 检查配置…")
        self.assertFalse(window.side.one_click_button.isEnabled())
        posts = [c[1] for c in api.calls if c[0] == "POST"]
        # 准备阶段只会切换抖音粉丝团任务来源，不会启动任何任务
        self.assertEqual([path for path in posts if path != "/douyin-fans/api/config"], [])
        self.assertEqual({path for path, _, _ in held}, {"/spark/Api/Account/List", "/spark/Time/getlist", "/amap/api/state"})

        # 回包后等待下一次 tick 再统一启动
        for path, callback, done in held:
            if path == "/spark/Api/Account/List":
                callback(auto.respond("GET", path, None, None))
            elif path == "/spark/Time/getlist":
                callback(auto.respond("GET", path, None, None))
            else:
                callback(auto.respond("GET", path, None, None))
            if done:
                done()
        window.global_checkin._tick()
        self.assertEqual(window.side.one_click_button.text(), "一键签到")
        self.assertTrue(window.side.one_click_button.isEnabled())
        posts = [c[1] for c in api.calls if c[0] == "POST"]
        # StarSky / 高德 / 抖音粉丝团 / AI 工具签到未完成配置：不启动
        self.assertNotIn("/starsky/api/run", posts)
        self.assertNotIn("/amap/api/run", posts)
        self.assertNotIn("/douyin-fans/api/checkin", posts)
        self.assertNotIn("/ai-checkin/api/run", posts)
        # 已配置的仍会启动
        self.assertIn("/spark/Time/runBatch", posts)
        self.assertIn("/qq/api/run", posts)
        text = window.toast_label.text()
        self.assertIn("未完成配置，已跳过：抖音粉丝团、AI 工具签到、StarSky、高德地图", text)

    def test_background_poll_reaches_started_pages_and_announces_completion(self):
        api = FakeApiIo(running=True)
        window = self.make_window(api)
        window.side.one_click_button.click()
        spark_index = self.page_index(window, "火花续期")
        spark = window._loaded_pages[spark_index]
        self.assertTrue(window.global_checkin.watch_pages())
        self.assertIn(spark, window.global_checkin.watch_pages())

        # 当前页面不是火花续期，poll 仍会轮到它
        spark.poll = Mock()
        window.poll()
        spark.poll.assert_called_once()
        # 任务仍在运行：不提示“全部结束”
        self.assertNotIn("本轮启动的任务已全部结束", window.toast_label.text())

        # 所有启动的页面都结束运行
        for page in window.global_checkin.watch_pages():
            page.checkin_busy = lambda: False
        window.poll()
        self.assertIn("本轮启动的任务已全部结束", window.toast_label.text())
        self.assertEqual(window.global_checkin.watch_pages(), [])


if __name__ == "__main__":
    unittest.main()
