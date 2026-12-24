"""A shared signin Task receives all selected welfare signers in one request."""
from copy import deepcopy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtWidgets import QApplication, QCheckBox
from app import task_switches
from app.desktop.welfare_page import WelfarePage
from modules.signin import core


class DeferredApi:
    def __init__(self):
        self.requests = []

    def get(self, path, callback=None, **kwargs):
        self.requests.append({"method": "GET", "path": path, "callback": callback, **kwargs})

    def post(self, path, callback=None, **kwargs):
        self.requests.append({"method": "POST", "path": path, "callback": callback, **kwargs})

    def take(self, path):
        index = next(i for i, item in enumerate(self.requests) if item["path"] == path)
        return self.requests.pop(index)

    def calls(self, path):
        return [item for item in self.requests if item["path"] == path]


class WelfareSigninBatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="welfare_signin_batch_")
        self.addCleanup(self.tmp.cleanup)
        switch = patch.object(task_switches, "SWITCHES_PATH", Path(self.tmp.name) / "switches.json")
        switch.start()
        self.addCleanup(switch.stop)
        self.api = DeferredApi()
        self.page = WelfarePage(self.api)
        self.addCleanup(self.page.deleteLater)
        self.page._loaded = True
        self.page.platforms = []
        config = deepcopy(core.DEFAULT_CONFIG)
        for key in ("weibo", "pojie", "tieba"):
            config[key]["cookie"] = "test=fake"
            self.page.signin_pages[key]._render_login({"config": config})
            self.page.signin_pages[key]._state_loaded = True

    def test_global_one_click_submits_three_signers_to_singleton_once(self):
        outcome = self.page.start_checkin(["weibo", "pojie", "tieba"])
        self.assertEqual(outcome, {"started": [], "pending": ["weibo", "pojie", "tieba"]})
        runs = self.api.calls("/signin/api/run")
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["body"], {"targets": ["weibo", "pojie", "tieba"]})
        self.assertTrue(all(page._starting for page in self.page.signin_pages.values()))
        self.assertTrue(self.page.checkin_busy())
        task = core.Task()
        with patch.object(core.threading, "Thread"):
            accepted = task.start(runs[0]["body"]["targets"], {})
        self.assertTrue(accepted)
        runs[0]["callback"]({"ok": accepted})
        self.assertTrue(all(page._running and not page._starting for page in self.page.signin_pages.values()))
        self.assertEqual({entry["state"] for entry in self.page._checkin_launch.values()}, {"started"})
        self.assertEqual(len(self.api.calls("/signin/api/state")), 3)

    def test_page_one_click_waits_for_backend_acceptance_and_respects_switches(self):
        self.page.signin_pages["tieba"].task_switch.setChecked(False)
        self.assertTrue(self.page.run_all())
        run = self.api.take("/signin/api/run")
        self.assertEqual(run["body"], {"targets": ["weibo", "pojie"]})
        self.assertEqual(self.api.calls("/welfare/api/run-all"), [])
        self.assertNotIn("已启动签到任务", self.page.status_label.text())
        run["callback"]({"ok": True})
        welfare = self.api.take("/welfare/api/run-all")
        welfare["callback"]({"ok": True, "started": [], "running": [], "skipped": []})
        self.assertIn("已启动签到任务：微博超话、吾爱破解", self.page.status_label.text())
        self.assertIn("已关闭开关，已跳过：百度贴吧", self.page.status_label.text())
        self.assertFalse(self.page.signin_pages["tieba"]._starting)

    def test_late_signer_starts_immediately_while_other_signer_is_running(self):
        self.page.start_checkin(["weibo"])
        self.api.take("/signin/api/run")["callback"]({"ok": True})

        outcome = self.page.start_checkin(["tieba"])

        # 微博仍在执行中，但贴吧不等它，自己一条独立线程立即启动。
        self.assertEqual(outcome, {"started": [], "pending": ["tieba"]})
        run = self.api.take("/signin/api/run")
        self.assertEqual(run["body"], {"targets": ["tieba"]})
        self.assertEqual(self.page._checkin_signin_queue, set())
        self.assertEqual(self.page._checkin_launch["tieba"],
                         {"state": "pending", "error": "", "queued": False})
        run["callback"]({"ok": True, "targets": ["tieba"]})
        self.assertEqual(self.page._checkin_launch["tieba"], {"state": "started", "error": ""})
        self.assertEqual(self.page._checkin_launch["weibo"], {"state": "started", "error": ""})
        self.assertTrue(self.page.signin_pages["weibo"]._running)
        self.assertTrue(self.page.signin_pages["tieba"]._running)

    def test_queued_signers_wait_only_for_their_own_settings_save(self):
        self.page.signin_pages["tieba"]._saving_settings = True
        self.page.start_checkin(["tieba"])
        self.page.start_checkin(["pojie"])
        # 吾爱破解自己没有在保存配置：立即独立提交，不等贴吧。
        run = self.api.take("/signin/api/run")
        self.assertEqual(run["body"], {"targets": ["pojie"]})
        self.assertEqual(self.page._checkin_signin_queue, {"tieba"})
        self.assertEqual(self.page._checkin_launch["tieba"],
                         {"state": "pending", "error": "", "queued": True})
        run["callback"]({"ok": True, "targets": ["pojie"]})
        self.assertEqual(self.page._checkin_launch["pojie"], {"state": "started", "error": ""})

        # 贴吧自己的配置保存完成后才提交，被后端拒绝时如实记录。
        self.page.signin_pages["tieba"]._saving_settings = False
        self.page._launch_queued_signin()
        tieba_run = self.api.take("/signin/api/run")
        self.assertEqual(tieba_run["body"], {"targets": ["tieba"]})
        self.assertEqual(self.page._checkin_signin_queue, set())
        tieba_run["callback"]({"ok": False, "error": "签到服务拒绝启动"})
        self.assertEqual(self.page._checkin_launch["tieba"],
                         {"state": "failed", "error": "签到服务拒绝启动"})
        self.page._launch_queued_signin()
        self.assertEqual(self.api.calls("/signin/api/run"), [])

    def test_dirty_settings_are_saved_once_before_batch_start(self):
        editor = self.page.signin_pages["weibo"].settings
        editor.findChild(QCheckBox, "config_weibo_fans_enable").setChecked(True)
        self.page.start_checkin(["weibo", "pojie", "tieba"])
        self.assertEqual(self.api.calls("/signin/api/run"), [])
        saved = self.api.take("/signin/api/save")
        self.assertEqual(set(saved["body"]), {"weibo"})
        self.assertIs(saved["body"]["weibo"]["fans_enable"], True)
        saved["callback"]({"ok": True})
        self.assertFalse(self.page.signin_pages["weibo"]._settings_dirty)
        self.assertEqual(len(self.api.calls("/signin/api/run")), 1)
        self.assertEqual(self.api.calls("/signin/api/run")[0]["body"],
                         {"targets": ["weibo", "pojie", "tieba"]})

    def test_backend_rejection_is_shown_for_every_selected_signer(self):
        self.page.start_checkin(["weibo", "pojie", "tieba"])
        self.api.take("/signin/api/run")["error"]("正在签到中，等它跑完")
        for key, page in self.page.signin_pages.items():
            self.assertFalse(page._starting or page._running)
            self.assertIn("启动失败：正在签到中，等它跑完", page.result_view.toPlainText())
            self.assertEqual(self.page._checkin_launch[key],
                             {"state": "failed", "error": "正在签到中，等它跑完"})
        self.assertIn("正在签到中，等它跑完", self.page.status_label.text())

    def test_save_rejection_preserves_draft_and_does_not_run_stale_settings(self):
        page = self.page.signin_pages["weibo"]
        page.settings.findChild(QCheckBox, "config_weibo_fans_enable").setChecked(True)
        self.page.start_checkin(["weibo", "pojie"])
        self.api.take("/signin/api/save")["error"]("配置写入失败")
        self.assertTrue(page._settings_dirty)
        self.assertFalse(page._saving_settings)
        self.assertTrue(page.settings.isEnabled())
        self.assertEqual(self.api.calls("/signin/api/run"), [])
        self.assertIn("配置写入失败", page.result_view.toPlainText())

    def test_page_batch_rejection_does_not_claim_started(self):
        self.page.run_all()
        self.api.take("/signin/api/run")["callback"]({"ok": False, "error": "正在签到中"})
        self.api.take("/welfare/api/run-all")["callback"]({"ok": True, "started": []})
        text = self.page.status_label.text()
        self.assertIn("签到任务未启动", text)
        self.assertIn("正在签到中", text)
        self.assertNotIn("已启动签到任务", text)
