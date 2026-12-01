"""Explicit, in-app phone-code login with safe responses and no auto-send."""
from __future__ import annotations

from datetime import datetime
import json
import re
import time

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget


_REASONS = {
    "invalid_request": "请检查手机号或验证码。",
    "busy": "任务或登录操作正在进行，请稍后重试。",
    "configuration_required": "请先保存目标歌手设置。",
    "rate_limited": "发送过于频繁，请等待倒计时结束。",
    "verification_required": "官方要求安全验证，当前登录未完成。",
    "code_invalid": "验证码不正确，请重新输入。",
    "code_expired": "验证码已过期，请重新获取。",
    "request_failed": "登录请求未能完成，请稍后重试。",
    "invalid_response": "官方登录响应未能确认。",
    "context_changed": "登录期间设置发生变化，请重新获取验证码。",
    "session_unavailable": "登录后未通过账号和今日任务检查，尚未保存。",
    "save_failed": "登录信息未能保存，请稍后重试。",
    "protocol_unavailable": "手机号登录接口尚未接通，当前无法发送验证码。",
    "device_context_required": "官方未读取到原生设备 DID，当前任务登录未建立；需要先接通真实设备上下文。",
}
_STAGES = {"code_sent", "success", "expired", "cancelled", "error"}
_FAILURE_STEPS = {"send": "发送验证码失败", "confirm": "验证码登录失败",
                  "verify": "登录核验失败", "save": "保存登录失败"}
_INTRO = "手机号任务登录尚在联调。请使用本人手机号和短信验证码；只有账号及今日任务检查通过后才保存。"


def _identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value) is not None


def _safe_state(value):
    if (not isinstance(value, dict) or type(value.get("ok")) is not bool
            or not isinstance(value.get("stage"), str) or value["stage"] not in _STAGES
            or type(value.get("session_saved")) is not bool):
        return None
    identifier = value.get("login_id")
    if identifier is not None and not _identifier(identifier):
        return None
    retry = value.get("retry_after_seconds", 0)
    if type(retry) is not int or not 0 <= retry <= 300:
        return None
    expiry = None
    stamp = value.get("expires_at")
    if stamp is not None:
        try:
            if not isinstance(stamp, str) or len(stamp) > 40:
                return None
            parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                return None
            expiry = parsed.timestamp()
        except (ValueError, OverflowError, OSError):
            return None
    stage = value["stage"]
    if stage in {"code_sent", "success"} and not _identifier(identifier):
        return None
    if stage == "code_sent" and (not value["ok"] or value["session_saved"] or expiry is None):
        return None
    state = {"ok": value["ok"], "stage": stage, "login_id": identifier,
             "session_saved": value["session_saved"], "retry_after_seconds": retry,
             "expires_at": expiry, "reason": value.get("reason") if isinstance(value.get("reason"), str) and value["reason"] in _REASONS else "request_failed"}
    if stage == "success":
        connection = value.get("connection")
        if (not value["ok"] or not value["session_saved"] or not isinstance(connection, dict)
                or connection.get("stage") != "connected"
                or any(connection.get(key) is not True for key in
                       ("ok", "connected", "session_configured", "api_available", "tasks_available"))):
            return None
        state["connection"] = {key: True for key in
            ("ok", "connected", "session_configured", "api_available", "tasks_available")}
        state["connection"]["stage"] = "connected"
        state["connection"]["checked_at"] = None
    elif value["session_saved"]:
        return None
    step = value.get("failure_step")
    if isinstance(step, str) and step in _FAILURE_STEPS:
        state["failure_step"] = step
    http_status, business_code = value.get("http_status"), value.get("business_code")
    if type(http_status) is int and 100 <= http_status <= 599:
        state["http_status"] = http_status
    if type(business_code) is int and -(2 ** 31) <= business_code < 2 ** 31:
        state["business_code"] = business_code
    return state


def _failure_message(state):
    message = _REASONS[state["reason"]]
    if (state["reason"] == "request_failed" and state.get("failure_step") == "send" and state.get("http_status") == 200
            and type(state.get("business_code")) is int and state["business_code"] != 0):
        message = "官方未接受本次验证码请求，尚未确认验证码发送成功。当前任务登录未建立。"
    if state.get("failure_step") in _FAILURE_STEPS:
        message = _FAILURE_STEPS[state["failure_step"]] + "：" + message
    codes = []
    if "http_status" in state:
        codes.append("HTTP " + str(state["http_status"]))
    if "business_code" in state:
        codes.append("业务码 " + str(state["business_code"]))
    if codes:
        message += "（" + "，".join(codes) + "）"
    return message


