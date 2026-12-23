"""同页部分配置迟到或失败时，已就绪任务仍应独立启动。"""
import os
from pathlib import Path
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from PySide6.QtWidgets import QApplication, QWidget
from app.desktop import global_checkin
from app.desktop.global_checkin import CheckinTask, GlobalCheckin


class _PartialPage:
    def __init__(self):
        self.signin_state = "loading"
        self.calls = []

    def prepare_checkin(self):
        pass

    def checkin_pending(self):
        # Welfare metadata is known; only an individual signer's request is late.
        return False

    def checkin_tasks(self):
        return [CheckinTask("welfare", "kugou_youth", "酷狗概念版"),
                CheckinTask("signin", "weibo", "微博超话", self.signin_state)]

    def start_checkin(self, keys):
        self.calls.append(list(keys))
        return {"started": list(keys)}

    def checkin_busy(self):
        return False


class _Window(QWidget):
    checkin_page_indices = (0,)

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.notifications = []

    def ensure_page(self, index):
        return self.page

    def statusBar(self):
        return None

    def toast(self, message, **kwargs):
        self.notifications.append(str(message))

    def sync_checkin_button(self):
        pass


@pytest.fixture
def partial(monkeypatch):
    app = QApplication.instance() or QApplication([])
    page = _PartialPage()
    window = _Window(page)
    runner = GlobalCheckin(window)
    now = [0.0]
    monkeypatch.setattr(global_checkin.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(global_checkin.task_switches, "is_task_enabled", lambda *_: True)
    yield page, window, runner, now
    runner.stop()
    window.close()
    window.deleteLater()
    app.processEvents()


def test_soft_timeout_starts_ready_task_then_only_dispatches_late_signer(partial):
    page, window, runner, now = partial
    assert runner.start()
    now[0] = global_checkin.PREPARE_TIMEOUT_SECONDS + 0.1
    runner._tick()
    assert page.calls == [["kugou_youth"]]
    assert runner.preparing, "the delayed signer still needs a later dispatch"

    page.signin_state = "ready"
    now[0] += 1
    runner._tick()
    assert page.calls == [["kugou_youth"], ["weibo"]]
    assert not runner.preparing
    runner._tick()
    assert page.calls == [["kugou_youth"], ["weibo"]]


def test_disabled_loading_signer_cannot_block_or_timeout_ready_task(partial, monkeypatch):
    page, window, runner, now = partial
    monkeypatch.setattr(global_checkin.task_switches, "is_task_enabled", lambda group, key: key != "weibo")
    assert runner.start()
    now[0] = global_checkin.PREPARE_TIMEOUT_SECONDS + 0.1
    runner._tick()
    assert page.calls == [["kugou_youth"]]
    assert not runner.preparing
    assert any("开关已关闭" in text and "微博超话" in text for text in window.notifications)
    assert not any("超时" in text and "酷狗概念版" in text for text in window.notifications)


def test_hard_timeout_fails_only_unresolved_task_and_preserves_started_result(partial):
    page, window, runner, now = partial
    assert runner.start()
    now[0] = global_checkin.PREPARE_TIMEOUT_SECONDS + 0.1
    runner._tick()
    now[0] = global_checkin.PREPARE_HARD_TIMEOUT_SECONDS + 0.1
    runner._tick()
    assert page.calls == [["kugou_youth"]]
    assert not runner.preparing
    outcomes = {task.key: (state, error) for task, state, error in runner._outcomes.values()}
    assert outcomes["kugou_youth"][0] == "started"
    assert outcomes["weibo"][0] in {"failed", "loading"}
    assert "超时" in outcomes["weibo"][1]
