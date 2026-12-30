"""Three-step views for music platforms and one-click check-in."""
from __future__ import annotations

import base64
from copy import deepcopy
import time

from PySide6.QtCore import Qt, QTime, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QHBoxLayout, QLabel, QLayout, QPlainTextEdit, QPushButton,
    QScrollArea, QTabWidget, QTimeEdit, QVBoxLayout, QWidget,
)

from .global_checkin import CheckinTask
from .simple_platform_pages import (
    SimpleApiTaskPage, _format_task_result, _task_log_text,
)
from .task_components import Fold, KugouLoginDialog, TaskSettingsEditor, overview_data
from .service_pages import _Card, _button, _label
from .task_run_bar import TaskRunBar


SIGNIN_TARGETS = ("weibo", "pojie", "tieba")
SIGNIN_LABELS = {"weibo": "微博超话", "pojie": "吾爱破解", "tieba": "百度贴吧"}


def _format_signin_result(summary, logs, targets=None):
    summary = summary if isinstance(summary, dict) else {}
    logs = logs if isinstance(logs, list) else []
    lines = []
    top_error = str(summary.get("error") or "").strip()
    if top_error:
        lines.append("执行失败：" + top_error)
    rows = [(key, summary.get(key)) for key in (targets or SIGNIN_TARGETS)
            if isinstance(summary.get(key), dict)]
    if rows:
        if not top_error:
            lines.append("执行结果：")
        for key, item in rows:
            label = SIGNIN_LABELS[key]
            error = str(item.get("error") or "").strip()
            if error:
                lines.append(f"{label}：失败 — {error}")
                continue
            parts = []
            for field_name, text in (("ok", "成功"), ("already", "已签"), ("fail", "失败")):
                value = item.get(field_name)
                if type(value) is int and value:
                    parts.append(f"{text} {value}")
            lines.append(f"{label}：" + ("，".join(parts) if parts else "没有需要签到的项目"))
            for detail in item.get("items") or []:
                if isinstance(detail, dict) and detail.get("state") in ("fail", "pending"):
                    lines.append(f"  {detail.get('name') or '签到'}：失败 — {detail.get('msg') or '未完成'}")
    elif not top_error:
        names = "、".join(SIGNIN_LABELS[key] for key in (targets or SIGNIN_TARGETS))
        lines.append(f"{names}：尚无执行结果，请点击“启动”。")
    details = _task_log_text(logs)
    if details:
        lines.extend(("本次日志：", details))
    return "\n".join(lines)


def _qq_medal_progress(summary):
    """勋章累计进度与本轮各入口的执行计数分别显示。"""
    medal = summary.get("medal")
    if not isinstance(medal, dict):
        return []
    lines = []
    for row in medal.get("medals") or []:
        if not isinstance(row, dict) or row.get("unselected") or not row.get("task_total"):
            continue
        total, done = row["task_total"], row.get("task_done", 0)
        tasks = [t for t in row.get("tasks") or [] if isinstance(t, dict)]
        scope = "上次进度，待核对" if row.get("task_verified") is False else "勋章任务"
        parts = [f"{row.get('name') or '所选歌手'} · {scope} {done}/{total}"]
        paid = [t for t in tasks if t.get("capability") == "paid"]
        if paid and len(tasks) == total and len(paid) < total:
            nonpaid_done = sum(t.get("done") is True for t in tasks if t.get("capability") != "paid")
            parts.append(f"扣除付费和会员项后 {nonpaid_done}/{total - len(paid)}")
        if row.get("task_fail"):
            parts.append(f"主任务失败 {row['task_fail']}")
        if row.get("extra_fail"):
            parts.append(f"额外任务失败 {row['extra_fail']}")
        free_pending = row.get("free_pending") or {}
        if free_pending.get("total"):
            parts.append(f"本轮免费待办 {free_pending['total']} 项，其中额外入口 {len(free_pending.get('extra') or [])} 项")
        lines.append("，".join(parts))
    return lines


def _format_qq_recheck(data):
    lines = []
    for row in data.get("medals") or []:
        name = row.get("name") or "所选歌手"
        if row.get("task_error"):
            lines.append(f"{name} · 核对失败，{row['task_error']}")
            continue
        if not row.get("task_total"):
            lines.append(f"{name} · 本次未返回勋章任务")
            continue
        lines.extend(_qq_medal_progress({"medal": {"medals": [row]}}))
        pending = [t for t in row["tasks"] if not t["done"] and t["capability"] != "paid"]
        if not pending:
            lines.append("  未发现待完成的非付费项目。")
        for task in pending:
            progress = f"{task['finish']}/{task['need']}" if task["need"] else "未完成"
            lines.append(f"  {progress}  {task['name']}")
    return "\n".join(lines) or "本次未返回勋章任务。"


def _format_music_result(prefix, summary, logs):
    summary = summary if isinstance(summary, dict) else {}
    if prefix != "/qq" or not summary or summary.get("error"):
        return _format_task_result(summary, logs)
    totals = {"done": 0, "fail": 0, "skipped": 0}
    found = False
    if any(field in summary for field in totals):
        found = True
        for field in totals:
            value = summary.get(field)
            totals[field] = value if type(value) is int else 0
    else:
        for value in summary.values():
            if not isinstance(value, dict):
                continue
            row_found = any(field in value for field in totals)
            if row_found:
                found = True
            for field in totals:
                v = value.get(field)
                if type(v) is int:
                    totals[field] += v
    lines = []
    if found:
        parts = [f"成功 {totals['done']}"] if totals["done"] else []
        if totals["skipped"]:
            parts.append(f"跳过 {totals['skipped']}")
        if totals["fail"]:
            parts.append(f"失败 {totals['fail']}")
        head = "部分失败" if totals["fail"] and (totals["done"] or totals["skipped"]) else (
            "执行失败" if totals["fail"] and not totals["done"] else "执行结果")
        lines.append(head + ("：" + "，".join(parts) if parts else "：任务已完成。"))
    else:
        lines.append("执行结果：任务已完成。")
    lines.extend(_qq_medal_progress(summary))
    details = _task_log_text(logs)
    if details:
        lines.extend(("本次日志：", details))
    return "\n".join(lines)


