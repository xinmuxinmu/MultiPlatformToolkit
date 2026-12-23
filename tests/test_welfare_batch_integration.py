"""Run the real welfare API and task threads against isolated, gated adapters."""
from contextlib import ExitStack
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.welfare import core, routes


class _GatedAdapter:
    """Only task behavior is fake; configuration, dispatch and persistence stay real."""

    GROUP = "integration"
    DESCRIPTION = "An isolated test adapter"
    ADS_REMOVED = []
    NOTES = []
    FIELDS = [{"key": "credential", "label": "Test credential", "type": "secret",
               "secret": True, "default": ""}]

    def __init__(self, platform):
        self.NAME = platform
        self.entered = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()
        self.received = []
        self.failure = False
        self.silent = False

    def run(self, config, log):
        try:
            self.received.append(config)
            if not self.silent:
                log(f"{self.NAME}: started")
            self.entered.set()
            if not self.release.wait(timeout=5):
                raise RuntimeError("test gate was not released")
            if self.failure:
                raise RuntimeError(f"{self.NAME}: test failure")
            if not self.silent:
                log(f"{self.NAME}: completed")
            return {"ok": True, "summary": f"{self.NAME}: success"}
        finally:
            self.finished.set()


class WelfareBatchIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.home = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix="welfare_batch_")))
        self.adapters = {pid: _GatedAdapter(pid) for pid in core.PLATFORM_IDS}
        self.tasks = {pid: core.Task() for pid in core.PLATFORM_IDS}
        for name, value in (("HOME", self.home), ("CONFIG_PATH", self.home / "config.json"),
                            ("STATE_PATH", self.home / "state.json"),
                            ("_modules", self.adapters), ("TASKS", self.tasks)):
            self.stack.enter_context(patch.object(core, name, value))
        # If an isolation regression reaches a real adapter, fail before its HTTP call.
        self.stack.enter_context(patch("requests.sessions.Session.request",
                                       side_effect=AssertionError("external HTTP is forbidden in this test")))
        self.stack.enter_context(patch("urllib.request.urlopen",
                                       side_effect=AssertionError("external HTTP is forbidden in this test")))
        app = FastAPI()
        app.include_router(routes.router)
        self.client = self.stack.enter_context(TestClient(app))
        # This cleanup runs before TestClient, patches and the temporary directory close.
        self.addCleanup(self._finish_workers)

    def _finish_workers(self):
        for adapter in self.adapters.values():
            adapter.release.set()
        deadline = time.monotonic() + 5
        while any(task.running for task in self.tasks.values()) and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertFalse(any(task.running for task in self.tasks.values()), "task threads leaked out of test")

    def _configure(self, platform):
        response = self.client.post("/welfare/api/save", json={
            "platform": platform, "config": {"credential": f"test-only-{platform}"}})
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["config"]["credential"], "")
        self.assertTrue(payload["config"]["has_credential"])

    def _logs(self, platform, since=0):
        response = self.client.get("/welfare/api/logs", params={"platform": platform, "since": since})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def _wait_done(self, platform):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            snapshot = self._logs(platform)
            if snapshot["done"]:
                self.assertFalse(snapshot["running"])
                return snapshot
            time.sleep(0.005)
        self.fail(f"{platform} did not finish")

    def test_filtered_batch_reports_started_running_skipped_and_persists_results(self):
        for pid in ("kkidc", "gpt456", "rainyun", "bing_rewards"):
            self._configure(pid)
        self.adapters["gpt456"].failure = True
        response = self.client.post("/welfare/api/run", json={"platform": "rainyun"})
        self.assertEqual(response.json(), {"ok": True, "error": ""})
        self.assertTrue(self.adapters["rainyun"].entered.wait(timeout=2))

        response = self.client.post("/welfare/api/run-all", json={
            "platforms": ["kkidc", "gpt456", "cmcc", "rainyun", "kkidc"]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "started": ["kkidc", "gpt456"],
                                           "skipped": ["cmcc"], "running": ["rainyun"]})
        for pid in ("kkidc", "gpt456"):
            self.assertTrue(self.adapters[pid].entered.wait(timeout=2))
            active = self._logs(pid)
            self.assertTrue(active["running"])
            self.assertFalse(active["done"])
            self.assertEqual(active["summary"], {})
            self.assertTrue(active["started_at"])
            self.assertEqual(active["finished_at"], "")
        self.assertEqual(self.adapters["cmcc"].received, [])
        self.assertEqual(self.adapters["bing_rewards"].received, [])

        # A second click while these actual worker threads are blocked cannot duplicate work.
        again = self.client.post("/welfare/api/run-all", json={
            "platforms": ["kkidc", "gpt456", "rainyun", "cmcc"]}).json()
        self.assertEqual(again, {"ok": True, "started": [], "skipped": ["cmcc"],
                                 "running": ["kkidc", "gpt456", "rainyun"]})
        for pid in ("kkidc", "gpt456", "rainyun"):
            self.adapters[pid].release.set()
        completed = {pid: self._wait_done(pid) for pid in ("kkidc", "gpt456", "rainyun")}
        self.assertTrue(completed["kkidc"]["summary"]["ok"])
        failure = completed["gpt456"]
        self.assertFalse(failure["summary"]["ok"])
        self.assertEqual(failure["summary"]["error"], "gpt456: test failure")
        self.assertIn("执行异常：gpt456: test failure", [row["message"] for row in failure["logs"]])

        saved = json.loads((self.home / "state.json").read_text("utf-8"))
        self.assertEqual(set(saved), {"kkidc", "gpt456", "rainyun"})
        for pid, snapshot in completed.items():
            self.assertEqual(saved[pid], {"kind": "run", **snapshot["summary"]})
            self.assertEqual(saved[pid]["finished_at"], snapshot["finished_at"])
            self.assertTrue(snapshot["finished_at"])
            self.assertEqual(len(self.adapters[pid].received), 1)
            self.assertEqual(self.adapters[pid].received[0]["credential"], f"test-only-{pid}")
            self.assertEqual(self._logs(pid, snapshot["seq"])["logs"], [])
        state = self.client.get("/welfare/api/state", params={"platform": "gpt456"}).json()
        self.assertTrue(state["done"])
        self.assertFalse(state["running"])
        self.assertEqual(state["cached"], saved["gpt456"])
        self.assertEqual(state["config"]["credential"], "")

    def test_unfiltered_batch_runs_all_nine_platforms_to_completion(self):
        for pid in core.PLATFORM_IDS:
            self._configure(pid)
        # A valid adapter may return a result without logging anything itself.
        self.adapters["cmcc"].silent = True
        response = self.client.post("/welfare/api/run-all")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "started": core.PLATFORM_IDS,
                                           "skipped": [], "running": []})
        for adapter in self.adapters.values():
            self.assertTrue(adapter.entered.wait(timeout=2))
        for adapter in self.adapters.values():
            adapter.release.set()
        for pid in core.PLATFORM_IDS:
            snapshot = self._wait_done(pid)
            self.assertTrue(snapshot["summary"]["ok"], pid)
            self.assertEqual(snapshot["summary"]["summary"], f"{pid}: success")
            self.assertEqual(len(self.adapters[pid].received), 1)
        self.assertEqual([row["message"] for row in self._logs("cmcc")["logs"]], ["cmcc: success"])
        saved = json.loads((self.home / "state.json").read_text("utf-8"))
        self.assertEqual(set(saved), set(core.PLATFORM_IDS))
        self.assertTrue(all(row["kind"] == "run" and row["ok"] for row in saved.values()))


if __name__ == "__main__":
    unittest.main()
