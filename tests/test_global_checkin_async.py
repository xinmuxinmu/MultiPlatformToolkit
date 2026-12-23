"""Real Qt / worker-pool checks for delayed welfare startup acknowledgements.

HTTP responses are supplied in process; no real service or user account is used.
"""
import os
from pathlib import Path
import sys
import threading
import time

import httpx
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QWidget

from app import task_switches
from app.desktop.api import Api
from app.desktop import global_checkin
from app.desktop.global_checkin import CheckinTask, GlobalCheckin
from app.desktop.welfare_page import WelfarePage


class _Window(QWidget):
    def __init__(self, pages):
        super().__init__()
        self.task_pages = pages
        self.checkin_page_indices = tuple(range(len(pages)))
        self.notifications = []

    def ensure_page(self, index):
        return self.task_pages[index]

    def statusBar(self):
        return None

    def toast(self, message, **kwargs):
        self.notifications.append(str(message))

    def sync_checkin_button(self):
        pass


class _ReadyPage:
    """An unrelated page whose metadata is already available."""
    def __init__(self):
        self.started = []

    def prepare_checkin(self):
        pass

    def checkin_tasks(self):
        return [CheckinTask("test", "ready", "已就绪任务")]

    def start_checkin(self, keys):
        self.started.extend(keys)
        return {"started": list(keys)}

    def checkin_busy(self):
        return False


class _Backend:
    def __init__(self):
        self.blockers = threading.Event()
        self.ack = threading.Event()
        self.ack.set()
        self.running = threading.Event()
        self.running.set()
        self.log_response = threading.Event()
        self.log_response.set()
        self.log_waiting = threading.Event()
        self.run_error = ""
        self.calls = []

    @staticmethod
    def state():
        platforms = [
            {"id": "kkidc", "name": "白嫖服务器", "configured": False,
             "running": False, "description": "", "ads_removed": [], "notes": []},
            {"id": "kugou_youth", "name": "酷狗概念版", "configured": True,
             "running": False, "description": "", "ads_removed": [], "notes": []},
        ]
        return {"platform": "kkidc", "platforms": platforms, "fields": [],
                "config": {}, "cached": {}, "summary": {}, "running": False, "seq": 0}

    def request(self, client, method, path, **kwargs):
        path = str(path)
        params, body = kwargs.get("params") or {}, kwargs.get("json")
        self.calls.append((method, path, params, body))
        if path == "/test/block-pool":
            if not self.blockers.wait(10):
                raise RuntimeError("test did not release worker-pool blockers")
            data = {}
        elif path == "/welfare/api/state":
            data = self.state()
        elif path == "/welfare/api/run-all":
            if not self.ack.wait(10):
                raise RuntimeError("test did not release startup acknowledgement")
            if self.run_error:
                return httpx.Response(503, json={"ok": False, "error": self.run_error})
            data = {"ok": True, "started": ["kugou_youth"], "skipped": [], "running": []}
        elif path == "/welfare/api/logs":
            active = self.running.is_set()
            data = {"logs": [], "running": active, "done": not active, "seq": 0,
                    "summary": {} if active else {"ok": True, "summary": "任务完成"}}
            self.log_waiting.set()
            if not self.log_response.wait(10):
                raise RuntimeError("test did not release delayed log response")
        elif path == "/signin/api/state":
            data = {"config": {}, "running": False}
        else:
            data = {"logs": [], "summary": {}, "running": False, "seq": 0}
        return httpx.Response(200, json=data)

    def paths(self, method, path):
        return [call for call in self.calls if call[:2] == (method, path)]


def _wait_until(predicate, timeout=4):
    """Keep Qt's real event loop dispatching worker signals while waiting."""
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        loop = QEventLoop()
        QTimer.singleShot(10, loop.quit)
        loop.exec()
    assert predicate(), "condition was not met before the asynchronous test deadline"


def _pump(milliseconds):
    loop = QEventLoop()
    QTimer.singleShot(milliseconds, loop.quit)
    loop.exec()