class MusicSimplePage(SimpleApiTaskPage):
    def __init__(self, api, prefix, title, parent=None):
        super().__init__(api, parent)
        self.prefix = prefix
        self.title = title
        self.setProperty("platform", prefix)
        self.start_note.setText("使用当前登录态执行已保存的默认任务配置。")
        self.recheck_button = None
        self.schedule_button = None
        self._checking_medals = False
        self._schedule_editor = None
        self._schedule_poll_at = 0
        if prefix == "/qq":
            self.schedule_button = _button("自动任务与定时", self._schedule_dialog, self.start_row)
            self.schedule_button.setEnabled(False)
            self.start_note.setTextFormat(Qt.TextFormat.PlainText)
            self.recheck_button = _button("核对勋章进度", self._recheck_medals, self.start_row)
            self.recheck_button.setToolTip("只查询所选歌手的勋章任务，不执行任务或消耗次数。")
            self.recheck_button.setEnabled(False)

    def _update_controls(self):
        super()._update_controls()
        if getattr(self, "schedule_button", None) is not None:
            self.schedule_button.setEnabled(self._state_loaded and self._schedule_editor is None)
        if getattr(self, "recheck_button", None) is not None:
            self.recheck_button.setEnabled(self._configured and self.start_button.isEnabled()
                                           and not self._checking_medals)

    def has_pending_account_operation(self):
        return (self._checking_medals or self._schedule_editor is not None
                or super().has_pending_account_operation())

    def poll(self):
        super().poll()
        if (self.prefix == "/qq" and self.isVisible() and not self.has_pending_account_operation()
                and (self._state.get("music") or {}).get("schedule_enabled")
                and time.monotonic() >= self._schedule_poll_at):
            self._schedule_poll_at = time.monotonic() + 20
            self.refresh()

    def _fit_schedule_note(self):
        if self.prefix == "/qq" and self.isVisible():
            label = self.start_note
            label.setMinimumHeight(max(0, label.heightForWidth(label.width())))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_schedule_note()

    def _schedule_dialog(self):
        if self._schedule_editor is not None or not self._state_loaded:
            return
        config = self._state.get("music") or {}
        dialog = QDialog(self)
        self._schedule_editor = dialog
        self._update_controls()
        dialog.setWindowTitle("QQ 音乐 · 自动任务设置")
        dialog.setMinimumWidth(480)
        layout = QVBoxLayout(dialog)
        layout.addWidget(_label("免费任务 · 点击启动和每日定时都生效"))
        farm_options = {}
        for key, title, default in (
            ("http_only", "任务仅用 HTTP，不启动浏览器或客户端", True),
            ("farm_rewards_enable", "自动领取农场每日签到和免费通行证奖励", True),
            ("farm_harvest_enable", "种乐迷花没有空地时，允许收获 1 株成熟普通作物", False),
            ("miner_browser_enable", "旧矿工网页设置（已停用，免费模式使用 HTTP）", False),
        ):
            option = QCheckBox(title)
            option.setObjectName(key)
            option.setChecked(config.get(key, default) is True)
            farm_options[key] = (option, option.isChecked())
            layout.addWidget(option)
        miner_option = farm_options["miner_browser_enable"][0]
        miner_option.setEnabled(False)
        layout.addWidget(_label("广告和广告换次数均属于免费任务。仅 HTTP 模式会保留尚未接入的客户端任务，不会打开本机窗口。"))
        layout.addWidget(_label("仅处理所选歌手的农场。先核实花种，再收一株普通单季作物。果实保留在仓库，不买种、不催熟。"))
        layout.addSpacing(8)
        layout.addWidget(_label("每日定时"))
        row = QHBoxLayout()
        enabled = QCheckBox("每天按北京时间执行")
        enabled.setObjectName("schedule_enabled")
        enabled.setChecked(config.get("schedule_enabled") is True)
        at = QTimeEdit()
        at.setDisplayFormat("HH:mm")
        value = QTime.fromString(str(config.get("schedule_time")), "HH:mm")
        at.setTime(value if value.isValid() else QTime(9, 30))
        row.addWidget(enabled)
        row.addWidget(at)
        layout.addLayout(row)
        follow = QCheckBox("执行后自动核对进度，补做新开放的免费浏览和乐迷花种收")
        follow.setObjectName("schedule_followup")
        follow.setChecked(config.get("schedule_followup", True) is True)
        layout.addWidget(follow)
        supported = all(config.get(k, True) is True
                        for k in ("auto_all_free", "medal_enable", "medal_tasks_enable"))

        def toggle(checked):
            at.setEnabled(checked)
            follow.setEnabled(checked and supported)

        toggle(enabled.isChecked())
        enabled.toggled.connect(toggle)
        layout.addWidget(_label("应用需保持运行。错过时间会补跑一次，当天已触发后不重复。"))
        if supported:
            layout.addWidget(_label("结束后约 2 分钟、30 分钟和 3 小时核对所选歌手。仅使用已有的普通乐迷花，不重复抽卡或开局。"))
        else:
            layout.addWidget(_label("自动复核需同时开启乐迷勋章、勋章页任务和全部免费任务。"))
        note = _label("")
        note.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(note)
        actions = QHBoxLayout()
        actions.addStretch()
        layout.addLayout(actions)

        def close(_result):
            self._schedule_editor = None
            self._update_controls()
            dialog.deleteLater()

        def failed(message):
            if self._schedule_editor is dialog:
                note.setText("保存失败，" + str(message or "请稍后再试。"))
                dialog.setEnabled(True)

        def saved(data):
            if not isinstance(data, dict) or data.get("ok") is not True:
                failed(data.get("error") if isinstance(data, dict) else "")
                return
            if self._schedule_editor is dialog:
                dialog.accept()
            self._serial += 1
            self._refresh_inflight = False
            self.refresh()

        def submit():
            dialog.setEnabled(False)
            changes = {"schedule_enabled": enabled.isChecked(), "schedule_time": at.time().toString("HH:mm"),
                       "schedule_followup": follow.isChecked()}
            changes.update({key: option.isChecked() for key, (option, original) in farm_options.items()
                            if option.isChecked() != original})
            try:
                self.api.post("/qq/api/save", saved, body={"music": changes}, quiet=True, error=failed)
            except Exception as exc:
                failed(str(exc))

        _button("取消", dialog.reject, actions)
        _button("保存", submit, actions, "primary")
        dialog.finished.connect(close)
        dialog.open()

    def _recheck_medals(self):
        if not self.recheck_button or not self.recheck_button.isEnabled():
            return
        self._checking_medals = True
        self._update_controls()
        dialog = QDialog(self)
        dialog.setWindowTitle("QQ 音乐 · 所选勋章进度")
        dialog.resize(600, 410)
        layout = QVBoxLayout(dialog)
        layout.addWidget(_label("只读核对勋章主任务。下方列出尚未完成的非付费项目，本次执行日志保持不变。"))
        content = QPlainTextEdit("正在核对所选歌手的勋章进度…", dialog)
        content.setReadOnly(True)
        layout.addWidget(content)
        _button("关闭", dialog.close, layout)
        dialog.open()

        def finish(text):
            self._checking_medals = False
            self._update_controls()
            if dialog.isVisible():
                content.setPlainText(text)
                dialog.finished.connect(dialog.deleteLater)
            else:
                dialog.deleteLater()

        def loaded(data):
            if isinstance(data, dict) and data.get("ok") is True:
                finish(_format_qq_recheck(data))
            else:
                finish("未取得有效的勋章进度，请稍后再试。")

        def failed(message):
            finish("勋章进度核对失败，" + str(message or "请稍后再试。"))

        try:
            self.api.get("/qq/api/medal-progress", loaded, quiet=True, error=failed)
        except Exception as exc:
            failed(str(exc))

    def _render_login(self, data):
        overview = overview_data(self.prefix, data)
        config = data.get("music" if self.prefix == "/qq" else "config")
        config = config if isinstance(config, dict) else {}
        cached = data.get("cached") if isinstance(data.get("cached"), dict) else {}
        group = cached.get("group") if isinstance(cached.get("group"), dict) else {}
        login = str(overview.get("login") or "登录状态未确认。").strip()
        configured = bool(config.get("cookie") or config.get("token"))
        self._configured = configured
        if self.prefix == "/qq":
            name = str(cached.get("nickname") or "").strip()
            schedule = data.get("scheduler") or {}
            self._schedule_poll_at = time.monotonic() + 20
            if not config.get("schedule_enabled"):
                note = "可开启每日自动执行，按所选歌手运行。"
            elif schedule.get("active") is False:
                note = "定时服务未启动，请重新打开应用。"
            elif not configured:
                note = "已开启定时，请先登录 QQ 音乐。"
            else:
                note = schedule.get("message") or "每日定时已开启，应用需保持运行。"
            self.start_note.setText(note)
            self.start_note.setToolTip(note)
            self._fit_schedule_note()
        elif self.prefix == "/netease-fans":
            name = str(group.get("name") or config.get("artist_name") or "").strip()
        else:
            name = str(cached.get("nickname") or "").strip()
        if login == "已登录" and name:
            text = "已登录：" + name
        elif login == "已保存登录态" and name:
            text = "已保存登录态：" + name
        elif not configured and login in {"未配置登录态", "未配置登录态，请点击“登录”"}:
            text = "未配置登录态，请点击“登录”。"
        else:
            text = login
        metrics = " · ".join(f"{label}：{value}" for label, value in overview.get("metrics") or []
                            if value not in (None, "", "—"))
        if metrics:
            text += "\n" + metrics
        self._set_login_status(text)

    def _render_result(self, running):
        if running:
            text = "执行中…"
            history = _task_log_text(self._last_logs)
            if history:
                text += "\n" + history
            self._set_result(text)
            return
        if self._prefer_local_result:
            return
        text = _format_music_result(self.prefix, self._summary, self._last_logs)
        if self.prefix == "/qq":
            schedule = self._state.get("scheduler") or {}
            trigger = schedule.get("last_trigger") or {}
            if not text and trigger.get("result") and schedule.get("today") == trigger.get("date"):
                text = "今日定时记录\n" + str(schedule.get("message") or "")
            elif text and self._summary and schedule.get("progress"):
                text = "主任务结束时的记录（最新进度见上方复核结果）\n" + text
        if text:
            scroll = self.result_view.verticalScrollBar()
            show_summary = (self.prefix == "/qq" and self._summary and text != self._result_text
                            and not self.result_view.textCursor().hasSelection()
                            and scroll.value() >= scroll.maximum() - 1)
            self._set_result(text)
            if show_summary:
                scroll.setValue(scroll.minimum())

    def _after_login(self):
        if self.prefix == "/kugou":
            self._login_kugou()
            return
        dialog = MusicBrowserLoginDialog(self.api, self.prefix, self.title, self)
        dialog.begin()
        dialog.exec()
        if dialog.saved:
            self._prefer_local_result = True
            self._set_result("登录成功：" + (dialog.message or "登录态已保存。"))
        elif dialog.message:
            self._prefer_local_result = True
            self._set_result("登录未完成：" + dialog.message)
        self.refresh()

    def _login_kugou(self):
        dialog = KugouLoginDialog(self.api, "standard", self)
        saved = []
        unverified = []
        dialog.saved.connect(lambda: saved.append(True))
        dialog.unverified.connect(lambda msg: unverified.append(str(msg)))
        dialog.start()
        dialog.exec()
        if saved:
            self._prefer_local_result = True
            self._set_result("登录成功：酷狗登录态已保存。")
        elif unverified:
            self._prefer_local_result = True
            self._set_result("登录未完成：" + unverified[-1])
        self.refresh()


