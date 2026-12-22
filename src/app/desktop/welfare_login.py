"""福利签到的登录弹窗。

- WelfareQrDialog：酷狗 App 扫码登录（二维码由 /welfare/api/login/qr-start 下发，
  每 2 秒轮询 /welfare/api/login/qr-poll，确认后后端已把账号写进配置）。
- WelfareBrowserLoginDialog：浏览器快捷登录（/welfare/api/login/start 打开专用
  浏览器窗口，用户登录后点「我已登录，读取并保存」触发 /welfare/api/login/grab）。
- WelfareFormLoginDialog：账号密码 / App token 类平台快捷登录（弹窗填表 →
  /welfare/api/login/submit 校验并写入配置）。
"""
from __future__ import annotations

import base64

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout,
)

from .task_components import label


class WelfareQrDialog(QDialog):
    """扫码登录弹窗：显示二维码并轮询扫码状态。"""

    saved = Signal(str)   # 参数为保存成功后的提示文案

    def __init__(self, api, platform, title, tip, parent=None):
        super().__init__(parent)
        self.api, self.platform, self.key = api, platform, ""
        self.tip = tip
        self._closed, self._polling = False, False
        self.setWindowTitle(title)
        self.setMinimumWidth(330)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        self.message = label(tip or "正在获取二维码…")
        layout.addWidget(self.message)
        self.picture = QLabel()
        self.picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.picture.setMinimumSize(240, 240)
        layout.addWidget(self.picture)
        actions = QHBoxLayout()
        self.reload = QPushButton("换一张")
        self.reload.clicked.connect(self.start)
        close = QPushButton("关闭")
        close.clicked.connect(self.close)
        actions.addStretch()
        actions.addWidget(self.reload)
        actions.addWidget(close)
        layout.addLayout(actions)
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.poll)
        self.finished.connect(lambda _result: self._stop())

    def _stop(self):
        self._closed = True
        self.key = ""
        self.timer.stop()

    def start(self):
        self._closed = False
        self.key = ""
        self.timer.stop()
        self.picture.clear()
        self.message.setText("正在获取二维码…")
        self.reload.setEnabled(False)
        flags = {"loaded": False, "failed": False}

        def done():
            if self._closed:
                return
            self.reload.setEnabled(True)
            if not flags["loaded"] and not flags["failed"]:
                self.message.setText("二维码获取失败，请检查网络后重试。")

        def loaded(data):
            if self._closed:
                return
            flags["loaded"] = True
            data = data or {}
            self.key = str(data.get("key") or "")
            encoded = str(data.get("img") or "").split(",")[-1]
            try:
                picture = QPixmap()
                if not encoded or not picture.loadFromData(base64.b64decode(encoded, validate=True)):
                    raise ValueError("图片格式无效")
                self.picture.setPixmap(picture.scaled(240, 240, Qt.AspectRatioMode.KeepAspectRatio,
                                                      Qt.TransformationMode.SmoothTransformation))
            except (ValueError, TypeError):
                self.key = ""
                self.message.setText("二维码图片无效，请点「换一张」。")
                return
            self.message.setText(str(data.get("msg") or self.tip or "请用手机 App 扫码"))
            if self.key:
                self.timer.start()

        def failed(message):
            if self._closed:
                return
            flags["failed"] = True
            self.message.setText(f"获取二维码失败：{message}")

        self.api.post("/welfare/api/login/qr-start", loaded, body={"platform": self.platform},
                      quiet=True, done=done, error=failed)

    def poll(self):
        if self._closed or self._polling or not self.key:
            return
        self._polling = True
        requested = self.key

        def loaded(data):
            if self._closed or requested != self.key:
                return
            data = data or {}
            stage = str(data.get("stage") or "")
            self.message.setText(str(data.get("msg") or "等待扫码…"))
            if stage in ("expired", "error", "success"):
                self.timer.stop()
            if stage == "success":
                self.key = ""
                self.saved.emit(str(data.get("msg") or "登录成功，已写入配置"))
                self.accept()

        def failed(message):
            if self._closed or requested != self.key:
                return
            self.timer.stop()
            self.message.setText(f"扫码状态查询失败：{message or '本机服务暂时不可用'}")

        self.api.get("/welfare/api/login/qr-poll", loaded,
                     params={"platform": self.platform, "key": self.key},
                     quiet=True, error=failed, done=lambda: setattr(self, "_polling", False))

    def closeEvent(self, event):
        self._stop()
        super().closeEvent(event)


