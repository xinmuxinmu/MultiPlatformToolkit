"""Import a signed-in Android client's own credentials into the task session."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QPushButton,
                               QVBoxLayout, QWidget)

_INTRO = ("如果手机验证码登录被官方设备校验拦住，可以改用这条路：\n"
          "在模拟器或已 root 的设备里登录汽水音乐，程序直接读取该客户端自己的登录凭据，"
          "再经账号与今日任务核验后保存。不发送短信，也不改动客户端。")
_REASONS = {
    "adb_unavailable": "没有找到 adb，请确认已安装并可用。",
    "device_unavailable": "没有检测到已启动的模拟器或设备。",
    "app_not_installed": "该设备没有安装汽水音乐客户端。",
    "root_required": "读取客户端凭据需要该设备具备 root 权限。",
    "credential_unavailable": "没能在客户端里找到有效登录凭据，请先在客户端里登录。",
    "session_unavailable": "客户端凭据没能通过账号与今日任务核验，未保存。",
    "configuration_required": "请先保存汽水模式与目标歌手设置。",
    "busy": "任务正在执行，请结束后再导入。",
    "save_failed": "登录信息未能保存，请稍后重试。",
    "context_changed": "导入期间设置发生变化，请重新导入。",
}


class QishuiClientLoginWidget(QWidget):
    PREFIX = "/douyin-fans/api/qishui-login/client"

    def __init__(self, api, parent=None, on_saved=None):
        super().__init__(parent)
        self.api, self.on_saved = api, on_saved
        self._devices = []
        layout = QVBoxLayout(self)
        self.intro = QLabel(_INTRO)
        self.intro.setWordWrap(True)
        self.intro.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.intro)
        row = QHBoxLayout()
        self.scan_button = QPushButton("扫描设备")
        self.scan_button.clicked.connect(self.scan)
        row.addWidget(self.scan_button)
        self.device = QComboBox()
        self.device.setMinimumContentsLength(18)
        row.addWidget(self.device, 1)
        layout.addLayout(row)
        self.import_button = QPushButton("导入客户端登录态")
        self.import_button.setEnabled(False)
        self.import_button.clicked.connect(self.import_session)
        layout.addWidget(self.import_button)
        self.status = QLabel("先扫描设备，再导入已登录客户端的凭据。")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        layout.addStretch(1)

    def _failed(self, message):
        self.status.setText(str(message))
        self._update_buttons()

    def _update_buttons(self):
        self.import_button.setEnabled(bool(self._devices))

    def scan(self):
        self.scan_button.setEnabled(False)
        self.status.setText("正在检测 adb 与已连接的设备…")
        self.api.post(self.PREFIX + "/scan", self._scanned, body={},
                      error=self._failed, done=self._scan_done)

    def _scan_done(self):
        self.scan_button.setEnabled(True)
        self._update_buttons()

    def _scanned(self, data):
        devices = [row for row in (data.get("devices") or [])
                   if isinstance(row, dict) and row.get("app_installed")]
        self._devices = devices
        self.device.clear()
        for row in devices:
            self.device.addItem(f"{row.get('model') or 'Android'} · {row.get('serial')}",
                                row.get("serial"))
        if not devices:
            self.status.setText(_REASONS["device_unavailable"] if data.get("ok") is False
                                else "设备上没有安装汽水音乐客户端。")
            return
        self.status.setText(f"已发现 {len(devices)} 个可用设备，请选择后导入。")
        self._update_buttons()

    def import_session(self):
        serial = self.device.currentData()
        if not serial:
            self.status.setText("请选择要导入的设备。")
            return
        self.import_button.setEnabled(False)
        self.status.setText("正在读取客户端凭据并核验账号与今日任务…")
        self.api.post(self.PREFIX + "/import", self._imported, body={"serial": serial},
                      quiet=True, error=self._failed, done=self._update_buttons)

    def _imported(self, data):
        if data.get("ok") is not True or data.get("connected") is not True:
            reason = data.get("reason")
            self.status.setText(_REASONS.get(reason) or data.get("message") or "导入未完成。")
            return
        self.status.setText(data.get("message") or "客户端登录态已导入。")
        if self.on_saved:
            try:
                self.on_saved({"stage": "connected", "connected": True,
                               "api_available": True, "tasks_available": True})
            except Exception:
                pass