class MusicBrowserLoginDialog(QDialog):
    """Open the real browser login window and grab the saved session automatically."""

    def __init__(self, api, prefix, platform_name, parent=None):
        super().__init__(parent)
        self.api = api
        self.prefix = prefix
        self.platform_name = platform_name
        self.saved = False
        self.message = ""
        self._closed = False
        self._start_inflight = False
        self._poll_inflight = False
        self._grab_inflight = False
        self._next_grab = 0.0

        self.setWindowTitle(f"{platform_name}登录")
        self.setMinimumWidth(430)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        title = QLabel(f"登录 {platform_name}")
        title.setStyleSheet("font-size: 16px; font-weight: 600;")
        layout.addWidget(title)
        self.status = QLabel("准备打开登录窗口…")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        hint = QLabel("在弹出的浏览器窗口里完成登录，程序会自动读取并保存登录态。")
        hint.setWordWrap(True)
        hint.setProperty("role", "muted")
        layout.addWidget(hint)
        actions = QHBoxLayout()
        actions.addStretch()
        self.retry_button = QPushButton("重新打开登录窗口")
        self.retry_button.setEnabled(False)
        self.retry_button.clicked.connect(self.begin)
        close_button = QPushButton("关闭")
        close_button.clicked.connect(self.accept)
        actions.addWidget(self.retry_button)
        actions.addWidget(close_button)
        layout.addLayout(actions)

        self.timer = QTimer(self)
        self.timer.setInterval(1500)
        self.timer.timeout.connect(self._poll_status)

    def begin(self):
        if self._closed or self._start_inflight:
            return
        self._start_inflight = True
        self._grab_inflight = False
        self._next_grab = 0.0
        self.saved = False
        self.message = ""
        self.retry_button.setEnabled(False)
        self._set_status("正在打开登录窗口…", error=False)

        def loaded(data):
            self._start_inflight = False
            if self._closed:
                return
            data = data if isinstance(data, dict) else {}
            error = str(data.get("error") or "").strip()
            if data.get("ok") is False:
                self._fail("打开登录窗口失败：" + (error or "平台未返回原因。"))
                return
            note = str(data.get("note") or "").strip()
            self._set_status(note or "登录窗口已打开，请在浏览器里完成登录；程序会自动读取并保存登录态。",
                             error=False)
            self.timer.start()

        def failed(message):
            self._start_inflight = False
            if self._closed:
                return
            self._fail("打开登录窗口失败：" + str(message or "本机服务未返回原因。"))

        try:
            self.api.post(self.prefix + "/api/login", loaded, body={}, quiet=True, error=failed)
        except Exception as exc:
            failed(str(exc))

    def _poll_status(self):
        if self._closed or self._poll_inflight:
            return
        self._poll_inflight = True

        def loaded(data):
            self._poll_inflight = False
            if self._closed:
                return
            data = data if isinstance(data, dict) else {}
            stage = str(data.get("stage") or "")
            msg = str(data.get("msg") or "").strip()
            if stage == "error":
                self._fail(msg or "登录失败：登录窗口已关闭或登录超时。")
                return
            if stage == "success":
                self._success(msg or "登录成功，登录态已保存。")
                return
            if stage == "launching":
                self._set_status(msg or "正在打开登录窗口…", error=False)
                return
            if stage == "waiting":
                self._set_status(msg or f"请在弹出的窗口里登录{self.platform_name}，完成后会自动保存。",
                                 error=False)
                if not self._grab_inflight and time.monotonic() >= self._next_grab:
                    self._grab()
                return
            self._set_status(msg or "等待登录窗口…", error=False)

        def failed(message):
            self._poll_inflight = False
            if self._closed:
                return
            self._fail("读取登录状态失败：" + str(message or "本机服务未返回原因。"))

        try:
            self.api.get(self.prefix + "/api/login-status", loaded, quiet=True, error=failed)
        except Exception as exc:
            failed(str(exc))

    def _grab(self):
        if self._closed or self._grab_inflight:
            return
        self._grab_inflight = True
        self._next_grab = time.monotonic() + 2.5

        def loaded(data):
            self._grab_inflight = False
            if self._closed:
                return
            data = data if isinstance(data, dict) else {}
            stage = str(data.get("stage") or "")
            msg = str(data.get("msg") or "").strip()
            if stage == "success":
                self._success(msg or "登录成功，登录态已保存。")
            elif stage == "error":
                self._fail(msg or "读取登录态失败。")
            elif msg:
                self._set_status(msg, error=False)

        def failed(message):
            self._grab_inflight = False
            if self._closed:
                return
            self._fail("读取并保存登录态失败：" + str(message or "本机服务未返回原因。"))

        try:
            self.api.post(self.prefix + "/api/login-grab", loaded, body={}, quiet=True,
                          error=failed, done=lambda: setattr(self, "_grab_inflight", False))
        except Exception as exc:
            failed(str(exc))

    def _set_status(self, text, *, error=False):
        self.status.setStyleSheet("color: #b91c1c;" if error else "")
        self.status.setText(str(text or ""))

    def _fail(self, message):
        self.timer.stop()
        self.message = str(message or "登录失败。")
        self.retry_button.setEnabled(True)
        self._set_status(self.message, error=True)

    def _success(self, message):
        self.timer.stop()
        self.saved = True
        self.message = str(message or "登录成功，登录态已保存。")
        self._set_status(self.message, error=False)
        self.accept()

    def closeEvent(self, event):
        self._closed = True
        self.timer.stop()
        super().closeEvent(event)

    def done(self, result):
        self._closed = True
        self.timer.stop()
        super().done(result)


