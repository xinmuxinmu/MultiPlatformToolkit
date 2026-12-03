"""One user-facing entry for Bilibili, Heybox and Douyin fan tasks."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QPushButton, QTabWidget, QVBoxLayout, QWidget,
)

from .fans_page import FansPage
from .task_page import TaskPage


class PlatformTasksPage(QWidget):
    """Keep each platform's account and safeguards behind one run action."""

    def __init__(self, api, parent=None):
        super().__init__(parent)
        self.api = api
        self._launching = False
        self._batch_requested = False
        self._batch_issues = []
        self.platform_names = ("B站大会员", "小黑盒", "抖音粉丝团")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)

        toolbar = QHBoxLayout()
        self.status = QLabel("正在读取各平台设置…")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setProperty("role", "muted")
        toolbar.addWidget(self.status, 1)
        self.refresh_all_button = QPushButton("刷新全部")
        self.refresh_all_button.setProperty("variant", "secondary")
        self.refresh_all_button.clicked.connect(self.refresh_all)
        toolbar.addWidget(self.refresh_all_button)
        self.run_all_button = QPushButton("统一执行任务")
        self.run_all_button.setObjectName("platformTasksRunAll")
        self.run_all_button.setProperty("variant", "primary")
        self.run_all_button.setToolTip(
            "B站大会员和小黑盒会保存当前任务设置后执行；抖音粉丝团使用已保存的账号和圈子，确认后尝试免费签到。")
        self.run_all_button.clicked.connect(self.run_all)
        self.run_all_button.setEnabled(False)
        toolbar.addWidget(self.run_all_button)
        outer.addLayout(toolbar)
        self.batch_status = QLabel("使用各栏当前账号和任务设置；抖音粉丝团需确认免费签到。")
        self.batch_status.setTextFormat(Qt.TextFormat.PlainText)
        self.batch_status.setWordWrap(True)
        self.batch_status.setProperty("role", "muted")
        outer.addWidget(self.batch_status)

        self.platform_tabs = QTabWidget()
        self.platform_tabs.setObjectName("platformTaskTabs")
        outer.addWidget(self.platform_tabs, 1)
        self.pages = [
            TaskPage(api, "/bili-vip", "B站大会员", self.platform_tabs),
            TaskPage(api, "/heybox", "小黑盒", self.platform_tabs),
            FansPage(api, self.platform_tabs),
        ]
        for name, page in zip(self.platform_names, self.pages):
            page.setMinimumWidth(0)
            if page.layout():
                page.layout().setContentsMargins(4, 4, 4, 4)
                page.layout().setSpacing(8)
            self.platform_tabs.addTab(page, name)
        self.platform_tabs.currentChanged.connect(self._update_controls)

    def on_activate(self):
        for page in self.pages:
            page.on_activate()
        self._update_controls()

    def refresh_accounts(self):
        for page in self.pages:
            page.refresh_accounts()
        self._update_controls()

    def has_pending_account_operation(self):
        return self._launching or any(page.has_pending_account_operation() for page in self.pages)

    def refresh_all(self):
        if self.has_pending_account_operation():
            self.batch_status.setText("正在保存或启动任务，请稍后再刷新。")
            return
        for page in self.pages:
            page.refresh_platform()
        self._update_controls()

    @staticmethod
    def _ready(page):
        return page.config_loaded and not getattr(page, "_account_refresh_pending", False)

    def run_all(self):
        if self.has_pending_account_operation() or any(page.state.get("running") for page in self.pages):
            self.batch_status.setText("仍有任务正在执行或提交，请等待本轮结束。")
            return
        if not all(self._ready(page) for page in self.pages):
            self.batch_status.setText("请等各平台设置读取完成后再执行；读取失败时可点“刷新全部”重试。")
            return
        self._launching = True
        self._batch_requested = True
        self._batch_issues = []
        self.run_all_button.setEnabled(False)
        try:
            for name, page in zip(self.platform_names, self.pages):
                if page.run() is False:
                    self._batch_issues.append(name + "：" + page.status.text())
        finally:
            self._launching = False
            self._update_controls()

    def _update_controls(self, *_):
        ready = all(self._ready(page) for page in self.pages)
        pending = self.has_pending_account_operation()
        running = any(page.state.get("running") for page in self.pages)
        self.run_all_button.setEnabled(ready and not pending and not running)
        self.refresh_all_button.setEnabled(not pending)
        states = []
        for index, (name, page) in enumerate(zip(self.platform_names, self.pages)):
            text = ("读取中" if not self._ready(page) else
                    "执行中" if page.state.get("running") else
                    "提交中" if page.has_pending_account_operation() else "已就绪")
            states.append(name + "：" + text)
            self.platform_tabs.setTabToolTip(index, page.status.text())
        self.status.setText(" · ".join(states))
        if self._batch_requested:
            if self._batch_issues:
                message = "以下平台未启动：" + "；".join(self._batch_issues)
                message += "。其他平台的进度和结果请在对应栏查看。"
            elif pending or running:
                message = "正在分别提交或执行任务；各平台右侧日志显示实际进度。"
            else:
                message = "本轮启动请求已处理，请查看各平台状态和右侧日志，确认实际执行结果。"
            self.batch_status.setText(message)

    def poll(self):
        for page in self.pages:
            page.poll()
        self._update_controls()
