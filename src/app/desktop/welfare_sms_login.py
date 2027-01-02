"""福利平台手机号登录；短信仅在用户点击时发送。"""
from __future__ import annotations

import re
import time

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QCheckBox, QDialog, QFormLayout, QHBoxLayout, QLineEdit, QPushButton, QVBoxLayout

from .task_components import label


class WelfareSmsLoginDialog(QDialog):
    saved = Signal(str)
    not_saved = Signal(str)

    def __init__(self, api, platform, parent=None):
        super().__init__(parent)
        self.api, self.platform = api, platform
        self.key = ""
        self._generation = 0
        self._closed = self._pending = self._terminal = False
        self._checking_save = False
        self._stage = "idle"
        self._retry_at = self._expires_at = 0.0
        telecom = platform == "telecom"
        self._code_max = 6 if telecom else 8
        self.setWindowTitle("电信AI奇遇手机号登录" if telecom else "快手手机号登录")
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)
        self.intro = label(
            "短信登录仍待真实账号验证。点击「获取验证码」才会请求短信；活动身份、积分及已保存配置核验通过后，才显示账号已保存。"
            "本地登录窗口期限不代表官方验证码有效期。" if telecom else
            "手机号登录尚未接通完整链路：当前账号核验被官网拒绝（业务码 50），尚不能保存账号。")
        self.intro.setWordWrap(True)
        layout.addWidget(self.intro)
        form = QFormLayout()
        self.phone = QLineEdit()
        self.phone.setPlaceholderText("中国大陆手机号")
        self.phone.setMaxLength(11)
        self.code = QLineEdit()
        self.code.setPlaceholderText("短信验证码")
        self.code.setMaxLength(self._code_max)
        self.code.setEchoMode(QLineEdit.EchoMode.Normal)
        self.send_button = QPushButton("获取验证码")
        self.send_button.clicked.connect(self.send)
        phone_row = QHBoxLayout()
        phone_row.addWidget(self.phone, 1)
        phone_row.addWidget(self.send_button)
        form.addRow("手机号", phone_row)
        form.addRow("验证码", self.code)
        layout.addLayout(form)
        self.agreement = None
        if telecom:
            self.agreement = QCheckBox("我已阅读并同意用户协议和隐私政策")
            self.agreement.toggled.connect(self._controls)
            layout.addWidget(self.agreement)
            self.agreement_urls = label(
                "用户协议：https://m.imusic.cn/imapp/aiyinxieyi\n"
                "隐私政策：https://m.imusic.cn/h5/privacy_policy_page")
            self.agreement_urls.setWordWrap(True)
            self.agreement_urls.setTextFormat(Qt.TextFormat.PlainText)
            self.agreement_urls.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(self.agreement_urls)
        self.message = label("输入手机号后点击「获取验证码」。")
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.message)
        actions = QHBoxLayout()
        actions.addStretch()
        self.confirm_button = QPushButton("登录并保存")
        self.confirm_button.clicked.connect(self.confirm)
        actions.addWidget(self.confirm_button)
        close = QPushButton("关闭")
        close.clicked.connect(self.close)
        actions.addWidget(close)
        layout.addLayout(actions)
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._tick)
        self.phone.textChanged.connect(self._controls)
        self.code.textChanged.connect(self._controls)
        self.finished.connect(lambda _result: self._stop())
        self._controls()

    def _controls(self):
        ready = not self._closed and not self._pending and not self._terminal and not self._checking_save
        agreed = self.agreement is None or self.agreement.isChecked()
        remaining = max(0, int(self._retry_at - time.monotonic() + 0.999))
        self.phone.setEnabled(ready and not self.key)
        self.code.setEnabled(ready and self._stage == "code_sent")
        self.send_button.setText(f"{remaining} 秒后可重发" if remaining else "获取验证码")
        if self.agreement is not None:
            self.agreement.setEnabled(ready and not self.key)
        self.send_button.setEnabled(ready and agreed and remaining == 0 and
                                    re.fullmatch(r"1[3-9][0-9]{9}", self.phone.text()) is not None)
        self.confirm_button.setEnabled(ready and self._stage == "code_sent" and bool(self.key) and
                                       re.fullmatch(r"[0-9]{4," + str(self._code_max) + r"}", self.code.text()) is not None)

    def _tick(self):
        if not self._pending and not self._checking_save and self._stage == "code_sent" and time.monotonic() >= self._expires_at:
            self._stage = "expired"
            self.code.clear()
            self.message.setText("本次登录窗口已过期，请重新获取验证码。")
        self._controls()

    def _cancel(self, key, callback=None):
        if not key:
            if callback:
                callback({"stage": "cancelled"})
            return
        settled = False

        def received(data):
            nonlocal settled
            if settled:
                return
            settled = True
            if callback:
                callback(data if isinstance(data, dict) else {"stage": "unknown"})

        try:
            self.api.post("/welfare/api/login/sms-cancel", received,
                          body={"platform": self.platform, "key": key}, quiet=True,
                          error=lambda _msg: received({"stage": "unknown"}),
                          done=lambda: received({"stage": "unknown"}))
        except Exception:
            received({"stage": "unknown"})

    def _stop(self):
        if self._closed:
            return
        self._closed = True
        self._checking_save = False
        self._generation += 1
        self.timer.stop()
        key, self.key = self.key, ""
        self.code.clear()
        self._cancel(key)

    def _success(self, data):
        if data.get("stage") != "success" or data.get("session_saved") is not True:
            return False
        if self.platform == "telecom":
            self._confirm_telecom_save(str(data.get("msg") or "电信活动账号已核验并保存"))
            return True
        self.key = ""
        self.saved.emit(str(data.get("msg") or "快手账号已核验并保存"))
        self.accept()
        return True

    def _report_not_saved(self):
        if self.platform == "telecom":
            self.not_saved.emit(self.message.text())

    def _confirm_telecom_save(self, message):
        if self._closed or self._checking_save:
            return
        self._checking_save = True
        generation, key = self._generation, self.key
        self.code.clear()
        self.timer.stop()
        self.message.setText("活动核验已通过，正在回读已保存的电信活动账号…")
        self._controls()
        settled = False

        def current():
            return not self._closed and generation == self._generation and key == self.key

        def failed(_error=None):
            nonlocal settled
            if settled:
                return
            settled = True
            if current():
                self._checking_save = False
                self._terminal = True
                text = "无法确认本机配置中已保存的电信活动会话；保存结果未确认，窗口保持打开。"
                self.message.setText(text)
                self.not_saved.emit(text)
                self._controls()

        def loaded(data):
            nonlocal settled
            if settled or not current():
                return
            data = data if isinstance(data, dict) else {}
            config = data.get("config")
            if (data.get("platform") != "telecom" or not isinstance(config, dict)
                    or config.get("has_sessions") is not True):
                failed()
                return
            settled = True
            self._checking_save = False
            self.key = ""
            self.saved.emit(message)
            self.accept()

        try:
            self.api.get("/welfare/api/state", loaded, params={"platform": "telecom"}, quiet=True,
                         error=failed, done=lambda: failed() if not settled else None)
        except Exception:
            failed()

    def _request(self, suffix, body, loaded):
        generation = self._generation
        self._pending = True
        self._controls()
        settled = False

        def received(data):
            nonlocal settled
            if settled:
                return
            settled = True
            data = data if isinstance(data, dict) else {}
            if self._closed or generation != self._generation:
                self._cancel(str(data.get("key") or ""))
                return
            loaded(data)

        def failed(_message):
            nonlocal settled
            if settled:
                return
            settled = True
            if self._closed or generation != self._generation:
                return
            self._terminal = True
            self.message.setText("请求结果未确认，已停止自动操作。请先刷新账号状态，避免重复发送或登录。")
            self._report_not_saved()

        def done():
            if self._closed or generation != self._generation:
                return
            if not settled:
                failed(None)
            self._pending = False
            self._controls()

        try:
            self.api.post("/welfare/api/login/sms-" + suffix, received,
                          body={"platform": self.platform, **body}, quiet=True, error=failed, done=done)
        except Exception:
            failed(None)
            done()

    def send(self):
        if self._closed or self._pending or self._terminal or self._checking_save or time.monotonic() < self._retry_at:
            return
        if self.agreement is not None and not self.agreement.isChecked():
            self.message.setText("请先阅读并同意用户协议和隐私政策。")
            return
        phone = self.phone.text().strip()
        if re.fullmatch(r"1[3-9][0-9]{9}", phone) is None:
            self.message.setText("请输入 11 位中国大陆手机号。")
            return
        self._generation += 1
        generation = self._generation

        def start():
            self.code.clear()
            self.message.setText("正在请求短信验证码…")

            def loaded(data):
                self.message.setText(str(data.get("msg") or "官方尚未确认短信发送成功。"))
                key = data.get("key")
                self.key = key if isinstance(key, str) and 0 < len(key) <= 256 else ""
                if data.get("stage") == "code_sent" and self.key:
                    ttl, retry = data.get("expires_in"), data.get("retry_after", 60)
                    if type(ttl) not in (int, float) or not 0 < ttl <= 1800:
                        self._terminal = True
                        self.message.setText("本次登录期限未确认，请关闭窗口后重新登录。")
                        self._report_not_saved()
                        return
                    self._stage = "code_sent"
                    self._expires_at = time.monotonic() + ttl
                    self._retry_at = time.monotonic() + (retry if type(retry) in (int, float) and 0 <= retry <= 1800 else 60)
                    self.timer.start()
                else:
                    self._terminal = True
                    self._report_not_saved()

            body = {"phone": phone}
            if self.platform == "telecom":
                body["agreed"] = True
            self._request("send", body, loaded)

        if self.key:
            self._pending = True
            self._controls()

            def cancelled(data):
                if self._closed or generation != self._generation:
                    return
                self._pending = False
                if self._success(data):
                    return
                if data.get("stage") not in {"cancelled", "expired"}:
                    self._terminal = True
                    self.message.setText("上次登录结果未确认，请先刷新账号状态。")
                    self._report_not_saved()
                    self._controls()
                    return
                self.key, self._stage = "", "idle"
                start()

            self._cancel(self.key, cancelled)
        else:
            start()

    def confirm(self):
        if self._closed or self._pending or self._terminal or self._checking_save or self._stage != "code_sent" or not self.key:
            return
        self._tick()
        if self._stage != "code_sent":
            return
        code = self.code.text().strip()
        if re.fullmatch(r"[0-9]{4," + str(self._code_max) + r"}", code) is None:
            self.message.setText(f"请输入 4 至 {self._code_max} 位数字验证码。")
            return
        self.message.setText("正在登录并核验账号…")

        def loaded(data):
            if self._success(data):
                return
            self.message.setText(str(data.get("msg") or "本次登录未确认，请重新打开登录窗口。"))
            self._terminal = True
            self.code.clear()
            self._report_not_saved()

        self._request("confirm", {"key": self.key, "code": code}, loaded)

    def closeEvent(self, event):
        self._stop()
        super().closeEvent(event)