class _QuickBrowserLoginPanel(QWidget):
    """Browser login helper for one-click check-in platforms."""

    def __init__(self, api, label, name, start_path, status_path, grab_path,
                 on_saved, parent=None):
        super().__init__(parent)
        self.api = api
        self.label = label
        self.name = name
        self.start_path = start_path
        self.status_path = status_path
        self.grab_path = grab_path
        self.on_saved = on_saved
        self._closed = False
        self._start_inflight = False
        self._poll_inflight = False
        self._grab_inflight = False
        self._next_grab = 0.0
        self._stage = "idle"

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 10, 4, 4)
        layout.setSpacing(12)
        self.status = QLabel(f"点击下方按钮打开浏览器，登录{name}。登录成功后会自动保存登录态。")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.action_button = QPushButton(f"打开浏览器登录{name}")
        self.action_button.clicked.connect(self.start)
        actions.addWidget(self.action_button)
        actions.addStretch()
        layout.addLayout(actions)
        layout.addStretch()

        self.timer = QTimer(self)
        self.timer.setInterval(1500)
        self.timer.timeout.connect(self._poll_status)

    def start(self):
        if self._closed or self._start_inflight:
            return
        if self._stage in {"launching", "waiting"}:
            return
        self._start_inflight = True
        self._grab_inflight = False
        self._next_grab = 0.0
        self._stage = "launching"
        self.action_button.setEnabled(False)
        self._set_status(f"正在打开{self.name}登录窗口…", error=False)

        def loaded(data):
            self._start_inflight = False
            if self._closed:
                return
            data = data if isinstance(data, dict) else {}
            error = str(data.get("error") or "").strip()
            if data.get("ok") is False:
                self._fail("打开登录窗口失败：" + (error or "平台未返回原因。"))
                return
            note = str(data.get("note") or "").strip()
            self._set_status(note or f"登录窗口已打开，请完成登录；程序会自动读取并保存登录态。",
                             error=False)
            self.timer.start()

        def failed(message):
            self._start_inflight = False
            if self._closed:
                return
            self._fail("打开登录窗口失败：" + str(message or "本机服务未返回原因。"))

        try:
            self.api.post(self.start_path, loaded, body={}, quiet=True, error=failed)
        except Exception as exc:
            failed(str(exc))

    def _poll_status(self):
        if self._closed or self._poll_inflight:
            return
        self._poll_inflight = True

        def loaded(data):
            self._poll_inflight = False
            if self._closed:
                return
            data = data if isinstance(data, dict) else {}
            stage = str(data.get("stage") or "")
            msg = str(data.get("msg") or "").strip()
            if stage == "error":
                self._fail(msg or "登录失败：登录窗口已关闭或登录超时。")
                return
            if stage == "success":
                self._success(msg or "登录成功，登录态已保存。")
                return
            if stage == "launching":
                self._stage = "launching"
                self._set_status(msg or f"正在打开{self.name}登录窗口…", error=False)
                return
            if stage == "waiting":
                self._stage = "waiting"
                self._set_status(msg or f"请在弹出的窗口里登录{self.name}，完成后会自动保存。",
                                 error=False)
                if not self._grab_inflight and time.monotonic() >= self._next_grab:
                    self._grab()
                return
            self._set_status(msg or "等待登录窗口…", error=False)

        def failed(message):
            self._poll_inflight = False
            if self._closed:
                return
            self._fail("读取登录状态失败：" + str(message or "本机服务未返回原因。"))

        try:
            self.api.get(self.status_path, loaded, quiet=True, error=failed)
        except Exception as exc:
            failed(str(exc))

    def _grab(self):
        if self._closed or self._grab_inflight:
            return
        self._grab_inflight = True
        self._next_grab = time.monotonic() + 2.5

        def loaded(data):
            self._grab_inflight = False
            if self._closed:
                return
            data = data if isinstance(data, dict) else {}
            stage = str(data.get("stage") or "")
            msg = str(data.get("msg") or "").strip()
            if stage == "success":
                self._success(msg or "登录成功，登录态已保存。")
            elif stage == "error":
                self._fail(msg or "读取登录态失败。")
            elif msg:
                self._set_status(msg, error=False)

        def failed(message):
            self._grab_inflight = False
            if self._closed:
                return
            self._fail("读取并保存登录态失败：" + str(message or "本机服务未返回原因。"))

        try:
            self.api.post(self.grab_path, loaded, body={}, quiet=True, error=failed,
                          done=lambda: setattr(self, "_grab_inflight", False))
        except Exception as exc:
            failed(str(exc))

    def _set_status(self, text, *, error=False):
        self.status.setStyleSheet("color: #b91c1c;" if error else "")
        self.status.setText(str(text or ""))

    def _fail(self, message):
        self.timer.stop()
        self._stage = "error"
        self.action_button.setEnabled(True)
        self.action_button.setText(f"重新打开浏览器登录{self.name}")
        self._set_status(str(message or "登录失败。"), error=True)

    def _success(self, message):
        self.timer.stop()
        self._stage = "success"
        self.action_button.setEnabled(True)
        self.action_button.setText(f"重新登录{self.name}")
        self._set_status(str(message or "登录成功，登录态已保存。"), error=False)
        if self.on_saved:
            self.on_saved(self.label, str(message or "登录态已保存。"))

    def stop(self):
        self._closed = True
        self.timer.stop()


