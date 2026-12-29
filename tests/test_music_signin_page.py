"""Music platform pages expose only login, start and a concrete result."""
import os
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QObject, QTime, Signal
from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QPlainTextEdit, QPushButton, QTimeEdit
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

    def test_qq_progress_recheck_never_runs_or_changes_the_original_log(self):
        page = self.page.pages[0]
        page.on_activate()
        self.api.deliver(self.api.take_get("/qq/api/state"), {
            "music": {"cookie": "offline"}, "cached": {}})
        self.api.deliver(self.api.take_get("/qq/api/logs"), {
            "summary": {"done": 1, "fail": 2}, "logs": [{"m": "原执行记录"}]})
        before = page.result_view.toPlainText()
        page.recheck_button.click()
        self.assertFalse(page.recheck_button.isEnabled())
        self.assertTrue(self.page.has_pending_account_operation())
        page.recheck_button.click()
        self.api.deliver(self.api.take_get("/qq/api/medal-progress"), {"ok": True, "medals": [
            {"name": "歌手", "task_done": 1, "task_total": 3, "tasks": [
                {"name": "听歌", "finish": 3, "need": 6, "done": False, "capability": "auto"},
                {"name": "开通会员", "finish": 0, "need": 1, "done": False, "capability": "paid"},
                {"name": "签到", "finish": 1, "need": 1, "done": True, "capability": "auto"}]}]})
        dialog = page.findChild(QDialog)
        self.assertTrue(dialog.isVisible())
        content = dialog.findChild(QPlainTextEdit).toPlainText()
        self.assertIn("勋章任务 1/3", content)
        self.assertIn("3/6  听歌", content)
        self.assertNotIn("开通会员", content)
        dialog.close()
        self.assertEqual(page.result_view.toPlainText(), before)
        self.assertEqual(self.api.posts, [])
        self.assertEqual(self.api.gets, [])
        self.assertTrue(page.recheck_button.isEnabled())
        self.assertFalse(self.page.has_pending_account_operation())
        self.assertIsNone(self.page.pages[1].recheck_button)

    def test_qq_daily_controls_only_send_schedule_fields_and_keep_selection(self):
        page = self.page.pages[0]
        self.assertFalse(page.schedule_button.isEnabled())
        page.on_activate()
        config = {"cookie": "private", "medal_selected_ids": ["one"], "schedule_enabled": True,
                  "schedule_time": "09:30"}
        self.api.deliver(self.api.take_get("/qq/api/state"), {
            "music": config, "scheduler": {"active": True, "message": "下次复核 10:02（北京时间）"}})
        self.api.deliver(self.api.take_get("/qq/api/logs"), {"logs": [{"m": "原执行记录"}]})
        self.assertIn("下次复核 10:02", page.start_note.text())
        self.assertNotIn("private", page.start_note.text())
        page.schedule_button.click()
        dialog = page.findChild(QDialog)
        self.assertTrue(dialog.isVisible())
        self.assertTrue(page.has_pending_account_operation())
        enabled = dialog.findChild(QCheckBox, "schedule_enabled")
        follow = dialog.findChild(QCheckBox, "schedule_followup")
        self.assertTrue(dialog.findChild(QCheckBox, "farm_rewards_enable").isChecked())
        self.assertFalse(dialog.findChild(QCheckBox, "farm_harvest_enable").isChecked())
        http_only = dialog.findChild(QCheckBox, "http_only")
        miner = dialog.findChild(QCheckBox, "miner_browser_enable")
        self.assertTrue(http_only.isChecked())
        self.assertFalse(miner.isEnabled())
        http_only.setChecked(False)
        self.assertFalse(miner.isEnabled())
        http_only.setChecked(True)
        at = dialog.findChild(QTimeEdit)
        self.assertTrue(follow.isChecked())
        self.assertEqual(at.time(), QTime(9, 30))
        enabled.setChecked(False)
        self.assertFalse(at.isEnabled())
        self.assertFalse(follow.isEnabled())
        enabled.setChecked(True)
        at.setTime(QTime(8, 15))
        follow.setChecked(False)
        save = next(b for b in dialog.findChildren(QPushButton) if b.text() == "保存")
        save.click()
        save.click()
        request = self.api.take_post("/qq/api/save")
        self.assertEqual(request["body"], {"music": {"schedule_time": "08:15", "schedule_enabled": True,
                                                    "schedule_followup": False}})
        request["error"]("暂时无法保存")
        self.assertTrue(save.isEnabled())
        self.assertTrue(dialog.isVisible())
        save.click()
        self.api.deliver(self.api.take_post("/qq/api/save"), {"ok": True})
        self.assertFalse(page.has_pending_account_operation())
        self.assertEqual(self.api.posts, [])
        self.assertEqual([r["path"] for r in self.api.gets], ["/qq/api/state"])
        self.assertIn("原执行记录", page.result_view.toPlainText())
        self.assertIsNone(self.page.pages[1].schedule_button)

    def test_qq_daily_status_poll_only_reads_local_state_and_never_autostarts_tasks(self):
        page = self.page.pages[0]
        page.on_activate()
        self.api.deliver(self.api.take_get("/qq/api/state"), {
            "music": {"cookie": "private", "schedule_enabled": True, "auto_all_free": False},
            "scheduler": {"active": False}})
        self.api.deliver(self.api.take_get("/qq/api/logs"), {"logs": []})
        self.assertIn("定时服务未启动", page.start_note.text())
        page.schedule_button.click()
        dialog = page.findChild(QDialog)
        self.assertFalse(dialog.findChild(QCheckBox, "schedule_followup").isEnabled())
        dialog.close()
        with patch.object(page, "isVisible", return_value=True):
            page.poll()
            self.assertEqual(self.api.gets, [])
            page._schedule_poll_at = 0
            page.poll()
            page.poll()
        self.assertEqual([r["path"] for r in self.api.gets], ["/qq/api/state"])
        self.assertEqual(self.api.posts, [])

    def test_qq_daily_summary_is_restored_without_replacing_execution_records(self):
        page = self.page.pages[0]
        page.on_activate()
        schedule = {"active": True, "today": "2026-12-30", "message": "复核勋章 16/35",
                    "last_trigger": {"date": "2026-12-30", "result": {"done": 1}},
                    "progress": {"done": 16, "total": 35}}
        self.api.deliver(self.api.take_get("/qq/api/state"), {
            "music": {"cookie": "private", "schedule_enabled": True}, "scheduler": schedule})
        self.api.deliver(self.api.take_get("/qq/api/logs"), {"logs": []})
        self.assertIn("今日定时记录", page.result_view.toPlainText())
        self.assertIn("复核后勋章任务：16/35", page.login_status.text())
        page._summary = {"done": 1, "fail": 1}
        page._last_logs = [{"m": "勋章 14/35"}]
        page._render_result(False)
        self.assertIn("主任务结束时的记录", page.result_view.toPlainText())
        self.assertIn("勋章 14/35", page.result_view.toPlainText())
        self.assertEqual(self.api.posts, [])

    def test_long_qq_result_opens_on_summary_then_preserves_reader_position(self):
        page = self.page.pages[0]
        page.resize(800, 500)
        page._last_logs = [{"id": i, "m": f"任务 {i}"} for i in range(100)]
        page._render_result(True)
        scroll = page.result_view.verticalScrollBar()
        self.assertGreater(scroll.maximum(), 0)
        self.assertEqual(scroll.value(), scroll.maximum())
        page._summary = {"done": 1, "skipped": 21, "fail": 16}
        page._render_result(False)
        self.assertEqual(scroll.value(), 0)
        scroll.setValue(10)
        page._render_result(False)
        self.assertEqual(scroll.value(), 10)

    def test_qq_recheck_handles_early_close_and_read_failure(self):
        page = self.page.pages[0]
        page._configured = True
        page._running = True
        page._update_controls()
        self.assertFalse(page.recheck_button.isEnabled())
        page._running = False
        page._update_controls()
        page.recheck_button.click()
        page.findChild(QDialog).close()
        self.api.take_get("/qq/api/medal-progress")["error"]("正在执行任务")
        self.assertTrue(page.recheck_button.isEnabled())
        self.assertFalse(self.api.posts)

    def test_qq_top_level_counts_include_signin_and_moneytree_once(self):
        row = {"name": "所选歌手", "task_done": 14, "task_total": 35,
               "task_fail": 5, "extra_fail": 10,
               "tasks": ([{"done": True, "capability": "auto"}] * 14 +
                         [{"done": False, "capability": "auto"}] * 8 +
                         [{"done": False, "capability": "paid"}] * 13)}
        summary = {"done": 1, "fail": 16, "skipped": 21,
                   "medal": {"done": 0, "skipped": 14, "fail": 15,
                             "medals": [row, dict(row, name="未选歌手", unselected=True)]},
                   "card_pool": {"fail": 1, "skipped": 3}}
        text = _format_music_result("/qq", summary, [])
        self.assertIn("部分失败：成功 1，跳过 21，失败 16", text)
        self.assertIn("勋章任务 14/35，扣除付费和会员项后 14/22", text)
        self.assertIn("主任务失败 5，额外任务失败 10", text)
        self.assertNotIn("未选歌手", text)


if __name__ == "__main__":
    unittest.main()
