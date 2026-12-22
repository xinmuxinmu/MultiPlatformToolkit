"""Compact platform task entry: each platform only exposes Login, Start and Result."""
from __future__ import annotations

from PySide6.QtWidgets import QTabWidget, QVBoxLayout, QWidget

from .global_checkin import CheckinTask
from .simple_platform_pages import (
    BiliSimplePage, DouyinFansSimplePage, HeyboxSimplePage,
)
from .task_run_bar import TaskRunBar


class PlatformTasksPage(QWidget):
    """Keep every platform on the same three-step flow: login, start, result."""

    PLATFORM_SWITCH_KEYS = ("bili", "heybox", "douyin")

    def __init__(self, api, parent=None):
        super().__init__(parent)
        self.api = api
        self._activated = False
        # 抖音粉丝团与汽水音乐是同一个任务：一个标签页同时覆盖圈子签到和汽水任务。
        self.platform_names = ("B站大会员", "小黑盒", "抖音粉丝团")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)

        self.platform_tabs = QTabWidget()
        self.platform_tabs.setObjectName("platformTaskTabs")
        self.pages = [
            BiliSimplePage(api, self.platform_tabs),
            HeyboxSimplePage(api, self.platform_tabs),
            DouyinFansSimplePage(api, self.platform_tabs),
        ]
        for name, page in zip(self.platform_names, self.pages):
            page.setMinimumWidth(0)
            self.platform_tabs.addTab(page, name)
        for key, page in zip(self.PLATFORM_SWITCH_KEYS, self.pages):
            page.attach_task_switch("platform_tasks", key)
        self.platform_tabs.currentChanged.connect(self._tab_changed)

        self.run_bar = TaskRunBar(
            list(zip(self.platform_names, self.pages)),
            hint="点击“一键执行任务”会启动已开启开关的任务（B站大会员、小黑盒、抖音粉丝团）；各标签页分别显示进度和结果。",
            tooltip="一键启动已开启开关的平台任务：B站大会员、小黑盒、抖音粉丝团（先执行抖音圈子签到，再执行汽水音乐默认免费任务）。关闭某个任务左上角的开关后，一键执行会跳过它。",
        )
        self.run_all_button = self.run_bar.button
        outer.addLayout(self.run_bar.row())
        outer.addWidget(self.platform_tabs, 1)

    def _tab_changed(self, index):
        if not self._activated:
            return
        if 0 <= index < len(self.pages):
            self.pages[index].on_shown()
        self.run_bar.update()

    def on_activate(self):
        self._activated = True
        index = self.platform_tabs.currentIndex()
        if 0 <= index < len(self.pages):
            self.pages[index].on_activate()
        self.run_bar.update()

    def run_all(self):
        return self.run_bar.run_all()

    def refresh_accounts(self):
        for page in self.pages:
            page.refresh_accounts()

    def has_pending_account_operation(self):
        return any(page.has_pending_account_operation() for page in self.pages)

    def poll(self):
        for page in self.pages:
            page.poll()
        self.run_bar.update()

    # ---- 侧栏「一键签到」约定 ----
    def prepare_checkin(self):
        for page in self.pages:
            page.on_activate()

    def checkin_tasks(self):
        return [CheckinTask("platform_tasks", key, name, page.checkin_state(), page.checkin_busy())
                for key, name, page in zip(self.PLATFORM_SWITCH_KEYS, self.platform_names, self.pages)]

    def start_checkin(self, keys):
        started = []
        for key, page in zip(self.PLATFORM_SWITCH_KEYS, self.pages):
            if key not in keys:
                continue
            try:
                accepted = bool(page.start())
            except Exception:  # noqa: BLE001
                accepted = False
            if accepted:
                started.append(key)
        return {"started": started}

    def checkin_busy(self):
        return any(page.checkin_busy() for page in self.pages)