class _WeiboLoginPanel(QWidget):
    def __init__(self, api, on_saved, parent=None):
        super().__init__(parent)
        self.api = api
        self.on_saved = on_saved
        self._closed = False
        self._start_inflight = False
        self._poll_inflight = False
        self._stage = "idle"
        self._qr_key = "weibo"
        self._request_generation = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 10, 4, 4)
        layout.setSpacing(10)
        self.status = QLabel("微博网页登录与任务中心使用独立会话。点击「任务中心扫码」可直接获取官方二维码，用当前微博账号扫码确认后自动保存每日任务 Cookie。")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.picture = QLabel()
        self.picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.picture.setMinimumHeight(220)
        self.picture.setStyleSheet("background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px;")
        layout.addWidget(self.picture)
        actions = QHBoxLayout()
        self.action_button = QPushButton("打开微博扫码登录")
        self.action_button.clicked.connect(self.start)
        actions.addWidget(self.action_button)
        self.mobile_button = QPushButton("任务中心扫码")
        self.mobile_button.clicked.connect(self.start_mobile)
        actions.addWidget(self.mobile_button)
        self.cancel_button = QPushButton("取消扫码")
        self.cancel_button.clicked.connect(self._cancel_mobile)
        self.cancel_button.setEnabled(False)
        actions.addWidget(self.cancel_button)
        actions.addStretch()
        layout.addLayout(actions)

        self.timer = QTimer(self)
        self.timer.setInterval(1500)
        self.timer.timeout.connect(self._poll_status)

    def start(self):
        self._start("weibo")

    def start_mobile(self):
        self._start("weibo-m")

    def _start(self, key):
        if self._closed or self._start_inflight:
            return
        if self._stage in {"launching", "waiting", "confirm", "verifying"}:
            return
        self._qr_key = key
        self._request_generation += 1
        generation = self._request_generation
        self._start_inflight = True
        self._stage = "launching"
        self.picture.clear()
        self.action_button.setEnabled(False)
        self.mobile_button.setEnabled(False)
        self.cancel_button.setEnabled(key == "weibo-m")
        starting = "正在获取任务中心官方二维码…" if key == "weibo-m" else "正在打开微博登录页…"
        self._set_status(starting, error=False)

        def loaded(data):
            if generation != self._request_generation:
                return
            self._start_inflight = False
            if self._closed:
                if key == "weibo-m":
                    self._cancel_mobile()
                return
            data = data if isinstance(data, dict) else {}
            error = str(data.get("error") or "").strip()
            if data.get("ok") is False:
                self._fail("打开微博登录页失败：" + (error or "平台未返回原因。"))
                return
            self._set_status(error or starting, error=False)
            self.timer.start()

        def failed(message):
            if generation != self._request_generation:
                return
            self._start_inflight = False
            if self._closed:
                return
            self._fail("打开微博登录页失败：" + str(message or "本机服务未返回原因。"))

        try:
            self.api.post(f"/signin/api/{key}-qr-login", loaded, body={}, quiet=True, error=failed)
        except Exception as exc:
            failed(str(exc))

    def _poll_status(self):
        if self._closed or self._poll_inflight:
            return
        self._poll_inflight = True
        generation = self._request_generation

        def loaded(data):
            if generation != self._request_generation:
                return
            self._poll_inflight = False
            if self._closed:
                return
            data = data if isinstance(data, dict) else {}
            stage = str(data.get("stage") or "idle")
            msg = str(data.get("msg") or "").strip()
            qr = str(data.get("qr") or "").strip()
            if qr:
                self._show_picture(qr)
            elif self._qr_key == "weibo-m":
                self.picture.clear()
            if stage in {"launching", "waiting", "confirm", "verifying"}:
                self._stage = stage
                self._set_status(msg or "请用微博 App 扫码并在手机上确认。", error=False)
                self.action_button.setEnabled(False)
                return
            if stage == "success":
                self._success(msg or "微博登录成功，Cookie 已自动保存。")
                return
            if stage in {"error", "cancelled"}:
                self._fail(msg or "微博扫码登录失败。")
                return
            self._set_status(msg or "正在打开微博登录页…", error=False)

        def failed(message):
            if generation != self._request_generation:
                return
            self._poll_inflight = False
            if self._closed:
                return
            self._fail("读取微博登录状态失败：" + str(message or "本机服务未返回原因。"))

        try:
            self.api.get(f"/signin/api/{self._qr_key}-qr-status", loaded, quiet=True, error=failed)
        except Exception as exc:
            failed(str(exc))

    def _show_picture(self, qr):
        encoded = qr.split(",", 1)[-1]
        try:
            pixmap = QPixmap()
            if pixmap.loadFromData(base64.b64decode(encoded, validate=True)):
                self.picture.setPixmap(pixmap.scaled(
                    360, 230, Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation))
        except Exception:
            pass

    def _set_status(self, text, *, error=False):
        self.status.setStyleSheet("color: #b91c1c;" if error else "")
        self.status.setText(str(text or ""))

    def _fail(self, message):
        self.timer.stop()
        self._stage = "error"
        self.action_button.setEnabled(True)
        self.mobile_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        self.action_button.setText("重新打开微博扫码登录")
        self._set_status(str(message or "微博扫码登录失败。"), error=True)

    def _success(self, message):
        self.timer.stop()
        self._stage = "success"
        self.action_button.setEnabled(True)
        self.mobile_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        self.action_button.setText("重新扫码登录")
        self._set_status(str(message or "微博登录成功，Cookie 已自动保存。"), error=False)
        if self.on_saved:
            self.on_saved("微博超话", str(message or "登录态已保存。"))

    def stop(self):
        self._closed = True
        self.timer.stop()
        if self._qr_key == "weibo-m" and self._stage in {"launching", "waiting", "confirm", "verifying"}:
            self._cancel_mobile()

    def _cancel_mobile(self):
        if self._qr_key != "weibo-m":
            return
        self._request_generation += 1
        self._start_inflight = False
        self._poll_inflight = False
        try:
            self.api.post("/signin/api/weibo-m-qr-cancel", lambda _data: None,
                          body={}, quiet=True, error=lambda _message: None)
        except Exception:
            pass
        self.timer.stop()
        self.picture.clear()
        self._fail("已取消任务中心扫码登录。")


