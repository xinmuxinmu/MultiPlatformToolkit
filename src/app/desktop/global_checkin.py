"""侧栏「一键签到」：把已完成配置且开关开启的任务统一跑一遍。

每个参与的任务页实现同一套约定（均可缺省，缺省视为不参与）：

- ``prepare_checkin()``：点一键签到后先调用，让页面发起读取配置 / 状态请求；
- ``checkin_tasks()``：返回本页任务列表 ``[CheckinTask, ...]``，状态为
  ``loading`` / ``ready`` / ``unconfigured``，并带上当前是否在运行；
- ``checkin_pending()``：本页用于枚举任务的数据（如平台列表）是否还在读取；
- ``start_checkin(keys)``：按任务 key 批量启动，返回 ``{"started": [key, ...]}``；
- ``checkin_busy()``：本页是否有由一键签到启动、仍在执行的任务。

开关（task_switches）与“是否完成配置”在这里统一判断：开关关闭或未完成配置的
任务会被跳过并写进汇总提示；已经运行的任务不会重复启动。
"""
from __future__ import annotations

from dataclasses import dataclass
import time

from PySide6.QtCore import QObject, QTimer

from app import task_switches

# 参与「一键签到」的侧栏页面（按侧栏顺序）；未列出的页面（AI 账号与反代、全局设置）不参与。
CHECKIN_PAGES = ("火花续期", "音乐平台签到", "平台任务", "AI 工具签到", "StarSky", "高德地图", "福利签到")

PREPARE_TIMEOUT_SECONDS = 5.0
PREPARE_INTERVAL_MS = 150


@dataclass
class CheckinTask:
    """一键签到里的单个任务条目。state: loading / ready / unconfigured。"""

    group: str
    key: str
    name: str
    state: str = "ready"
    busy: bool = False


