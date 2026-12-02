"""Combined entry point for the three music-platform check-in pages."""
from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QPushButton, QTabWidget, QVBoxLayout, QWidget,
)

from .task_page import TaskPage


class MusicSigninPage(QWidget):
    """Show QQ Music, NetEase Music and Kugou tasks together with one run action."""

    PLATFORMS = (
        ("QQ 音乐", "/qq"),
        ("网易云音乐", "/netease-fans"),
        ("酷狗音乐", "/kugou"),
    )

    def __init__(self, api, parent=None):
        super().__init__(parent)
        self.api = api
        self.pages: list[TaskPage] = []
        self._launching = False
        self._batch_active = False
        self._batch_seen_running = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        intro = QLabel("在各平台栏查看任务和登录状态；统一执行会为三个平台分别保存设置并启动任务。")
        intro.setWordWrap(True)
        intro.setProperty("role", "muted")
        toolbar.addWidget(intro, 1)
        self.status = QLabel("正在读取各平台设置…")
        self.status.setProperty("role", "muted")
        self.status.setMinimumWidth(150)
        self.status.setWordWrap(True)
        toolbar.addWidget(self.status)
        self.refresh_all_button = QPushButton("刷新全部")
        self.refresh_all_button.setProperty("variant", "secondary")
        self.refresh_all_button.clicked.connect(self.refresh_all)
        toolbar.addWidget(self.refresh_all_button)
        self.run_all_button = QPushButton("统一执行任务")
        self.run_all_button.setObjectName("musicRunAll")
        self.run_all_button.setProperty("variant", "primary")
        self.run_all_button.setToolTip("保存各平台当前设置，并统一启动 QQ 音乐、网易云音乐和酷狗任务。")
        self.run_all_button.clicked.connect(self.run_all)
        self.run_all_button.setEnabled(False)
        toolbar.addWidget(self.run_all_button)
        outer.addLayout(toolbar)

        self.platform_tabs = QTabWidget()
        self.platform_tabs.setObjectName("musicPlatformTabs")
        outer.addWidget(self.platform_tabs, 1)

        for name, prefix in self.PLATFORMS:
            page = TaskPage(api, prefix, name, self.platform_tabs)
            page.setObjectName("musicTaskPage_" + prefix.strip("/").replace("-", "_"))
            page.setMinimumWidth(0)
            page_layout = page.layout()
            if page_layout:
                page_layout.setContentsMargins(4, 4, 4, 4)
                page_layout.setSpacing(8)
            self.platform_tabs.addTab(page, name)
            self.pages.append(page)
        self._launch_timer = QTimer(self)
        self._launch_timer.setSingleShot(True)
        self._launch_timer.setInterval(15000)
        self._launch_timer.timeout.connect(self._finish_launch_window)

    def on_activate(self):
        for page in self.pages:
            page.on_activate()
        self._update_controls()

    def refresh_all(self):
        for page in self.pages:
            page.refresh_platform()
        self.status.setText("正在刷新三个平台的任务状态…")

    def run_all(self):
        if not all(page.config_loaded for page in self.pages):
            self.status.setText("请等三个平台的设置读取完成后再执行。")
            return
        running = [page.title for page in self.pages if page.state.get("running")]
        if running:
            self.status.setText("仍在执行：" + "、".join(running))
            return

        self._launching = True
        self._batch_active = True
        self._batch_seen_running = False
        for page in self.pages:
            page._was_running = False
        self._launch_timer.start()
        self.run_all_button.setEnabled(False)
        self.status.setText("正在保存设置并启动三个平台的任务…")
        for page in self.pages:
            page.run()

    def _finish_launch_window(self):
        self._launching = False
        self._update_controls()
        if any(page.state.get("running") for page in self.pages):
            self.status.setText("音乐平台任务执行中；各栏分别显示进度和日志。")
        else:
            self.status.setText("启动请求已处理；请查看各平台栏的状态和日志。")
            self._batch_active = False

    def _update_controls(self):
        ready = all(page.config_loaded for page in self.pages)
        running = any(page.state.get("running") for page in self.pages)
        self.run_all_button.setEnabled(ready and not running and not self._launching)
        if not ready:
            self.status.setText("正在读取各平台设置…")
        elif running:
            self._batch_seen_running = self._batch_active or self._batch_seen_running
            active = [page.title for page in self.pages if page.state.get("running")]
            self.status.setText("执行中：" + "、".join(active))
        elif self._batch_active and (self._batch_seen_running or any(page._was_running for page in self.pages)):
            self.status.setText("本轮音乐平台任务已结束；各平台结果保留在对应栏内。")
            self._batch_active = False

    def poll(self):
        for page in self.pages:
            page.poll()
        self._update_controls()
