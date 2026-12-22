"""User-facing manager for platform login sessions and saved credentials."""
from __future__ import annotations

from urllib.parse import quote

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QPushButton, QScrollArea,
    QSplitter, QVBoxLayout, QWidget,
)


class AccountManagerDialog(QDialog):
    """Manage saved sign-in accounts without ever fetching secret values for display."""

    def __init__(self, api, parent=None, *, platform_id: str = ""):
        super().__init__(parent)
        self.api = api
        self._preferred_platform = str(platform_id or "")
        self.saved_changes = False
        self.platforms: list[dict] = []
        self.accounts: list[dict] = []
        self.selected_id = ""
        self._busy = False
        self._loading_accounts = False
        self._accounts_request = 0
        self.setWindowTitle("账号与 Cookie 管理")
        self.resize(900, 680)
        self.setMinimumSize(720, 520)

        outer = QVBoxLayout(self)
        intro = QLabel(
            "这里统一管理 QQ 音乐、网易云音乐、酷狗、B站大会员、微博、吾爱破解、贴吧和小黑盒的登录凭据。"
            "每个平台可保存多个账号，切换后该平台的任务使用当前账号；Cookie 和令牌保存在本机。"
            "AI、聊天、火花续期、StarSky、高德和抖音粉丝团账号，请在各自功能页管理。")
        intro.setWordWrap(True)
        intro.setProperty("role", "muted")
        outer.addWidget(intro)

        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel("平台"))
        self.platform = QComboBox()
        self.platform.currentIndexChanged.connect(self._platform_changed)
        toolbar.addWidget(self.platform, 1)
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.clicked.connect(self.refresh)
        toolbar.addWidget(self.refresh_button)
        outer.addLayout(toolbar)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.account_list = QListWidget()
        self.account_list.setMinimumWidth(190)
        self.account_list.currentItemChanged.connect(self._account_selected)
        splitter.addWidget(self.account_list)

        editor = QWidget()
        editor_layout = QVBoxLayout(editor)
        editor_layout.setContentsMargins(8, 0, 0, 0)
        form_scroll = QScrollArea()
        form_scroll.setWidgetResizable(True)
        form = QWidget()
        self.form_layout = QFormLayout(form)
        self.name = QLineEdit()
        self.name.setMaxLength(80)
        self.form_layout.addRow("账号名称", self.name)
        self.fields_host = QWidget()
        self.fields_layout = QFormLayout(self.fields_host)
        self.form_layout.addRow(QLabel("登录凭据"), self.fields_host)
        form_scroll.setWidget(form)
        editor_layout.addWidget(form_scroll, 1)

        self.show_secrets = QCheckBox("显示本次输入的凭据")
        self.show_secrets.toggled.connect(self._toggle_secrets)
        editor_layout.addWidget(self.show_secrets)
        note = QLabel("已有凭据不会回显。修改账号时，留空表示保留已保存的值；输入新值后会更新相应字段。")
        note.setWordWrap(True)
        note.setProperty("role", "muted")
        editor_layout.addWidget(note)

        actions = QHBoxLayout()
        self.new_button = QPushButton("新建账号")
        self.new_button.clicked.connect(self._new_account)
        actions.addWidget(self.new_button)
        self.activate_button = QPushButton("设为当前账号")
        self.activate_button.clicked.connect(self._activate)
        actions.addWidget(self.activate_button)
        self.delete_button = QPushButton("删除账号")
        self.delete_button.setProperty("variant", "danger")
        self.delete_button.clicked.connect(self._delete)
        actions.addWidget(self.delete_button)
        actions.addStretch(1)
        self.save_button = QPushButton("保存")
        self.save_button.setProperty("variant", "primary")
        self.save_button.clicked.connect(self._save)
        actions.addWidget(self.save_button)
        editor_layout.addLayout(actions)
        splitter.addWidget(editor)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([230, 620])
        outer.addWidget(splitter, 1)

        self.status = QLabel("正在读取平台…")
        self.status.setWordWrap(True)
        self.status.setProperty("role", "muted")
        outer.addWidget(self.status)
        self._credential_inputs: dict[str, QLineEdit] = {}
        self._platform_id = ""

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def _current_platform(self) -> dict | None:
        index = self.platform.currentIndex()
        return self.platforms[index] if 0 <= index < len(self.platforms) else None

    def refresh(self):
        if self._busy:
            return
        self._busy = True
        self._update_action_state()
        self.api.get("/api/cookie-accounts", self._platforms_loaded,
                     done=self._refresh_done)

    def _refresh_done(self):
        self._busy = False
        self._update_action_state()

    def _platforms_loaded(self, data):
        previous = self.platform.currentData()
        self.platforms = data.get("platforms") or []
        self.platform.blockSignals(True)
        self.platform.clear()
        for item in self.platforms:
            self.platform.addItem(item.get("name", item.get("id", "平台")), item.get("id"))
        desired = previous or self._preferred_platform
        index = self.platform.findData(desired)
        self.platform.setCurrentIndex(index if index >= 0 else (0 if self.platforms else -1))
        self.platform.blockSignals(False)
        self._platform_changed()

    def _platform_changed(self, *_):
        self._accounts_request += 1
        platform = self._current_platform()
        if not platform:
            self.account_list.clear()
            self.status.setText("没有可管理的平台。")
            return
        next_platform_id = platform.get("id", "")
        if next_platform_id != self._platform_id:
            self.accounts = []
            self.account_list.clear()
            self._new_account()
        self._platform_id = next_platform_id
        self._build_fields(platform.get("fields") or {})
        self._load_accounts(keep_id=self.selected_id)

    def _build_fields(self, fields: dict):
        while self.fields_layout.rowCount():
            self.fields_layout.removeRow(0)
        self._credential_inputs = {}
        for key, label in fields.items():
            edit = QLineEdit()
            edit.setObjectName("credential_" + key)
            edit.setEchoMode(QLineEdit.EchoMode.Password)
            edit.setMaxLength(256 * 1024)
            edit.setPlaceholderText("粘贴或输入" + str(label))
            self.fields_layout.addRow(str(label), edit)
            self._credential_inputs[key] = edit
        self._toggle_secrets(self.show_secrets.isChecked())

    def _load_accounts(self, keep_id=""):
        if not self._platform_id:
            return
        self._accounts_request += 1
        request_id = self._accounts_request
        platform_id = self._platform_id
        self._loading_accounts = True
        self._update_action_state()
        self.status.setText("正在读取账号…")
        loaded = [False]

        def is_current():
            return request_id == self._accounts_request and platform_id == self._platform_id

        def receive(data):
            if is_current():
                loaded[0] = True
                self._accounts_loaded(data, keep_id)

        def done():
            if is_current():
                self._loading_accounts = False
                self._update_action_state()
                if not loaded[0]:
                    self.status.setText("账号读取失败，请刷新后重试。")

        self.api.get("/api/cookie-accounts/" + quote(platform_id, safe=""),
                     receive, done=done)

    def _accounts_loaded(self, data, keep_id=""):
        self.accounts = data.get("accounts") or []
        self.account_list.blockSignals(True)
        self.account_list.clear()
        target = -1
        active_id = data.get("active_id") or ""
        for index, account in enumerate(self.accounts):
            active = account.get("id") == active_id
            configured = len(account.get("credential_fields") or [])
            label = str(account.get("name") or "账号")
            label += "  · 当前" if active else ""
            label += "  · 已保存登录态" if configured else "  · 未填写凭据"
            row = QListWidgetItem(label)
            row.setData(Qt.ItemDataRole.UserRole, account.get("id", ""))
            self.account_list.addItem(row)
            if account.get("id") == keep_id or (not keep_id and active):
                target = index
        self.account_list.blockSignals(False)
        if target >= 0:
            self.account_list.setCurrentRow(target)
        else:
            self._new_account()
        self.status.setText(
            f"{data.get('name') or '平台'}：{len(self.accounts)} 个账号。切换当前账号后，该平台任务使用对应登录状态。")

    def _account_selected(self, item, _previous=None):
        if item is None:
            return
        self.selected_id = item.data(Qt.ItemDataRole.UserRole) or ""
        account = next((row for row in self.accounts if row.get("id") == self.selected_id), {})
        self.name.setText(account.get("name", ""))
        for edit in self._credential_inputs.values():
            edit.clear()
        self._set_action_state(is_new=False, account=account)

    def _new_account(self):
        self.account_list.blockSignals(True)
        self.account_list.clearSelection()
        self.account_list.setCurrentRow(-1)
        self.account_list.blockSignals(False)
        self.selected_id = ""
        self.name.clear()
        for edit in self._credential_inputs.values():
            edit.clear()
        self._set_action_state(is_new=True, account={})
        self.name.setFocus()

    def _set_action_state(self, *, is_new: bool, account: dict):
        active = bool(account.get("active"))
        blocked = self._busy or self._loading_accounts
        self.activate_button.setVisible(not is_new)
        self.activate_button.setEnabled(not active and not blocked)
        self.delete_button.setVisible(not is_new)
        self.delete_button.setEnabled(not blocked)
        self.save_button.setEnabled(not blocked and bool(self._current_platform()))
        self.platform.setEnabled(not self._busy)
        self.refresh_button.setEnabled(not self._busy)
        self.account_list.setEnabled(not blocked)
        self.new_button.setEnabled(not blocked)
        self.name.setEnabled(not blocked)
        self.fields_host.setEnabled(not blocked)

    def _update_action_state(self):
        account = next((row for row in self.accounts if row.get("id") == self.selected_id), {})
        self._set_action_state(is_new=not bool(self.selected_id), account=account)

    def _toggle_secrets(self, visible):
        mode = QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password
        for edit in self._credential_inputs.values():
            edit.setEchoMode(mode)

    def _save(self):
        platform = self._current_platform()
        if not platform or self._busy or self._loading_accounts:
            return
        name = self.name.text().strip()
        credentials = {key: edit.text().strip() for key, edit in self._credential_inputs.items()
                       if edit.text().strip()}
        is_new = not bool(self.selected_id)
        body = {"name": name, "source": "manual"}
        if credentials:
            body["credentials"] = credentials
        path = "/api/cookie-accounts/" + quote(self._platform_id, safe="")
        if not is_new:
            path += "/" + quote(self.selected_id, safe="")
        self._mutate(
            "POST", path, body,
            success=("账号与登录凭据已保存。" if credentials else
                     ("账号已创建，可稍后补充登录凭据。" if is_new else "账号名称已保存。")))

    def _activate(self):
        if not self.selected_id or self._busy or self._loading_accounts:
            return
        path = ("/api/cookie-accounts/" + quote(self._platform_id, safe="") + "/"
                + quote(self.selected_id, safe="") + "/active")
        self._mutate("POST", path, {}, success="当前账号已切换。")

    def _delete(self):
        if not self.selected_id or self._busy or self._loading_accounts:
            return
        account = next((row for row in self.accounts if row.get("id") == self.selected_id), {})
        answer = QMessageBox.question(
            self, "删除账号",
            f"删除“{account.get('name') or '账号'}”及其本机保存的登录状态？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes:
            return
        path = ("/api/cookie-accounts/" + quote(self._platform_id, safe="") + "/"
                + quote(self.selected_id, safe=""))
        self._mutate("DELETE", path, None, success="账号已删除。", keep_id="")

    def _mutate(self, method, path, body, *, success: str, keep_id=None):
        self._busy = True
        self._update_action_state()
        self.status.setText("正在保存…")
        result = [False]

        def done():
            self._busy = False
            self._update_action_state()
            if result[0]:
                self.saved_changes = True
                self.status.setText(success)
                self._load_accounts(self.selected_id if keep_id is None else keep_id)
            else:
                self.status.setText("操作未完成，请检查输入后重试。")
                self._update_action_state()

        def loaded(_data):
            result[0] = True

        self.api.call(method, path, loaded, body=body, done=done)
