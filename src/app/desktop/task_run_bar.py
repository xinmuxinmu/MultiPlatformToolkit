"""顶部「一键执行任务」工具栏：给多标签任务页统一启动已开启的默认任务。

每个任务左上角都有一个「一键执行」开关（TaskSwitchBar）。一键执行只会启动
开关处于开启状态的任务；关闭的任务会被跳过，但仍可在对应标签页单独启动。
"""
from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QPushButton

from .service_pages import _label


def _page_busy(page) -> bool:
    state = getattr(page, "state", None)
    running = bool(state.get("running")) if isinstance(state, dict) else False
    return bool(getattr(page, "_starting", False) or getattr(page, "_running", False) or running)


class TaskRunBar:
    """页面顶部的「一键执行任务」入口。

    entries 为 [(标签名, 页面), ...]；页面沿用 SimplePlatformPage 约定：
    start() 返回是否已提交，_starting / _running / state["running"] 表示进行中，
    batch_enabled() 表示任务左上角开关是否开启（缺省视为开启）。
    """

    def __init__(self, entries, hint, tooltip=""):
        self.entries = [(name, page) for name, page in entries]
        self.hint = hint
        self.label = _label(hint)
        self.button = QPushButton("一键执行任务")
        self.button.setObjectName("runAllTasksButton")
        self.button.setProperty("variant", "primary")
        if tooltip:
            self.button.setToolTip(tooltip)
        self.button.clicked.connect(self.run_all)
        self._active = False
        self._started: list[str] = []
        self._refused: list[str] = []
        self._busy_notice = False
        for _name, page in self.entries:
            bar = getattr(page, "task_switch", None)
            if bar is not None:
                try:
                    bar.toggled.connect(lambda _checked: self.update())
                except Exception:  # noqa: BLE001
                    pass

    def row(self) -> QHBoxLayout:
        layout = QHBoxLayout()
        layout.setSpacing(8)
        layout.addWidget(self.label, 1)
        layout.addWidget(self.button)
        return layout

    @staticmethod
    def _page_enabled(page) -> bool:
        checker = getattr(page, "batch_enabled", None)
        if callable(checker):
            try:
                return bool(checker())
            except Exception:  # noqa: BLE001
                return True
        return True

    def enabled_entries(self) -> list[tuple[str, object]]:
        return [(name, page) for name, page in self.entries if self._page_enabled(page)]

    def disabled_names(self) -> list[str]:
        return [name for name, page in self.entries if not self._page_enabled(page)]

    def busy_names(self) -> list[str]:
        return [name for name, page in self.enabled_entries() if _page_busy(page)]

    def _disabled_suffix(self) -> str:
        disabled = self.disabled_names()
        return f"已关闭跳过：{'、'.join(disabled)}。" if disabled else ""

    def _idle_text(self) -> str:
        return self.hint + self._disabled_suffix()

    def run_all(self) -> bool:
        enabled = self.enabled_entries()
        disabled = self.disabled_names()
        if not enabled:
            self._active = False
            self._busy_notice = False
            self.label.setText("没有开启可一键执行的任务：请先打开至少一个任务左上角的开关。")
            return False
        busy = self.busy_names()
        if busy:
            self.update()
            if not self._active:
                self._busy_notice = True
                self.label.setText("正在执行：" + "、".join(busy) + "。请等本轮结束再点“一键执行任务”。"
                                   + self._disabled_suffix())
            return False
        self._busy_notice = False
        self._active = True
        self._started, self._refused = [], []
        for name, page in enabled:
            try:
                accepted = bool(page.start())
            except Exception:  # noqa: BLE001 - 单个标签出错不能挡住其它标签
                accepted = False
            (self._started if accepted else self._refused).append(name)
        if not self._started:
            self._active = False
            message = "没有启动任何任务：" + "、".join(self._refused) + " 未启动，请到对应标签页查看原因。"
            if disabled:
                message += "已关闭跳过：" + "、".join(disabled) + "。"
            self.label.setText(message)
            self.button.setEnabled(True)
            return False
        self.update()
        return True

    def update(self):
        enabled = self.enabled_entries()
        busy = self.busy_names()
        disabled = self.disabled_names()
        if self._active:
            if busy:
                parts = ["执行中：" + "、".join(busy)]
                done = [name for name in self._started if name not in busy]
                if done:
                    parts.append("已结束：" + "、".join(done))
                if self._refused:
                    parts.append("未启动：" + "、".join(self._refused))
                if disabled:
                    parts.append("已关闭跳过：" + "、".join(disabled))
                self.label.setText("一键执行任务 · " + "；".join(parts) + "。")
                self.button.setEnabled(False)
                return
            self._active = False
            message = "本轮一键执行已结束：" + "、".join(self._started) + "。"
            if self._refused:
                message += "未启动：" + "、".join(self._refused) + "。"
            if disabled:
                message += "已关闭跳过：" + "、".join(disabled) + "。"
            self.label.setText(message + "请到对应标签页查看结果。")
            self.button.setEnabled(True)
            return
        if not busy and self._busy_notice:
            self._busy_notice = False
            self.label.setText(self._idle_text() if enabled else "没有开启可一键执行的任务：请先打开至少一个任务左上角的开关。")
        elif not busy and not enabled:
            self.label.setText("没有开启可一键执行的任务：请先打开至少一个任务左上角的开关。")
        elif not busy:
            self.label.setText(self._idle_text())
        self.button.setEnabled(not busy)