"""Local-only form for importing a Xingchi browser session."""
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QDialog, QFormLayout, QHBoxLayout, QLineEdit, QPushButton, QVBoxLayout

from .task_components import label


class XingchiImportDialog(QDialog):
    submitted = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("导入星驰登录账号")
        self.setMinimumWidth(500)
        self.setModal(True)
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        self.instructions = label(
            "先在常用浏览器完成登录，再按 F12 → 应用/Application → 本地存储/Local Storage → "
            "https://api.xingchiapi.com，复制 auth_token 和 refresh_token。"
            "请确认域名完全一致；只在本机输入。", muted=True)
        layout.addWidget(self.instructions)
        form = QFormLayout()
        self.auth_token = QLineEdit()
        self.auth_token.setObjectName("xingchi_import_auth_token")
        self.auth_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.auth_token.setPlaceholderText("必填：官网本地存储中的 auth_token")
        form.addRow("auth_token（必填）", self.auth_token)
        self.refresh_token = QLineEdit()
        self.refresh_token.setObjectName("xingchi_import_refresh_token")
        self.refresh_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.refresh_token.setPlaceholderText("可选：同一登录会话的 refresh_token")
        form.addRow("refresh_token（可选）", self.refresh_token)
        layout.addLayout(form)
        self.message = label("验证成功后会添加到星驰账号列表，不修改下方设置。", muted=True)
        layout.addWidget(self.message)
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        self.submit_button = QPushButton("验证并导入")
        self.submit_button.clicked.connect(self.submit)
        actions.addWidget(self.submit_button)
        layout.addLayout(actions)
        self.finished.connect(self.clear_credentials)

    def clear_credentials(self, *_args):
        self.auth_token.clear()
        self.refresh_token.clear()

    def submit(self):
        auth_token = self.auth_token.text().strip()
        refresh_token = self.refresh_token.text().strip()
        if not auth_token:
            self.message.setText("请填写 auth_token。")
            self.auth_token.setFocus()
            return
        # Close and clear the temporary form before starting the request.
        self.accept()
        self.submitted.emit(auth_token, refresh_token)
