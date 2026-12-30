"""Native Qt pages for spark automation and StarSky."""
from __future__ import annotations

import time

from PySide6.QtCore import QTimer, Qt, QTime
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QCompleter, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QInputDialog,
    QLabel, QLineEdit, QMenu, QMessageBox, QPlainTextEdit,
    QPushButton, QScrollArea, QSpinBox, QSplitter, QTabWidget, QTimeEdit,
    QStackedWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .global_checkin import CheckinTask
from .widgets import JsonTree
from .log_view import RuntimeLog
from .task_switch import TaskSwitchBar


def _payload(data):
    return data.get("data", data) if isinstance(data, dict) else data


def _button(text, callback, layout, variant="secondary"):
    button = QPushButton(text)
    button.setProperty("variant", variant)
    button.clicked.connect(callback)
    layout.addWidget(button)
    return button


def _label(text, role="muted"):
    label = QLabel(text)
    label.setProperty("role", role)
    label.setWordWrap(True)
    return label


def _page_layout(widget, margin=16):
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(margin, margin, margin, margin)
    layout.setSpacing(12)
    return layout


class _Card(QFrame):
    def __init__(self, title="", parent=None):
        super().__init__(parent)
        self.setProperty("variant", "card")
        self.box = _page_layout(self, 12)
        self.box.setSpacing(8)
        if title:
            self.box.addWidget(_label(title, "sectionTitle"))


def _menu_button(layout, entries):
    button = QPushButton("更多")
    button.setProperty("menuButton", True)
    menu = QMenu(button)
    for label, callback in entries:
        if label is None:
            menu.addSeparator()
        else:
            action = menu.addAction(label)
            action.triggered.connect(callback)
    button.setMenu(menu)
    layout.addWidget(button)
    return button


def _empty_stack(widget, message):
    stack = QStackedWidget()
    stack.addWidget(widget)
    empty = QWidget()
    box = _page_layout(empty)
    box.addStretch()
    label = _label(message)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    box.addWidget(label)
    box.addStretch()
    stack.addWidget(empty)
    stack.setCurrentIndex(1)
    return stack


class _ResultView(QWidget):
    """Readable status first; the exact response remains on a secondary tab."""
    def __init__(self, empty="暂无执行记录，完成操作后可在这里查看结果。"):
        super().__init__()
        box = _page_layout(self, 0)
        self.tabs = QTabWidget()
        self.summary = RuntimeLog()
        self.summary.setPlainText(empty)
        self.raw = JsonTree()
        self.tabs.addTab(self.summary, "运行日志")
        self.tabs.addTab(self.raw, "详细结果")
        box.addWidget(self.tabs)

    def show_data(self, data):
        self.raw.show_data(data)
        value = _payload(data)
        lines = []
        if isinstance(value, str):
            lines.append(value)
        elif isinstance(value, dict):
            if value.get("log_tail"):
                lines.extend(str(line) for line in value["log_tail"])
            else:
                for entry in value.get("detail") or []:
                    if isinstance(entry, dict):
                        result = "成功" if entry.get("ok") else "失败"
                        lines.append(f"{entry.get('name') or '任务'} · {result} · {entry.get('msg') or ''}")
                for key in ("message", "msg", "note", "stage", "current", "last_line", "error"):
                    if value.get(key):
                        prefix = {"stage": "当前步骤", "current": "当前好友"}.get(key)
                        lines.append((prefix + "：" if prefix else "") + str(value[key]))
                if "running" in value:
                    lines.insert(0, "正在执行" if value["running"] else "当前没有执行中的任务")
                if "total" in value:
                    lines.append(f"已完成 {value.get('done', 0)} / {value['total']}；成功 {value.get('ok', 0)}，失败 {value.get('fail', 0)}")
                if not lines and isinstance(value.get("state"), dict):
                    lines.append("正在签到" if value["state"].get("running") else "当前未执行签到")
        self.summary.setPlainText("\n".join(lines) if lines else "操作已完成，可在「详细结果」查看返回内容。")


class _FriendsTable(QTreeWidget):
    def __init__(self):
        super().__init__()
        self.setHeaderLabels(["好友", "火花", "账号标识"])
        self.setColumnWidth(0, 150)
        self.setColumnWidth(1, 90)
        self.header().setStretchLastSection(True)
        self.setSelectionMode(QTreeWidget.SelectionMode.NoSelection)
        self._press_item = None
        self._press_check = None
        self._filter_text = ""
        self.itemClicked.connect(self._toggle_clicked)

    def mousePressEvent(self, event):
        self._press_item = self.itemAt(event.position().toPoint()) if event.button() == Qt.MouseButton.LeftButton else None
        self._press_check = self._press_item.checkState(0) if self._press_item else None
        super().mousePressEvent(event)

    def _toggle_clicked(self, item, column):
        # The native indicator already toggles itself. Clicking the rest of a
        # row toggles only when the indicator did not, so neither path doubles.
        if item is self._press_item and item.checkState(0) == self._press_check:
            item.setCheckState(0, Qt.CheckState.Unchecked if self._press_check == Qt.CheckState.Checked else Qt.CheckState.Checked)
        self._press_item = self._press_check = None

    def checked_rows(self):
        return [self.topLevelItem(index).data(0, Qt.ItemDataRole.UserRole)
                for index in range(self.topLevelItemCount())
                if self.topLevelItem(index).checkState(0) == Qt.CheckState.Checked]

    def choose(self, mode):
        blocked = self.blockSignals(True)
        for index in range(self.topLevelItemCount()):
            item = self.topLevelItem(index)
            if item.isHidden():
                continue
            checked = mode == "all" or (mode == "invert" and item.checkState(0) != Qt.CheckState.Checked)
            item.setCheckState(0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self.blockSignals(blocked)

    def filter_rows(self, keyword):
        """按昵称或账号标识过滤可见行，不影响已有勾选状态。返回可见行数。"""
        needle = str(keyword or "").strip().lower()
        self._filter_text = str(keyword or "")
        visible = 0
        for index in range(self.topLevelItemCount()):
            item = self.topLevelItem(index)
            text = f"{item.text(0)} {item.text(2)}".lower()
            matched = not needle or needle in text
            item.setHidden(not matched)
            if matched:
                visible += 1
        return visible

    def visible_count(self):
        return sum(1 for index in range(self.topLevelItemCount())
                   if not self.topLevelItem(index).isHidden())

    def show_data(self, data):
        selected = {row["key"] for row in self.checked_rows()}
        blocked = self.blockSignals(True)
        self.clear()
        value = _payload(data)
        friends = value.get("list", {}) if isinstance(value, dict) else {}
        if not isinstance(friends, (dict, list)):
            friends = {}
        records = friends.items() if isinstance(friends, dict) else ((item.get("name") or item.get("username") or "", item) for item in friends if isinstance(item, dict))
        for name, detail in records:
            fire = detail[1] if isinstance(detail, list) and len(detail) > 1 else detail.get("fire", "") if isinstance(detail, dict) else ""
            uid = detail[2] if isinstance(detail, list) and len(detail) > 2 else detail.get("id", "") if isinstance(detail, dict) else ""
            item = QTreeWidgetItem([str(name), str(fire or "—"), str(uid or "—")])
            key = "uid:" + str(uid) if uid else "name:" + str(name)
            item.setData(0, Qt.ItemDataRole.UserRole, {"key": key, "name": str(name), "uid": str(uid or "")})
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Checked if key in selected else Qt.CheckState.Unchecked)
            for column in range(3):
                item.setToolTip(column, item.text(column))
            self.addTopLevelItem(item)
        self.blockSignals(blocked)
        self.filter_rows(self._filter_text)


