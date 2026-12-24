"""The compact platform task entry only exposes Login, Start and Result."""
import os
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QTabWidget
from app.desktop.platform_tasks_page import PlatformTasksPage


class DeferredApi:
    def __init__(self):
        self.calls = []
        self.posts = []
        self.gets = []

    def _record(self, method, path, callback, kwargs):
        entry = {"method": method, "path": path, "callback": callback, "kwargs": kwargs}
        self.calls.append(entry)
        (self.posts if method == "POST" else self.gets).append(entry)

    def get(self, path, callback=None, **kwargs):
        self._record("GET", path, callback, kwargs)

    def post(self, path, callback=None, **kwargs):
        self._record("POST", path, callback, kwargs)

    def _pop(self, pool, path):
        index = next(i for i, row in enumerate(pool) if row["path"] == path)
        return pool.pop(index)

    def complete_get(self, path, data=None):
        row = self._pop(self.gets, path)
        if row["callback"]:
            row["callback"](deepcopy(data or {}))
        if row["kwargs"].get("done"):
            row["kwargs"]["done"]()

    def complete_post(self, path, data=None):
        row = self._pop(self.posts, path)
        if row["callback"]:
            row["callback"](deepcopy(data or {}))
        if row["kwargs"].get("done"):
            row["kwargs"]["done"]()

    def fail_post(self, path, message):
        row = self._pop(self.posts, path)
        if row["kwargs"].get("error"):
            row["kwargs"]["error"](message)
        if row["kwargs"].get("done"):
            row["kwargs"]["done"]()

    def pending(self, method, path):
        pool = self.posts if method == "POST" else self.gets
        return [row for row in pool if row["path"] == path]


class PlatformTasksPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = DeferredApi()
        self.page = PlatformTasksPage(self.api)
        self.addCleanup(self.page.deleteLater)

    def complete_bili_start_refresh(self, *, summary=None, logs=None, running=False):
        self.api.complete_get("/bili-vip/api/state",
                              {"config": {"cookie_source": "account_center", "sign_enable": True},
                               "managed_accounts": {"active_id": "a1", "accounts": [{"id": "a1", "name": "B站账号"}]},
                               "cached": {"nickname": "B站账号"}, "running": running})
        self.api.complete_get("/bili-vip/api/logs",
                              {"logs": logs or [], "summary": summary or {}, "running": running, "done": not running})

    def test_three_flow_tabs_and_no_import_or_settings_controls(self):
        self.assertEqual(self.page.platform_tabs.count(), 3)
        self.assertEqual([self.page.platform_tabs.tabText(i) for i in range(3)],
                         ["B站大会员", "小黑盒", "抖音粉丝团"])
        banned = ("导入", "抓包", "保存设置", "刷新任务", "高级设置", "单项操作")
        for page in self.page.pages:
            buttons = [button.text() for button in page.findChildren(QPushButton)]
            labels = [label.text() for label in page.findChildren(QLabel)]
            self.assertEqual(buttons, ["登录", "启动"])
            self.assertIn("① 登录", labels)
            self.assertIn("② 启动", labels)
            self.assertIn("③ 结果", labels)
            for text in buttons + labels:
                for word in banned:
                    self.assertNotIn(word, text)
            self.assertFalse(page.findChildren(QTabWidget))

    def test_activation_only_loads_current_tab_and_switching_loads_other_tabs(self):
        self.page.on_activate()
        self.assertEqual([row["path"] for row in self.api.gets], ["/bili-vip/api/state"])
        self.page.platform_tabs.setCurrentIndex(2)
        self.assertEqual([row["path"] for row in self.api.posts], ["/douyin-fans/api/config"])
        self.assertEqual(self.api.posts[0]["kwargs"]["body"], {"provider": "qishui"})
        self.api.complete_post("/douyin-fans/api/config", {"ok": True})
        state_call = [row for row in self.api.gets if row["path"] == "/douyin-fans/api/state"][-1]
        self.assertEqual(state_call["kwargs"].get("params"), {"shared_accounts": 1})

    def test_bili_start_shows_specific_failure_from_platform_logs(self):
        self.page.on_activate()
        self.complete_bili_start_refresh()
        bili = self.page.pages[0]
        self.assertIn("B站账号", bili.login_status.text())

        bili.start()
        self.api.complete_post("/bili-vip/api/run", {"ok": True})
        self.complete_bili_start_refresh(
            running=False,
            summary={"ok": 1, "already": 1, "fail": 1},
            logs=[{"id": 1, "l": "error", "t": "09:30:01", "m": "签到失败：-101 账号未登录"}],
        )
        result = bili.result_view.toPlainText()
        self.assertIn("部分失败", result)
        self.assertIn("成功 1", result)
        self.assertIn("失败 1", result)
        self.assertIn("签到失败：-101 账号未登录", result)

    def test_heybox_start_failure_displays_concrete_error(self):
        self.page.on_activate()
        self.complete_bili_start_refresh()
        self.page.platform_tabs.setCurrentIndex(1)
        self.api.complete_get("/heybox/api/state", {
            "config": {"sign_enable": True}, "app_logged_in": False, "cached": {},
        })
        self.api.complete_get("/heybox/api/logs", {"logs": [], "summary": {}, "running": False})
        heybox = self.page.pages[1]
        self.assertIn("App 短信登录", heybox.login_status.text())

        heybox.start()
        self.api.fail_post("/heybox/api/run", "请先完成小黑盒 App 短信登录，验证成功后再执行任务。")
        self.assertIn("请先完成小黑盒 App 短信登录，验证成功后再执行任务。",
                      heybox.result_view.toPlainText())

    def test_complete_run_keeps_all_log_levels_from_start_to_finish(self):
        page = self.page.pages[0]
        entries = [{"id": i, "l": ("info", "success", "warn")[i % 3],
                    "t": f"09:30:{i:02d}", "m": f"任务步骤 {i} 已处理"}
                   for i in range(1, 31)]
        page.on_activate()
        self.complete_bili_start_refresh(logs=entries, running=True)
        for entry in entries:
            self.assertIn(entry["m"], page.result_view.toPlainText())
        page.poll()
        self.complete_bili_start_refresh(
            summary={"ok": 2, "skipped": 2}, logs=entries, running=False)
        text = page.result_view.toPlainText()
        self.assertIn("成功 2", text)
        for entry in entries:
            self.assertEqual(text.count(entry["m"]), 1)
        self.assertLess(text.index(entries[0]["m"]), text.index(entries[-1]["m"]))
        # Returning to this tab fetches the same run without losing its history.
        page.on_shown()
        self.complete_bili_start_refresh(
            summary={"ok": 2, "skipped": 2}, logs=entries, running=False)
        self.assertEqual(page.result_view.toPlainText(), text)

    def test_log_read_error_retains_running_history_until_refresh_recovers(self):
        page = self.page.pages[0]
        entries = [{"id": 1, "l": "success", "m": "签到已确认完成"}]
        page.on_activate()
        self.complete_bili_start_refresh(logs=entries, running=True)
        page.poll()
        self.api.complete_get("/bili-vip/api/state", {"running": True})
        request = self.api._pop(self.api.gets, "/bili-vip/api/logs")
        request["kwargs"]["error"]("暂时连接失败")
        self.assertIn(entries[0]["m"], page.result_view.toPlainText())
        self.assertIn("暂时连接失败", page.result_view.toPlainText())
        page.poll()
        self.complete_bili_start_refresh(summary={"ok": 1}, logs=entries)
        self.assertIn(entries[0]["m"], page.result_view.toPlainText())
        self.assertNotIn("暂时连接失败", page.result_view.toPlainText())

    def test_rejected_start_keeps_history_and_accepted_start_begins_a_new_run(self):
        page = self.page.pages[0]
        page.on_activate()
        self.complete_bili_start_refresh(
            summary={"ok": 1}, logs=[{"id": 1, "l": "success", "m": "上一轮签到完成"}])
        page.start()
        self.api.fail_post("/bili-vip/api/run", "服务暂不可用")
        self.assertIn("上一轮签到完成", page.result_view.toPlainText())
        self.assertIn("启动失败：服务暂不可用", page.result_view.toPlainText())
        page.refresh()
        old_state = self.api._pop(self.api.gets, "/bili-vip/api/state")
        page.start()
        old_state["callback"]({"running": False})
        self.assertFalse(self.api.pending("GET", "/bili-vip/api/logs"))
        self.api.complete_post("/bili-vip/api/run", {"ok": True})
        self.complete_bili_start_refresh(
            summary={"ok": 1}, logs=[{"id": 1, "l": "success", "m": "新一轮任务完成"}])
        text = page.result_view.toPlainText()
        self.assertIn("新一轮任务完成", text)
        self.assertNotIn("上一轮签到完成", text)
        self.assertNotIn("服务暂不可用", text)

    def test_poll_keeps_history_scroll_and_selection_while_following_new_output(self):
        page = self.page.pages[0]
        self.page.resize(1000, 900)
        self.page.show()
        self.application.processEvents()
        entries = [{"id": i, "l": "info", "m": f"步骤 {i}：已确认完成 ✨🎵"}
                   for i in range(1, 151)]
        page._last_logs = entries
        page._render_result(True)
        self.application.processEvents()
        view = page.result_view
        bar = view.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        self.assertEqual(bar.value(), bar.maximum())
        bar.setValue(0)
        cursor = view.document().find(entries[1]["m"])
        view.setTextCursor(cursor)
        bar.setValue(0)
        page._last_logs = entries + [{"id": 151, "l": "success", "m": "本次执行完成"}]
        page._summary = {"ok": 2, "skipped": 2}
        page._render_result(False)
        self.application.processEvents()
        self.assertEqual(bar.value(), 0)
        self.assertEqual(view.textCursor().selectedText(), entries[1]["m"])
        self.assertIn("本次执行完成", view.toPlainText())
        cursor = view.textCursor()
        cursor.clearSelection()
        view.setTextCursor(cursor)
        bar.setValue(bar.maximum())
        page._last_logs.append({"id": 152, "l": "info", "m": "最终状态已保存"})
        page._render_result(False)
        self.application.processEvents()
        self.assertEqual(bar.value(), bar.maximum())
        self.assertGreater(view.height(), view.parentWidget().height() * 0.8)
        self.page.hide()

    def test_selected_log_words_do_not_move_to_the_final_summary(self):
        page = self.page.pages[0]
        page._set_result("执行中…\n已核对：成功 2")
        cursor = page.result_view.document().find("成功 2")
        page.result_view.setTextCursor(cursor)
        page._set_result("执行结果：成功 2\n本次日志：\n已核对：成功 2")
        cursor = page.result_view.textCursor()
        self.assertEqual(cursor.selectedText(), "成功 2")
        self.assertEqual(cursor.block().text(), "已核对：成功 2")

    @staticmethod
    def fans_state(**changes):
        state = {
            "config": {"provider": "qishui"},
            "shared_accounts": {"active": "acc-1", "accounts": [{"id": "acc-1", "name": "菌菌"}]},
            "qishui": {
                "session_configured": True,
                "connection": {"stage": "configured", "connected": False, "session_configured": True,
                               "message": "已配置本机会话，尚需只读检查当前登录状态。"},
                "execution_enabled": True,
            },
            "circle_checkin": {},
            "running": False, "last_result": {}, "http_probe": {},
        }
        state.update(changes)
        return state

    def test_merged_douyin_fans_tab_runs_checkin_then_qishui_and_reports_both_results(self):
        self.page.on_activate()
        self.complete_bili_start_refresh()
        self.page.platform_tabs.setCurrentIndex(2)
        self.api.complete_post("/douyin-fans/api/config", {"ok": True})
        state = self.fans_state()
        self.api.complete_get("/douyin-fans/api/state", state)
        fans = self.page.pages[2]
        self.assertIn("抖音账号：已登录：菌菌", fans.login_status.text())
        self.assertIn("汽水音乐：已保存登录信息", fans.login_status.text())

        self.assertTrue(fans.start())
        self.assertEqual(self.api.posts[-1]["path"], "/douyin-fans/api/checkin")
        self.api.complete_post("/douyin-fans/api/checkin", {"ok": True, "started": True})
        self.assertIn("正在执行抖音圈子签到", fans.result_view.toPlainText())

        running_checkin = self.fans_state(running=True)
        self.api.complete_get("/douyin-fans/api/state", running_checkin)
        self.assertIn("正在执行抖音圈子签到", fans.result_view.toPlainText())

        checkin = {
            "available": True, "historical": False,
            "message": "官方圈子资料及今日日历均确认已签到。",
            "result": {"status": "already", "verified": True, "operation": "circle_checkin",
                       "message": "官方圈子资料及今日日历均确认已签到。"},
        }
        fans.poll()
        self.api.complete_get("/douyin-fans/api/state", self.fans_state(circle_checkin=checkin))
        post = self.api.posts[-1]
        self.assertEqual(post["path"], "/douyin-fans/api/qishui-run")
        body = post["kwargs"]["body"]
        self.assertRegex(body["request_id"], r"^[0-9a-f]{32}$")
        self.assertEqual(body["text"], "只愿菌心似我心，定不负相思意！")
        self.assertEqual(body["comment_track_id"], "")
        self.assertEqual(body["share_track_id"], "")
        self.assertEqual(body["listening_track_id"], "")
        self.api.complete_post("/douyin-fans/api/qishui-run", {"ok": True, "started": True})

        running_state = self.fans_state(circle_checkin=checkin, running=True)
        running_state["qishui"]["run_job"] = {
            "status": "run_running", "message": "正在执行听歌任务：官方 120/1200 秒",
            "comment_completed": 4, "comment_total": 4,
            "share_completed": 2, "share_total": 2,
            "listening_seconds": 120, "listening_total": 1200,
            "task_complete": False,
        }
        running_state["last_result"] = {
            "status": "running", "message": "正在执行听歌任务：官方 120/1200 秒",
            "run_job": running_state["qishui"]["run_job"],
        }
        self.api.complete_get("/douyin-fans/api/state", running_state)
        progress = fans.result_view.toPlainText()
        self.assertIn("圈子签到：官方圈子资料及今日日历均确认已签到。", progress)
        self.assertIn("汽水音乐：执行中", progress)
        self.assertIn("评论 4/4 条", progress)
        self.assertIn("听歌 120/1200 秒", progress)

        fans.poll()
        blocked_state = self.fans_state(circle_checkin=checkin, running=False)
        blocked_state["qishui"]["task_access"] = {
            "status": "available", "checked_at": "2026-12-22T10:00:00+08:00",
        }
        blocked_state["qishui"]["run_job"] = {
            "status": "run_blocked", "message": "听歌上报被拒绝：20555 看广告任务未完成",
            "comment_completed": 4, "comment_total": 4,
            "share_completed": 2, "share_total": 2,
            "listening_seconds": 120, "listening_total": 1200,
            "task_complete": False,
        }
        blocked_state["last_result"] = {
            "status": "run_blocked", "message": "听歌上报被拒绝：20555 看广告任务未完成",
            "run_job": blocked_state["qishui"]["run_job"],
        }
        self.api.complete_get("/douyin-fans/api/state", blocked_state)
        result = fans.result_view.toPlainText()
        self.assertIn("圈子签到：官方圈子资料及今日日历均确认已签到。", result)
        self.assertIn("执行被阻止", result)
        self.assertIn("听歌上报被拒绝：20555 看广告任务未完成", result)

    def test_stale_interrupted_run_from_previous_process_does_not_block_checkin(self):
        self.page.on_activate()
        self.complete_bili_start_refresh()
        self.page.platform_tabs.setCurrentIndex(2)
        self.api.complete_post("/douyin-fans/api/config", {"ok": True})
        fans = self.page.pages[2]
        for historical in (True, False):
            with self.subTest(historical=historical):
                stale_job = {
                    "status": "run_running",
                    "message": "正在听歌上报：本次累计已报 366 秒，官方 243/1200 秒。",
                    "comment_completed": 4, "comment_total": 4,
                    "share_completed": 1, "share_total": 2,
                    "listening_seconds": 243, "listening_total": 1200,
                    "task_complete": False, "historical": historical,
                    "task_date_is_today": not historical, "observed_date": "2026-12-23",
                }
                state = self.fans_state(running=False)
                state["qishui"]["run_job"] = stale_job
                state["last_result"] = {"status": "run_running", "message": stale_job["message"],
                                        "run_job": stale_job}
                fans._apply_state(state)
                # 进程退出后残留的“运行中”日志不能再把页面卡在执行中，也不能让一键签到跳过它。
                self.assertFalse(fans._running)
                self.assertFalse(fans.checkin_busy())
                self.assertEqual(fans.checkin_state(), "ready")
                text = fans.result_view.toPlainText()
                self.assertIn("上次执行已中断", text)
                self.assertIn("听歌 243/1200 秒", text)
                self.assertNotIn("执行中", text)

                self.assertTrue(fans.start())
                self.assertEqual(self.api.posts[-1]["path"], "/douyin-fans/api/checkin")
                self.api.complete_post("/douyin-fans/api/checkin", {"ok": True, "started": True})
                self.assertIn("正在执行抖音圈子签到", fans.result_view.toPlainText())
                fans._starting = False
                fans._running = False
                fans._phase = ""

    def test_douyin_checkin_runs_alone_when_qishui_session_expired(self):
        self.page.on_activate()
        self.complete_bili_start_refresh()
        self.page.platform_tabs.setCurrentIndex(2)
        self.api.complete_post("/douyin-fans/api/config", {"ok": True})
        expired = {"stage": "session_expired", "connected": False,
                   "session_configured": True, "message": "登录已过期，请重新登录。"}
        initial = self.fans_state()
        initial["qishui"]["connection"] = expired
        self.api.complete_get("/douyin-fans/api/state", initial)
        fans = self.page.pages[2]
        self.assertIn("汽水音乐：登录已过期，请点击“登录”重新登录。", fans.login_status.text())

        fans.start()
        self.api.complete_post("/douyin-fans/api/checkin", {"ok": True, "started": True})
        self.api.complete_get("/douyin-fans/api/state", self.fans_state(running=True))
        posts = len(self.api.posts)
        fans.poll()
        blocked = self.fans_state()
        blocked["qishui"]["connection"] = expired
        blocked["last_result"] = {"status": "blocked", "verified": False,
                                  "operation": "circle_checkin",
                                  "message": "抖音账号登录态已失效，请重新扫码登录。"}
        self.api.complete_get("/douyin-fans/api/state", blocked)
        self.assertEqual(len(self.api.posts), posts)
        result = fans.result_view.toPlainText()
        self.assertIn("圈子签到：抖音账号登录态已失效，请重新扫码登录。", result)
        self.assertIn("汽水音乐：无法启动：登录已过期，请重新登录。", result)

    def test_login_buttons_open_existing_flows_without_import_mode(self):
        self.page.on_activate()
        self.complete_bili_start_refresh()

        class FakeManager:
            saved_changes = True
            calls = []

            def __init__(self, api, parent=None, *, platform_id=""):
                self.calls.append(platform_id)

            def exec(self):
                return 0

        with patch("app.desktop.simple_platform_pages.AccountManagerDialog", FakeManager):
            self.page.pages[0].login()
        self.assertEqual(FakeManager.calls, ["bili_vip"])
        self.assertEqual(self.api.posts[-1]["path"], "/bili-vip/api/save")
        self.assertEqual(self.api.posts[-1]["kwargs"]["body"], {"cookie_source": "account_center"})
        self.api.complete_post("/bili-vip/api/save", {"ok": True})
        self.complete_bili_start_refresh()

        self.page.platform_tabs.setCurrentIndex(2)
        self.api.complete_post("/douyin-fans/api/config", {"ok": True})
        self.api.complete_get("/douyin-fans/api/state", self.fans_state(
            shared_accounts={"active": "", "accounts": []}))

        class FakeFansDialog:
            saved = True
            saved_messages = ["汽水音乐：已登录，登录态已保存。"]

            def __init__(self, api, parent=None):
                pass

            @property
            def message(self):
                return "；".join(self.saved_messages)

            def exec(self):
                return 0

            def deleteLater(self):
                pass

        with patch("app.desktop.simple_platform_pages.FansLoginDialog", FakeFansDialog):
            self.page.pages[2].login()
        self.assertIn("登录信息已更新：汽水音乐：已登录，登录态已保存。",
                      self.page.pages[2].result_view.toPlainText())

    def test_fans_login_dialog_logs_in_douyin_and_qishui_separately(self):
        from app.desktop.simple_platform_pages import FansLoginDialog
        dialog = FansLoginDialog(self.api)
        self.addCleanup(dialog.deleteLater)
        self.assertEqual([dialog.tabs.tabText(i) for i in range(dialog.tabs.count())],
                         ["抖音账号", "汽水音乐"])

        def fake_qr(api, parent, on_saved=None):
            if on_saved:
                on_saved({"id": "acc-1", "name": "菌菌"})

        with patch("app.desktop.simple_platform_pages.open_douyin_qr_login", side_effect=fake_qr) as qr:
            dialog.douyin_panel.action_button.click()
        qr.assert_called_once()
        self.assertIn("已登录：菌菌", dialog.douyin_panel.status.text())
        self.assertEqual(dialog.tabs.tabText(0), "抖音账号（已登录）")

        with patch("app.desktop.qishui_login.open_qishui_login") as login:
            def fake_login(api, parent, on_saved=None, *, show_imports=True):
                self.assertFalse(show_imports)
                if on_saved:
                    on_saved({"ok": True, "stage": "success", "session_saved": True})
                return 0
            login.side_effect = fake_login
            dialog.qishui_panel.action_button.click()
        login.assert_called_once()
        self.assertEqual(dialog.tabs.tabText(1), "汽水音乐（已登录）")
        self.assertTrue(dialog.saved)
        self.assertIn("抖音账号：已登录：菌菌", dialog.message)
        self.assertIn("汽水音乐：已登录，登录态已保存。", dialog.message)

    def test_qishui_login_dialog_can_hide_import_tabs(self):
        from app.desktop.qishui_login import QishuiLoginDialog
        dialog = QishuiLoginDialog(self.api, show_imports=False)
        self.addCleanup(dialog.deleteLater)
        tabs = [dialog.tabs.tabText(i) for i in range(dialog.tabs.count())]
        self.assertEqual(tabs, ["手机号登录", "电脑扫码"])
        self.assertIsNone(dialog.connection_file)
        self.assertIsNone(dialog.client_login_widget)
        self.api.complete_get("/douyin-fans/api/qishui-login/status", {
            "ok": True, "connected": False, "session_configured": False,
            "api_available": False, "tasks_available": False, "stage": "disconnected",
        })
        dialog.reject()

    def test_top_run_all_starts_all_three_platform_tabs(self):
        self.assertEqual(self.page.run_all_button.text(), "一键执行任务")
        self.assertEqual(self.page.run_all_button.property("variant"), "primary")
        self.assertEqual(self.api.posts, [])
        self.assertTrue(self.page.run_all_button.isEnabled())

        self.page.run_all_button.click()
        self.assertEqual([row["path"] for row in self.api.posts],
                         ["/bili-vip/api/run", "/heybox/api/run", "/douyin-fans/api/config"])
        self.assertIn("执行中：B站大会员、小黑盒、抖音粉丝团", self.page.run_bar.label.text())
        self.assertFalse(self.page.run_all_button.isEnabled())
        # 运行中再点不会重复提交
        self.assertFalse(self.page.run_all())

        self.api.complete_post("/bili-vip/api/run", {"ok": True})
        self.api.complete_post("/heybox/api/run", {"ok": True})
        self.api.complete_post("/douyin-fans/api/config", {"ok": True})
        self.assertEqual(self.api.posts[-1]["path"], "/douyin-fans/api/checkin")
        self.api.complete_post("/douyin-fans/api/checkin", {"ok": True, "started": True})
        self.complete_bili_start_refresh(running=False, summary={"ok": 1}, logs=[])
        self.api.complete_get("/heybox/api/state", {
            "config": {"sign_enable": True}, "app_logged_in": True, "cached": {}})
        self.api.complete_get("/heybox/api/logs", {"logs": [], "summary": {}, "running": False})
        self.page.poll()
        self.assertIn("执行中：抖音粉丝团；已结束：B站大会员、小黑盒", self.page.run_bar.label.text())

        checkin = {
            "available": True, "historical": False,
            "message": "官方圈子资料及今日日历均确认已签到。",
            "result": {"status": "already", "verified": True, "operation": "circle_checkin",
                       "message": "官方圈子资料及今日日历均确认已签到。"},
        }
        self.api.complete_get("/douyin-fans/api/state", self.fans_state(circle_checkin=checkin))
        self.assertEqual(self.api.posts[-1]["path"], "/douyin-fans/api/qishui-run")
        self.api.complete_post("/douyin-fans/api/qishui-run", {"ok": True, "started": True})
        done_state = self.fans_state(circle_checkin=checkin, running=False)
        done_state["qishui"]["run_job"] = {
            "status": "run_complete", "message": "官方今日评论、转发和听歌任务均已完成，没有重复执行。",
            "comment_completed": 4, "comment_total": 4, "share_completed": 2, "share_total": 2,
            "listening_seconds": 1217, "listening_total": 1200, "task_complete": True,
        }
        done_state["last_result"] = {"status": "complete", "run_job": done_state["qishui"]["run_job"]}
        self.api.complete_get("/douyin-fans/api/state", done_state)
        self.page.poll()
        self.assertTrue(self.page.run_all_button.isEnabled())
        self.assertIn("本轮一键执行已结束：B站大会员、小黑盒、抖音粉丝团", self.page.run_bar.label.text())
        fans_result = self.page.pages[2].result_view.toPlainText()
        self.assertIn("圈子签到：官方圈子资料及今日日历均确认已签到。", fans_result)
        self.assertIn("汽水音乐：今日任务完成", fans_result)

    def test_refresh_and_poll_reach_all_inner_pages(self):
        for method, target in (("refresh_accounts", "refresh_accounts"), ("poll", "poll")):
            with self.subTest(method=method):
                with patch.object(self.page.pages[0], target) as first, \
                        patch.object(self.page.pages[1], target) as second, \
                        patch.object(self.page.pages[2], target) as third:
                    getattr(self.page, method)()
                    for called in (first, second, third):
                        called.assert_called_once_with()

    def test_task_switch_at_top_left_and_run_all_skips_disabled(self):
        import json
        import tempfile
        from app import task_switches

        tmp = tempfile.TemporaryDirectory(prefix="task_switches_platform_")
        self.addCleanup(tmp.cleanup)
        switch_path = Path(tmp.name) / "task_switches.json"
        api = DeferredApi()
        with patch.object(task_switches, "SWITCHES_PATH", switch_path):
            page = PlatformTasksPage(api)
            self.addCleanup(page.deleteLater)
            for key, inner in zip(("bili", "heybox", "douyin"), page.pages):
                self.assertIsNotNone(inner.task_switch)
                self.assertEqual((inner.task_switch.group, inner.task_switch.key), ("platform_tasks", key))
                self.assertTrue(inner.task_switch.isChecked())
                self.assertIs(inner.layout().itemAt(0).widget(), inner.task_switch)  # 左上角第一个控件
                self.assertEqual(inner.task_switch.label.text(), "一键执行：开启")
            page.pages[1].task_switch.switch.setChecked(False)
            self.assertEqual(page.pages[1].task_switch.label.text(), "一键执行：关闭")
            self.assertFalse(page.pages[1].batch_enabled())
            saved = json.loads(switch_path.read_text("utf-8"))
            self.assertEqual(saved["platform_tasks"], {"heybox": False})
            self.assertIn("已关闭跳过：小黑盒", page.run_bar.label.text())

            page.run_all_button.click()
            self.assertEqual([row["path"] for row in api.posts],
                             ["/bili-vip/api/run", "/douyin-fans/api/config"])
            self.assertIn("已关闭跳过：小黑盒", page.run_bar.label.text())
            # 关掉的任务仍可单独点「启动」手动执行
            api.posts.clear()
            self.assertTrue(page.pages[1].start())
            self.assertEqual([row["path"] for row in api.posts], ["/heybox/api/run"])

            # 全部关闭时一键执行不发任何请求，并提示先打开开关
            for inner in page.pages:
                inner.task_switch.switch.setChecked(False)
            api.posts.clear()
            self.assertFalse(page.run_all())
            self.assertEqual(api.posts, [])
            self.assertIn("没有开启可一键执行的任务", page.run_bar.label.text())


if __name__ == "__main__":
    unittest.main()