class _PojieLoginPanel(QWidget):
    def __init__(self, api, parent=None):
        super().__init__(parent)
        self.api = api
        self._start_inflight = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 10, 4, 4)
        layout.setSpacing(12)
        self.status = QLabel("打开浏览器登录吾爱破解。完成登录后关闭本窗口即可，后续签到会直接复用该浏览器的登录态。")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.action_button = QPushButton("打开浏览器登录吾爱破解")
        self.action_button.clicked.connect(self.start)
        actions.addWidget(self.action_button)
        actions.addStretch()
        layout.addLayout(actions)
        layout.addStretch()

    def start(self):
        if self._start_inflight:
            return
        self._start_inflight = True
        self.action_button.setEnabled(False)
        self._set_status("正在打开吾爱破解登录窗口…", error=False)

        def loaded(data):
            self._start_inflight = False
            data = data if isinstance(data, dict) else {}
            error = str(data.get("error") or "").strip()
            if data.get("ok") is False:
                self._fail("打开登录窗口失败：" + (error or "平台未返回原因。"))
                return
            note = str(data.get("note") or "").strip()
            self.action_button.setEnabled(True)
            self._set_status(note or "登录窗口已打开；完成登录后关闭本窗口即可，后续签到会复用该浏览器登录态。",
                             error=False)

        def failed(message):
            self._start_inflight = False
            self._fail("打开登录窗口失败：" + str(message or "本机服务未返回原因。"))

        try:
            self.api.post("/signin/api/pojie-login", loaded, body={}, quiet=True, error=failed)
        except Exception as exc:
            failed(str(exc))

    def _set_status(self, text, *, error=False):
        self.status.setStyleSheet("color: #b91c1c;" if error else "")
        self.status.setText(str(text or ""))

    def _fail(self, message):
        self.action_button.setEnabled(True)
        self._set_status(str(message or "打开登录窗口失败。"), error=True)

    def stop(self):
        pass


