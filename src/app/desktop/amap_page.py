"""Native Amap overview with Daren task progress and built-in activity reads."""
from __future__ import annotations

import math

from PySide6.QtCore import Qt, QTime, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QHBoxLayout, QHeaderView, QMessageBox, QPushButton,
    QScrollArea, QSplitter, QTimeEdit, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .amap_login import AmapLoginDialog
from .global_checkin import CheckinTask
from .task_components import Card, label
from .log_view import RuntimeLog, chronological_entries
from .task_switch import TaskSwitchBar


_SOURCES = {
    "user_screenshot": "截图参考", "screenshot": "截图参考",
    "screenshot_reference": "截图参考",
    "reference": "参考任务", "history_snapshot": "历史记录",
    "official_http_snapshot": "官方活动接口记录",
    "official_activity": "官方写评活动",
    "official_ugc_activity": "官方写评活动任务",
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
        self._closed = False
        self._state_loaded_flag = False
        self._checkin_pending = False
        self._request_generation = 0
        self._login_dialog = None
        self._schedule_dirty = False
        self.setProperty("pageSurface", True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        self.task_switch = TaskSwitchBar("amap", "amap", self)
        layout.insertWidget(0, self.task_switch)

        toolbar = QHBoxLayout()
        self.status = label("保存高德登录后，可检查并领取已达标的活动奖励。", muted=True)
        toolbar.addWidget(self.status, 1)
        self.local_refresh_button = self._button(toolbar, "刷新本地状态", self.refresh)
        layout.addLayout(toolbar)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        overview = QWidget()
        content = QVBoxLayout(overview)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(12)
        scroll.setWidget(overview)
        self.log_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.log_splitter.setHandleWidth(12)
        self.log_splitter.addWidget(scroll)
        layout.addWidget(self.log_splitter, 1)

        account = Card("高德账号")
        self.connection_label = label("高德网页登录：未登录")
        self.profile_label = label("")
        self.profile_label.hide()
        self.connection_message = label("尚未读取本地状态。", muted=True)
        account.content.addWidget(self.connection_label)
        account.content.addWidget(self.profile_label)
        account.content.addWidget(self.connection_message)
        self.account_list = QTreeWidget()
        self.account_list.setHeaderLabels(["保存的账号", "账号标识", "状态"])
        self.account_list.setRootIsDecorated(False)
        self.account_list.setMaximumHeight(125)
        self.account_list.setAccessibleName("高德登录账号")
        self.account_list.currentItemChanged.connect(self._account_selection_changed)
        account.content.addWidget(self.account_list)
        account_actions = QHBoxLayout()
        self.login_button = self._button(account_actions, "扫码登录", self.open_login)
        self.login_button.setProperty("variant", "primary")
        self.switch_account_button = self._button(account_actions, "切换账号", self.switch_account)
        self.remove_account_button = self._button(account_actions, "移除账号", self.remove_account)
        account_actions.addStretch()
        account.content.addLayout(account_actions)
        account_actions = QHBoxLayout()
        self.check_login_button = self._button(account_actions, "校验登录", self.check_login)
        self.activity_refresh_button = self._button(account_actions, "刷新任务", self.refresh_activity)
        self.run_button = self._button(account_actions, "检查并领取奖励", self.run_tasks)
        account_actions.addStretch()
        self.logout_button = self._button(account_actions, "退出登录", self.logout)
        account.content.addLayout(account_actions)
        self._buttons = [self.local_refresh_button, self.login_button, self.switch_account_button,
                         self.remove_account_button, self.check_login_button,
                         self.activity_refresh_button, self.run_button, self.logout_button]
        content.addWidget(account)

        tasks_card = Card("达人任务")
        self.task_notice = label("已同步“写真实评价”的官方写评活动进度；其余五项尚未取得官方个人进度，也无自动执行适配。未知进度不会记为 0。", muted=True)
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

        activity = Card("当前官方活动")
        self.activity_name = label("内置活动尚未读取，请点击“刷新任务”。")
        self.activity_observation = label("最近读取：—", muted=True)
        self.activity_source = label("数据来源：内置公开活动入口，尚未读取。", muted=True)
        self.activity_stale_notice = label("", muted=True)
        self.activity_stale_notice.hide()
        self.activity_tasks_notice = label("可直接刷新内置公开活动资料，无需额外配置。", muted=True)
        self.activity_notice = label("自动化范围：检查并领取当前官方活动中已达到条件的奖励。该活动对应达人任务“写真实评价 领10元打车券”；自动写评价尚未支持。", muted=True)
        for widget in (self.activity_name, self.activity_observation,
                       self.activity_source, self.activity_stale_notice, self.activity_tasks_notice):
            activity.content.addWidget(widget)
        self.activity_tasks = QTreeWidget()
        self.activity_tasks.setHeaderLabels(["写评活动任务", "进度", "状态", "来源"])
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

        schedule = Card("每日自动处理")
        schedule_row = QHBoxLayout()
        self.schedule_enabled = QCheckBox("每天自动检查并领取已达标奖励")
        self.schedule_time = QTimeEdit(QTime(9, 30))
        self.schedule_time.setDisplayFormat("HH:mm")
        self.schedule_time.setToolTip("北京时间；工具箱需保持运行。")
        schedule_row.addWidget(self.schedule_enabled)
        schedule_row.addWidget(self.schedule_time)
        schedule_row.addStretch()
        self.schedule_save_button = self._button(schedule_row, "保存自动化", self.save_automation)
        self._buttons.append(self.schedule_save_button)
        schedule.content.addLayout(schedule_row)
        self.schedule_notice = label("默认关闭；按北京时间自动检查，工具箱需保持运行。只领取官方已达标奖励；自动写评价及其余五项达人任务尚未支持。", muted=True)
        schedule.content.addWidget(self.schedule_notice)
        content.addWidget(schedule)
        self.schedule_enabled.toggled.connect(lambda _value: self._mark_schedule_dirty())
        self.schedule_time.timeChanged.connect(lambda _value: self._mark_schedule_dirty())

        result_card = Card("执行结果")
        self.run_message = label("尚未执行任务。", muted=True)
        result_card.content.addWidget(self.run_message)
        self.results = QTreeWidget()
        self.results.setHeaderLabels(["任务", "结果", "说明"])
        self.results.setRootIsDecorated(False)
        self.results.setMaximumHeight(145)
        self.results.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.results.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.results.header().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.results.hide()
        result_card.content.addWidget(self.results)
        log_card = Card("运行日志")
        self.run_log = RuntimeLog(max_blocks=500)
        self.run_log.setPlaceholderText("执行过程和官方核验结果将显示在这里。")
        log_card.content.addWidget(self.run_log, 1)
        self.log_splitter.addWidget(log_card)
        self.log_splitter.setStretchFactor(0, 3)
        self.log_splitter.setStretchFactor(1, 2)
        self.log_splitter.setSizes([580, 360])
        content.addWidget(result_card)
        # Keep account and usable activity actions before screenshot references.
        content.removeWidget(tasks_card)
        content.addWidget(tasks_card)
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(1500)
        self.poll_timer.timeout.connect(self._poll_running)
        self._set_busy(False)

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
        automation = self.state.get("automation") or {}
        running = automation.get("running") is True
        for button in self._buttons:
            button.setEnabled(not busy)
        can_login = capabilities.get("account_login", True) is True
        for button in (self.login_button, self.check_login_button, self.logout_button):
            button.setEnabled(not busy and not running and can_login)
        self._account_selection_changed()
        self.activity_refresh_button.setEnabled(not busy and not running and capabilities.get("activity_read", True) is True)
        self.run_button.setEnabled(not busy and not running and capabilities.get("reward_check_available") is True)
        self.run_button.setText("执行中…" if running else "检查并领取奖励")
        self.run_button.setToolTip("重新校验保存的账号并检查官方奖励；只有已达标时才发送领取请求。")
        self.schedule_enabled.setEnabled(not busy and not running)
        self.schedule_time.setEnabled(not busy and not running)
        self.schedule_save_button.setEnabled(not busy and not running)

    def _request(self, method, path, *, body=None, message="本地状态已更新。"):
        if self.busy or self._closed:
            return
        self._set_busy(True)
        self._request_generation += 1
        generation = self._request_generation
        def active():
            return not self._closed and generation == self._request_generation
        self.status.setText("正在读取…")
        def loaded(state):
            if not active():
                return
            self._state_loaded(state)
            if path == "/amap/api/automation":
                self._schedule_dirty = False
                self._load_schedule()
            activity = self.state.get("activity") or {}
            if path == "/amap/api/refresh" and (activity.get("stale") is True or activity.get("error")):
                self.status.setText("活动资料刷新未成功，已保留上次记录。")
            else:
                self.status.setText(message)
        def failed(*_):
            if not active():
                return
            previous = self.state.get("activity")
            if path == "/amap/api/refresh" and isinstance(previous, dict) and previous:
                retained = dict(self.state)
                retained["activity"] = dict(previous, stale=True, error="本次刷新失败，保留上次读取记录。")
                self._state_loaded(retained)
                self.status.setText("活动资料刷新未成功，已保留上次记录。")
            else:
                self.status.setText("请求失败，请检查本机服务或稍后重试。")
        def finished():
            if active():
                self._checkin_pending = False
                self._set_busy(False)
        kwargs = dict(quiet=True, error=failed, done=finished)
        try:
            if method == "GET":
                self.api.get(path, loaded, **kwargs)
            elif method == "DELETE":
                self.api.call("DELETE", path, loaded, body=None, **kwargs)
            else:
                self.api.post(path, loaded, body=body, **kwargs)
        except Exception:
            failed()
            finished()

    def on_activate(self):
        self._closed = False
        self.refresh()

    def refresh(self):
        self._request("GET", "/amap/api/state")

    def refresh_activity(self):
        self._request("POST", "/amap/api/refresh", body={}, message="官方活动和任务状态已刷新。")

    def open_login(self):
        if self.busy or self._closed:
            return
        if self._login_dialog is not None:
            self._login_dialog.raise_()
            self._login_dialog.activateWindow()
            return
        dialog = AmapLoginDialog(self.api, self)
        self._login_dialog = dialog
        dialog.connected.connect(self.refresh_activity)
        def finished(_result):
            self._login_dialog = None
            dialog.deleteLater()
        dialog.finished.connect(finished)
        dialog.open()
        dialog.start()

    def check_login(self):
        self._request("POST", "/amap/api/login/check", body={}, message="登录与任务权限已核验。")

    def logout(self):
        self._request("POST", "/amap/api/logout", body={}, message="已退出高德登录。")

    def _selected_account(self):
        item = self.account_list.currentItem()
        return str(item.data(0, Qt.ItemDataRole.UserRole) or "") if item else ""

    def _account_selection_changed(self, *_):
        if not hasattr(self, "account_list"):
            return
        item = self.account_list.currentItem()
        account_id = str(item.data(0, Qt.ItemDataRole.UserRole) or "") if item else ""
        accounts = self.state.get("accounts") or {}
        current_id = str(accounts.get("active_id") or "") if isinstance(accounts, dict) else ""
        running = ((self.state.get("automation") or {}).get("running") is True)
        if hasattr(self, "switch_account_button"):
            self.switch_account_button.setEnabled(bool(account_id) and account_id != current_id
                                                  and not self.busy and not running)
        if hasattr(self, "remove_account_button"):
            self.remove_account_button.setEnabled(bool(account_id) and not self.busy and not running)

    def switch_account(self):
        account_id = self._selected_account()
        if account_id and not self.busy:
            self._request("POST", f"/amap/api/accounts/{account_id}/active",
                          body={}, message="账号已切换，请校验登录状态后刷新任务。")

    def remove_account(self):
        account_id = self._selected_account()
        if not account_id or self.busy:
            return
        item = self.account_list.currentItem()
        name = item.text(0) if item else "这个高德账号"
        answer = QMessageBox.question(
            self, "移除高德账号", f"移除“{name}”保存在本机的加密登录态？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if answer == QMessageBox.StandardButton.Yes:
            self._request("DELETE", f"/amap/api/accounts/{account_id}",
                          message="高德账号已移除。")

    def run_tasks(self):
        automation = self.state.get("automation") or {}
        if ((self.state.get("capabilities") or {}).get("reward_check_available") is not True
                or automation.get("running") is True):
            self.status.setText("请先保存高德登录，或等待当前奖励检查结束。")
            return
        self._request("POST", "/amap/api/run", body={}, message="奖励检查状态已更新，结果见下方。")

    # ---- 侧栏「一键签到」约定 ----
    def batch_enabled(self) -> bool:
        return bool(self.task_switch.isChecked()) if self.task_switch is not None else True

    def prepare_checkin(self):
        self._closed = False
        if not self._state_loaded_flag:
            self.refresh()

    def checkin_state(self) -> str:
        if not self._state_loaded_flag:
            return "loading"
        capabilities = self.state.get("capabilities") or {}
        automation = self.state.get("automation") or {}
        ready = (capabilities.get("reward_check_available") is True
                 or automation.get("running") is True)
        return "ready" if ready else "unconfigured"

    def checkin_busy(self) -> bool:
        automation = self.state.get("automation") or {}
        return bool(automation.get("running") is True or self._checkin_pending)

    def checkin_tasks(self):
        return [CheckinTask("amap", "amap", "高德地图",
                            self.checkin_state(), self.checkin_busy())]

    def start_checkin(self, keys):
        """侧栏一键签到：已登录高德时直接提交奖励检查。"""
        if "amap" not in keys or self.busy or self._closed or self.checkin_state() != "ready":
            return {"started": []}
        if (self.state.get("automation") or {}).get("running") is True:
            return {"started": []}
        self._checkin_pending = True
        self._request("POST", "/amap/api/run", body={}, message="一键签到：奖励检查已启动，结果见下方。")
        return {"started": ["amap"]}

    def _mark_schedule_dirty(self):
        self._schedule_dirty = True

    def _load_schedule(self):
        if self._schedule_dirty:
            return
        settings = (self.state.get("automation") or {}).get("settings") or {}
        if not isinstance(settings, dict):
            settings = {}
        stamp = QTime.fromString(str(settings.get("time") or "09:30"), "HH:mm")
        if not stamp.isValid():
            stamp = QTime(9, 30)
        self.schedule_enabled.blockSignals(True)
        self.schedule_time.blockSignals(True)
        self.schedule_enabled.setChecked(settings.get("enabled") is True)
        self.schedule_time.setTime(stamp)
        self.schedule_enabled.blockSignals(False)
        self.schedule_time.blockSignals(False)

    def save_automation(self):
        self._request("POST", "/amap/api/automation",
                      body={"enabled": self.schedule_enabled.isChecked(),
                            "time": self.schedule_time.time().toString("HH:mm")},
                      message="自动化设置已保存。")

    def _poll_running(self):
        if not self.busy and not self._closed:
            self.refresh()

    def closeEvent(self, event):
        self._closed = True
        self._request_generation += 1
        self.busy = False
        self.poll_timer.stop()
        if self._login_dialog is not None:
            self._login_dialog.reject()
        super().closeEvent(event)

    def _state_loaded(self, state):
        self._state_loaded_flag = True
        self.state = dict(state) if isinstance(state, dict) else {}
        for field in ("connection", "capabilities", "activity", "automation", "integration"):
            if not isinstance(self.state.get(field), dict):
                self.state[field] = {}
        connection = self.state.get("connection") or {}
        accounts = self.state.get("accounts") or {}
        if not isinstance(accounts, dict):
            accounts = {}
        account_rows = accounts.get("accounts") or []
        active_id = str(accounts.get("active_id") or "")
        self.account_list.blockSignals(True)
        self.account_list.clear()
        selected = None
        for account in account_rows if isinstance(account_rows, list) else []:
            if not isinstance(account, dict):
                continue
            account_id = str(account.get("id") or "")
            if not account_id:
                continue
            active = account_id == active_id or account.get("active") is True
            row = QTreeWidgetItem([str(account.get("name") or "高德网页账号"),
                                   str(account.get("masked_id") or "****"),
                                   "当前账号" if active else "已保存"])
            row.setData(0, Qt.ItemDataRole.UserRole, account_id)
            for column in range(3):
                row.setToolTip(column, row.text(column))
            self.account_list.addTopLevelItem(row)
            if active:
                selected = row
        if selected is None and self.account_list.topLevelItemCount():
            selected = self.account_list.topLevelItem(0)
        self.account_list.setCurrentItem(selected)
        if not self.account_list.topLevelItemCount():
            self.account_list.addTopLevelItem(QTreeWidgetItem(["暂无保存的高德账号", "—", ""]))
            self.account_list.setCurrentItem(None)
        self.account_list.blockSignals(False)
        is_login = connection.get("is_login") is True
        self.connection_label.setText("高德网页登录：" + ("已登录" if is_login else "未登录"))
        self.connection_message.setText(str(connection.get("message") or connection.get("label") or "达人任务状态尚未核验。"))
        profile = self.state.get("profile") or connection.get("profile") or {}
        profile_name = (profile.get("nickname") or profile.get("name")) if isinstance(profile, dict) else ""
        self.profile_label.setText("当前账号：" + profile_name[:100] if is_login and isinstance(profile_name, str) and profile_name else "")
        self.profile_label.setVisible(bool(self.profile_label.text()))
        self.tasks.clear()
        tasks = self.state.get("tasks") or []
        for task in tasks if isinstance(tasks, list) else []:
            if not isinstance(task, dict):
                continue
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
        activity_tasks = activity.get("tasks") or []
        for task in activity_tasks if task_data_available and isinstance(activity_tasks, list) else []:
            if not isinstance(task, dict):
                continue
            item = QTreeWidgetItem([str(task.get("title") or "活动任务"), _progress(task.get("progress")),
                                   str(task.get("status") or "未核验"), _source(task.get("source"))])
            item.setToolTip(0, str(task.get("reason") or "来自官方写评活动的个人任务进度。"))
            self.activity_tasks.addTopLevelItem(item)
        self.activity_tasks.setVisible(bool(self.activity_tasks.topLevelItemCount()))
        if self.activity_tasks.topLevelItemCount():
            prefix = "历史记录，当前进度未核验；" if stale or activity_error else ""
            self.activity_tasks_notice.setText(prefix + "以下为官方写评活动进度，对应达人任务“写真实评价 领10元打车券”。")
        elif activity and activity.get("is_login") is not True:
            self.activity_tasks_notice.setText("当前为匿名活动资料，尚未取得个人写评活动任务进度。")
        elif not activity:
            self.activity_tasks_notice.setText("可直接刷新内置公开活动资料，无需额外配置。")
        else:
            self.activity_tasks_notice.setText("尚未取得个人写评活动任务进度。")
        automation = self.state.get("automation") or {}
        running = automation.get("running") is True
        self.run_message.setText(str(automation.get("message") or ("正在执行支持的任务…" if running else "尚未执行任务。")))
        self._load_schedule()
        logs = automation.get("logs") or []
        lines = [str(row.get("time") or "") + " " + str(row.get("message") or "")
                 for row in chronological_entries(logs)[-500:] if isinstance(row, dict)] if isinstance(logs, list) else []
        text = "\n".join(line.strip() for line in lines)
        self.run_log.setPlainText(text)
        self.results.clear()
        results = automation.get("results") or []
        for row in results[:200] if isinstance(results, list) else []:
            if not isinstance(row, dict):
                continue
            self.results.addTopLevelItem(QTreeWidgetItem([
                str(row.get("title") or row.get("name") or "活动任务"),
                str(row.get("status") or "待核验"), str(row.get("message") or row.get("reason") or "")]))
        self.results.setVisible(bool(self.results.topLevelItemCount()))
        if running and not self._closed:
            self.poll_timer.start()
        else:
            self.poll_timer.stop()
        self._set_busy(self.busy)