class GlobalCheckin(QObject):
    """侧栏「一键签到」编排器。"""

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self._preparing = False
        self._pages: list = []
        self._watch: list = []
        self._deadline = 0.0
        self._announce_finish = False
        self._timer = QTimer(self)
        self._timer.setInterval(PREPARE_INTERVAL_MS)
        self._timer.timeout.connect(self._tick)

    # ------------------------------------------------------------------ 状态
    @property
    def preparing(self) -> bool:
        return self._preparing

    def watch_pages(self) -> list:
        """上一轮一键签到启动、仍需要后台轮询的页面（不含当前页面）。"""
        return [page for page in self._watch if self._page_busy(page)]

    def stop(self):
        self._timer.stop()
        self._preparing = False

    # ------------------------------------------------------------------ 入口
    def start(self) -> bool:
        if self._preparing:
            return False
        self._pages = self._prepare_pages()
        if not self._pages:
            self._notify("一键签到：没有可执行的任务页面。", error=True)
            return False
        self._preparing = True
        self._deadline = time.monotonic() + PREPARE_TIMEOUT_SECONDS
        self._changed()
        self._timer.start()
        self._tick()
        return True

    def _prepare_pages(self) -> list:
        pages = []
        for index in getattr(self.window, "checkin_page_indices", ()):
            try:
                page = self.window.ensure_page(index)
            except Exception:  # noqa: BLE001 - 单个页面创建失败不能挡住其它页面
                continue
            prepare = getattr(page, "prepare_checkin", None)
            if callable(prepare):
                try:
                    prepare()
                except Exception:  # noqa: BLE001
                    pass
            pages.append(page)
        return pages

    # ------------------------------------------------------------------ 准备 -> 启动
    @staticmethod
    def _collect(page) -> list[CheckinTask]:
        getter = getattr(page, "checkin_tasks", None)
        if not callable(getter):
            return []
        try:
            tasks = getter() or []
        except Exception:  # noqa: BLE001
            return []
        return [task for task in tasks if isinstance(task, CheckinTask)]

    @staticmethod
    def _page_pending(page) -> bool:
        checker = getattr(page, "checkin_pending", None)
        if not callable(checker):
            return False
        try:
            return bool(checker())
        except Exception:  # noqa: BLE001
            return False

    @staticmethod
    def _page_busy(page) -> bool:
        checker = getattr(page, "checkin_busy", None)
        if not callable(checker):
            return False
        try:
            return bool(checker())
        except Exception:  # noqa: BLE001
            return False

    def _entries(self) -> list[tuple[object, CheckinTask]]:
        entries = []
        for page in self._pages:
            for task in self._collect(page):
                entries.append((page, task))
        return entries

    def _tick(self):
        if not self._preparing:
            return
        entries = self._entries()
        loading = (any(task.state == "loading" for _, task in entries)
                   or any(self._page_pending(page) for page in self._pages))
        if loading and time.monotonic() < self._deadline:
            return
        self._timer.stop()
        self._preparing = False
        self._dispatch(entries)
        self._changed()

    def _dispatch(self, entries: list[tuple[object, CheckinTask]]):
        disabled: list[str] = []
        unconfigured: list[str] = []
        loading: list[str] = []
        running: list[str] = []
        ready: dict[object, list[CheckinTask]] = {}
        for page, task in entries:
            if not task_switches.is_task_enabled(task.group, task.key):
                disabled.append(task.name)
            elif task.state == "loading":
                loading.append(task.name)
            elif task.state != "ready":
                unconfigured.append(task.name)
            elif task.busy:
                running.append(task.name)
            else:
                ready.setdefault(page, []).append(task)

        started: list[str] = []
        refused: list[str] = []
        for page, tasks in ready.items():
            keys = [task.key for task in tasks]
            accepted: set[str] = set()
            starter = getattr(page, "start_checkin", None)
            if callable(starter):
                try:
                    outcome = starter(keys) or {}
                    accepted = {str(key) for key in (outcome.get("started") or [])}
                except Exception:  # noqa: BLE001 - 单个页面启动失败不能挡住其它页面
                    accepted = set()
            for task in tasks:
                (started if task.key in accepted else refused).append(task.name)

        self._watch = [page for page in self._pages if self._page_busy(page)]
        self._announce_finish = bool(self._watch)
        self._notify(self._summary(started, running, refused, unconfigured, loading, disabled))

    @staticmethod
    def _summary(started, running, refused, unconfigured, loading, disabled) -> str:
        parts = []
        if started:
            parts.append("已启动：" + "、".join(started))
        if running:
            parts.append("正在执行，未重复启动：" + "、".join(running))
        if refused:
            parts.append("启动失败：" + "、".join(refused))
        if unconfigured:
            parts.append("未完成配置，已跳过：" + "、".join(unconfigured))
        if loading:
            parts.append("状态未读取，已跳过：" + "、".join(loading))
        if disabled:
            parts.append("开关已关闭，已跳过：" + "、".join(disabled))
        if not started and not running:
            head = "一键签到：没有可执行的任务。"
            return head + ("；".join(parts) + "。" if parts else "")
        return "一键签到：" + "；".join(parts) + "。"

    # ------------------------------------------------------------------ 后台轮询与结束提示
    def poll(self):
        if not self._watch:
            return
        self._watch = [page for page in self._watch if self._page_busy(page)]
        if self._watch or not self._announce_finish:
            return
        self._announce_finish = False
        message = "一键签到：本轮启动的任务已全部结束，结果可在对应页面查看。"
        bar = self.window.statusBar()
        if bar is not None:
            bar.showMessage(message, 20000)
        self.window.toast(message, duration=6000)

    def _notify(self, message: str, error: bool = False):
        bar = self.window.statusBar()
        if bar is not None:
            bar.showMessage(message, 20000)
        self.window.toast(message, error=error, duration=8000 if error else 6500)

    def _changed(self):
        sync = getattr(self.window, "sync_checkin_button", None)
        if callable(sync):
            sync()