def _confirm(parent, title, text):
    return QMessageBox.question(parent, title, text,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes


class SparkPage(QWidget):
    """Account, browser login, friend and scheduled-message controls."""

    SPARK_TASK_NAME = "续火花"

    def __init__(self, api, parent=None):
        super().__init__(parent)
        self.api = api
        self._loaded = False
        self._login_pending = False
        self._poll_at = 0.0
        self._polling = False
        self._batch_busy = False
        self._browser_busy = False
        self._send_running = False
        self._checkin_pending = False
        self._checkin_launch = {}
        self._risk_paused = None
        self._risk_loading = False
        self._risk_resuming = False
        self._active_account_id = None
        self._accounts_state_loaded = False
        self._tasks_state_loaded = False
        self._accounts_info = []
        self._task_ids = []
        self._selection_customized = False
        self._tasks_filling = False
        layout = _page_layout(self)
        self.task_switch = TaskSwitchBar("spark", "spark", self)
        layout.insertWidget(0, self.task_switch)
        account_box = _Card("账号与登录")
        account_row = QHBoxLayout()
        account_row.setSpacing(8)
        self.accounts = QComboBox()
        self.accounts.setMinimumWidth(80)
        self.accounts.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.accounts.setMinimumContentsLength(10)
        account_row.addWidget(self.accounts, 1)
        self.switch_button = _button("切换账号", self.switch_account, account_row)
        _menu_button(account_row, [("刷新账号", self.refresh), ("新增账号", self.add_account),
            ("修改备注", self.rename_account), ("检查登录", self.check_login),
            ("取消登录", self.cancel_login), (None, None), ("删除账号", self.delete_account)])
        self.init_button = _button("初始化浏览器", self.initialize_browser, account_row)
        self.login_button = _button("登录账号", self.login, account_row, "primary")
        account_box.box.addLayout(account_row)
        self.status = _label("选择账号后登录，再添加每日消息任务。")
        account_box.box.addWidget(self.status)
        risk_row = QHBoxLayout()
        self.risk_status = _label("自动任务暂停状态尚未读取。")
        self.risk_status.setTextFormat(Qt.TextFormat.PlainText)
        risk_row.addWidget(self.risk_status, 1)
        self.resume_button = _button("恢复自动任务", self.resume_risk, risk_row)
        self.resume_button.setEnabled(False)
        self.resume_button.setToolTip("清除暂停和连续失败计数，定时任务按原计划运行；本次未执行项不会自动补发。")
        account_box.box.addLayout(risk_row)
        layout.addWidget(account_box)
        self.content_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.content_splitter.setChildrenCollapsible(False)
        self.tabs = QTabWidget()
        self.tabs.setMinimumWidth(0)
        self.content_splitter.addWidget(self.tabs)
        layout.addWidget(self.content_splitter, 1)

        task_page = QWidget()
        task_layout = _page_layout(task_page, 12)
        task_actions = QHBoxLayout()
        self.task_count = _label("暂无任务")
        task_actions.addWidget(self.task_count)
        task_actions.addStretch()
        _menu_button(task_actions, [("停止本次发送", self.stop_sending), ("删除所选任务", self.delete_task)])
        self.run_button = _button("执行所选", self.run_task, task_actions)
        _button("添加任务", lambda: self.tabs.setCurrentWidget(self.add_page), task_actions, "primary")
        task_layout.addLayout(task_actions)
        task_selection = QHBoxLayout()
        _button("全选", lambda: self.select_tasks("all"), task_selection)
        _button("反选", lambda: self.select_tasks("invert"), task_selection)
        _button("清空", lambda: self.select_tasks("none"), task_selection)
        self.task_selected_count = _label("已选 0 项")
        task_selection.addWidget(self.task_selected_count)
        task_selection.addStretch()
        task_layout.addLayout(task_selection)
        self.tasks = QTreeWidget()
        self.tasks.setHeaderLabels(["好友", "时间", "消息", "类型", "上次结果", "下次执行"])
        self.tasks.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
        self.tasks.itemSelectionChanged.connect(self._on_task_selection_changed)
        self.tasks.header().setStretchLastSection(False)
        self.tasks.header().setMinimumSectionSize(50)
        for column, width in enumerate((100, 65, 140, 70, 110, 135)):
            self.tasks.setColumnWidth(column, width)
        self.tasks.header().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.task_stack = _empty_stack(self.tasks, "还没有定时任务\n登录账号后，点「添加任务」设置好友和发送时间。")
        task_layout.addWidget(self.task_stack, 1)
        self.tabs.addTab(task_page, "定时任务")

        self.add_page = QWidget()
        add_page_layout = _page_layout(self.add_page, 12)
        add_scroll = QScrollArea()
        add_scroll.setWidgetResizable(True)
        add_page_layout.addWidget(add_scroll, 1)
        add_content = QWidget()
        add_layout = _page_layout(add_content, 12)
        add_group = _Card("添加每日消息")
        add_form = QFormLayout()
        add_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        add_form.setSpacing(8)
        self.friend = QComboBox()
        self.friend.setEditable(True)
        self.friend.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.friend.setPlaceholderText("好友昵称")
        friend_completer = QCompleter(self.friend.model(), self.friend)
        friend_completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        friend_completer.setFilterMode(Qt.MatchFlag.MatchContains)
        friend_completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.friend.setCompleter(friend_completer)
        add_form.addRow("发送给", self.friend)
        target_row = QHBoxLayout()
        self.use_selected_friends = QCheckBox("用所选好友")
        self.use_selected_friends.toggled.connect(self._update_friend_selection)
        target_row.addWidget(self.use_selected_friends)
        self.friend_targets_summary = _label("尚未勾选好友")
        target_row.addWidget(self.friend_targets_summary, 1)
        _button("选择好友", lambda: self.tabs.setCurrentWidget(self.friend_page), target_row)
        add_form.addRow(target_row)
        self.task_time = QTimeEdit(QTime(22, 0))
        self.task_time.setDisplayFormat("HH:mm")
        add_form.addRow("每天时间", self.task_time)
        self.message = QPlainTextEdit()
        self.message.setFixedHeight(80)
        self.message.setPlaceholderText("输入要发送给好友的消息")
        add_form.addRow("消息", self.message)
        self.send_type = QComboBox()
        for label, value in (("文字", "text"), ("表情包", "sticker"), ("文字与表情包", "both")):
            self.send_type.addItem(label, value)
        add_form.addRow("发送类型", self.send_type)
        self.sticker = QLineEdit()
        self.sticker.setPlaceholderText("发送表情包时填写")
        add_form.addRow("表情地址", self.sticker)
        add_group.box.addLayout(add_form)
        add_actions = QHBoxLayout()
        add_actions.addStretch()
        self.add_button = _button("添加任务", self.add_task, add_actions, "primary")
        add_page_layout.addLayout(add_actions)
        add_layout.addWidget(add_group)
        add_layout.addStretch()
        add_scroll.setWidget(add_content)
        self.tabs.addTab(self.add_page, "添加任务")

        self.friend_page = QWidget()
        friend_layout = _page_layout(self.friend_page, 12)
        friend_actions = QHBoxLayout()
        self.friend_count = _label("尚未加载好友")
        friend_actions.addWidget(self.friend_count)
        friend_actions.addStretch()
        _menu_button(friend_actions, [("重新获取好友", lambda: self.refresh_friends(True))])
        _button("加载好友", self.refresh_friends, friend_actions)
        _button("用所选好友", self.use_friend_selection, friend_actions, "primary")
        friend_layout.addLayout(friend_actions)
        friend_search_row = QHBoxLayout()
        self.friend_search = QLineEdit()
        self.friend_search.setPlaceholderText("搜索好友昵称或账号标识...")
        self.friend_search.setClearButtonEnabled(True)
        self.friend_search.textChanged.connect(self._filter_friends)
        friend_search_row.addWidget(self.friend_search, 1)
        friend_layout.addLayout(friend_search_row)
        friend_selection = QHBoxLayout()
        _button("全选", lambda: self.select_friends("all"), friend_selection)
        _button("反选", lambda: self.select_friends("invert"), friend_selection)
        _button("清空", lambda: self.select_friends("none"), friend_selection)
        self.friend_selected_count = _label("已选 0 位")
        friend_selection.addWidget(self.friend_selected_count)
        friend_selection.addStretch()
        friend_layout.addLayout(friend_selection)
        self.friends = _FriendsTable()
        self.friends.itemChanged.connect(self._update_friend_selection)
        self.friend_stack = _empty_stack(self.friends, "还没有好友记录\n请先登录抖音账号，再点「加载好友」。")
        friend_layout.addWidget(self.friend_stack, 1)
        self.tabs.addTab(self.friend_page, "好友")
        self.result = _ResultView("暂无执行记录，任务运行后可在这里查看进度。")
        self.result.setMinimumWidth(0)
        self.content_splitter.addWidget(self.result)
        self.content_splitter.setStretchFactor(0, 3)
        self.content_splitter.setStretchFactor(1, 2)
        self.content_splitter.setSizes([570, 380])
        self._update_task_selection()

    def on_activate(self):
        if not self._loaded:
            self._loaded = True
            self.refresh()

    def _show(self, data, refresh=False):
        self.result.show_data(data)
        value = _payload(data)
        if isinstance(value, str):
            self.status.setText(value)
        if refresh:
            self.refresh()

    def refresh(self):
        self.api.get("/spark/Api/Account/List", self._accounts_loaded)
        self.refresh_tasks()
        self.refresh_risk_status()

    def _update_risk_controls(self):
        self.resume_button.setEnabled(self._risk_paused is True and not (
            self._risk_loading or self._risk_resuming or self._browser_busy
            or self._batch_busy or self._send_running))

    def refresh_risk_status(self):
        if self._risk_loading or self._risk_resuming:
            return
        self._risk_loading = True
        self._update_risk_controls()
        self.api.get("/spark/Api/GetRiskStatus", self._risk_loaded, quiet=True,
                     error=self._risk_load_error, done=self._risk_load_finished)

    def _risk_load_finished(self):
        self._risk_loading = False
        self._update_risk_controls()

    def _risk_loaded(self, data):
        value = _payload(data)
        if not isinstance(value, dict) or not isinstance(value.get("paused"), bool):
            self._risk_load_error("暂停状态响应格式无效")
            return
        self._risk_paused = value["paused"]
        if self._risk_paused:
            reason = str(value.get("pause_reason") or value.get("last_error") or "连续发送失败")
            self.risk_status.setText("自动任务已暂停：" + reason
                                     + "\n恢复后定时任务按原计划运行；本次未执行项不会自动补发。")
        else:
            self.risk_status.setText("自动任务未暂停。")
        self._update_risk_controls()

    def _risk_load_error(self, message):
        self._risk_paused = None
        self.risk_status.setText(f"无法读取自动任务暂停状态：{message}")
        self._update_risk_controls()

    def resume_risk(self):
        self._update_risk_controls()
        if not self.resume_button.isEnabled():
            return
        self._risk_resuming = True
        self._update_risk_controls()
        self.risk_status.setText("正在恢复自动任务…")
        self.api.post("/spark/Api/ResumeRisk", self._risk_resumed,
                      error=self._risk_resume_error, done=self._risk_resume_finished)

    def _risk_resumed(self, data):
        self._risk_paused = False
        self._risk_resuming = False
        self._show({"data": "自动任务已恢复，定时任务按原计划运行；本次未执行项不会自动补发。"})
        self.risk_status.setText("自动任务已恢复，正在确认暂停状态…")
        self.refresh_risk_status()

    def _risk_resume_error(self, message):
        self.risk_status.setText(f"恢复自动任务失败：{message}")

    def _risk_resume_finished(self):
        self._risk_resuming = False
        self._update_risk_controls()

    def _accounts_loaded(self, data):
        value = _payload(data)
        if not isinstance(value, dict):
            self._show(data)
            return
        accounts = value.get("accounts") if isinstance(value.get("accounts"), list) else []
        self._accounts_info = [row for row in accounts if isinstance(row, dict)]
        self._accounts_state_loaded = True
        selected = self.accounts.currentData() or value.get("active_id")
        active_id = value.get("active_id")
        account_changed = self._active_account_id is not None and active_id != self._active_account_id
        if account_changed:
            self._selection_customized = False
            self.tasks.clearSelection()
            self.friends.clear()
            self.friend_search.clear()
            self.friend.clear()
            self.friend_stack.setCurrentIndex(1)
            self.friend_count.setText("账号已切换，请重新加载好友")
            self._update_friend_selection()
        self._active_account_id = active_id
        self.accounts.clear()
        for account in value.get("accounts", []):
            label = account.get("name") or account.get("id", "")
            if account.get("nickname"):
                label += " · " + account["nickname"]
            if account.get("is_active"):
                label += "（当前）"
            self.accounts.addItem(label, account.get("id"))
        index = self.accounts.findData(selected)
        if index >= 0:
            self.accounts.setCurrentIndex(index)
        self._login_pending = bool(value.get("login_pending"))
        self.accounts.setEnabled(self.accounts.count() > 0)
        if not self.accounts.count():
            self.status.setText("还没有账号，从「更多 → 新增账号」开始。")
        self.accounts.setToolTip(self.accounts.currentText())
        if account_changed:
            self.refresh_tasks()

    def _require_active_account(self):
        if self._active_account_id and self.accounts.currentData() != self._active_account_id:
            QMessageBox.information(self, "切换账号", "请先切换到所选账号，再操作它的好友和任务。")
            return False
        return True

    def _set_browser_busy(self, busy):
        self._browser_busy = busy
        busy = busy or self._batch_busy or self._send_running
        for button in (self.init_button, self.login_button, self.switch_button):
            button.setEnabled(not busy)
        self.accounts.setEnabled(not busy and self.accounts.count() > 0)
        self._update_risk_controls()

    def _browser_error(self, message):
        self._login_pending = False
        self.status.setText(str(message))
        self.result.show_data({"data": str(message)})

    def initialize_browser(self):
        account_id = self._account_id()
        if not account_id or self._browser_busy or self._batch_busy or self._send_running:
            return
        self._set_browser_busy(True)
        self.status.setText("正在初始化浏览器并恢复此账号的登录态，请稍候…")
        self.api.get("/spark/Api/Init", self._browser_ready, params={"account_id": account_id},
                     error=self._browser_error, done=lambda: self._set_browser_busy(False))

    def _browser_ready(self, data):
        self._show(data)
        self.refresh()

    def _login_started(self, data):
        self._show(data)
        self.check_login()
        self.api.get("/spark/Api/Account/List", self._accounts_loaded)

    def _account_id(self):
        account_id = self.accounts.currentData()
        if not account_id:
            QMessageBox.information(self, "账号", "请先新增或选择账号。")
        return account_id

    def add_account(self):
        name, accepted = QInputDialog.getText(self, "新增账号", "账号备注名")
        if accepted and name.strip():
            self.api.post("/spark/Api/Account/Add", lambda data: self._show(data, True), body={"name": name.strip()})

    def rename_account(self):
        account_id = self._account_id()
        if not account_id:
            return
        name, accepted = QInputDialog.getText(self, "修改账号备注", "新备注名")
        if accepted and name.strip():
            self.api.get("/spark/Api/Account/Rename", lambda data: self._show(data, True), params={"account_id": account_id, "name": name.strip()})

    def delete_account(self):
        account_id = self._account_id()
        if account_id and _confirm(self, "删除账号", "删除所选账号及其 Cookie、定时任务、分组、好友缓存和浏览器数据？此操作无法撤销。"):
            self.api.get("/spark/Api/Account/Remove", lambda data: self._show(data, True), params={"account_id": account_id})

    def switch_account(self):
        account_id = self._account_id()
        if account_id and not self._browser_busy and not self._batch_busy and not self._send_running:
            self._set_browser_busy(True)
            self.status.setText("正在切换账号并初始化浏览器，请稍候…")
            self.api.get("/spark/Api/Account/Switch", self._browser_ready, params={"account_id": account_id},
                         error=self._browser_error, done=lambda: self._set_browser_busy(False))

    def login(self):
        account_id = self._account_id()
        if account_id and not self._browser_busy and not self._batch_busy and not self._send_running:
            self._set_browser_busy(True)
            self._login_pending = True
            self.status.setText("正在打开登录浏览器，请在窗口中完成登录。")
            self.api.post("/spark/Api/Account/BrowserLogin", self._login_started, body={"account_id": account_id},
                          error=self._browser_error, done=lambda: self._set_browser_busy(False))

    def cancel_login(self):
        self._login_pending = False
        self.api.post("/spark/Api/Account/CancelLogin", self._show)

    def check_login(self):
        self.api.get("/spark/Api/Account/LoginState", self._login_loaded)

    def _login_loaded(self, data):
        value = _payload(data)
        if isinstance(value, dict):
            self._login_pending = value.get("status") == "waiting"
            if value.get("logged_in"):
                self.status.setText("抖音账号已登录，登录态已保存。")
            elif value.get("message"):
                self.status.setText(str(value["message"]))
            elif self._login_pending:
                self.status.setText("浏览器已打开，请在窗口中完成登录。")
        self.result.show_data(data)

    def refresh_tasks(self):
        self.api.get("/spark/Time/getlist", self._tasks_loaded)

    def _tasks_loaded(self, data):
        value = _payload(data)
        if not isinstance(value, dict):
            return
        selected_ids = set(self._selected_tasks(False))
        tasks = value.get("tasks") if isinstance(value.get("tasks"), list) else []
        self._tasks_state_loaded = True
        self._task_ids = [str(task.get("task_id")) for task in tasks
                          if isinstance(task, dict) and task.get("task_id")]
        self._tasks_filling = True
        blocked = self.tasks.blockSignals(True)
        self.tasks.clear()
        for task in tasks:
            if not isinstance(task, dict):
                continue
            item = QTreeWidgetItem([str(task.get(key) or "") for key in
                                  ("name", "time", "msg", "send_type", "last_result", "next_run")])
            item.setText(3, {"text": "文字", "sticker": "表情包", "both": "文字+表情"}.get(task.get("send_type"), "文字"))
            item.setData(0, Qt.ItemDataRole.UserRole, task.get("task_id"))
            self.tasks.addTopLevelItem(item)
            for column in range(6):
                item.setToolTip(column, item.text(column))
            # 续火花默认全选：用户没有手动改过勾选时，加载后默认选中全部任务。
            if not self._selection_customized or task.get("task_id") in selected_ids:
                item.setSelected(True)
        self.tasks.blockSignals(blocked)
        self._tasks_filling = False
        count = self.tasks.topLevelItemCount()
        self.task_stack.setCurrentIndex(0 if count else 1)
        self.task_count.setText(f"共 {count} 个每日任务" if count else "暂无任务")
        self._update_task_selection()

    def _on_task_selection_changed(self):
        if not self._tasks_filling:
            self._selection_customized = True
        self._update_task_selection()

    def _selected_tasks(self, notify=True):
        selected = [self.tasks.topLevelItem(index).data(0, Qt.ItemDataRole.UserRole)
                    for index in range(self.tasks.topLevelItemCount())
                    if self.tasks.topLevelItem(index).isSelected()]
        selected = [task_id for task_id in selected if task_id]
        if not selected and notify:
            QMessageBox.information(self, "定时任务", "请先选择一个或多个任务。")
        return selected

    def _update_task_selection(self):
        count = len(self._selected_tasks(False))
        self.task_selected_count.setText(f"已选 {count} 项")
        self.run_button.setEnabled(bool(count) and not self._batch_busy and not self._send_running
                                  and not self._browser_busy and not self._checkin_pending)

    def select_tasks(self, mode):
        self._selection_customized = True
        for index in range(self.tasks.topLevelItemCount()):
            item = self.tasks.topLevelItem(index)
            item.setSelected(mode == "all" or (mode == "invert" and not item.isSelected()))
        self._update_task_selection()

    # ---- 侧栏「一键签到」约定 ----
    def batch_enabled(self) -> bool:
        return bool(self.task_switch.isChecked()) if self.task_switch is not None else True

    def prepare_checkin(self):
        self._loaded = True
        self.refresh()

    def _spark_configured(self) -> bool:
        active = next((row for row in self._accounts_info
                       if str(row.get("id") or "") == str(self._active_account_id or "")), None)
        return bool(active and active.get("has_cookies")) and bool(self._task_ids)

    def checkin_state(self) -> str:
        if not (self._accounts_state_loaded and self._tasks_state_loaded):
            return "loading"
        return "ready" if self._spark_configured() else "unconfigured"

    def checkin_busy(self) -> bool:
        return bool(self._send_running or self._batch_busy or self._checkin_pending)

    def checkin_tasks(self):
        return [CheckinTask("spark", "spark", self.SPARK_TASK_NAME,
                            self.checkin_state(), self.checkin_busy(), background_safe=False)]

    def checkin_start_status(self, keys):
        state = dict(self._checkin_launch) if self._checkin_launch else {}
        return {str(key): dict(state) for key in keys}

    def start_checkin(self, keys):
        """侧栏一键签到：先打开浏览器，浏览器就绪后再全选提交全部续期任务。"""
        if "spark" not in keys:
            return {"started": []}
        if self._checkin_pending:
            return {"started": []}
        if not self._spark_configured() or self._browser_busy or self._batch_busy or self._send_running:
            self._checkin_launch = {"state": "failed", "error": "当前无法启动续期，请稍后重试"}
            return {"started": []}
        account_id = str(self._active_account_id or "")
        task_ids = list(self._task_ids)
        if not account_id or not task_ids:
            self._checkin_launch = {"state": "failed", "error": "没有可执行的续火花任务"}
            return {"started": []}
        self._checkin_pending = True
        self._checkin_launch = {"state": "pending", "error": ""}
        self._set_browser_busy(True)
        self._update_task_selection()
        self.status.setText("一键签到：正在打开浏览器，就绪后开始全部续期…")
        try:
            self.api.get("/spark/Api/Init", self._checkin_browser_ready,
                         params={"account_id": account_id}, quiet=True,
                         error=self._checkin_browser_error,
                         done=lambda: self._set_browser_busy(False))
        except Exception as exc:  # noqa: BLE001
            self._checkin_browser_error(str(exc))
            return {"started": []}
        return {"started": [], "pending": ["spark"]}

    def _checkin_browser_ready(self, data):
        if not self._checkin_pending:
            return
        value = _payload(data)
        if not isinstance(data, dict) or data.get("initialized") is not True:
            self._checkin_browser_error(str(value or "浏览器初始化未完成"))
            return
        if data.get("logged_in") is not True:
            self._checkin_browser_error("浏览器已打开，但抖音账号尚未登录，请先在火花续期页登录账号")
            return
        self._show(data)
        self.refresh()
        task_ids = list(self._task_ids)
        if not task_ids:
            self._checkin_browser_error("没有可执行的续火花任务")
            return
        self.select_tasks("all")
        self._send_running = True
        self._set_browser_busy(self._browser_busy)
        self._update_task_selection()
        self.status.setText("一键签到：浏览器已打开，正在开始全部续期…")
        try:
            self.api.post("/spark/Time/runBatch", self._checkin_batch_started,
                          body={"task_ids": task_ids}, quiet=True, error=self._checkin_batch_error)
        except Exception as exc:  # noqa: BLE001
            self._checkin_batch_error(str(exc))

    def _checkin_browser_error(self, message):
        reason = str(message or "浏览器初始化失败")
        self._checkin_pending = False
        self._checkin_launch = {"state": "failed", "error": reason}
        self._set_browser_busy(False)
        self._update_task_selection()
        self._browser_error("一键签到启动失败：" + reason)

    def _checkin_batch_started(self, data):
        self._checkin_pending = False
        self._checkin_launch = {"state": "started", "error": ""}
        self._batch_started(data)

    def _checkin_batch_error(self, message):
        reason = str(message or "启动失败")
        self._checkin_pending = False
        self._checkin_launch = {"state": "failed", "error": reason}
        self._send_error(reason)
        self.status.setText("一键签到启动失败：" + reason)

    def select_friends(self, mode):
        self.friends.choose(mode)
        self._update_friend_selection()

    def _filter_friends(self, *_args):
        keyword = self.friend_search.text().strip()
        visible = self.friends.filter_rows(keyword)
        total = self.friends.topLevelItemCount()
        if total:
            self.friend_count.setText(
                f"筛选到 {visible} / 共 {total} 位好友" if keyword else f"共 {total} 位好友")

    def _update_friend_selection(self, *_args):
        count = len(self.friends.checked_rows())
        self.friend_selected_count.setText(f"已选 {count} 位")
        self.friend_targets_summary.setText(f"已勾选 {count} 位好友" if count else "尚未勾选好友")
        self.friend.setEnabled(not self.use_selected_friends.isChecked())

    def use_friend_selection(self):
        if not self.friends.checked_rows():
            QMessageBox.information(self, "好友", "请先勾选一个或多个好友。")
            return
        self.use_selected_friends.setChecked(True)
        self.tabs.setCurrentWidget(self.add_page)

    def _mutate_each(self, path, entries, action):
        """Keep browser mutations sequential and report partial failures."""
        self._batch_busy = True
        self._set_browser_busy(self._browser_busy)
        self.add_button.setEnabled(False)
        self._update_task_selection()
        pending = list(entries)
        results = []

        def step():
            if not pending:
                self._batch_busy = False
                self._set_browser_busy(self._browser_busy)
                self.add_button.setEnabled(True)
                self._update_task_selection()
                ok = sum(result["ok"] for result in results)
                summary = f"{action}完成：成功 {ok} 项，失败 {len(results) - ok} 项"
                self.status.setText(summary)
                self.result.show_data({"data": {"message": summary, "results": results}})
                self.refresh_tasks()
                return
            label, params = pending.pop(0)
            self.status.setText(f"正在{action}：{label}（剩余 {len(pending)} 项）")

            def finish(ok, detail):
                results.append({"name": label, "ok": ok, "message": str(detail)})
                QTimer.singleShot(0, step)

            self.api.get(path, lambda data: finish(True, _payload(data)), params=params,
                         quiet=True, error=lambda message: finish(False, message))
        step()

    def run_task(self):
        if (self._batch_busy or self._send_running or self._browser_busy
                or self._checkin_pending or not self._require_active_account()):
            return
        task_ids = self._selected_tasks()
        if task_ids and _confirm(self, "立即发送", f"立即执行所选 {len(task_ids)} 项任务并向好友发送消息？"):
            self._send_running = True
            self._set_browser_busy(self._browser_busy)
            self._update_task_selection()
            self.api.post("/spark/Time/runBatch", self._batch_started, body={"task_ids": task_ids}, error=self._send_error)

    def _send_error(self, message):
        self._send_running = False
        self._set_browser_busy(self._browser_busy)
        self._update_task_selection()
        self._show({"data": str(message)})
        self.refresh_risk_status()

    def _batch_started(self, data):
        self._send_running = True
        self._set_browser_busy(self._browser_busy)
        self._update_task_selection()
        self._show(data)
        self.result.tabs.setCurrentWidget(self.result.summary)

    def stop_sending(self):
        self.api.post("/spark/Time/batchCancel", self._show)

    def _progress_loaded(self, data):
        value = _payload(data)
        if isinstance(value, dict):
            was_running = self._send_running
            self._send_running = bool(value.get("running"))
            self._set_browser_busy(self._browser_busy)
            self._update_task_selection()
            if was_running and not self._send_running:
                self.refresh_tasks()
                self.refresh_risk_status()
        self.result.show_data(data)

    def delete_task(self):
        if self._batch_busy or self._send_running or not self._require_active_account():
            return
        task_ids = self._selected_tasks()
        if task_ids and _confirm(self, "删除定时任务", f"删除所选 {len(task_ids)} 项定时消息任务？"):
            self._mutate_each("/spark/Time/del", [(task_id, {"task_id": task_id}) for task_id in task_ids], "删除任务")

    def add_task(self):
        if self._batch_busy or self._send_running or not self._require_active_account():
            return
        name = self.friend.currentText().strip()
        targets = [row["name"] for row in self.friends.checked_rows()] if self.use_selected_friends.isChecked() else [name]
        targets = list(dict.fromkeys(target for target in targets if target))
        message = self.message.toPlainText()
        kind = self.send_type.currentData()
        sticker = self.sticker.text().strip()
        if not targets or (kind in ("text", "both") and not message.strip()):
            QMessageBox.information(self, "添加任务", "请填写好友与消息正文。")
            return
        if kind in ("sticker", "both") and not sticker:
            QMessageBox.information(self, "添加任务", "请填写表情包地址。")
            return
        target_label = f"「{targets[0]}」" if len(targets) == 1 else f"所选 {len(targets)} 位好友"
        if not _confirm(self, "添加每日消息", f"每天 {self.task_time.time().toString('HH:mm')} 向{target_label}发送所填内容，确定添加？"):
            return
        params = {"name": name, "time": self.task_time.time().toString("HH:mm"), "text": message, "send_type": kind}
        if sticker:
            params["sticker_src"] = sticker
        self._mutate_each("/spark/Time/add", [(target, dict(params, name=target)) for target in targets], "添加任务")

    def refresh_friends(self, force=False):
        if not self._require_active_account():
            return
        self.api.get("/spark/Api/GetFriendsList", self._friends_loaded, params={"force": 1 if force else 0})

    def _friends_loaded(self, data):
        self.friends.show_data(data)
        count = self.friends.topLevelItemCount()
        self.friend_stack.setCurrentIndex(0 if count else 1)
        self._filter_friends()
        if not count:
            self.friend_count.setText("暂无好友，请确认已登录后重试。")
        value = _payload(data)
        friends = value.get("list", {}) if isinstance(value, dict) else {}
        current = self.friend.currentText()
        self.friend.clear()
        if isinstance(friends, dict):
            self.friend.addItems(list(friends))
        elif isinstance(friends, list):
            self.friend.addItems([str(item.get("name") or item.get("username") or "") for item in friends if isinstance(item, dict)])
        self.friend.setCurrentText(current)
        self._update_friend_selection()

    def poll(self):
        if not self._loaded or self._polling or time.monotonic() - self._poll_at < 4:
            return
        self._poll_at = time.monotonic()
        self._polling = True
        # 这里只读任务进度；不刷新好友，不启动浏览器，不触发发送。
        self.api.get("/spark/Time/progress", self._progress_loaded, quiet=True,
                     done=lambda: setattr(self, "_polling", False))
        self.refresh_risk_status()
        if self._login_pending:
            self.api.get("/spark/Api/Account/LoginState", self._login_loaded, quiet=True)


class StarskyPage(QWidget):
    def __init__(self, api, parent=None):
        super().__init__(parent)
        self.api = api
        self._loaded = False
        self._running = False
        self._mode = "api"
        self._polling = False
        self._poll_at = 0.0
        self._state_loaded = False
        self._checkin_starting = False
        self._accounts_info = {}
        self._exe_exists = False
        layout = _page_layout(self, 0)
        self.task_switch = TaskSwitchBar("starsky", "starsky", self)
        layout.insertWidget(0, self.task_switch)
        tabs = QTabWidget()
        self.tabs = tabs
        tabs.setMinimumWidth(0)
        overview = QWidget()
        overview_layout = _page_layout(overview, 12)
        accounts_box = _Card("后台签到账号")
        self.account_combo = QComboBox()
        self.account_combo.addItem("使用 StarSky 客户端当前登录账号", "")
        self.account_combo.setToolTip("后台签到使用所选账号；窗口点击模式始终使用客户端当前登录账号。")
        accounts_row = QHBoxLayout()
        accounts_row.addWidget(self.account_combo, 1)
        _button("导入当前账号", self.import_account, accounts_row)
        _button("使用所选账号", self.activate_account, accounts_row, "primary")
        _menu_button(accounts_row, [("重命名", self.rename_account), ("删除", self.delete_account)])
        accounts_box.box.addLayout(accounts_row)
        self.account_hint = _label("后台签到会使用所选账号。窗口点击模式继续使用 StarSky 客户端当前登录账号。")
        accounts_box.box.addWidget(self.account_hint)
        layout.addWidget(accounts_box)
        self.content_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.content_splitter.setChildrenCollapsible(False)
        self.content_splitter.addWidget(tabs)
        layout.addWidget(self.content_splitter, 1)
        status_card = _Card("签到状态")
        self.status = _label("尚未读取状态，点「刷新状态」检查。")
        status_card.box.addWidget(self.status)
        actions = QHBoxLayout()
        actions.addStretch()
        _menu_button(actions, [("停止签到", self.stop)])
        _button("刷新状态", self.refresh, actions)
        self.run_button = _button("立即签到", self.run, actions, "primary")
        self.run_button.setEnabled(False)
        status_card.box.addLayout(actions)
        overview_layout.addWidget(status_card)
        schedule_box = _Card("每日自动签到")
        self.schedule_status = _label("未启用每日自动签到。")
        schedule_box.box.addWidget(self.schedule_status)
        self.schedule_enabled = QCheckBox("启用每日自动签到")
        self.schedule_enabled.setChecked(False)
        self.schedule_enabled.setToolTip("开启并保存会按设定时间创建或更新 Windows 每日计划任务；关闭并保存会停用计划任务但保留设置。")
        schedule_box.box.addWidget(self.schedule_enabled)
        schedule_row = QHBoxLayout()
        self.schedule_time = QTimeEdit(QTime(9, 30))
        self.schedule_time.setDisplayFormat("HH:mm")
        schedule_row.addWidget(self.schedule_time)
        schedule_row.addStretch()
        _menu_button(schedule_row, [("删除计划任务", self.delete_schedule)])
        self.schedule_save_button = _button("保存自动化", self.create_schedule, schedule_row, "primary")
        schedule_box.box.addLayout(schedule_row)
        schedule_hint = _label("开启并保存会创建或更新计划任务；关闭并保存会停用但保留任务，可随时重新启用。创建、启停或删除计划任务可能请求管理员授权。")
        schedule_box.box.addWidget(schedule_hint)
        overview_layout.addWidget(schedule_box)
        overview_layout.addStretch()
        self.result = _ResultView("暂无签到日志，执行签到后可在这里查看结果。")
        self.result.setMinimumWidth(0)
        self.content_splitter.addWidget(self.result)
        self.content_splitter.setStretchFactor(0, 3)
        self.content_splitter.setStretchFactor(1, 2)
        self.content_splitter.setSizes([570, 380])
        tabs.addTab(overview, "签到")

        settings_scroll = QScrollArea()
        settings_scroll.setWidgetResizable(True)
        settings = QWidget()
        settings_layout = _page_layout(settings, 12)
        config_box = _Card("运行设置")
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setSpacing(8)
        self.mode = QComboBox()
        self.mode.addItem("本地账户后台签到", "api")
        self.mode.addItem("窗口点击签到", "desktop")
        form.addRow("签到方式", self.mode)
        self.executable = QLineEdit()
        self.executable.setPlaceholderText("StarSky.exe 完整路径，留空自动查找")
        form.addRow("软件路径", self.executable)
        self.auto_start = QCheckBox("未运行时自动打开 StarSky")
        self.auto_start.setChecked(True)
        form.addRow(self.auto_start)
        self.wait = QSpinBox()
        self.wait.setRange(5, 300)
        self.wait.setSuffix(" 秒")
        self.wait.setValue(30)
        form.addRow("等待时间", self.wait)
        self.close_after = QCheckBox("签到成功后关闭软件")
        self.close_after.setChecked(True)
        form.addRow(self.close_after)
        config_box.box.addLayout(form)
        save_row = QHBoxLayout()
        save_row.addStretch()
        _button("保存设置", self.save, save_row, "primary")
        config_box.box.addLayout(save_row)
        settings_layout.addWidget(config_box)
        self.mode_help = _label("")
        settings_layout.addWidget(self.mode_help)
        self.mode.currentIndexChanged.connect(self._update_mode_help)
        self._update_mode_help()
        settings_layout.addStretch()
        settings_scroll.setWidget(settings)
        tabs.addTab(settings_scroll, "设置")

    def _update_mode_help(self):
        desktop = self.mode.currentData() == "desktop"
        self.auto_start.setEnabled(desktop)
        self.close_after.setEnabled(desktop)
        self.mode_help.setText(
            "窗口点击会移动鼠标并可能请求管理员授权，请保持桌面解锁、StarSky 窗口可见。"
            if desktop else
            "后台签到使用上方选定的账号；未选定时读取客户端当前登录态。窗口点击模式始终使用客户端当前登录账号。登录失效时请打开客户端重新登录。"
        )

    def on_activate(self):
        if not self._loaded:
            self._loaded = True
            self.refresh()

    def refresh(self):
        self.api.get("/starsky/api/status", lambda data: self._status_loaded(data, True))

    def _update_accounts(self, data):
        data = data if isinstance(data, dict) else {}
        active_id = str(data.get("active_id") or "")
        rows = data.get("accounts") or []
        self.account_combo.blockSignals(True)
        self.account_combo.clear()
        self.account_combo.addItem("使用 StarSky 客户端当前登录账号", "")
        for row in rows:
            if isinstance(row, dict) and row.get("id"):
                self.account_combo.addItem(str(row.get("name") or "StarSky 账号"), str(row["id"]))
        self.account_combo.setCurrentIndex(max(0, self.account_combo.findData(active_id)))
        self.account_combo.blockSignals(False)
        note = "后台签到会使用所选账号。窗口点击模式继续使用 StarSky 客户端当前登录账号。"
        if data.get("error"):
            note += "\n账号列表读取失败：" + str(data["error"])
        elif not rows:
            note += "\n导入当前客户端账号后，可保存并管理多个 StarSky 账号。"
        self.account_hint.setText(note)

    def _status_loaded(self, data, load_config=False):
        data = data if isinstance(data, dict) else {}
        self._state_loaded = True
        accounts = data.get("accounts", {})
        self._accounts_info = accounts if isinstance(accounts, dict) else {}
        self._exe_exists = bool(data.get("exe_exists"))
        self._update_accounts(accounts)
        state = data.get("state", {})
        self._running = bool(state.get("running"))
        self.run_button.setEnabled(not self._running)
        config = data.get("config", {})
        self._mode = "desktop" if config.get("签到方式") == "desktop" else "api"
        task = data.get("task", {})
        label = ("正在签到，请保持 StarSky 窗口可见。" if self._mode == "desktop" else "正在后台签到，无需打开 StarSky。") if self._running else "当前没有执行中的签到。"
        if state.get("exit_code") is not None:
            label += " 上次已完成。" if state["exit_code"] == 0 else " 上次未能确认成功，请查看记录。"
        if task.get("legacy"):
            label += " 旧版计划任务需要重新保存时间。"
        if data.get("last_line"):
            label += "\n" + str(data["last_line"])
        self.status.setText(label)
        exists = bool(task.get("exists"))
        task_enabled = exists and bool(task.get("enabled", False))
        if task_enabled:
            task_info = task.get("info") or {}
            next_run = str(task_info.get("下次运行时间") or task_info.get("Next Run Time") or "").strip()
            prefix = "每日自动签到已启用（旧版计划任务，重新保存时间可迁移）。" if task.get("legacy") else "每日自动签到已启用。"
            self.schedule_status.setText(prefix + (f"下次运行：{next_run}" if next_run else ""))
        elif exists:
            suffix = " 旧版计划任务重新启用时会重建为当前版本。" if task.get("legacy") else ""
            self.schedule_status.setText("每日自动签到已停用：计划任务已保留，勾选并保存可重新启用。" + suffix)
        else:
            self.schedule_status.setText("未启用每日自动签到：勾选后点「保存自动化」创建计划任务。")
        self.schedule_enabled.setChecked(task_enabled)
        self.result.show_data(data)
        if load_config:
            self.mode.setCurrentIndex(max(0, self.mode.findData(self._mode)))
            self.executable.setText(str(config.get("软件路径", "")))
            self.auto_start.setChecked(str(config.get("自动启动", "1")) == "1")
            self.close_after.setChecked(str(config.get("签到后关闭软件", "1")) == "1")
            try:
                self.wait.setValue(int(config.get("等待超时", 30)))
            except (TypeError, ValueError):
                self.wait.setValue(30)

    def _done(self, data):
        self.result.show_data(data)
        self.api.get("/starsky/api/status", self._status_loaded)

    def import_account(self):
        self.api.post("/starsky/api/accounts/import", self._done)

    def activate_account(self):
        account_id = str(self.account_combo.currentData() or "")
        if account_id:
            self.api.post(f"/starsky/api/accounts/{account_id}/activate", self._done)
        else:
            self.api.post("/starsky/api/accounts/client-login", self._done)

    def rename_account(self):
        account_id = str(self.account_combo.currentData() or "")
        if not account_id:
            QMessageBox.information(self, "重命名账号", "请先选择已导入的 StarSky 账号。")
            return
        old_name = self.account_combo.currentText()
        name, accepted = QInputDialog.getText(self, "重命名 StarSky 账号", "账号名称", text=old_name)
        if accepted and name.strip():
            self.api.call("PATCH", f"/starsky/api/accounts/{account_id}", self._done, body={"name": name.strip()})

    def delete_account(self):
        account_id = str(self.account_combo.currentData() or "")
        if not account_id:
            QMessageBox.information(self, "删除账号", "请先选择已导入的 StarSky 账号。")
            return
        name = self.account_combo.currentText()
        if _confirm(self, "删除 StarSky 账号", f"删除已保存的「{name}」登录态？此操作不可撤销。"):
            self.api.call("DELETE", f"/starsky/api/accounts/{account_id}", self._done)

    def save(self):
        config = {"签到方式": self.mode.currentData(),
                  "软件路径": self.executable.text().strip(),
                  "自动启动": "1" if self.auto_start.isChecked() else "0",
                  "签到后关闭软件": "1" if self.close_after.isChecked() else "0",
                  "等待超时": str(self.wait.value())}
        self.api.post("/starsky/api/config", self._done, body=config)

    def run(self):
        if self._mode != "desktop" or _confirm(self, "执行 StarSky 签到", "立即打开或切到 StarSky 并点击签到？执行期间会移动鼠标，系统可能请求管理员授权。"):
            self.api.post("/starsky/api/run", self._done)

    # ---- 侧栏「一键签到」约定 ----
    def batch_enabled(self) -> bool:
        return bool(self.task_switch.isChecked()) if self.task_switch is not None else True

    def prepare_checkin(self):
        self._loaded = True
        self.refresh()

    def _starsky_configured(self) -> bool:
        accounts = self._accounts_info if isinstance(self._accounts_info, dict) else {}
        active_id = str(accounts.get("active_id") or "")
        rows = accounts.get("accounts") if isinstance(accounts.get("accounts"), list) else []
        has_account = bool(active_id) and any(isinstance(row, dict) and str(row.get("id") or "") == active_id
                                              for row in rows)
        return has_account or self._exe_exists

    def checkin_state(self) -> str:
        if not self._state_loaded:
            return "loading"
        return "ready" if self._starsky_configured() else "unconfigured"

    def checkin_busy(self) -> bool:
        return bool(self._running or self._checkin_starting)

    def checkin_tasks(self):
        return [CheckinTask("starsky", "starsky", "StarSky",
                            self.checkin_state(), self.checkin_busy(), background_safe=self._mode == "api")]

    def start_checkin(self, keys):
        """侧栏一键签到：不弹确认框直接提交 StarSky 签到。"""
        if "starsky" not in keys or not self._starsky_configured():
            return {"started": []}
        if self._running or self._checkin_starting:
            return {"started": []}
        self._checkin_starting = True
        try:
            self.api.post("/starsky/api/run", self._done, quiet=True, error=self._checkin_error,
                          done=lambda: setattr(self, "_checkin_starting", False))
        except Exception as exc:  # noqa: BLE001
            self._checkin_starting = False
            self._checkin_error(str(exc))
            return {"started": []}
        return {"started": ["starsky"]}

    def _checkin_error(self, message):
        self.status.setText("启动失败：" + str(message or "本机服务未返回原因。"))

    def stop(self):
        self.api.post("/starsky/api/stop", self._done)

    def create_schedule(self):
        enabled = self.schedule_enabled.isChecked()
        body = {"enabled": enabled}
        if enabled:
            body["time"] = self.schedule_time.time().toString("HH:mm")
        self.api.post("/starsky/api/schedule", self._done, body=body)

    def delete_schedule(self):
        if _confirm(self, "删除计划任务", "删除 StarSky 的 Windows 每日签到计划任务？"):
            self.api.call("DELETE", "/starsky/api/schedule", self._done)

    def poll(self):
        if not self._loaded or not self._running or self._polling or time.monotonic() - self._poll_at < 4:
            return
        self._poll_at = time.monotonic()
        self._polling = True
        self.api.get("/starsky/api/status", self._status_loaded, quiet=True,
                     done=lambda: setattr(self, "_polling", False))
