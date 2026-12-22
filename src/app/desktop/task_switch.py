"""任务左上角的「一键执行」开关控件。"""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPalette
from PySide6.QtWidgets import QAbstractButton, QHBoxLayout, QLabel, QWidget

from app import task_switches

SWITCH_TOOLTIP = "开启后，点“一键执行任务”或侧栏“一键签到”会运行此任务；关闭后一键执行会跳过它，单独点启动 / 执行任务仍可手动运行。"


class TaskSwitch(QAbstractButton):
    """圆角拨动开关：开 = 高亮轨道 + 右侧圆点，关 = 灰色轨道 + 左侧圆点。"""

    def __init__(self, checked: bool = True, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(bool(checked))
        self.setFixedSize(42, 24)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("一键执行开关")
        self.setToolTip(SWITCH_TOOLTIP)

    def sizeHint(self) -> QSize:
        return QSize(42, 24)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect().adjusted(1, 1, -1, -1)
        radius = rect.height() / 2.0
        palette = self.palette()
        if self.isChecked():
            track = palette.color(QPalette.ColorRole.Highlight)
        else:
            track = palette.color(QPalette.ColorRole.Mid)
        if not self.isEnabled():
            track.setAlpha(110)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track)
        painter.drawRoundedRect(rect, radius, radius)
        diameter = rect.height() - 4
        knob_x = rect.right() - diameter - 2 if self.isChecked() else rect.left() + 2
        painter.setBrush(QColor("#ffffff"))
        painter.drawEllipse(knob_x, rect.top() + 2, diameter, diameter)
        painter.end()


class TaskSwitchBar(QWidget):
    """任务页左上角的开关行：开关 + 文字状态；切换时持久化并发出 toggled。"""

    toggled = Signal(bool)

    def __init__(self, group: str, key: str = "", parent=None):
        super().__init__(parent)
        self.group = str(group or "")
        self.key = str(key or "")
        self._binding = False
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.switch = TaskSwitch(True, self)
        self.label = QLabel("")
        self.label.setWordWrap(True)
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setProperty("role", "muted")
        layout.addWidget(self.switch)
        layout.addWidget(self.label)
        layout.addStretch()
        self.switch.toggled.connect(self._on_toggled)
        if self.key:
            self.bind(self.group, self.key)
        else:
            self._refresh_text()

    def bind(self, group: str, key: str):
        """绑定到某个任务并回填已保存的开关状态（不会触发保存）。"""
        self.group = str(group or "")
        self.key = str(key or "")
        enabled = task_switches.is_task_enabled(self.group, self.key) if self.key else True
        self._binding = True
        try:
            self.switch.setChecked(bool(enabled))
        finally:
            self._binding = False
        self._refresh_text()

    def isChecked(self) -> bool:
        return self.switch.isChecked()

    def setChecked(self, checked: bool):
        self.switch.setChecked(bool(checked))

    def _refresh_text(self):
        self.label.setText("一键执行：开启" if self.switch.isChecked() else "一键执行：关闭")

    def _on_toggled(self, checked: bool):
        if self._binding or not self.key:
            return
        task_switches.set_task_enabled(self.group, self.key, bool(checked))
        self._refresh_text()
        self.toggled.emit(bool(checked))