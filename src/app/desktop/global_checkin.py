"""侧栏「一键签到」：把已完成配置且开关开启的任务统一跑一遍。

每个参与的任务页实现同一套约定（均可缺省，缺省视为不参与）：

- ``prepare_checkin()``：点一键签到后先调用，让页面发起读取配置 / 状态请求；
- ``checkin_tasks()``：返回本页任务列表 ``[CheckinTask, ...]``，状态为
  ``loading`` / ``ready`` / ``unconfigured``，并带上当前是否在运行；
- ``checkin_pending()``：本页用于枚举任务的数据（如平台列表）是否还在读取；
- ``start_checkin(keys)``：返回已确认的 started 与等待后台确认的 pending；
- ``checkin_start_status(keys)``：查询 pending 的后台确认结果；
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
# 本地 API 有线程队列，后排配置请求可能晚于首批任务；等完整请求超时后才判失败。
PREPARE_HARD_TIMEOUT_SECONDS = 130.0
PREPARE_INTERVAL_MS = 150


@dataclass
class CheckinTask:
    """一键签到里的单个任务条目。state: loading / ready / unconfigured。"""

    group: str
    key: str
    name: str
    state: str = "ready"
    busy: bool = False
    background_safe: bool = True


class GlobalCheckin(QObject):
    """侧栏「一键签到」编排器。"""

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self._background_only = False
        self._preparing = False
        self._pages: list = []
        self._watch: list = []
        self._deadline = 0.0
        self._hard_deadline = 0.0
        self._dispatched = set()
        self._outcomes = {}
        self._pending_launch = {}
        self._launch_deadlines = {}
        self._last_notice = ""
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
    def start(self, *, background_only=False) -> bool:
        if self._preparing:
            return False
        self._background_only = background_only
        self._dispatched = set()
        self._outcomes = {}
        self._pending_launch = {}
        self._launch_deadlines = {}
        self._last_notice = ""
        self._pages = self._prepare_pages()
        if not self._pages:
            self._notify("一键签到：没有可执行的任务页面。", error=True)
            return False
        self._preparing = True
        self._deadline = time.monotonic() + PREPARE_TIMEOUT_SECONDS
        self._hard_deadline = time.monotonic() + PREPARE_HARD_TIMEOUT_SECONDS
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
        now = time.monotonic()
        waiting = [page for page in self._pages if page not in self._dispatched]
        entries = {page: self._collect(page) for page in waiting}
        loading = {page for page in waiting if self._page_pending(page)
                   or any(task.state == "loading" and task_switches.is_task_enabled(task.group, task.key)
                          for task in entries[page])}
        if loading and now < self._deadline:
            return
        for page in waiting:
            metadata_pending = self._page_pending(page)
            if metadata_pending and now < self._hard_deadline:
                continue
            outstanding = [task for task in entries[page]
                           if (page, task.group, task.key) not in self._outcomes]
            ready = [task for task in outstanding if task.state != "loading"
                     or not task_switches.is_task_enabled(task.group, task.key)]
            self._dispatch([(page, task) for task in ready])
            unresolved = [task for task in outstanding if task not in ready]
            if now >= self._hard_deadline:
                for task in unresolved:
                    self._record(page, task, "loading", "配置读取超时，请重试")
                if metadata_pending:
                    task = CheckinTask("", "__prepare__", str(getattr(page, "title", "福利平台列表")), "loading")
                    self._record(page, task, "loading", "配置读取超时，请重试")
                self._dispatched.add(page)
            elif not metadata_pending and not unresolved:
                self._dispatched.add(page)
        self._resolve_launches()
        pending_pages = [page for page in self._pages if page not in self._dispatched]
        self._preparing = bool(pending_pages or self._pending_launch)
        if not self._preparing:
            self._timer.stop()
        for page in self._pages:
            if self._page_busy(page) and page not in self._watch:
                self._watch.append(page)
        self._report(pending_pages)
        self._changed()

    def _record(self, page, task, state, error=""):
        self._outcomes[(page, task.group, task.key)] = (task, state, str(error or ""))
        if state in ("started", "running"):
            self._announce_finish = True

    def _resolve_launches(self):
        for page, tasks in list(self._pending_launch.items()):
            getter = getattr(page, "checkin_start_status", None)
            try:
                statuses = getter([task.key for task in tasks]) if callable(getter) else {}
            except Exception:
                statuses = {}
            pending = []
            for task in tasks:
                item = statuses.get(task.key) or {}
                state = item.get("state")
                token = (page, task.key)
                if item.get("queued"):
                    self._launch_deadlines[token] = time.monotonic() + PREPARE_HARD_TIMEOUT_SECONDS
                timed_out = time.monotonic() >= self._launch_deadlines.get(token, float("inf"))
                if state in ("started", "failed", "skipped", "running"):
                    self._record(page, task, state, item.get("error"))
                    self._launch_deadlines.pop(token, None)
                elif timed_out:
                    self._record(page, task, "failed", "启动请求未获后台确认，请查看该平台结果")
                else:
                    pending.append(task)
            if pending:
                self._pending_launch[page] = pending
            else:
                self._pending_launch.pop(page, None)

    def _dispatch(self, entries: list[tuple[object, CheckinTask]]):
        ready: dict[object, list[CheckinTask]] = {}
        for page, task in entries:
            if not task_switches.is_task_enabled(task.group, task.key):
                self._record(page, task, "disabled")
            elif task.state == "loading":
                self._record(page, task, "loading")
            elif task.state != "ready":
                self._record(page, task, "unconfigured")
            elif self._background_only and not task.background_safe:
                self._record(page, task, "interactive")
            elif task.busy:
                self._record(page, task, "running")
            else:
                ready.setdefault(page, []).append(task)

        for page, tasks in ready.items():
            keys = [task.key for task in tasks]
            accepted: set[str] = set()
            pending: set[str] = set()
            error = ""
            starter = getattr(page, "start_checkin", None)
            if callable(starter):
                try:
                    outcome = starter(keys) or {}
                    accepted = {str(key) for key in (outcome.get("started") or [])}
                    pending = {str(key) for key in (outcome.get("pending") or [])}
                except Exception as exc:  # noqa: BLE001
                    accepted = set()
                    error = str(exc)
            for task in tasks:
                if task.key in accepted:
                    self._record(page, task, "started")
                elif task.key in pending:
                    self._record(page, task, "pending")
                    self._pending_launch.setdefault(page, []).append(task)
                    self._launch_deadlines[(page, task.key)] = time.monotonic() + PREPARE_HARD_TIMEOUT_SECONDS
                else:
                    status_getter = getattr(page, "checkin_start_status", None)
                    try:
                        statuses = status_getter([task.key]) if callable(status_getter) else {}
                    except Exception:
                        statuses = {}
                    status = statuses.get(task.key) or {}
                    reason = status.get("error") or error
                    state = status.get("state")
                    self._record(page, task, state if state in ("running", "skipped", "failed") else "failed", reason)

    def _report(self, pending_pages=()):
        def names(state):
            return [task.name + (f"（{error}）" if error else "")
                    for task, result, error in self._outcomes.values() if result == state]
        message = self._summary(names("started"), names("running"), names("failed"),
                                names("unconfigured") + names("skipped"),
                                names("loading"), names("disabled"))
        interactive = names("interactive")
        if interactive:
            message += "零点自动签到已跳过可能操作浏览器或窗口的任务：" + "、".join(interactive) + "。"
        pending = names("pending")
        if pending or pending_pages:
            message = message.replace("一键签到：没有可执行的任务。", "一键签到：正在准备任务。")
        if pending:
            message += "等待后台确认：" + "、".join(pending) + "。"
        if pending_pages:
            message += "仍在读取部分平台配置，读取完成后将继续启动。"
        if message != self._last_notice:
            self._last_notice = message
            self._notify(message, error=bool(names("failed") or names("loading")))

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
        self._watch = [page for page in self._watch if self._page_busy(page)]
        if self._watch or self._preparing or not self._announce_finish:
            return
        self._announce_finish = False
        message = "一键签到：本轮启动的任务已全部结束，结果可在对应页面查看。"
        details = []
        refused = [task.name + (f"（{error}）" if error else "")
                   for task, result, error in self._outcomes.values() if result in ("failed", "loading")]
        if refused:
            details.append("未执行：" + "、".join(refused))
        for page in self._pages:
            getter = getattr(page, "checkin_result_summary", None)
            if callable(getter):
                try:
                    detail = getter()
                except Exception:
                    detail = "部分平台结果读取失败，请到对应页面查看"
                if detail:
                    details.append(str(detail))
        if details:
            message += "；".join(details)
        bar = self.window.statusBar()
        if bar is not None:
            bar.showMessage(message, 20000)
        self.window.toast(message, error=bool(refused) or any("失败" in detail for detail in details), duration=6000)

    def _notify(self, message: str, error: bool = False):
        bar = self.window.statusBar()
        if bar is not None:
            bar.showMessage(message, 20000)
        self.window.toast(message, error=error, duration=8000 if error else 6500)

    def _changed(self):
        sync = getattr(self.window, "sync_checkin_button", None)
        if callable(sync):
            sync()
