"""Consistent, compact runtime logs with the newest output at the bottom."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QPlainTextEdit


def compact_log_text(value):
    """Remove empty output lines without changing meaningful log indentation."""
    return "\n".join(line for line in str(value or "").splitlines() if line.strip())


def chronological_entries(entries):
    """Return an oldest-first copy when a complete ordering key is available.

    Sequence numbers are authoritative. Otherwise use ISO dates or clock times;
    incomplete or unrecognised metadata keeps the source's original ordering.
    """
    rows = list(entries or [])
    if not rows or not all(isinstance(row, dict) for row in rows):
        return rows
    for key in ("seq", "id"):
        try:
            values = [int(row[key]) for row in rows]
        except (KeyError, ValueError, TypeError, OverflowError):
            continue
        return [row for _, row in sorted(zip(values, rows), key=lambda pair: pair[0])]
    for key in ("time", "at", "timestamp", "ts", "t"):
        if not all(row.get(key) is not None for row in rows):
            continue
        try:
            values = [float(row[key]) for row in rows]
        except (ValueError, TypeError, OverflowError):
            try:
                values = [datetime.fromisoformat(str(row[key]).replace("Z", "+00:00")).timestamp()
                          for row in rows]
            except (ValueError, TypeError, OverflowError, OSError):
                try:
                    values = [datetime.strptime(str(row[key]), "%H:%M:%S") for row in rows]
                except (ValueError, TypeError):
                    continue
        return [row for _, row in sorted(zip(values, rows), key=lambda pair: pair[0])]
    return rows


class RuntimeLog(QPlainTextEdit):
    """Read-only log output shared by every native task page."""

    def __init__(self, parent=None, *, max_blocks=5000):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setMaximumBlockCount(max_blocks)
        self.setMinimumWidth(220)
        self.setAccessibleName("运行日志，最新内容在底部")
        self._tail_timer = QTimer(self)
        self._tail_timer.setSingleShot(True)
        self._tail_timer.timeout.connect(self.scroll_to_bottom)

    def scroll_to_bottom(self):
        bar = self.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _follow_latest(self):
        self.scroll_to_bottom()
        # The viewport can gain its final geometry only after the current event.
        self._tail_timer.start(0)

    def setPlainText(self, text):
        text = compact_log_text(text)
        current = self.toPlainText()
        if text == current:
            return
        if current and text.startswith(current + "\n"):
            super().appendPlainText(text[len(current) + 1:])
        else:
            super().setPlainText(text)
        self._follow_latest()

    def appendPlainText(self, text):
        text = compact_log_text(text)
        if text:
            super().appendPlainText(text)
            self._follow_latest()

    def showEvent(self, event):
        super().showEvent(event)
        self._follow_latest()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_tail_timer"):
            self._follow_latest()