class WelfareBrowserLoginDialog(QDialog):
    """浏览器快捷登录弹窗：打开登录窗口 → 读取并保存登录态。"""

    saved = Signal(str)

    def __init__(self, api, platform, title, tip, parent=None):
        super().__init__(parent)
        self.api, self.platform = api, platform
        self._closed = False
        self._probing = False        # 自动探测登录态请求进行中
        self._probed_after_close = False  # 登录窗口关掉后是否已经兜底读过一次
        self._pending_rescue = False      # 兜底请求撞上正在进行的探测时，等它回来再补一次
        self.setWindowTitle(title)
        self.setMinimumWidth(400)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        self.tip = label(tip)
        layout.addWidget(self.tip)
        self.message = label("还没有开始：先点「打开登录窗口」。", muted=True)
        layout.addWidget(self.message)
        actions = QHBoxLayout()
        self.open_button = QPushButton("打开登录窗口")
        self.open_button.clicked.connect(self.open_window)
        self.grab_button = QPushButton("我已登录，读取并保存")
        self.grab_button.clicked.connect(self.read_login)
        close = QPushButton("关闭")
        close.clicked.connect(self.close)
        actions.addStretch()
        actions.addWidget(self.open_button)
        actions.addWidget(self.grab_button)
        actions.addWidget(close)
        layout.addLayout(actions)
        self.timer = QTimer(self)
        self.timer.setInterval(1500)
        self.timer.timeout.connect(self.refresh_status)
        self.finished.connect(lambda _result: self._stop())

    def _stop(self):
        self._closed = True
        self.timer.stop()

    def open_window(self):
        self.open_button.setEnabled(False)
        self.message.setText("正在打开登录窗口…")

        def started(data):
            if self._closed:
                return
            self.open_button.setEnabled(True)
            self._probed_after_close = False
            data = data or {}
            self.message.setText(str(data.get("msg") or "登录窗口已打开：在里面登录成功后会自动读取并保存，无需手动操作。"))
            self.timer.start()

        def failed(message):
            if self._closed:
                return
            self.open_button.setEnabled(True)
            self.message.setText(f"打开登录窗口失败：{message}")

        self.api.post("/welfare/api/login/start", started, body={"platform": self.platform},
                      quiet=True, error=failed)

    def refresh_status(self):
        def loaded(data):
            if self._closed:
                return
            data = data or {}
            stage = str(data.get("stage") or "")
            if stage == "error":
                # 登录窗口被关掉 / 超时：先让后端从已登录的专用 profile 兜底读一次
                self.timer.stop()
                if data.get("msg"):
                    self.message.setText(str(data["msg"]))
                if not self._probed_after_close:
                    self._probed_after_close = True
                    if self._probing:
                        self._pending_rescue = True
                    else:
                        self._auto_probe(show_result=True)
                return
            if data.get("msg"):
                self.message.setText(str(data["msg"]))
            # 登录窗口还开着：每次刷新状态顺带安静地探一次登录态，登完自动保存
            if stage == "waiting" and not self._probing and not self._probed_after_close:
                self._auto_probe()

        self.api.get("/welfare/api/login/status", loaded, params={"platform": self.platform},
                     quiet=True, error=lambda _message: None)

    def _auto_probe(self, show_result=False):
        """安静地调一次 /login/grab：登录成功就自动收尾，没登录不打扰界面。"""
        if self._closed or self._probing:
            return
        self._probing = True
        self.grab_button.setEnabled(False)

        def loaded(data):
            self._probing = False
            if self._closed:
                return
            self.grab_button.setEnabled(True)
            data = data or {}
            stage = str(data.get("stage") or "")
            msg = str(data.get("msg") or "")
            if stage == "success":
                self.timer.stop()
                text = msg or "登录成功，已写入配置"
                self.message.setText(text)
                self.saved.emit(text)
                self.accept()
                return
            if show_result:
                self.message.setText(msg or "还没有读到登录态，请重新点「打开登录窗口」登录。")
            if self._pending_rescue:
                self._pending_rescue = False
                if not show_result:
                    self._auto_probe(show_result=True)

        def failed(message):
            self._probing = False
            if self._closed:
                return
            self.grab_button.setEnabled(True)
            if show_result:
                self.message.setText(f"读取登录态失败：{message}")

        self.api.post("/welfare/api/login/grab", loaded, body={"platform": self.platform},
                      quiet=True, error=failed)

    def read_login(self):
        # 不能叫 grab：会覆盖 QWidget.grab() 截图方法
        if self._probing:
            return
        self._probing = True
        self._probed_after_close = True
        self.grab_button.setEnabled(False)
        self.message.setText("正在读取浏览器里的登录态并校验…")

        def loaded(data):
            self._probing = False
            if self._closed:
                return
            self.grab_button.setEnabled(True)
            data = data or {}
            stage = str(data.get("stage") or "")
            self.message.setText(str(data.get("msg") or "还没有读到登录态，请先在登录窗口里完成登录。"))
            if stage == "success":
                self.timer.stop()
                self.saved.emit(str(data.get("msg") or "登录成功，已写入配置"))
                self.accept()

        def failed(message):
            self._probing = False
            if self._closed:
                return
            self.grab_button.setEnabled(True)
            self.message.setText(f"读取登录态失败：{message}")

        self.api.post("/welfare/api/login/grab", loaded, body={"platform": self.platform},
                      quiet=True, error=failed)

    def closeEvent(self, event):
        self._stop()
        super().closeEvent(event)


