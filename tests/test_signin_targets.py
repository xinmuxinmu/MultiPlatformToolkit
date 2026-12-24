"""Shared signin batches expose their owners to each platform's refresh."""
import os
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtWidgets import QApplication
from app.desktop.simple_platform_pages import SimpleApiTaskPage
from app.desktop.simple_task_pages import SigninSimplePage
from modules.signin import core, routes


class DeferredApi:
    def __init__(self):
        self.requests = []

    def get(self, path, callback=None, **kwargs):
        self.requests.append({"path": path, "callback": callback, **kwargs})

    def take(self, path):
        index = next(i for i, item in enumerate(self.requests) if item["path"] == path)
        return self.requests.pop(index)


class SigninTargetsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = DeferredApi()
        self.page = SigninSimplePage(self.api, target="tieba")
        self.addCleanup(self.page.deleteLater)

    def refresh(self, state, logs=None, error=None):
        self.page.refresh()
        self.api.take("/signin/api/state")["callback"]({
            "config": {"tieba": {"cookie": "test=fake"}}, **state})
        request = self.api.take("/signin/api/logs")
        if error:
            request["error"](error)
        else:
            request["callback"]({"logs": [], "summary": {}, **(logs or {})})

    def test_task_starts_each_target_in_its_own_thread_without_blocking_others(self):
        task = core.Task()
        self.assertEqual(task.targets, [])
        targets = ["weibo"]
        with patch.object(core.threading, "Thread") as thread:
            self.assertTrue(task.start(targets, {}))
            targets.append("tieba")
            self.assertEqual(task.targets, ["weibo"])
            self.assertEqual(task.last_started, ["weibo"])
            self.assertEqual(thread.call_args.kwargs["args"], ("weibo", {}))
            self.assertEqual(thread.call_count, 1)
            # 已在运行的平台不重复启动；其它平台不必等它结束，各自分线执行。
            self.assertFalse(task.start(["weibo"], {}))
            self.assertTrue(task.start(["tieba"], {}))
            self.assertEqual(task.targets, ["weibo", "tieba"])
            self.assertEqual(task.last_started, ["tieba"])
            self.assertEqual(thread.call_count, 2)

    def test_targets_run_in_parallel_and_complete_independently(self):
        entered = {key: threading.Event() for key in ("weibo", "tieba")}
        release = threading.Event()

        def signer_for(key):
            class FakeSigner:
                def __init__(self, cfg, log):
                    self.log = log

                def run(self):
                    self.log("info", "开始执行")
                    entered[key].set()
                    if not release.wait(5):
                        raise RuntimeError("parallel timeout")
                    return {"ok": 1}

            return FakeSigner

        fake = {key: (signer_for(key), label)
                for key, label in (("weibo", "微博超话"), ("tieba", "百度贴吧"))}
        task = core.Task()
        with patch.dict(core.SIGNERS, fake):
            self.assertTrue(task.start(["weibo", "tieba"], {}))
            # 两个平台必须同时在跑，而不是等前一个结束才轮到下一个。
            self.assertTrue(entered["weibo"].wait(3))
            self.assertTrue(entered["tieba"].wait(3))
            self.assertTrue(task.running)
            self.assertEqual(sorted(task.targets), ["tieba", "weibo"])
            release.set()
            deadline = time.time() + 3
            while task.running and time.time() < deadline:
                time.sleep(0.01)
        self.assertFalse(task.running)
        self.assertTrue(task.done)
        self.assertEqual(task.targets, [])
        self.assertEqual(sorted(task.summary), ["tieba", "weibo"])
        self.assertEqual([row["m"] for row in task.logs if row["p"] == ""], ["全部完成"])

    def test_both_routes_return_independent_target_snapshots(self):
        task = core.Task()
        task.running = True
        task.targets = ["weibo"]
        with patch.object(core, "TASK", task), patch.object(core, "load_config", return_value={}):
            state, logs = routes.state(), routes.logs()
        for response in (state, logs):
            self.assertTrue(response["running"])
            self.assertEqual(response["targets"], ["weibo"])
            response["targets"].append("tieba")
        self.assertEqual(task.targets, ["weibo"])

    def test_other_platforms_running_batch_does_not_make_tieba_busy(self):
        self.refresh({"running": True, "targets": ["weibo"]},
                     {"running": True, "targets": ["weibo"]})
        self.assertEqual(self.page.checkin_state(), "ready")
        self.assertFalse(self.page.checkin_busy())
        self.assertTrue(self.page.start_button.isEnabled())

    def test_latest_logs_determine_membership_and_completion(self):
        for state, logs, expected in (
            ({"running": True, "targets": ["weibo"]},
             {"running": True, "targets": ["tieba"]}, True),
            ({"running": True, "targets": ["tieba"]},
             {"running": True, "targets": ["weibo"]}, False),
            ({"running": True, "targets": ["tieba"]},
             {"running": False, "targets": ["tieba"]}, False),
        ):
            with self.subTest(state=state, logs=logs):
                self.refresh(state, logs)
                self.assertEqual(self.page.checkin_busy(), expected)

    def test_logs_failure_uses_state_membership(self):
        for targets, expected in ((["weibo"], False), (["tieba"], True)):
            with self.subTest(targets=targets):
                self.refresh({"running": True, "targets": targets}, error="模拟日志读取失败")
                self.assertEqual(self.page.checkin_busy(), expected)

    def test_legacy_signin_and_other_platform_running_protocols_remain_supported(self):
        self.refresh({"running": True}, {"running": True})
        self.assertTrue(self.page.checkin_busy())
        self.page.target = None
        self.refresh({"running": True, "targets": ["weibo"]},
                     {"running": True, "targets": ["weibo"]})
        self.assertTrue(self.page.checkin_busy())
        self.assertTrue(SimpleApiTaskPage._task_running(
            None, {"running": True}, {"running": False}))


if __name__ == "__main__":
    unittest.main()