class QishuiSMSLoginWidget(QWidget):
    PREFIX = "/douyin-fans/api/qishui-login/sms"

    def __init__(self, api, parent=None, on_saved=None):
        super().__init__(parent)
        self.api, self.on_saved = api, on_saved
        self._closed = self._pending = False
        self._generation = 0
        self._login_id = ""
        self._stage = "idle"
        self._expiry = None
        self._retry_at = 0.0
        self._cancelled_ids = set()
        self._notified_ids = set()
        layout = QVBoxLayout(self)
        self.intro = QLabel(_INTRO)
        self.intro.setWordWrap(True)
        self.intro.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.intro)
        form = QFormLayout()
        self.phone = QLineEdit()
        self.phone.setObjectName("qishuiLoginPhone")
        self.phone.setPlaceholderText("中国大陆手机号")
        self.phone.setMaxLength(11)
        self.code = QLineEdit()
        self.code.setObjectName("qishuiLoginCode")
        self.code.setPlaceholderText("短信验证码")
        self.code.setMaxLength(8)
        self.code.setEchoMode(QLineEdit.EchoMode.Password)
        self.send_button = QPushButton("获取验证码")
        self.send_button.clicked.connect(self.send)
        phone_row = QHBoxLayout()
        phone_row.addWidget(self.phone, 1)
        phone_row.addWidget(self.send_button)
        form.addRow("手机号", phone_row)
        form.addRow("验证码", self.code)
        layout.addLayout(form)
        self.confirm_button = QPushButton("登录")
        self.confirm_button.clicked.connect(self.confirm)
        layout.addWidget(self.confirm_button)
        self.message = QLabel("输入手机号后，点击获取验证码。")
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.message)
        layout.addStretch()
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._tick)
        self.phone.textChanged.connect(self._controls)
        self.code.textChanged.connect(self._controls)
        self._controls()

    def _controls(self):
        ready = not self._closed and not self._pending and self._stage != "success"
        remaining = max(0, int(self._retry_at - time.monotonic() + 0.999))
        self.phone.setEnabled(ready and not self._login_id)
        self.code.setEnabled(ready and self._stage == "code_sent")
        cooldown = "秒后重发" if self._stage == "code_sent" else "秒后可再请求"
        self.send_button.setText(f"{remaining} {cooldown}" if remaining else "获取验证码")
        self.send_button.setEnabled(ready and not remaining and
            re.fullmatch(r"1[3-9][0-9]{9}", self.phone.text()) is not None)
        self.confirm_button.setEnabled(ready and self._stage == "code_sent" and
            re.fullmatch(r"[0-9]{4,8}", self.code.text()) is not None)

    def _tick(self):
        if self._closed:
            return
        if self._stage == "code_sent" and self._expiry is not None and time.time() >= self._expiry:
            self.pause(message="验证码已过期，请重新获取。")
        self._controls()
        if self._retry_at <= time.monotonic() and self._stage != "code_sent":
            self.timer.stop()

    def _cancel_id(self, identifier, callback=None):
        if not _identifier(identifier) or identifier in self._cancelled_ids:
            if callback:
                callback(False)
            return
        self._cancelled_ids.add(identifier)
        outcome, finished = {}, False
        def received(value):
            outcome["value"] = _safe_state(value)
        def failed(_error):
            outcome["error"] = True
        def done():
            nonlocal finished
            if finished:
                return
            finished = True
            state = outcome.get("value")
            ok = bool(not outcome.get("error") and state and state["ok"]
                and state["login_id"] == identifier and state["stage"] in {"cancelled", "expired"})
            if not ok:
                self._cancelled_ids.discard(identifier)
            if callback:
                callback(ok)
        try:
            self.api.post(self.PREFIX + "/cancel", received, body={"login_id": identifier},
                          quiet=True, error=failed, done=done)
        except Exception:
            failed(None)
            done()

    def _request(self, action, body, handler):
        serial = self._generation
        outcome, completed = {}, False
        self._pending = True
        self._controls()
        def active():
            return not self._closed and serial == self._generation
        def received(value):
            state = _safe_state(value)
            if action == "send" and state is None and isinstance(value, dict):
                self._cancel_id(value.get("login_id"))
            if not active():
                if action == "send" and isinstance(value, dict) and value.get("stage") == "code_sent":
                    self._cancel_id(value.get("login_id"))
                return
            if not completed and "state" not in outcome:
                outcome["state"] = state
        def failed(error):
            if not active() or completed:
                return
            outcome["error"] = True
            if isinstance(error, str) and len(error) <= 8192:
                try:
                    state = _safe_state(json.loads(error))
                except (ValueError, TypeError, RecursionError):
                    state = None
                if state and not state["ok"] and state["stage"] == "error":
                    outcome["failure"] = state
        def done():
            nonlocal completed
            if completed:
                return
            completed = True
            if not active():
                return
            self._pending = False
            if action == "confirm":
                self.code.clear()
            state = outcome.get("failure") if outcome.get("error") else outcome.get("state")
            if state is None:
                self._stage = "error"
                self.message.setText("登录结果未能确认，请稍后检查登录状态或重新获取验证码。")
            else:
                handler(state)
            self._controls()
        try:
            self.api.post(self.PREFIX + "/" + action, received, body=body, quiet=True, error=failed, done=done)
        except Exception:
            failed(None)
            done()

    def send(self):
        if self._closed or self._pending or self._stage == "success" or time.monotonic() < self._retry_at:
            return
        phone = self.phone.text()
        if re.fullmatch(r"1[3-9][0-9]{9}", phone) is None:
            self.message.setText("请输入 11 位中国大陆手机号。")
            return
        self.code.clear()
        self._generation += 1
        if self._login_id:
            identifier, serial = self._login_id, self._generation
            self._pending = True
            self._controls()
            def cancelled(ok):
                if self._closed or serial != self._generation:
                    return
                self._pending = False
                if not ok:
                    self.message.setText("上次验证码未能确认取消，请稍后重试。")
                    self._controls()
                    return
                self._login_id = ""
                self._begin_send(phone)
            self._cancel_id(identifier, cancelled)
        else:
            self._begin_send(phone)

    def _begin_send(self, phone):
        self.message.setText("正在请求短信验证码…")
        self._request("send", {"phone": phone}, self._sent)

    def _sent(self, state):
        self._retry_at = time.monotonic() + state["retry_after_seconds"]
        self.timer.start()
        if state["stage"] == "code_sent" and state["ok"]:
            if (state["expires_at"] <= time.time() or state["expires_at"] - time.time() > 1800):
                self._cancel_id(state["login_id"])
                self.message.setText("验证码有效期未能确认，请重新获取。")
                self._stage = "error"
                return
            self._login_id, self._expiry = state["login_id"], state["expires_at"]
            self._stage = "code_sent"
            self.message.setText("验证码已发送，请输入短信验证码并点击登录。")
            self.code.setFocus()
        else:
            self._stage = "error"
            self.message.setText(_failure_message(state))

    def confirm(self):
        if self._closed or self._pending or self._stage != "code_sent" or not self._login_id:
            return
        if self._expiry is None or time.time() >= self._expiry:
            self.pause(message="验证码已过期，请重新获取。")
            return
        code = self.code.text()
        if re.fullmatch(r"[0-9]{4,8}", code) is None:
            self.message.setText("请输入 4 至 8 位数字验证码。")
            return
        self.message.setText("正在登录并核验今日任务…")
        self.code.clear()
        self._request("confirm", {"login_id": self._login_id, "code": code}, self._confirmed)

    def _confirmed(self, state):
        if state["login_id"] != self._login_id:
            self._stage = "error"
            self.message.setText("本次登录结果未能确认，请重新获取验证码。")
            return
        if state["stage"] == "success":
            self._stage = "success"
            self.timer.stop()
            self.intro.setText("手机号登录已通过账号及今日任务检查，登录信息已保存。")
            self.message.setText("已登录，今日任务可用。")
            identifier = self._login_id
            if identifier not in self._notified_ids:
                self._notified_ids.add(identifier)
                if self.on_saved:
                    try:
                        self.on_saved(dict(state))
                    except Exception:
                        pass
        else:
            self.message.setText(_failure_message(state))
            self._stage = "error"
            identifier, self._login_id = self._login_id, ""
            self._expiry = None
            self._cancel_id(identifier)

    def pause(self, *, message="输入手机号后，点击获取验证码。"):
        if self._closed:
            return
        identifier = self._login_id if self._stage != "success" else ""
        self._generation += 1
        self._pending = False
        self.code.clear()
        if self._stage != "success":
            self._login_id, self._expiry, self._stage = "", None, "idle"
            self.message.setText(message)
        if identifier:
            self._cancel_id(identifier)
        self._controls()

    def invalidate_saved(self):
        if self._stage == "success" and not self._closed:
            self._stage, self._login_id = "idle", ""
            self.intro.setText(_INTRO)
            self.message.setText("当前登录状态未确认，可以重新登录。")
            self._controls()

    def cleanup(self):
        if self._closed:
            return
        self.pause()
        self._closed = True
        self.timer.stop()
        self.phone.clear()
        self._controls()

    def closeEvent(self, event):
        self.cleanup()
        super().closeEvent(event)