class WelfareFormLoginDialog(QDialog):
    """表单快捷登录弹窗：按后端下发的字段填写凭据，提交后端校验并写入配置。"""

    saved = Signal(str)

    def __init__(self, api, platform, title, tip, fields, submit_label="登录并保存", parent=None):
        super().__init__(parent)
        self.api, self.platform = api, platform
        self.fields = [dict(field) for field in (fields or []) if isinstance(field, dict)]
        self._closed = False
        self._submitting = False
        self.setWindowTitle(title or "快捷登录")
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        if tip:
            tip_label = label(str(tip))
            tip_label.setWordWrap(True)
            layout.addWidget(tip_label)
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        self.inputs: dict[str, QLineEdit] = {}
        for field in self.fields:
            key = str(field.get("key") or "")
            if not key:
                continue
            edit = QLineEdit()
            edit.setPlaceholderText(str(field.get("placeholder") or ""))
            if field.get("password"):
                edit.setEchoMode(QLineEdit.EchoMode.Password)
            form.addRow(label(str(field.get("label") or key)), edit)
            self.inputs[key] = edit
        layout.addLayout(form)
        self.message = label("填写完成后点「" + str(submit_label) + "」，校验通过会自动写入配置。", muted=True)
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        actions = QHBoxLayout()
        actions.addStretch()
        self.submit_button = QPushButton(str(submit_label or "登录并保存"))
        self.submit_button.setProperty("variant", "primary")
        self.submit_button.clicked.connect(self.submit)
        close_button = QPushButton("关闭")
        close_button.clicked.connect(self.close)
        actions.addWidget(self.submit_button)
        actions.addWidget(close_button)
        layout.addLayout(actions)

    def values(self) -> dict:
        return {key: edit.text().strip() for key, edit in self.inputs.items()}

    def submit(self):
        if self._submitting:
            return
        values = self.values()
        for field in self.fields:
            key = str(field.get("key") or "")
            if not field.get("optional") and key in values and not values[key]:
                self.message.setText(f"请填写「{field.get('label') or key}」。")
                self.inputs[key].setFocus()
                return
        if not self.fields:
            self.message.setText("该平台没有可填写的快捷登录字段。")
            return
        self._submitting = True
        self.submit_button.setEnabled(False)
        self.message.setText("正在登录并校验…")

        def loaded(data):
            self._submitting = False
            if self._closed:
                return
            self.submit_button.setEnabled(True)
            data = data or {}
            stage = str(data.get("stage") or "")
            msg = str(data.get("msg") or data.get("error") or "")
            if stage == "success":
                text = msg or "登录成功，已写入配置"
                self.message.setText(text)
                self.saved.emit(text)
                self.accept()
                return
            self.message.setText(msg or "登录未成功，请检查填写内容后重试。")

        def failed(message):
            self._submitting = False
            if self._closed:
                return
            self.submit_button.setEnabled(True)
            self.message.setText(f"登录失败：{message}")

        try:
            self.api.post("/welfare/api/login/submit", loaded,
                          body={"platform": self.platform, "values": values},
                          quiet=True, error=failed)
        except Exception as exc:  # noqa: BLE001
            failed(str(exc))

    def closeEvent(self, event):
        self._closed = True
        super().closeEvent(event)