@pytest.fixture
def session(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(task_switches, "SWITCHES_PATH", tmp_path / "switches.json")
    for key in ("weibo", "pojie", "tieba"):
        task_switches.set_task_enabled("signin", key, False)
    monkeypatch.setattr(global_checkin, "PREPARE_TIMEOUT_SECONDS", 0.04)
    backend = _Backend()
    monkeypatch.setattr(httpx.Client, "request", lambda client, *a, **kw: backend.request(client, *a, **kw))
    api = Api("http://127.0.0.1:9")
    page = WelfarePage(api)
    window = _Window([page])
    runner = GlobalCheckin(window)
    runner._timer.setInterval(10)
    yield app, backend, api, page, window, runner
    runner.stop()
    backend.blockers.set()
    backend.ack.set()
    backend.log_response.set()
    deadline = time.monotonic() + 10
    while api.pending and time.monotonic() < deadline:
        _pump(10)
    api.pool.waitForDone(10000)
    _pump(20)
    page.close()
    window.close()
    page.deleteLater()
    window.deleteLater()
    api.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_worker_queue_delayed_welfare_metadata_is_eventually_dispatched_once(session):
    app, backend, api, page, window, runner = session
    # Occupy the real six-worker Api pool as other cold pages can do on launch.
    for _ in range(api.pool.maxThreadCount()):
        api.get("/test/block-pool")
    _wait_until(lambda: len(backend.paths("GET", "/test/block-pool")) == api.pool.maxThreadCount())
    ready = _ReadyPage()
    window.task_pages = [ready, page]
    window.checkin_page_indices = (0, 1)
    assert runner.start()
    _pump(100)
    assert ready.started == ["ready"]
    assert not backend.paths("POST", "/welfare/api/run-all")
    backend.blockers.set()
    _wait_until(lambda: bool(backend.paths("POST", "/welfare/api/run-all")))
    _wait_until(lambda: page.checkin_start_status(["kugou_youth"])["kugou_youth"]["state"] == "started")
    _pump(100)
    assert backend.paths("POST", "/welfare/api/run-all")[0][3] == {"platforms": ["kugou_youth"]}
    assert len(backend.paths("POST", "/welfare/api/run-all")) == 1
    assert ready.started == ["ready"]


def test_failed_async_welfare_acknowledgement_is_never_announced_as_started(session):
    app, backend, api, page, window, runner = session
    backend.ack.clear()
    backend.run_error = "测试服务拒绝启动"
    assert runner.start()
    _wait_until(lambda: bool(backend.paths("POST", "/welfare/api/run-all")))
    assert not any("已启动" in note and "酷狗概念版" in note for note in window.notifications)
    backend.ack.set()
    _wait_until(lambda: any(backend.run_error in note for note in window.notifications))
    assert any("失败" in note and "酷狗概念版" in note for note in window.notifications)
    assert not any("已启动" in note and "酷狗概念版" in note for note in window.notifications)
    assert page.checkin_start_status(["kugou_youth"])["kugou_youth"]["state"] == "failed"


def test_noncurrent_welfare_task_is_polled_until_its_backend_completion(session):
    app, backend, api, page, window, runner = session
    assert runner.start()
    _wait_until(lambda: bool(backend.paths("POST", "/welfare/api/run-all")))
    _wait_until(lambda: not page._batch_pending)
    assert page.current == "kkidc"
    assert page.checkin_busy()
    assert page in runner.watch_pages()
    page.poll()
    _wait_until(lambda: any(call[2].get("platform") == "kugou_youth"
                            for call in backend.paths("GET", "/welfare/api/logs")))
    _pump(40)
    runner.poll()
    assert page.checkin_busy()
    assert not any("任务已全部结束" in note for note in window.notifications)
    backend.running.clear()
    deadline = time.monotonic() + 4
    while page.checkin_busy() and time.monotonic() < deadline:
        page.poll()
        _pump(20)
        runner.poll()
    assert not page.checkin_busy()
    runner.poll()
    assert any("任务已全部结束" in note for note in window.notifications)


def test_previous_run_log_reply_cannot_finish_a_new_run_of_the_same_platform(session):
    app, backend, api, page, window, runner = session
    assert runner.start()
    _wait_until(lambda: not runner.preparing)
    assert page.checkin_busy()

    # The old run has completed on the backend, but its log response is in flight.
    backend.running.clear()
    backend.log_response.clear()
    page.poll()
    _wait_until(backend.log_waiting.is_set)

    backend.running.set()
    assert runner.start()
    _wait_until(lambda: len(backend.paths("POST", "/welfare/api/run-all")) == 2)
    _wait_until(lambda: not runner.preparing)
    assert page.checkin_busy()

    backend.log_response.set()
    _wait_until(lambda: not api.pending)
    runner.poll()
    assert page.checkin_busy(), "late completion for the old run must not finish the new run"


def test_pending_restart_does_not_poll_previous_backend_completion_as_new_run(session):
    app, backend, api, page, window, runner = session
    assert runner.start()
    _wait_until(lambda: not runner.preparing)
    assert page.checkin_busy()

    backend.running.clear()
    backend.ack.clear()
    assert runner.start()
    _wait_until(lambda: len(backend.paths("POST", "/welfare/api/run-all")) == 2)
    assert page._batch_pending

    # A regular UI poll occurs while the restart waits for its acknowledgement.
    backend.log_response.clear()
    pending_before_poll = api.pending
    page.poll()
    if api.pending > pending_before_poll:
        _wait_until(backend.log_waiting.is_set)
    backend.running.set()
    backend.ack.set()
    _wait_until(lambda: not runner.preparing)
    assert page.checkin_busy()

    backend.log_response.set()
    _wait_until(lambda: not api.pending)
    runner.poll()
    assert page.checkin_busy(), "polling before restart acknowledgement must not finish the new run"
