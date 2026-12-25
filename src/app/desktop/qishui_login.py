"""Scan an official Qishui login QR or connect an existing local session."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path, PureWindowsPath

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QTabWidget, QVBoxLayout, QWidget,
)

from .qishui_qr_login import QishuiQRLoginWidget
from .qishui_client_login import QishuiClientLoginWidget
from .qishui_sms_login import QishuiSMSLoginWidget


_MESSAGES = {
    "disconnected": "请使用本人手机号和短信验证码登录任务会话。",
    "configured": "已找到保存的登录信息，正在确认…",
    "connected": "已登录，今日任务可用。",
    "pc_connected": "汽水账号已登录；当前PC扫码会话尚未接通原生任务登录。",
    "configuration_required": "请先关闭此窗口，保存汽水模式及有效的歌手、主播和直播间配置。",
    "session_invalid": "登录信息已失效，请重新登录。",
    "session_expired": "登录已过期，请重新登录。",
    "artist_unavailable": "已通过账号检查，暂时无法核对歌手资料，请稍后重试。",
    "artist_mismatch": "歌手资料与粉丝团目标未能匹配，请核对设置。",
    "invalid_request": "请选择本人的 JSON 或 ZIP 登录文件。",
    "capture_invalid": "文件中没有可用的登录信息，请重新选择。",
    "capture_ambiguous": "文件中有多个登录信息，请使用只含本人账号的文件。",
    "verification_failed": "登录状态未能确认，请重新登录。",
    "connection_failed": "登录信息未能保存，请重试。",
    "context_changed": "检查期间配置或会话发生变化，请重新连接或检查。",
    "busy": "任务或本地保存正在进行，请结束后重试。",
}
_BOOL_FIELDS = ("ok", "connected", "session_configured", "api_available", "tasks_available")


def _safe_result(data):
    """Only carry the login contract; never display raw responses or errors."""
    if (not isinstance(data, dict) or any(type(data.get(key)) is not bool for key in _BOOL_FIELDS)
            or not isinstance(data.get("stage"), str)):
        return None
    result = {key: data[key] for key in _BOOL_FIELDS}
    stage = data["stage"] if data["stage"] in _MESSAGES else "unknown"
    if stage == "session_expired":
        result.update(ok=False, connected=False, api_available=False, tasks_available=False)
    result["connected"] = (result["connected"] and result["ok"]
        and result["session_configured"] and result["api_available"]
        and ((result["tasks_available"] and stage == "connected")
             or (not result["tasks_available"] and stage == "pc_connected")))
    if stage in {"connected", "pc_connected"} and not result["connected"]:
        stage = "verification_failed"
    result["stage"] = stage
    result["message"] = _MESSAGES.get(stage, "登录状态尚未确认，请重新登录。")
    result["checked_at"] = None
    checked = data.get("checked_at")
    if isinstance(checked, str) and len(checked) <= 40:
        try:
            stamp = datetime.fromisoformat(checked.replace("Z", "+00:00"))
            if stamp.tzinfo is not None:
                result["checked_at"] = stamp.isoformat(timespec="seconds")
        except ValueError:
            pass
    result["credential_connect_supported"] = True
    result["native_qr_login_supported"] = data.get("native_qr_login_supported") is True
    return result


class QishuiLoginDialog(QDialog):
    PREFIX = "/douyin-fans/api/qishui-login"

    def __init__(self, api, parent=None, on_saved=None, *, show_imports=True):
        super().__init__(parent)
        self.api = api
        self.on_saved = on_saved
        self.show_imports = show_imports
        self._busy = False
        self._blocks_qr = False
        self._closed = False
        self._request_serial = 0
        self._state = {}
        self._qr_saved = False
        self._sms_saved = False
        self._client_saved = False
        self._refresh_after_qr = False
        self._auto_verify_attempted = False
        self._status_retry_suffix = ""
        self.setWindowTitle("汽水音乐登录")
        self.setMinimumWidth(620)

        outer = QVBoxLayout(self)
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs)
        self.session_tab = None
        self.connection_file = None
        self.browse_button = None
        self.connect_button = None
        if show_imports:
            self.session_tab = QWidget()
            layout = QVBoxLayout(self.session_tab)
            self.intro = self._label("也可以选择本人已有的登录文件（JSON 或 ZIP）。")
            layout.addWidget(self.intro)
            form = QFormLayout()
            self.connection_file = QLineEdit()
            self.connection_file.setObjectName("qishuiLoginFile")
            self.connection_file.setPlaceholderText("选择 JSON 或 ZIP 文件")
            self.connection_file.setMaxLength(4096)
            self.browse_button = QPushButton("选择文件")
            self.browse_button.clicked.connect(self.choose_file)
            self.connect_button = QPushButton("连接")
            self.connect_button.clicked.connect(self.connect_file)
            file_row = QHBoxLayout()
            file_row.addWidget(self.connection_file, 1)
            file_row.addWidget(self.browse_button)
            file_row.addWidget(self.connect_button)
            form.addRow("登录文件", file_row)
            layout.addLayout(form)
            layout.addWidget(self._label("仅限本人的文件。登录成功后，请回任务页选择要执行的任务。"))

        status_form = QFormLayout()
        self.login_status = self._label("正在确认…")
        self.task_status = self._label("未确认")
        for title, label in (("登录状态", self.login_status), ("任务状态", self.task_status)):
            status_form.addRow(title, label)
        outer.addLayout(status_form)
        self.message = self._label("正在确认登录状态…")
        outer.addWidget(self.message)
        retry_actions = QHBoxLayout()
        self.status_retry_button = QPushButton("重试")
        self.status_retry_button.clicked.connect(self._retry_status)
        retry_actions.addWidget(self.status_retry_button)
        retry_actions.addStretch()
        outer.addLayout(retry_actions)
        if self.session_tab is not None:
            self.session_tab.layout().addStretch()
        self.sms_login_widget = QishuiSMSLoginWidget(api, self, on_saved=self._sms_connected)
        self.qr_login_widget = QishuiQRLoginWidget(api, self, on_saved=self._qr_connected, auto_start=False)
        self.client_login_widget = None
        self.tabs.addTab(self.sms_login_widget, "手机号登录")
        self.tabs.addTab(self.qr_login_widget, "电脑扫码")
        if show_imports:
            self.client_login_widget = QishuiClientLoginWidget(api, self, on_saved=self._client_connected)
            self.tabs.addTab(self.client_login_widget, "客户端登录")
            self.tabs.addTab(self.session_tab, "导入会话")
        self.tabs.currentChanged.connect(self._tab_changed)
        close_actions = QHBoxLayout()
        self.exit_button = QPushButton("退出登录")
        self.exit_button.clicked.connect(self.disconnect)
        close_actions.addWidget(self.exit_button)
        close_actions.addStretch()
        self.close_button = QPushButton("关闭")
        self.close_button.clicked.connect(self.reject)
        close_actions.addWidget(self.close_button)
        outer.addLayout(close_actions)
        if self.connection_file is not None:
            self.connection_file.textChanged.connect(self._controls)
        self.finished.connect(self._mark_closed)
        self._controls()
        self.refresh_status()

    def _tab_changed(self, index):
        if self._closed:
            return
        current = self.tabs.widget(index)
        if current is not self.sms_login_widget:
            self.sms_login_widget.pause()
        if current is self.qr_login_widget:
            if not (self._busy and self._blocks_qr) and not self._qr_saved:
                self.qr_login_widget.start()
        else:
            self.qr_login_widget.pause()
            self.refresh_status()

    def _sms_connected(self, data):
        if (self._closed or self._sms_saved or not isinstance(data, dict)
                or data.get("ok") is not True or data.get("stage") != "success"
                or data.get("session_saved") is not True):
            return
        safe = _safe_result(data.get("connection"))
        if not safe or not safe["connected"] or safe["stage"] != "connected" or not safe["tasks_available"]:
            return
        self._sms_saved = True
        self._notify_saved(safe)
        if not self._closed:
            self._refresh_after_qr = True
            self.refresh_status()
            self.adjustSize()

    def _client_connected(self, data):
        if self._closed or self._client_saved or not isinstance(data, dict):
            return
        self._client_saved = True
        self._notify_saved({"ok": True, "stage": "success", "session_saved": True})
        if not self._closed:
            self._refresh_after_qr = True
            self.refresh_status()
            self.adjustSize()

    def _qr_connected(self, data):
        if (self._closed or self._qr_saved or not isinstance(data, dict)
                or data.get("ok") is not True or data.get("stage") != "success"
                or data.get("session_saved") is not True):
            return
        self._qr_saved = True
        self._notify_saved({"ok": True, "stage": "success", "session_saved": True})
        if not self._closed:
            self._refresh_after_qr = True
            self.refresh_status()
            self.adjustSize()

    @staticmethod
    def _label(text):
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        return label

    def _controls(self):
        ready = not self._busy and not self._closed
        login_ready = not self._closed and not (self._busy and self._blocks_qr)
        for page in (self.qr_login_widget, self.sms_login_widget, self.client_login_widget):
            if page is not None:
                self.tabs.setTabEnabled(self.tabs.indexOf(page), login_ready)
        for widget in (self.connection_file, self.browse_button):
            if widget is not None:
                widget.setEnabled(ready)
        if self.connect_button is not None:
            self.connect_button.setEnabled(ready and bool(self.connection_file.text().strip()))
        configured = self._state.get("session_configured") is True
        self.exit_button.setVisible(configured)
        self.exit_button.setEnabled(ready and configured)
        self.close_button.setText("完成" if self._state.get("connected") else "关闭")
        self.status_retry_button.setVisible(bool(self._status_retry_suffix))
        self.status_retry_button.setEnabled(ready)

    def _retry_status(self):
        if self._status_retry_suffix == "/verify":
            self.verify()
        elif self._status_retry_suffix == "/status":
            self.refresh_status()

    def _request(self, method, suffix, callback, *, body=None):
        if self._busy or self._closed:
            return
        self._busy = True
        self._status_retry_suffix = ""
        self._blocks_qr = suffix in {"/connect", "/disconnect"}
        if self._blocks_qr:
            self.sms_login_widget.pause()
            self.qr_login_widget.pause()
        self._request_serial += 1
        serial = self._request_serial
        self._controls()
        outcome = {}
        completed = False

        def active():
            return not self._closed and serial == self._request_serial and not completed

        def received(data):
            if active() and "data" not in outcome:
                outcome["data"] = data

        def failed(_error):
            if active():
                outcome["error"] = True
                # Api serializes a failed safe result into its error channel.
                # Recover only that contract, never arbitrary server messages.
                if isinstance(_error, str) and len(_error) <= 8192:
                    try:
                        safe = _safe_result(json.loads(_error))
                    except (ValueError, TypeError, RecursionError):
                        safe = None
                    if safe and safe["ok"] is False and safe["stage"] in _MESSAGES:
                        outcome["failure_data"] = safe

        def finished():
            nonlocal completed
            if not active():
                return
            completed = True
            self._busy = False
            self._controls()
            stale_for_qr = suffix in {"/status", "/verify"} and self._refresh_after_qr
            safe = (_safe_result(outcome.get("data")) if not outcome.get("error")
                    else outcome.get("failure_data"))
            if stale_for_qr:
                pass  # The scan saved a newer session while this read was pending.
            elif safe is None:
                self.message.setText("登录状态未能确认，请稍后重试。")
                if suffix in {"/status", "/verify"}:
                    self._status_retry_suffix = suffix
                    self.login_status.setText("尚未确认")
                    self.task_status.setText("未确认")
                    self._controls()
            else:
                callback(safe)
            if self._refresh_after_qr and not self._busy and not self._closed:
                self.refresh_status()

        kwargs = dict(quiet=True, done=finished, error=failed)
        if method == "post":
            kwargs["body"] = {} if body is None else body
        try:
            getattr(self.api, method)(self.PREFIX + suffix, received, **kwargs)
        except Exception:
            failed(None)
            finished()

    def _apply_state(self, data):
        self._status_retry_suffix = ""
        self._state = data
        if self._sms_saved and not (data["connected"] and data["tasks_available"] and data["stage"] == "connected"):
            self._sms_saved = False
            self._client_saved = False
            self.sms_login_widget.invalidate_saved()
        if self._qr_saved and not data["connected"] and data["stage"] in _MESSAGES:
            self._qr_saved = False
            self.qr_login_widget.invalidate_saved(disconnected=(data["stage"] == "disconnected"
                and not data["session_configured"]))
        self.login_status.setText("已登录" if data["connected"] else
            "正在确认…" if data["stage"] == "configured" and not self._auto_verify_attempted else
            {"disconnected": "未登录", "session_expired": "已过期",
             "session_invalid": "已失效"}.get(data["stage"], "尚未确认"))
        self.task_status.setText("可用" if data["connected"] and data["tasks_available"] else
            "未接通" if data["connected"] and data["stage"] == "pc_connected" else "未确认")
        self.message.setText("保存的登录信息尚未确认，请重新登录。"
            if data["stage"] == "configured" and self._auto_verify_attempted else data["message"])
        self._controls()

    def refresh_status(self):
        if not self._busy and not self._closed:
            self._refresh_after_qr = False
        self._request("get", "/status", self._status_received)

    def _status_received(self, data):
        self._apply_state(data)
        if (data["ok"] and data["stage"] == "configured" and data["session_configured"]
                and not self._auto_verify_attempted and not self._closed):
            self._auto_verify_attempted = True
            self.verify()

    def choose_file(self):
        if self._busy or self._closed:
            return
        filename, _selected = QFileDialog.getOpenFileName(self, "选择本人登录文件",
            self.connection_file.text().strip(), "登录文件 (*.json *.zip)")
        if filename:
            self.connection_file.setText(filename)

    def connect_file(self):
        if self._busy or self._closed:
            return
        value = self.connection_file.text().strip()
        suffix = Path(value).suffix.lower()
        if (not value or len(value) > 4096 or value.startswith(("\\", "//"))
                or "://" in value or any(ord(char) < 32 or ord(char) == 127 for char in value)
                or not (Path(value).is_absolute() or PureWindowsPath(value).is_absolute())
                or suffix not in {".json", ".zip"}):
            self.message.setText("请选择本人的 JSON 或 ZIP 登录文件。")
            self.connection_file.setFocus()
            return
        self.message.setText("正在确认登录…")
        key = "session_file" if suffix == ".json" else "capture_file"
        self._request("post", "/connect", self._connected, body={key: value})

    def _notify_saved(self, data):
        if self.on_saved and not self._closed:
            try:
                self.on_saved(dict(data))
            except Exception:
                # Parent refresh errors must not expose response or credential text.
                pass

    def _connected(self, data):
        self._apply_state(data)
        if data["connected"]:
            self._notify_saved(data)
            self.refresh_status()

    def verify(self):
        if self._busy or self._closed or not self._state.get("session_configured"):
            return
        self.message.setText("正在确认登录和任务状态…")
        self._request("post", "/verify", self._apply_state, body={})

    def disconnect(self):
        if self._busy or self._closed or not self._state.get("session_configured"):
            return
        self._request("post", "/disconnect", self._disconnected, body={})

    def _disconnected(self, data):
        self._apply_state(data)
        if data["ok"] and not data["session_configured"] and not data["connected"]:
            self.message.setText("已退出登录。")
            self._notify_saved(data)

    def _mark_closed(self, _result=None):
        self._closed = True
        self._request_serial += 1
        self.qr_login_widget.cleanup()
        self.sms_login_widget.cleanup()

    def reject(self):
        self._mark_closed()
        super().reject()

    def closeEvent(self, event):
        self._mark_closed()
        super().closeEvent(event)


def open_qishui_login(api, parent=None, on_saved=None, *, show_imports=True):
    # A local strong reference lives for the complete modal dialog lifetime.
    dialog = (QishuiLoginDialog(api, parent, on_saved) if show_imports
              else QishuiLoginDialog(api, parent, on_saved, show_imports=False))
    return dialog.exec()
