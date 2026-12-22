"""Display an official Amap QR and own one cancellable login attempt."""
from __future__ import annotations

import base64
import re
import time

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QTimer, Qt, Signal
from PySide6.QtGui import QImageReader, QPixmap
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from .task_components import label

_PREFIX = "/amap/api/login/"
_ACTIVE = {"waiting_scan", "waiting_confirm"}
_MESSAGES = {
    "waiting_scan": "请用高德地图 App 扫码，再按手机提示确认登录。",
    "waiting_confirm": "已扫码，请在手机上确认登录。",
    "connected": "高德网页登录已连接，正在核验可用任务。",
    "expired": "二维码已过期，请点击“重新扫码”。",
    "failed": "登录未能完成，请重新扫码。",
}


def _identifier(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value) else ""


def _qr_pixmap(value):
    prefix = "data:image/png;base64,"
    if not isinstance(value, str) or not value.startswith(prefix) or len(value) > 512 * 1024:
        return None
    try:
        raw = base64.b64decode(value[len(prefix):], validate=True)
    except (ValueError, TypeError):
        return None
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    buffer = QBuffer()
    buffer.setData(QByteArray(raw))
    if not buffer.open(QIODevice.OpenModeFlag.ReadOnly):
        return None
    reader = QImageReader(buffer, b"PNG")
    size = reader.size()
    if not 96 <= size.width() <= 1024 or not 96 <= size.height() <= 1024:
        return None
    image = reader.read()
    return None if image.isNull() else QPixmap.fromImage(image)


