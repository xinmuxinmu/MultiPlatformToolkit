"""Native Amap overview with separate Daren references and built-in activity reads."""
from __future__ import annotations

import math

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout, QHeaderView, QPushButton, QScrollArea, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .task_components import Card, label


_SOURCES = {
    "user_screenshot": "截图参考", "screenshot": "截图参考",
    "screenshot_reference": "截图参考",
    "reference": "参考任务", "history_snapshot": "历史记录",
    "official_http_snapshot": "官方活动接口记录",
    "official_ugc_activity": "独立 UGC 活动任务",
    "official_public_http": "官方匿名活动资料",
    "official_anonymous_http": "官方匿名活动资料",
    "official_public_activity": "官方匿名活动资料",
}


def _source(value):
    return _SOURCES.get(str(value or ""), str(value or "未核验来源"))


def _progress(value):
    if not isinstance(value, dict):
        return "—（未同步）"
    current, total = value.get("current"), value.get("total")
    if (type(current) not in (int, float) or type(total) not in (int, float)
            or not math.isfinite(current) or not math.isfinite(total)
            or current < 0 or total <= 0):
        return "—（未同步）"
    return f"{current:g} / {total:g}"


class AmapPage(QWidget):
    def __init__(self, api, parent=None):
        super().__init__(parent)
        self.api, self.busy, self.state = api, False, {}
        self.setProperty("pageSurface", True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        toolbar = QHBoxLayout()
        self.status = label("读取本地状态后即可查看。", muted=True)
        toolbar.addWidget(self.status, 1)
        self.local_refresh_button = self._button(toolbar, "刷新本地状态", self.refresh)
        self.activity_refresh_button = self._button(toolbar, "刷新活动资料", self.refresh_activity)
        self._buttons = [self.local_refresh_button, self.activity_refresh_button]
        layout.addLayout(toolbar)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        overview = QWidget()
        content = QVBoxLayout(overview)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(12)
        scroll.setWidget(overview)
        layout.addWidget(scroll, 1)

        account = Card("高德账号与达人任务")
        self.connection_label = label("账号状态：未登录")
        self.connection_message = label("尚未读取本地状态。", muted=True)
        account.content.addWidget(self.connection_label)
        account.content.addWidget(self.connection_message)
        content.addWidget(account)

        tasks_card = Card("达人任务")
        self.task_notice = label("截图仅作任务参考；未知进度不会记为 0，匿名活动资料不会更新达人进度。", muted=True)
        tasks_card.content.addWidget(self.task_notice)
        self.tasks = QTreeWidget()
        self.tasks.setHeaderLabels(["任务", "进度", "状态", "来源", "说明"])
        self.tasks.setRootIsDecorated(False)
        self.tasks.setWordWrap(True)
        self.tasks.setMinimumHeight(180)
        self.tasks.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2, 3):
            self.tasks.header().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.tasks.header().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        tasks_card.content.addWidget(self.tasks, 1)
        content.addWidget(tasks_card, 1)

        activity = Card("内置公开活动资料")
        self.activity_name = label("内置公开活动尚未读取，请点击“刷新活动资料”。")
        self.activity_observation = label("最近读取：—", muted=True)
        self.activity_source = label("数据来源：内置公开活动入口，尚未读取。", muted=True)
        self.activity_stale_notice = label("", muted=True)
        self.activity_stale_notice.hide()
        self.activity_tasks_notice = label("可直接刷新内置公开活动资料，无需额外配置。", muted=True)
        self.activity_notice = label("活动资料读取不代表账号登录；独立 UGC 活动任务不计入达人进度或奖励到账。", muted=True)
        for widget in (self.activity_name, self.activity_observation,
                       self.activity_source, self.activity_stale_notice, self.activity_tasks_notice):
            activity.content.addWidget(widget)
        self.activity_tasks = QTreeWidget()
        self.activity_tasks.setHeaderLabels(["独立活动任务", "进度", "状态", "来源"])
        self.activity_tasks.setRootIsDecorated(False)
        self.activity_tasks.setWordWrap(True)
        self.activity_tasks.setMinimumHeight(110)
        self.activity_tasks.setMaximumHeight(180)
        self.activity_tasks.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2, 3):
            self.activity_tasks.header().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.activity_tasks.hide()
        activity.content.addWidget(self.activity_tasks)
        activity.content.addWidget(self.activity_notice)
        content.addWidget(activity)

    @staticmethod
    def _button(layout, text, callback):
        button = QPushButton(text)
        button.setProperty("variant", "secondary")
        button.clicked.connect(lambda _checked=False: callback())
        layout.addWidget(button)
        return button

    def _set_busy(self, busy):
        self.busy = busy
        capabilities = self.state.get("capabilities") or {}
        for button in self._buttons:
            button.setEnabled(not busy)
        self.activity_refresh_button.setEnabled(not busy and capabilities.get("activity_read", True))

    def _request(self, method, path, *, body=None, message="本地状态已更新。"):
        if self.busy:
            return
        self._set_busy(True)
        self.status.setText("正在读取…")
        def loaded(state):
            self._state_loaded(state)
            activity = self.state.get("activity") or {}
            if path == "/amap/api/refresh" and (activity.get("stale") is True or activity.get("error")):
                self.status.setText("活动资料刷新未成功，已保留上次记录。")
            else:
                self.status.setText(message)
        def failed(*_):
            previous = self.state.get("activity")
            if path == "/amap/api/refresh" and isinstance(previous, dict) and previous:
                retained = dict(self.state)
                retained["activity"] = dict(previous, stale=True, error="本次刷新失败，保留上次读取记录。")
                self._state_loaded(retained)
                self.status.setText("活动资料刷新未成功，已保留上次记录。")
            else:
                self.status.setText("请求失败，请检查本机服务或稍后重试。")
        kwargs = dict(quiet=True, error=failed, done=lambda: self._set_busy(False))
        try:
            if method == "GET":
                self.api.get(path, loaded, **kwargs)
            else:
                self.api.post(path, loaded, body=body, **kwargs)
        except Exception:
            failed()
            self._set_busy(False)

    def on_activate(self):
        self.refresh()

    def refresh(self):
        self._request("GET", "/amap/api/state")

    def refresh_activity(self):
        self._request("POST", "/amap/api/refresh", body={}, message="官方活动资料已刷新。")

    def _state_loaded(self, state):
        self.state = state if isinstance(state, dict) else {}
        connection = self.state.get("connection") or {}
        is_login = connection.get("is_login") is True
        self.connection_label.setText("账号状态：" + ("已登录" if is_login else "未登录"))
        self.connection_message.setText(str(connection.get("message") or connection.get("label") or "达人任务状态尚未核验。"))
        self.tasks.clear()
        for task in self.state.get("tasks") or []:
            item = QTreeWidgetItem([str(task.get("title") or "任务"), _progress(task.get("progress")),
                                   str(task.get("status") or "未同步"), _source(task.get("source")),
                                   str(task.get("reason") or "")])
            item.setData(0, Qt.ItemDataRole.UserRole, str(task.get("id") or ""))
            for column in (0, 2, 3, 4):
                item.setToolTip(column, item.text(column))
            self.tasks.addTopLevelItem(item)
        if not self.tasks.topLevelItemCount():
            self.tasks.addTopLevelItem(QTreeWidgetItem(["暂无达人任务记录", "—（未同步）", "未核验", "—", ""]))
        activity = self.state.get("activity") or {}
        integration = self.state.get("integration") or {}
        activity_name = str(activity.get("name") or integration.get("activity_name") or "内置公开活动")
        self.activity_name.setText(activity_name + ("" if activity else "（尚未读取）"))
        self.activity_observation.setText("最近读取：" + str(activity.get("observed_at") or "—"))
        self.activity_source.setText("数据来源：" + (_source(activity.get("source")) if activity else "内置公开活动入口，尚未读取。"))
        stale = activity.get("stale") is True
        activity_error = str(activity.get("error") or "")
        self.activity_stale_notice.setText("以下为上次读取的活动记录，当前状态未核验。" + activity_error)
        self.activity_stale_notice.setVisible(stale or bool(activity_error))
        self.activity_tasks.clear()
        task_data_available = (activity.get("is_login") is True
                               and activity.get("task_data_available") is True)
        for task in activity.get("tasks") or [] if task_data_available else []:
            item = QTreeWidgetItem([str(task.get("title") or "活动任务"), _progress(task.get("progress")),
                                   str(task.get("status") or "未核验"), _source(task.get("source"))])
            item.setToolTip(0, str(task.get("reason") or "该活动任务不计入达人任务。"))
            self.activity_tasks.addTopLevelItem(item)
        self.activity_tasks.setVisible(bool(self.activity_tasks.topLevelItemCount()))
        if self.activity_tasks.topLevelItemCount():
            prefix = "历史记录，当前进度未核验；" if stale or activity_error else ""
            self.activity_tasks_notice.setText(prefix + "以下仅为独立 UGC 活动任务，不计入高德达人任务。")
        elif activity and activity.get("is_login") is not True:
            self.activity_tasks_notice.setText("当前为匿名活动资料，尚未取得独立 UGC 活动任务进度。")
        elif not activity:
            self.activity_tasks_notice.setText("可直接刷新内置公开活动资料，无需额外配置。")
        else:
            self.activity_tasks_notice.setText("尚未取得独立 UGC 活动任务进度。")
        self._set_busy(self.busy)