class SigninLoginDialog(QDialog):
    def __init__(self, api, parent=None, on_saved=None, initial=None):
        super().__init__(parent)
        self.api = api
        self._on_saved = on_saved
        self._closed = False
        self.saved_messages = []

        self.setWindowTitle("一键签到登录")
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        intro = QLabel("选择要登录的平台。登录成功后会自动保存登录态；关掉本窗口即可返回。")
        intro.setWordWrap(True)
        intro.setProperty("role", "muted")
        layout.addWidget(intro)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.weibo_panel = _WeiboLoginPanel(api, self._mark_saved, self)
        self.pojie_panel = _PojieLoginPanel(api, self)
        self.tieba_panel = _QuickBrowserLoginPanel(
            api, "百度贴吧", "贴吧", "/signin/api/tieba-login",
            "/signin/api/tieba-login-status", "/signin/api/tieba-login-grab",
            self._mark_saved, self)
        self._tab_indexes = {
            "weibo": self.tabs.addTab(self.weibo_panel, "微博超话"),
            "pojie": self.tabs.addTab(self.pojie_panel, "吾爱破解"),
            "tieba": self.tabs.addTab(self.tieba_panel, "百度贴吧"),
        }
        if initial in self._tab_indexes:
            self.tabs.setCurrentIndex(self._tab_indexes[initial])
        actions = QHBoxLayout()
        actions.addStretch()
        close_button = QPushButton("关闭")
        close_button.clicked.connect(self.accept)
        actions.addWidget(close_button)
        layout.addLayout(actions)

    @property
    def saved(self):
        return bool(self.saved_messages)

    @property
    def message(self):
        return "；".join(self.saved_messages)

    def _mark_saved(self, label, message):
        entry = f"{label}：{message}"
        if entry not in self.saved_messages:
            self.saved_messages.append(entry)
        index = self._tab_indexes.get({"微博超话": "weibo", "吾爱破解": "pojie",
                                       "百度贴吧": "tieba"}.get(label, ""))
        if index is not None:
            base = self.tabs.tabText(index).replace("（已登录）", "")
            self.tabs.setTabText(index, base + "（已登录）")
        if self._on_saved:
            self._on_saved(label, message)

    def closeEvent(self, event):
        self._closed = True
        self.weibo_panel.stop()
        self.tieba_panel.stop()
        self.pojie_panel.stop()
        super().closeEvent(event)

    def done(self, result):
        self._closed = True
        self.weibo_panel.stop()
        self.tieba_panel.stop()
        self.pojie_panel.stop()
        super().done(result)


class SigninSimplePage(SimpleApiTaskPage):
    """默认聚合三个签到平台；传 target 时只负责其中一个平台（福利签到下的三个页签）。"""

    prefix = "/signin"

    def __init__(self, api, parent=None, target=None):
        self._saving_settings = False
        super().__init__(api, parent)
        self.target = target if target in SIGNIN_TARGETS else None
        if self.target:
            self.title = SIGNIN_LABELS[self.target]
            self.start_note.setText(f"按④配置执行{SIGNIN_LABELS[self.target]}签到与已启用的任务。")
        else:
            self.title = "一键签到"
            self.start_note.setText("按④配置并行执行微博超话、吾爱破解、百度贴吧的签到任务（各平台独立线程，互不等待）。")
        self._settings_loaded = False
        self._settings_dirty = False
        self.settings = TaskSettingsEditor(self.prefix)
        self.settings.changed.connect(self._mark_settings_dirty)
        settings_body = QWidget()
        settings_layout = QVBoxLayout(settings_body)
        settings_layout.setContentsMargins(0, 0, 0, 0)
        settings_layout.addWidget(self.settings)
        actions = QHBoxLayout()
        self.save_button = _button("保存配置", self.save_settings, actions, "primary")
        self.save_hint = _label("正在读取配置…")
        actions.addWidget(self.save_hint, 1)
        settings_layout.addLayout(actions)
        self.config_card = _Card("④ 配置")
        self.config_fold = Fold("展开任务配置", settings_body)
        self.config_card.box.addWidget(self.config_fold)

        # Keep all four cards reachable in a short window, including an expanded editor.
        root = self.layout()
        body = QWidget()
        cards = QVBoxLayout(body)
        cards.setContentsMargins(0, 0, 0, 0)
        cards.setSpacing(12)
        cards.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        while root.count():
            item = root.takeAt(0)
            if item.widget():
                cards.addWidget(item.widget())
        cards.addWidget(self.config_card)
        cards.addStretch(1)
        self.config_scroll = QScrollArea()
        self.config_scroll.setWidgetResizable(True)
        self.config_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.config_scroll.setWidget(body)
        root.addWidget(self.config_scroll, 1)

    def _mark_settings_dirty(self):
        self._settings_dirty = True
        self.save_hint.setText("配置已修改，保存后生效；启动时会自动保存。")

    def background_safe(self):
        # 微博消息失败时会回退浏览器，吾爱破解默认用浏览器签到。
        if self.target == "tieba":
            return True
        if self._settings_dirty or self._saving_settings or not self._settings_loaded:
            return False
        config = self.settings.config.get(self.target) or {}
        if self.target == "pojie":
            return config.get("pojie_mode") == "http"
        return not (config.get("dm_enable") or config.get("group_enable"))

    def _sync_settings(self, config):
        scoped = {key: deepcopy(config[key]) for key in (
            [self.target] if self.target else SIGNIN_TARGETS) if isinstance(config.get(key), dict)}
        if not self._settings_loaded or (not self._settings_dirty and scoped != self.settings.config):
            self.settings.set_config(scoped)
            self._settings_loaded = True
            self.save_hint.setText("可在这里修改任务开关、互动目标与文案。")
        else:
            self.settings.merge_login(scoped)

    def save_settings(self, after_saved=None):
        # QPushButton.clicked passes a bool; only explicit callbacks continue an action.
        after_saved = after_saved if callable(after_saved) else None
        if self._saving_settings or not self._settings_loaded:
            return False
        try:
            values = self.settings.value()
        except Exception as exc:
            self.save_hint.setText("配置格式有误：" + str(exc))
            return False
        self._saving_settings = True
        self.save_button.setEnabled(False)
        self.save_hint.setText("正在保存…")

        def failed(message):
            self._saving_settings = False
            self.save_button.setEnabled(True)
            self.save_hint.setText("保存失败：" + str(message or "服务未返回原因"))

        def saved(data):
            if not isinstance(data, dict) or data.get("ok") is not True:
                failed((data or {}).get("error") if isinstance(data, dict) else "响应格式异常")
                return
            self._saving_settings = False
            self._settings_dirty = False
            self.save_button.setEnabled(True)
            self.settings.config = deepcopy(values)
            self.save_hint.setText("配置已保存")
            if after_saved:
                after_saved()

        try:
            self.api.post("/signin/api/save", saved, body=values, quiet=True, error=failed)
        except Exception as exc:
            failed(str(exc))
            return False
        return True

    def _task_running(self, state, logs=None):
        latest = logs if isinstance(logs, dict) and "running" in logs else state
        running = bool(latest.get("running"))
        targets = latest.get("targets")
        if not running or not self.target or not isinstance(targets, list):
            return running
        return self.target in targets

    def _scoped_logs(self, logs):
        if not self.target or not isinstance(logs, list):
            return logs
        scoped = []
        for entry in logs:
            if not isinstance(entry, dict):
                continue
            owner = str(entry.get("p") or "").strip()
            if owner and owner != self.target:
                continue
            scoped.append(entry)
        return scoped

    def _render_login(self, data):
        config = data.get("config") if isinstance(data.get("config"), dict) else {}
        self._sync_settings(config)

        def group(key):
            value = config.get(key)
            return value if isinstance(value, dict) else {}

        def configured(key):
            return bool(str(group(key).get("cookie") or "").strip())

        def status_of(key):
            if configured(key):
                return "已配置登录态"
            return "使用浏览器登录态" if key == "pojie" else "未配置，请点击“登录”"

        if self.target:
            self._configured = configured(self.target) or self.target == "pojie"
            self._set_login_status(status_of(self.target))
            return
        self._configured = any(configured(key) or key == "pojie" for key in SIGNIN_TARGETS)
        text = "\n".join(f"{SIGNIN_LABELS[key]}：{status_of(key)}" for key in SIGNIN_TARGETS)
        self._set_login_status(text)

    def _render_result(self, running):
        if running:
            text = "执行中…"
            history = _task_log_text(self._scoped_logs(self._last_logs))
            if history:
                text += "\n" + history
            self._set_result(text)
            return
        if self._prefer_local_result:
            return
        targets = [self.target] if self.target else None
        text = _format_signin_result(self._summary, self._scoped_logs(self._last_logs), targets=targets)
        if text:
            self._set_result(text)

    def start(self):
        if self._starting or self._running or self._saving_settings:
            return False
        if self._settings_dirty:
            return self.save_settings(after_saved=self.start)
        self._serial += 1
        self._refresh_inflight = False
        self._starting = True
        self._prefer_local_result = False
        self._result_notice("正在启动…")
        self._update_controls()

        def started(data):
            self._starting = False
            if isinstance(data, dict) and data.get("ok") is False:
                self._result_notice("启动失败：" + str(data.get("error") or "平台未启动。"))
                self._update_controls()
                return
            self._summary = {}
            self._last_logs = []
            self._running = True
            self._set_result("已启动，正在执行…")
            self._update_controls()
            self.poll()

        def failed(message):
            self._starting = False
            self._result_notice("启动失败：" + str(message or "本机服务未返回原因。"))
            self._update_controls()

        targets = [self.target] if self.target else list(SIGNIN_TARGETS)
        try:
            self.api.post("/signin/api/run", started, body={"targets": targets},
                          quiet=True, error=failed)
        except Exception as exc:
            failed(str(exc))
            return False
        return True

    def _after_login(self):
        dialog = SigninLoginDialog(self.api, self, on_saved=self._login_saved, initial=self.target)
        dialog.exec()
        if dialog.saved:
            self._prefer_local_result = True
            self._set_result("登录成功：" + dialog.message)
        self.refresh()

    def _login_saved(self, label, message):
        self._prefer_local_result = True
        self._set_result(f"登录成功：{label}：{message}")
        self.refresh()