class AmapLoginDialog(QDialog):
    connected = Signal()

    def __init__(self, api, parent=None):
        super().__init__(parent)
        self.api = api
        self._closed = False
        self._pending = False
        self._generation = 0
        self._login_id = ""
        self._stage = "idle"
        self._expires_at = 0.0
        self._cancelled_ids = set()
        self.setWindowTitle("高德扫码登录")
        self.setModal(True)
        self.setMinimumWidth(360)
        box = QVBoxLayout(self)
        box.setContentsMargins(18, 18, 18, 18)
        box.setSpacing(12)
        self.message = label("点击“获取二维码”开始登录。")
        box.addWidget(self.message)
        self.picture = QLabel("尚未获取二维码")
        self.picture.setTextFormat(Qt.TextFormat.PlainText)
        self.picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.picture.setFixedSize(280, 280)
        self.picture.setStyleSheet("background: white; color: #303030; border-radius: 4px;")
        box.addWidget(self.picture, alignment=Qt.AlignmentFlag.AlignHCenter)
        self.notice = label("扫码连接高德网页账号。活动和达人任务权限会在登录后分别核验。", muted=True)
        box.addWidget(self.notice)
        actions = QHBoxLayout()
        self.reload_button = QPushButton("获取二维码")
        self.reload_button.clicked.connect(lambda: self.start())
        self.close_button = QPushButton("关闭")
        self.close_button.clicked.connect(self.reject)
        actions.addWidget(self.reload_button)
        actions.addStretch()
        actions.addWidget(self.close_button)
        box.addLayout(actions)
        self.timer = QTimer(self)
        self.timer.setInterval(3000)
        self.timer.timeout.connect(self.poll)
        self.finished.connect(lambda _result: self.cleanup())

    def _controls(self):
        self.reload_button.setEnabled(not self._closed and not self._pending)
        self.reload_button.setText("刷新二维码" if self._stage in _ACTIVE else "重新扫码")

    def _clear_picture(self, text="暂无有效二维码"):
        self.picture.clear()
        self.picture.setText(text)

    def _cancel(self, identifier, after=None):
        identifier = _identifier(identifier)
        if not identifier or identifier in self._cancelled_ids:
            if after:
                after(True)
            return
        self._cancelled_ids.add(identifier)
        def failed(*_):
            self._cancelled_ids.discard(identifier)
            if after:
                after(False)
        try:
            self.api.post(_PREFIX + "cancel", lambda data: after(isinstance(data, dict) and data.get("ok") is True) if after else None,
                          body={"login_id": identifier}, quiet=True, error=failed)
        except Exception:
            failed()

    def start(self):
        if self._closed:
            return
        self._generation += 1
        generation = self._generation
        old_id, self._login_id = self._login_id, ""
        self.timer.stop()
        self._pending = True
        self._stage = "creating"
        self._clear_picture("正在获取二维码…")
        self.message.setText("正在获取高德官方登录二维码…")
        self._controls()
        def ready(cancelled=True):
            if self._closed or generation != self._generation:
                return
            if not cancelled:
                self._login_id = old_id
                self._pending = False
                self._stop("failed", "上一次登录尚未取消，请稍后重新扫码。")
                return
            self._request("start", {}, generation)
        if old_id:
            self._cancel(old_id, ready)
        else:
            ready()

    def _request(self, action, body, generation):
        self._pending = True
        self._controls()
        def active():
            return not self._closed and generation == self._generation
        def loaded(data):
            if not active():
                if action == "start" and isinstance(data, dict):
                    self._cancel(data.get("login_id"))
                return
            self._apply(data, creating=action == "start")
        def failed(*_):
            if active():
                self._stop("failed", "登录请求未能完成，请检查本机服务后重新扫码。")
        def done():
            if active():
                self._pending = False
                self._controls()
        try:
            self.api.post(_PREFIX + action, loaded, body=body, quiet=True, error=failed, done=done)
        except Exception:
            failed()
            done()

    def _apply(self, value, *, creating):
        if not isinstance(value, dict) or value.get("ok") is not True:
            self._stop("failed")
            return
        stage = value.get("stage")
        identifier = _identifier(value.get("login_id"))
        if stage not in {*_ACTIVE, "connected", "expired", "failed"}:
            self._cancel(identifier)
            self._stop("failed")
            return
        if creating:
            expires = value.get("expires_in")
            pixmap = _qr_pixmap(value.get("img"))
            if (stage != "waiting_scan" or not identifier or pixmap is None
                    or type(expires) not in (int, float) or not 1 <= expires <= 1800):
                self._cancel(identifier)
                self._stop("failed", "官方二维码无效，请重新扫码。")
                return
            self._login_id = identifier
            self._expires_at = time.monotonic() + expires
            interval = value.get("poll_interval", 3)
            if type(interval) not in (int, float) or not 1 <= interval <= 10:
                interval = 3
            self.timer.setInterval(int(interval * 1000))
            self.picture.setPixmap(pixmap.scaled(280, 280, Qt.AspectRatioMode.KeepAspectRatio,
                                                 Qt.TransformationMode.SmoothTransformation))
        elif identifier != self._login_id and (identifier or stage in _ACTIVE | {"connected"}):
            self._stop("failed", "登录尝试已变化，请重新扫码。")
            return
        self._stage = stage
        self.message.setText(_MESSAGES[stage])
        if stage in _ACTIVE:
            self.timer.start()
        elif stage == "connected":
            self.timer.stop()
            self._login_id = ""
            self._clear_picture("登录已连接")
            self.connected.emit()
            self.accept()
        else:
            self._stop(stage)

    def _stop(self, stage, message=None):
        self.timer.stop()
        self._stage = stage
        self._clear_picture("二维码已过期" if stage == "expired" else "暂无有效二维码")
        self.message.setText(message or _MESSAGES.get(stage, _MESSAGES["failed"]))
        self._controls()

    def poll(self):
        if self._closed or self._pending or not self._login_id or self._stage not in _ACTIVE:
            return
        if time.monotonic() >= self._expires_at:
            self._stop("expired")
            self._cancel(self._login_id)
            self._login_id = ""
            return
        self._request("poll", {"login_id": self._login_id}, self._generation)

    def cleanup(self):
        if self._closed:
            return
        self._closed = True
        self._generation += 1
        self.timer.stop()
        identifier, self._login_id = self._login_id, ""
        self._cancel(identifier)

    def reject(self):
        self.cleanup()
        super().reject()

    def closeEvent(self, event):
        self.cleanup()
        super().closeEvent(event)
