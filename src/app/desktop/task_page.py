"""Native task pages preserving the original overview → settings workflow."""
from __future__ import annotations

from copy import deepcopy
import json
from urllib.parse import quote

from PySide6.QtCore import QEvent, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QHBoxLayout, QMessageBox, QPushButton,
    QScrollArea, QSplitter, QTabWidget, QVBoxLayout, QWidget,
)

from .global_checkin import CheckinTask
from .widgets import JsonTree, secret
from .log_view import RuntimeLog, chronological_entries
from .task_components import (
    Card, Fold, KugouLoginDialog, MissionView, NAMES, TaskPicker,
    TaskSettingsEditor, label, overview_data,
)
from .task_switch import TaskSwitchBar


class TaskPage(QWidget):
    credentials_refreshed = Signal()

    def __init__(self, api, prefix, title, parent=None):
        super().__init__(parent)
        self.api, self.prefix, self.title = api, prefix, title
        self.initialized = self.busy = self.config_loaded = False
        self._state_loaded = False
        self._checkin_pending = False
        self.task_switch = None
        self._state_request = 0
        self._account_refresh_pending = False
        self._pending_account_operations = 0
        self.seq, self._revision = 0, 0
        self.state, self._summary = {}, {}
        self._dirty = self._was_running = False
        self._concept_sign_pending = False
        self.concept_login_button = None
        self.concept_sign_button = None
        self.bili_account_selector = None
        self._bili_accounts = []
        self._bili_managed_accounts = []
        self._bili_managed_active_id = ""
        self._login_pending = False
        self._signin_login = None
        self._xingchi_login_stage = "idle"
        self._xingchi_login_message = ""
        self._xingchi_login_request = self._xingchi_status_request = False
        self._xingchi_login_epoch = 0
        self.xingchi_login_button = self.xingchi_cancel_button = None
        self.xingchi_browser_button = self.xingchi_import_button = None
        self._xingchi_import_dialog = None
        self._xingchi_accounts, self._xingchi_account_controls = [], []
        self._xingchi_account_requests = set()
        self._dialogs = []
        self.setProperty("pageSurface", True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        if prefix == "/ai-checkin":
            self.task_switch = TaskSwitchBar("ai_checkin", "ai_checkin", self)
            layout.insertWidget(0, self.task_switch)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.status = label("读取本地设置后即可使用。", muted=True)
        toolbar.addWidget(self.status, 1)
        self.refresh_button = self.add_button(toolbar, "刷新", self.refresh_platform)
        self.save_button = self.add_button(toolbar, "保存", self.save)
        self.run_button = self.add_button(toolbar, "执行任务", self.run)
        if prefix == "/kugou":
            self.concept_login_button = self.add_button(
                toolbar, "概念版扫码登录", lambda: self.kugou_login("concept_sign"))
            self.concept_login_button.setToolTip("获取酷狗概念版登录态，供概念版每日签到使用。")
            self.concept_login_button.setEnabled(False)
            self.concept_sign_button = self.add_button(toolbar, "概念版签到", self.concept_sign)
            self.concept_sign_button.setToolTip("立即单独执行概念版每日签到；无需启用自动任务选项。")
            self.concept_sign_button.setEnabled(False)
        self.run_button.setProperty("variant", "primary")
        self.run_button.setEnabled(False)
        layout.addLayout(toolbar)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("taskTabs")
        layout.addWidget(self.tabs, 1)

        overview = QWidget()
        overview_layout = QVBoxLayout(overview)
        overview_layout.setContentsMargins(0, 12, 0, 0)
        overview_layout.setSpacing(12)
        self._overview = overview
        self._overview_layout = overview_layout
        self._compact_overview = False
        self.account_card = Card()
        self.account_name = label("账号状态", section=True)
        self.account_login = label("读取中…", muted=True)
        self.account_detail = label("", muted=True)
        self.metrics = label("")
        self.account_card.content.addWidget(self.account_name)
        self.account_card.content.addWidget(self.account_login)
        self.account_card.content.addWidget(self.account_detail)
        self.account_card.content.addWidget(self.metrics)
        overview_layout.addWidget(self.account_card)
        split = QSplitter(Qt.Orientation.Horizontal)
        self.log_splitter = split
        split.setHandleWidth(12)
        self.mission_card = Card("今日任务")
        self.missions = MissionView()
        self.mission_card.content.addWidget(self.missions, 1)
        self.overview_notice = label("状态以最近一次平台返回为准。", muted=True)
        self.mission_card.content.addWidget(self.overview_notice)
        log_card = Card("运行日志")
        self.log = RuntimeLog()
        self.log.setPlaceholderText("执行任务后，过程和结果会显示在这里。")
        self.log.setMinimumWidth(230)
        log_card.content.addWidget(self.log, 1)
        mission_column = QWidget()
        self._mission_column_layout = QVBoxLayout(mission_column)
        self._mission_column_layout.setContentsMargins(0, 0, 0, 0)
        self._mission_column_layout.setSpacing(12)
        self._mission_column_layout.addWidget(self.mission_card, 1)
        self.overview_scroll = QScrollArea()
        self.overview_scroll.setObjectName("taskOverviewScroll")
        self.overview_scroll.setWidgetResizable(True)
        self.overview_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.overview_scroll.setWidget(mission_column)
        split.addWidget(self.overview_scroll)
        split.addWidget(log_card)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([580, 360])
        overview_layout.addWidget(split, 1)
        self.tabs.addTab(overview, "概览")
        overview.installEventFilter(self)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        setting_page = QWidget()
        settings_layout = QVBoxLayout(setting_page)
        settings_layout.setContentsMargins(0, 12, 0, 0)
        settings_layout.setSpacing(12)
        self.account_settings = Card("账号与登录")
        self.account_settings.content.addWidget(label(self._login_hint(), muted=True))
        if prefix == "/bili-vip":
            account_row = QHBoxLayout()
            account_row.addWidget(label("用于大会员任务的 B站账号", muted=True))
            self.bili_account_selector = QComboBox()
            self.bili_account_selector.setObjectName("biliVipAccountSelector")
            self.bili_account_selector.setMinimumWidth(260)
            self.bili_account_selector.setToolTip(
                "选择大会员任务使用的 B站登录账号；可在账号与 Cookie 管理中添加，也可复用 B站聊天账号。")
            self.bili_account_selector.currentIndexChanged.connect(self._mark_dirty)
            account_row.addWidget(self.bili_account_selector, 1)
            self.account_settings.content.addLayout(account_row)
            self.bili_account_source_hint = label(
                "“使用当前账号”会跟随 B站聊天页的当前登录账号；指定账号后则固定使用该账号。",
                muted=True)
            self.account_settings.content.addWidget(self.bili_account_source_hint)
        self.heybox_login_form = None
        if prefix == "/heybox":
            from .heybox_login import HeyboxLoginWidget
            self.heybox_login_form = HeyboxLoginWidget(api, self)
            self.heybox_login_form.message.connect(self.status.setText)
            self.heybox_login_form.saved.connect(lambda: self.refresh(merge_login=True))
            self.account_settings.content.addWidget(self.heybox_login_form)
        login_actions = QHBoxLayout()
        login_actions.setSpacing(8)
        if prefix in ("/qq", "/netease-fans", "/kugou"):
            if prefix == "/kugou":
                self.add_button(login_actions, "App 扫码登录", self.kugou_login)
                self.add_button(login_actions, "勋章网页登录", lambda: self.action("login"))
            else:
                self.add_button(login_actions, "快捷登录", lambda: self.action("login"))
            self.add_button(login_actions, "获取登录态", lambda: self.action("login-grab", reload=True))
        elif prefix == "/signin":
            self.add_button(login_actions, "微博扫码登录", lambda: self.action("weibo-qr-login"))
            self.add_button(login_actions, "吾爱网页登录", lambda: self.action("pojie-login"))
            self.add_button(login_actions, "贴吧浏览器登录", lambda: self.action("tieba-login"))
            self.add_button(login_actions, "获取贴吧登录态", lambda: self.action("tieba-login-grab", reload=True))
        elif prefix == "/ai-checkin":
            self.xingchi_browser_button = self.add_button(login_actions, "常用浏览器登录", self.xingchi_open_browser)
            self.xingchi_import_button = self.add_button(login_actions, "导入登录账号", self.xingchi_import)
            self.xingchi_login_button = self.add_button(login_actions, "独立窗口登录", self.xingchi_login)
            self.xingchi_cancel_button = self.add_button(login_actions, "取消星驰登录", self.xingchi_cancel_login)
            self.xingchi_login_button.setEnabled(False)
            self.xingchi_cancel_button.setEnabled(False)
            self.add_button(login_actions, "预览状态", lambda: self.run(dry=True))
            self.add_button(login_actions, "续期登录态", lambda: self.action("keepalive"))
        login_actions.addStretch()
        if prefix != "/heybox":
            self.account_settings.content.addLayout(login_actions)
        if prefix == "/ai-checkin":
            self.xingchi_accounts_widget = QWidget()
            self.xingchi_accounts_layout = QVBoxLayout(self.xingchi_accounts_widget)
            self.xingchi_accounts_layout.setContentsMargins(0, 0, 0, 0)
            self.account_settings.content.addWidget(self.xingchi_accounts_widget)
            self._render_xingchi_accounts()
        self.target_checks = {}
        if prefix == "/signin":
            choices = QHBoxLayout()
            for key in ("weibo", "pojie", "tieba"):
                check = QCheckBox(NAMES[key])
                check.setChecked(True)
                self.target_checks[key] = check
                choices.addWidget(check)
            choices.addStretch()
            self.account_settings.content.addLayout(choices)
        settings_layout.addWidget(self.account_settings)
        self.settings = TaskSettingsEditor(prefix)
        self.settings.changed.connect(self._mark_dirty)
        settings_layout.addWidget(self.settings)
        self.selection = None
        if prefix == "/qq":
            from .qq_selection import QQSelection
            box = Card("要处理的勋章与任务")
            self.selection = QQSelection()
            self.selection.changed.connect(self._mark_dirty)
            box.content.addWidget(self.selection)
            settings_layout.addWidget(box)
        self.task_picker = TaskPicker(prefix) if prefix in ("/netease-fans", "/kugou") else None
        if self.task_picker:
            self.task_picker.changed.connect(self._mark_dirty)
            settings_layout.addWidget(self.task_picker)
        self.result = JsonTree()
        self.result.setMinimumHeight(180)
        details = Card()
        details.content.addWidget(Fold("查看详细响应", self.result))
        settings_layout.addWidget(details)
        settings_layout.addStretch()
        scroll.setWidget(setting_page)
        self.tabs.addTab(scroll, "设置")
        self.tabs.setCurrentIndex(0)

    def eventFilter(self, watched, event):
        if watched is getattr(self, "_overview", None) and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            # A whole-overview scroll area can hide the log's latest line below
            # the fold. Keep the log fixed on the right; only the left side
            # scrolls when nested tabs or a small window reduce available space.
            compact = watched.width() < 740 or watched.height() < 440
            if compact != self._compact_overview:
                self._compact_overview = compact
                if compact:
                    self._overview_layout.removeWidget(self.account_card)
                    self._mission_column_layout.insertWidget(0, self.account_card)
                else:
                    self._mission_column_layout.removeWidget(self.account_card)
                    self._overview_layout.insertWidget(0, self.account_card)
                self.account_card.show()
        return super().eventFilter(watched, event)

    @staticmethod
    def add_button(layout, text, callback):
        button = QPushButton(text)
        button.setProperty("variant", "secondary")
        button.clicked.connect(lambda checked=False: callback())
        layout.addWidget(button)
        return button

    def _login_hint(self):
        if self.prefix == "/ai-checkin": return "在“AI 账号与反代”中扫码添加账号，或导入桌面客户端登录态；一键签到会处理各平台已启用的账号。已有账号时，签到以账号管理中的启用状态为准；旧版登录配置仍可继续使用。"
        if self.prefix == "/bili-vip": return "在“账号与 Cookie 管理”中添加或切换 B站账号，也可复用 B站聊天账号。多个账号可分别保存和选择；手动粘贴的 Cookie 会保存到当前账号。"
        if self.prefix == "/kugou": return "App 扫码用于听歌与广告任务；勋章需另存网页登录态。两种登录态分别保留。"
        if self.prefix == "/signin": return "选择本次要签到的平台。微博、吾爱和贴吧都支持浏览器登录：贴吧点“贴吧浏览器登录”打开窗口，登录完点“获取贴吧登录态”自动保存；也可展开下方手动填写 Cookie。"
        if self.prefix == "/heybox": return "直接输入手机号接收短信并登录。仅遇到人机验证时打开验证页，通过后自动继续。"
        return "先在浏览器完成登录，再点“获取登录态”。手动 Cookie 输入默认收起。"

    def _mark_dirty(self, *args):
        self._dirty = True
        self._revision += 1
        self.status.setText("有未保存的设置。")
        if self.bili_account_selector is not None and self.config_loaded:
            self._update_bili_account_source_controls()
            self._render_overview()
        if self.task_picker:
            try:
                current = self.settings.value()
                self.task_picker.update_mode(current)
                if not self.task_picker._dirty: self.task_picker.set_state(self.state, current)
            except (ValueError, KeyError): pass

    def on_activate(self):
        self.initialized = True
        self.refresh()

    def refresh(self, *, merge_login=False):
        self._state_request += 1
        request = self._state_request
        merge_login = merge_login or self._account_refresh_pending
        received = [False]

        def loaded(state):
            if request != self._state_request:
                return
            received[0] = True
            account_refresh = self._account_refresh_pending
            self._account_refresh_pending = False
            self.loaded(state, merge_login=merge_login)
            if account_refresh:
                self.save_button.setEnabled(True)
            if merge_login:
                self.credentials_refreshed.emit()

        def finished():
            if request == self._state_request and not received[0] and self._account_refresh_pending:
                self.status.setText("当前账号读取失败，请点“刷新”后再保存或执行任务。")

        self.api.get(self.prefix + "/api/state", loaded, done=finished)

    def refresh_accounts(self):
        if self.prefix not in ("/qq", "/netease-fans", "/kugou", "/bili-vip", "/signin", "/heybox"):
            return
        self._account_refresh_pending = True
        self.status.setText("正在读取当前账号，其他任务设置会保留…")
        self.save_button.setEnabled(False)
        self.run_button.setEnabled(False)
        self._update_concept_sign_controls()
        self.refresh(merge_login=True)

    def has_pending_account_operation(self):
        return self._pending_account_operations > 0

    def _begin_account_operation(self):
        tracked = self.prefix in ("/qq", "/netease-fans", "/kugou", "/bili-vip", "/signin", "/heybox")
        if tracked:
            self._pending_account_operations += 1
        finished = False

        def finish():
            nonlocal finished
            if finished:
                return
            finished = True
            if tracked:
                self._pending_account_operations -= 1

        return finish

    def refresh_platform(self):
        if not self.config_loaded or self._account_refresh_pending or self.prefix in ("/signin", "/ai-checkin"):
            self.refresh()
            return
        self.status.setText("正在刷新平台状态…")
        succeeded = [False]
        def refreshed(data):
            succeeded[0] = True
            self._platform_refreshed(data)
        def finished():
            if not succeeded[0]: self.status.setText("刷新未完成，设置草稿已保留。")
        self.api.post(self.prefix + "/api/refresh", refreshed, body={}, done=finished)

    def _platform_refreshed(self, data):
        self.result.show_data(data)
        self.refresh()

    @staticmethod
    def _merge_credentials(draft, server):
        result = deepcopy(draft)
        for key, value in server.items():
            if isinstance(value, dict) and isinstance(result.get(key), dict):
                result[key] = TaskPage._merge_credentials(result[key], value)
            elif secret(key) or key in ("userid", "heybox_id", "platform"):
                result[key] = value
        return result

    def loaded(self, state, *, merge_login=False):
        self.state = deepcopy(state)
        self._state_loaded = True
        config = state.get("music" if self.prefix == "/qq" else "config") or {}
        xingchi_login = state.get("xingchi_login") if self.prefix == "/ai-checkin" else None
        if isinstance(xingchi_login, dict) and self._login_pending and xingchi_login.get("stage") == "success":
            merge_login = True
        if not self.config_loaded or not self._dirty:
            self.settings.set_config(config)
        elif merge_login and self.prefix != "/ai-checkin":
            self.settings.merge_login(config)
        if self.bili_account_selector is not None:
            self._set_bili_account_options(
                state.get("accounts") or [],
                str(config.get("bili_chat_account") or ""),
                preserve=self._dirty)
            managed = state.get("managed_accounts") or {}
            self._bili_managed_accounts = [dict(item) for item in managed.get("accounts", [])
                                           if isinstance(item, dict) and item.get("id")]
            self._bili_managed_active_id = str(managed.get("active_id") or "")
        self.config_loaded = True
        if self.prefix == "/ai-checkin":
            self._set_xingchi_accounts(state.get("xingchi_accounts") or [])
        if self.heybox_login_form:
            self.heybox_login_form.update_state(state)
        if self.selection: self.selection.set_state(state)
        if self.task_picker:
            try: self.task_picker.set_state(state, self.settings.value())
            except ValueError: pass
        self.result.show_data({k: v for k, v in state.items() if k not in ("config", "music")})
        self._render_overview()
        self.status.setText("任务运行中…" if state.get("running") else
                            "状态已更新，未保存的设置已保留。" if self._dirty else
                            self._finished_message(self._summary)
                            if self.prefix == "/netease-fans" and self._summary else "状态已更新。")
        self.run_button.setEnabled(not state.get("running", False))
        self._update_concept_sign_controls()
        if isinstance(xingchi_login, dict) and not self._xingchi_login_request:
            self._apply_xingchi_login(xingchi_login)
        elif self.prefix == "/ai-checkin":
            self._update_xingchi_controls()
            if self._xingchi_login_message:
                self.status.setText(self._xingchi_login_message)

    def _render_overview(self):
        data = overview_data(self.prefix, self.state, self._summary)
        if self.prefix == "/bili-vip":
            config = (self.settings.value() if self.config_loaded
                      else self.state.get("config") or {})
            source = config.get("cookie_source") or "bili_chat"
            if source == "manual":
                data["login"] = "正在使用手动填写的 Cookie"
            elif source == "account_center":
                account = next((item for item in self._bili_managed_accounts
                                if str(item.get("id") or "") == self._bili_managed_active_id), None)
                if account:
                    account_name = account.get("name") or "B站账号"
                    data["account"] = account_name
                    data["login"] = "大会员任务使用账号管理中的当前账号：" + str(account_name)
                else:
                    data["login"] = "账号管理中还没有可用于大会员任务的 B站账号。"
            else:
                selected = (self.bili_account_selector.currentData()
                            if self.bili_account_selector is not None else
                            config.get("bili_chat_account") or "")
                active_id = next((str(item.get("id") or "") for item in self._bili_accounts
                                  if item.get("active")), "")
                target_id = str(selected or active_id)
                account = next((item for item in self._bili_accounts
                                if str(item.get("id") or "") == target_id), None)
                if account:
                    account_name = (account.get("nickname") or account.get("name")
                                    or "B站账号")
                    data["account"] = account_name
                    data["login"] = ("大会员任务使用：" + str(account_name)
                                        + ("（选择尚未保存）" if self._dirty else ""))
                elif self._bili_accounts:
                    data["login"] = "所选 B站账号暂不可用，请重新选择。"
                else:
                    data["login"] = "请在“账号与 Cookie 管理”中添加 B站账号，或先登录 B站聊天账号。"
        if self.prefix == "/bili-vip":
            self._update_bili_account_source_controls()
        self.account_name.setText(str(data["account"]))
        self.account_login.setText(str(data["login"]))
        self.account_detail.setText(str(data["detail"]))
        self.metrics.setText("    ·    ".join(f"{name}  {value}" for name, value in data["metrics"]))
        self.metrics.setVisible(bool(data["metrics"]))
        self.overview_notice.setText(str(data["notice"]))
        self.missions.show_tasks(data["tasks"])

    def _set_bili_account_options(self, accounts, selected_id="", *, preserve=False):
        selector = self.bili_account_selector
        if selector is None:
            return
        self._bili_accounts = [dict(item) for item in accounts if isinstance(item, dict)
                               and item.get("id")]
        current_id = (selector.currentData() if preserve and selector.count() else selected_id)
        active = next((item for item in self._bili_accounts if item.get("active")), None)
        active_name = ((active.get("nickname") or active.get("name") or "B站账号")
                       if active else "未找到已登录账号")
        blocked = selector.blockSignals(True)
        selector.clear()
        selector.addItem(f"使用当前账号：{active_name}", "")
        for account in self._bili_accounts:
            account_id = str(account.get("id") or "")
            name = str(account.get("nickname") or account.get("name") or "B站账号")
            if account.get("uid"):
                name += f"（UID {account['uid']}）"
            if account.get("active"):
                name += " · 当前"
            selector.addItem(name, account_id)
        selected_id = str(current_id or "")
        index = selector.findData(selected_id)
        if index < 0 and selected_id:
            selector.addItem("所选账号不可用（请重新选择）", selected_id)
            index = selector.count() - 1
        selector.setCurrentIndex(index if index >= 0 else 0)
        selector.blockSignals(blocked)

    def _update_bili_account_source_controls(self):
        if self.bili_account_selector is None:
            return
        config = self.settings.value() if self.config_loaded else (self.state.get("config") or {})
        source = config.get("cookie_source") or "bili_chat"
        chat_selected = source == "bili_chat"
        self.bili_account_selector.setEnabled(chat_selected)
        self.bili_account_source_hint.setText(
            "选择 B站聊天页中的登录账号；“使用当前账号”会跟随聊天页当前账号。"
            if chat_selected else
            "当前使用账号管理中的 B站账号；要改用聊天页登录态，请在上方切换登录态来源。"
            if source == "account_center" else
            "手动粘贴的 Cookie 会保存到账号管理中的当前 B站账号；切换账号后任务会使用新账号。")

    def current_config(self):
        if self._account_refresh_pending:
            raise ValueError("当前账号仍在读取，请稍候；读取失败时请点“刷新”重试。")
        if not self.config_loaded:
            raise ValueError("设置仍在读取，请稍候。")
        config = self.settings.value()
        if self.bili_account_selector is not None and config.get("cookie_source", "bili_chat") == "bili_chat":
            config["bili_chat_account"] = str(self.bili_account_selector.currentData() or "")
        if self.selection: config = self.selection.update_config(config)
        if self.task_picker: config = self.task_picker.update_config(config)
        return config

    def save(self, after=None, on_error=None):
        try:
            config = self.current_config()
        except ValueError as exc:
            QMessageBox.warning(self, "设置需要检查", str(exc))
            return False
        revision = self._revision
        body = {"music": config} if self.prefix == "/qq" else config
        if self.prefix == "/ai-checkin":
            body = deepcopy(config)
            for key in ("xingchi_token", "xingchi_refresh_token"):
                # Background check-ins can rotate the saved fallback credentials.
                if str(config.get(key) or "").strip() == str(self.settings.config.get(key) or "").strip():
                    body.pop(key, None)
        succeeded = [False]
        finish_account_operation = self._begin_account_operation()
        self.status.setText("正在保存…")
        self.save_button.setEnabled(False)
        def saved(result):
            succeeded[0] = True
            self.state["music" if self.prefix == "/qq" else "config"] = deepcopy(config)
            if self.prefix == "/ai-checkin":
                for key in ("xingchi_token", "xingchi_refresh_token"):
                    if key in config:
                        self.settings.config[key] = config[key]
            if self._revision == revision:
                self._dirty = False
                if self.selection: self.selection.mark_saved()
                if self.task_picker: self.task_picker.mark_saved()
            self.status.setText("设置已保存。" if not self._dirty else "已保存提交时的设置，后续改动仍待保存。")
            if callable(after): after(config)
        def finished():
            finish_account_operation()
            self.save_button.setEnabled(not self._account_refresh_pending)
            if not succeeded[0]: self.status.setText("保存未完成，改动已保留，请重试。")
        self.api.post(self.prefix + "/api/save", saved, body=body, done=finished, error=on_error)
        return True

    def batch_enabled(self) -> bool:
        """一键执行 / 一键签到是否包含本任务（未挂载开关时保持旧行为：包含）。"""
        return True if self.task_switch is None else bool(self.task_switch.isChecked())

    # ---- 侧栏「一键签到」约定 ----
    def prepare_checkin(self):
        self.initialized = True
        self.refresh()

    def checkin_state(self) -> str:
        if not self._state_loaded:
            return "loading"
        config = self.state.get("config") if isinstance(self.state.get("config"), dict) else {}
        platforms = config.get("platforms") if isinstance(config.get("platforms"), dict) else {}
        return "ready" if any(bool(enabled) for enabled in platforms.values()) else "unconfigured"

    def checkin_busy(self) -> bool:
        return bool(self.state.get("running") or self._checkin_pending)

    def checkin_tasks(self):
        return [CheckinTask("ai_checkin", "ai_checkin", self.title or "AI 工具签到",
                            self.checkin_state(), self.checkin_busy())]

    def start_checkin(self, keys):
        if "ai_checkin" not in keys:
            return {"started": []}
        return {"started": ["ai_checkin"]} if self.start_checkin_run() else {"started": []}

    def start_checkin_run(self) -> bool:
        """一键签到入口：不开确认弹窗，保存当前设置并启动已启用平台。"""
        if (self.has_pending_account_operation() or self.state.get("running")
                or self._concept_sign_pending or self._checkin_pending):
            return False
        if self.prefix == "/ai-checkin" and self._login_pending:
            return False
        if not self.config_loaded:
            return False
        try:
            config = self.current_config()
        except ValueError:
            return False
        targets = [key for key, enabled in (config.get("platforms") or {}).items() if enabled]
        if not targets:
            return False
        self._checkin_pending = True

        def failed(_message):
            self._checkin_pending = False

        def saved(saved_config):
            body_targets = [key for key, enabled in (saved_config.get("platforms") or {}).items() if enabled]
            if not body_targets:
                self._checkin_pending = False
                return
            self.run_button.setEnabled(False)
            started = [False]

            def accepted(data):
                started[0] = True
                self._checkin_pending = False
                self._run_started(data)

            def finished():
                self._checkin_pending = False
                if not started[0]:
                    self.run_button.setEnabled(self.config_loaded)
                    self.status.setText("任务未启动，请检查登录状态后重试。")

            self.api.post(self.prefix + "/api/run", accepted,
                          body={"targets": body_targets, "dry": False}, done=finished)

        if not self.save(after=saved, on_error=failed):
            self._checkin_pending = False
            return False
        return True

    def run(self, dry=False):
        if self.has_pending_account_operation():
            self.status.setText("正在保存设置或启动任务，请稍候。")
            return False
        if self.state.get("running"):
            self.status.setText("任务正在执行中，请等待本轮结束。")
            return False
        if self._concept_sign_pending:
            self.status.setText("概念版签到正在执行，请稍候。")
            return False
        if self.prefix == "/ai-checkin" and self._login_pending:
            self.status.setText("星驰正在登录，请完成或取消登录后再执行签到。")
            return False
        if self.prefix == "/heybox" and not self.state.get("app_logged_in"):
            self.tabs.setCurrentIndex(1)
            self.heybox_login_form.phone.setFocus()
            self.status.setText("请先在下方输入手机号和短信验证码，登录并验证任务后再执行。")
            return False
        def saved(config):
            body = {}
            if self.prefix == "/ai-checkin":
                body = {"targets": [key for key, enabled in config.get("platforms", {}).items() if enabled], "dry": dry}
                if not body["targets"]:
                    QMessageBox.information(self, "未选择平台", "请在设置中启用至少一个平台。")
                    return
            elif self.prefix == "/signin":
                body = {"targets": [key for key, check in self.target_checks.items() if check.isChecked()]}
                if not body["targets"]:
                    QMessageBox.information(self, "未选择平台", "请在设置中选择本次要签到的平台。")
                    return
            self.run_button.setEnabled(False)
            started = [False]
            finish_account_operation = self._begin_account_operation()
            def accepted(data):
                finish_account_operation()
                started[0] = True
                self._run_started(data)
            def finished():
                finish_account_operation()
                if not started[0]:
                    self.run_button.setEnabled(self.config_loaded)
                    self.status.setText("任务未启动，请检查登录状态后重试。")
            self.api.post(self.prefix + "/api/run", accepted, body=body, done=finished)
        return self.save(after=saved)

    def _run_started(self, data):
        self.seq = 0
        self.log.clear()
        self._was_running = True
        self.state["running"] = True
        self._summary = {}
        self.status.setText("任务已启动，执行过程显示在右侧日志。")
        self.tabs.setCurrentIndex(0)
        self._update_concept_sign_controls()
        self.poll()

    def concept_sign(self):
        if self.prefix != "/kugou" or self._concept_sign_pending:
            return
        if not self.config_loaded or self._account_refresh_pending:
            self.status.setText("请先等待设置读取完成。")
            return
        if self.state.get("running"):
            self.status.setText("任务正在运行，请等它结束后再签到。")
            return
        self._concept_sign_pending = True
        self._update_concept_sign_controls()
        self.status.setText("正在执行概念版每日签到…")
        succeeded = [False]

        def signed(data):
            succeeded[0] = True
            self.result.show_data(data)
            cached = self.state.get("cached")
            if not isinstance(cached, dict):
                cached = {}
                self.state["cached"] = cached
            previous = cached.get("concept_sign") or {}
            sign_state = data.get("state") or {}
            result = data.get("result") or {}
            awards = (result.get("data") or {}).get("awards") or {}
            award_coins = awards.get("coins", sign_state.get("award_coins", previous.get("award_coins")))
            cached["concept_sign"] = {
                **previous, "signed": True, "today": sign_state.get("today") or previous.get("today") or {},
                "award_coins": award_coins,
            }
            self._render_overview()
            self.status.setText("今天已经签到过了。" if data.get("already") else "概念版每日签到成功。")

        def finished():
            self._concept_sign_pending = False
            self._update_concept_sign_controls()
            if not succeeded[0]:
                self.status.setText("概念版签到未完成，请查看错误提示后重试。")

        self.api.post(self.prefix + "/api/concept-sign", signed, body={}, done=finished)

    def _update_concept_sign_controls(self):
        if self.concept_sign_button is None:
            return
        running = bool(self.state.get("running"))
        self.concept_login_button.setEnabled(
            self.config_loaded and not self._account_refresh_pending and not running and not self._concept_sign_pending)
        self.concept_sign_button.setEnabled(
            self.config_loaded and not self._account_refresh_pending and not running and not self._concept_sign_pending)
        if self._concept_sign_pending or self._account_refresh_pending:
            self.run_button.setEnabled(False)
        elif not running:
            self.run_button.setEnabled(self.config_loaded)

    def action(self, name, reload=False):
        self.status.setText("正在处理…")
        def finished(data):
            self.action_done(data)
            if name == "login":
                self._login_pending = True
                self.status.setText("登录窗口已打开；完成后请点“获取登录态”。")
            elif name == "weibo-qr-login":
                self._login_pending = True
                self._signin_login = "weibo"
                self.status.setText("请在浏览器中扫码，成功后登录态会自动保存。")
            elif name == "tieba-login":
                self._login_pending = True
                self._signin_login = "tieba"
                self.status.setText("贴吧登录窗口已打开；在窗口里登录百度贴吧后，点“获取贴吧登录态”。")
            elif name == "tieba-login-grab":
                if data.get("stage") in ("success", "error"):
                    self._login_pending = False
                    self._signin_login = None
            if name == "refresh" or (reload and data.get("stage") in (None, "success")):
                self.refresh(merge_login=reload)
        if name == "refresh" and self.prefix in ("/ai-checkin", "/signin"):
            self.refresh()
        else:
            self.api.post(self.prefix + "/api/" + name, finished, body={})

    def action_done(self, data):
        self.result.show_data(data)
        self.status.setText(str(data.get("note") or data.get("msg") or "操作已处理。"))
        self.poll()

    def _update_xingchi_controls(self):
        if self.prefix != "/ai-checkin":
            return
        running = bool(self.state.get("running"))
        can_start = self.config_loaded and not running and not self._login_pending and not self._xingchi_login_request
        self.run_button.setEnabled(can_start)
        self.xingchi_login_button.setEnabled(can_start)
        self.xingchi_browser_button.setEnabled(can_start)
        self.xingchi_import_button.setEnabled(can_start)
        if self._xingchi_import_dialog:
            self._xingchi_import_dialog.submit_button.setEnabled(can_start)
        self.xingchi_cancel_button.setEnabled(self._login_pending and not self._xingchi_login_request)
        for account_id, control in self._xingchi_account_controls:
            control.setEnabled(can_start and account_id not in self._xingchi_account_requests)

    def _set_xingchi_accounts(self, accounts):
        self._xingchi_accounts = [{"id": str(account["id"]), "name": str(account.get("name") or "星驰账号"),
                                   "enabled": bool(account.get("enabled")),
                                   **{key: str(account[key]) for key in ("status", "message", "at") if account.get(key)}}
                                  for account in accounts if isinstance(account, dict) and account.get("id")]
        self.state["xingchi_accounts"] = deepcopy(self._xingchi_accounts)
        self._render_xingchi_accounts()

    def _render_xingchi_accounts(self):
        self._xingchi_account_controls = []
        while self.xingchi_accounts_layout.count():
            item = self.xingchi_accounts_layout.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        if not self._xingchi_accounts:
            self.xingchi_accounts_layout.addWidget(label("尚未添加星驰账号，登录一次即可自动保存；可重复添加多个账号。", muted=True))
        for account in self._xingchi_accounts:
            account_id = account["id"]
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            enabled = QCheckBox("启用")
            enabled.setObjectName("xingchi_account_enabled_" + account_id)
            enabled.setChecked(account["enabled"])
            enabled.toggled.connect(lambda checked, key=account_id: self.xingchi_account_enabled(key, checked))
            row_layout.addWidget(enabled)
            row_layout.addWidget(label(account["name"]), 1)
            status = {"success": "已签到", "already": "今日已签", "failed": "执行失败", "skipped": "已跳过"}.get(account.get("status"), "")
            details = " · ".join(text for text in (status, account.get("at"), account.get("message")) if text)
            if details:
                row_layout.addWidget(label(details, muted=True), 2)
            delete = self.add_button(row_layout, "删除", lambda key=account_id: self.xingchi_account_delete(key))
            delete.setObjectName("xingchi_account_delete_" + account_id)
            self._xingchi_account_controls.extend(((account_id, enabled), (account_id, delete)))
            self.xingchi_accounts_layout.addWidget(row)
        self._update_xingchi_controls()

    def _change_xingchi_account(self, account_id, *, enabled=None):
        if self._login_pending or self.state.get("running") or account_id in self._xingchi_account_requests:
            return
        self._xingchi_account_requests.add(account_id)
        self._update_xingchi_controls()
        succeeded = [False]
        def changed(data):
            succeeded[0] = True
            self._set_xingchi_accounts(data.get("xingchi_accounts") or [])
            self._render_overview()
            self.status.setText("星驰账号已删除。" if enabled is None else "星驰账号启用状态已保存。")
        def finished():
            self._xingchi_account_requests.discard(account_id)
            if not succeeded[0]:
                self._render_xingchi_accounts()
                self.status.setText("星驰账号更新失败，请重试。")
            self._update_xingchi_controls()
        path = self.prefix + "/api/xingchi-accounts/" + quote(account_id, safe="")
        if enabled is None:
            self.api.call("DELETE", path, changed, done=finished)
        else:
            self.api.post(path, changed, body={"enabled": bool(enabled)}, done=finished)

    def xingchi_account_enabled(self, account_id, enabled):
        self._change_xingchi_account(account_id, enabled=enabled)

    def xingchi_account_delete(self, account_id):
        self._change_xingchi_account(account_id)

    def _can_start_xingchi_login(self):
        return (self.prefix == "/ai-checkin" and self.config_loaded and not self.state.get("running")
                and not self._login_pending and not self._xingchi_login_request)

    def xingchi_open_browser(self):
        if not self._can_start_xingchi_login():
            return
        if QDesktopServices.openUrl(QUrl("https://api.xingchiapi.com/login?redirect=/dashboard")):
            self.status.setText("已在常用浏览器打开星驰官网。完成登录后，点击“导入登录账号”。")
        else:
            self.status.setText("常用浏览器未能打开，请手动访问 https://api.xingchiapi.com/login。")

    def xingchi_import(self):
        if not self._can_start_xingchi_login():
            return
        if self._xingchi_import_dialog and self._xingchi_import_dialog.isVisible():
            self._xingchi_import_dialog.raise_()
            self._xingchi_import_dialog.activateWindow()
            return
        from .xingchi_import import XingchiImportDialog
        dialog = XingchiImportDialog(self)
        dialog.submitted.connect(self.xingchi_import_credentials)
        self._xingchi_import_dialog = dialog
        self._dialogs.append(dialog)
        dialog.show()

    def xingchi_import_credentials(self, auth_token, refresh_token=""):
        if not self._can_start_xingchi_login() or not auth_token.strip():
            return
        self._start_xingchi_login(
            "xingchi-import", {"auth_token": auth_token.strip(), "refresh_token": refresh_token.strip()},
            stage="verifying", message="正在验证并导入星驰登录账号…", failure="星驰登录态导入未启动，请重试。")

    def _apply_xingchi_login(self, data, *, refresh_success=False):
        stage = str(data.get("stage") or "idle")
        was_pending = self._login_pending
        self._xingchi_login_stage = stage
        self._xingchi_login_message = str(data.get("msg") or "")
        self._login_pending = stage in ("launching", "waiting", "verifying")
        self.state["xingchi_login"] = deepcopy(data)
        self._update_xingchi_controls()
        if self._xingchi_login_message and stage != "idle":
            self.status.setText(self._xingchi_login_message)
        if refresh_success and stage == "success" and was_pending:
            self.refresh(merge_login=True)

    def xingchi_login(self):
        if not self._can_start_xingchi_login():
            return
        self._start_xingchi_login("xingchi-login", {}, stage="launching",
                                  message="正在打开星驰官方登录页面…", failure="星驰登录未启动，请重试。")

    def _start_xingchi_login(self, endpoint, body, *, stage, message, failure):
        self._xingchi_login_epoch += 1
        epoch = self._xingchi_login_epoch
        self._xingchi_login_request = True
        self._apply_xingchi_login({"stage": stage, "msg": message})
        succeeded = [False]
        def started(data):
            if epoch != self._xingchi_login_epoch:
                return
            succeeded[0] = True
            self._apply_xingchi_login(data, refresh_success=True)
        def finished():
            if epoch != self._xingchi_login_epoch:
                return
            self._xingchi_login_request = False
            if not succeeded[0]:
                self._apply_xingchi_login({"stage": "error", "msg": failure})
            self._update_xingchi_controls()
        self.api.post(self.prefix + "/api/" + endpoint, started, body=body, done=finished)

    def xingchi_cancel_login(self):
        if self.prefix != "/ai-checkin" or not self._login_pending or self._xingchi_login_request:
            return
        self._xingchi_login_epoch += 1
        epoch = self._xingchi_login_epoch
        self._xingchi_login_request = True
        self._update_xingchi_controls()
        self.status.setText("正在取消星驰登录…")
        succeeded = [False]
        def cancelled(data):
            if epoch != self._xingchi_login_epoch:
                return
            succeeded[0] = True
            self._apply_xingchi_login(data, refresh_success=True)
        def finished():
            if epoch != self._xingchi_login_epoch:
                return
            self._xingchi_login_request = False
            if not succeeded[0]:
                self.status.setText("取消请求未完成，请重试；星驰登录仍在等待。")
            self._update_xingchi_controls()
        self.api.post(self.prefix + "/api/xingchi-login/cancel", cancelled, body={}, done=finished)

    def kugou_login(self, platform=None):
        platform = platform or (self.settings.value().get("platform", "standard")
                                if self.config_loaded else "standard")
        dialog = KugouLoginDialog(self.api, platform, self)
        def login_saved():
            self.refresh_accounts()
            if platform in {"concept_sign", "concept"}:
                self.status.setText("概念版签到接口验证通过，专用登录态已保存，可以重试签到。")
        dialog.saved.connect(login_saved)
        dialog.unverified.connect(lambda message: self.status.setText(message))
        self._dialogs.append(dialog)
        dialog.show()
        dialog.start()

    def poll(self):
        if self.busy: return
        self.busy = True
        self.api.get(self.prefix + "/api/logs", self.logs_loaded,
                     params={"since": self.seq}, quiet=True,
                     done=lambda: setattr(self, "busy", False))
        if self._login_pending:
            if self.prefix == "/ai-checkin":
                if self._xingchi_status_request or self._xingchi_login_request:
                    return
                self._xingchi_status_request = True
                epoch = self._xingchi_login_epoch
                def loaded(data):
                    if epoch == self._xingchi_login_epoch:
                        self._login_loaded(data)
                self.api.get(self.prefix + "/api/xingchi-login/status", loaded, quiet=True,
                             done=lambda: setattr(self, "_xingchi_status_request", False))
            else:
                if self.prefix == "/signin":
                    path = ("/signin/api/tieba-login-status" if self._signin_login == "tieba"
                            else "/signin/api/weibo-qr-status")
                else:
                    path = self.prefix + "/api/login-status"
                self.api.get(path, self._login_loaded, quiet=True)

    def _login_loaded(self, data):
        if self.prefix == "/ai-checkin":
            self._apply_xingchi_login(data, refresh_success=True)
            return
        stage = data.get("stage")
        if data.get("msg"): self.status.setText(str(data["msg"]))
        if stage in ("success", "error", "expired"):
            self._login_pending = False
            if self.prefix == "/signin":
                self._signin_login = None
            if stage == "success": self.refresh(merge_login=True)

    def _finished_message(self, summary):
        if summary.get("error"):
            return "任务执行失败，请查看日志并处理后重试。"
        if summary.get("fail"):
            return "本次执行仍有失败项，请查看日志。"
        if self.prefix == "/netease-fans":
            if summary.get("pending"):
                return "本次执行有任务已提交，等待核验；请刷新状态。"
            if summary.get("partial"):
                return "本次执行有任务仅完成部分进度，请查看任务卡片和日志。"
        return "任务已结束，详细结果见任务卡片和日志。"

    def logs_loaded(self, data):
        new_seq = int(data.get("seq") or 0)
        restarted = new_seq < self.seq
        if restarted:
            self.seq = 0
            self.log.clear()
        previous_seq = self.seq
        entries = chronological_entries(data.get("logs", []))
        for line in entries:
            if isinstance(line, str):
                self.log.appendPlainText(line)
            else:
                line_seq = int(line.get("id") or line.get("seq") or 0)
                if line_seq and line_seq <= previous_seq:
                    continue
                stamp = line.get("time") or line.get("at") or line.get("t") or ""
                message = line.get("text") or line.get("message") or line.get("msg") or line.get("m") or json.dumps(line, ensure_ascii=False)
                self.log.appendPlainText(f"{stamp} {message}".strip())
                self.seq = max(self.seq, line_seq)
        # An old cursor sent to a restarted service can yield no rows despite
        # the new service already having logs. Fetch that history from zero.
        self.seq = 0 if restarted and not entries else max(self.seq, new_seq)
        running = bool(data.get("running", False))
        self.state["running"] = running
        self.run_button.setEnabled(not running and self.config_loaded and not self._account_refresh_pending)
        self._update_concept_sign_controls()
        if running:
            self._was_running = True
            self.status.setText("任务运行中…")
        elif data.get("done") and not self._login_pending and not (self.heybox_login_form and self.heybox_login_form.in_progress):
            summary = data.get("summary") or {}
            self.status.setText(self._finished_message(summary))
        if data.get("summary"):
            self._summary = data["summary"]
            self.result.show_data(self._summary)
            self._render_overview()
        if not running and self._was_running:
            self._was_running = False
            self.refresh()
        self._update_xingchi_controls()