class MusicSigninPage(QWidget):
    """Only three steps per music platform: login, start and concrete result."""

    PLATFORM_TITLES = ("QQ 音乐", "网易云音乐", "酷狗音乐")
    SWITCH_KEYS = ("qq", "netease", "kugou")

    def __init__(self, api, parent=None):
        super().__init__(parent)
        self.api = api
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.pages = [
            MusicSimplePage(api, "/qq", "QQ 音乐"),
            MusicSimplePage(api, "/netease-fans", "网易云音乐"),
            MusicSimplePage(api, "/kugou", "酷狗音乐"),
        ]
        for key, page in zip(self.SWITCH_KEYS, self.pages):
            page.attach_task_switch("music", key)
        self.run_bar = TaskRunBar(
            list(zip(self.PLATFORM_TITLES, self.pages)),
            hint="点击“一键执行任务”会使用当前登录态启动已开启开关的任务（QQ 音乐、网易云音乐、酷狗音乐）；各标签页分别显示进度和结果。",
            tooltip="一键启动已开启开关的音乐平台默认任务；各平台进度和结果请在对应标签页查看。关闭某个任务左上角的开关后，一键执行会跳过它。",
        )
        self.run_all_button = self.run_bar.button
        layout.addLayout(self.run_bar.row())
        self.platform_tabs = QTabWidget()
        layout.addWidget(self.platform_tabs)
        for page, title in zip(self.pages, self.PLATFORM_TITLES):
            self.platform_tabs.addTab(page, title)
        self.platform_tabs.currentChanged.connect(self._tab_changed)

    def _current_page(self):
        return self.pages[self.platform_tabs.currentIndex()]

    def _tab_changed(self, index):
        if 0 <= index < len(self.pages):
            page = self.pages[index]
            if not page._loaded:
                page.on_activate()
            else:
                page.refresh()
        self.run_bar.update()

    def on_activate(self):
        page = self._current_page()
        if not page._loaded:
            page.on_activate()
        else:
            page.refresh()
        self.run_bar.update()

    def on_shown(self):
        self.on_activate()

    def run_all(self):
        return self.run_bar.run_all()

    def poll(self):
        for page in self.pages:
            page.poll()
        self.run_bar.update()

    def refresh_accounts(self):
        for page in self.pages:
            if page._loaded:
                page.refresh_accounts()

    def has_pending_account_operation(self):
        return any(page.has_pending_account_operation() for page in self.pages)

    # ---- 侧栏「一键签到」约定 ----
    def prepare_checkin(self):
        for page in self.pages:
            page.on_activate()

    def checkin_tasks(self):
        return [CheckinTask("music", key, title, page.checkin_state(), page.checkin_busy())
                for key, title, page in zip(self.SWITCH_KEYS, self.PLATFORM_TITLES, self.pages)]

    def start_checkin(self, keys):
        started = []
        for key, page in zip(self.SWITCH_KEYS, self.pages):
            if key not in keys:
                continue
            try:
                accepted = bool(page.start())
            except Exception:  # noqa: BLE001
                accepted = False
            if accepted:
                started.append(key)
        return {"started": started}

    def checkin_busy(self):
        return any(page.checkin_busy() for page in self.pages)
