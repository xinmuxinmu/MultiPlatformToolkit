"""Three-step platform task views: login, start, and a concrete result."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import uuid

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QPlainTextEdit, QPushButton, QTabWidget, QVBoxLayout, QWidget,
)

from .account_manager_dialog import AccountManagerDialog
from .client_login import open_douyin_qr_login
from .fans_page import (
    _DEFAULT_QISHUI_COMMENT, _job_message, _qishui_access_notice, _qishui_connection_text,
    _result_message,
)
from .heybox_login import HeyboxLoginWidget
from .log_view import chronological_entries
from .service_pages import _Card, _button, _label
from .task_components import overview_data
from .task_switch import TaskSwitchBar


_SHANGHAI = timezone(timedelta(hours=8))
_QISHUI_ACTIVE = {"run_queued", "run_preflight", "run_running"}


def _int(value):
    return value if type(value) is int else 0


def _task_log_text(logs):
    lines = []
    entries = chronological_entries(logs if isinstance(logs, list) else [])
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        message = str(entry.get("m") or entry.get("message") or entry.get("msg") or "").strip()
        if not message:
            continue
        stamp = str(entry.get("t") or entry.get("time") or "").strip()
        lines.append((stamp + " " + message).strip())
    return "\n".join(lines)


def _format_task_result(summary, logs):
    summary = summary if isinstance(summary, dict) else {}
    logs = logs if isinstance(logs, list) else []
    if not summary:
        return _task_log_text(logs)
    lines = []
    error = str(summary.get("error") or "").strip()
    if error:
        lines.append("执行失败：" + error)
    else:
        parts = []
        ok = _int(summary.get("ok"))
        already = _int(summary.get("already"))
        skip = _int(summary.get("skip", summary.get("skipped")))
        fail = _int(summary.get("fail"))
        if ok:
            parts.append(f"成功 {ok}")
        if already:
            parts.append(f"已完成 {already}")
        if skip:
            parts.append(f"跳过 {skip}")
        if fail:
            parts.append(f"失败 {fail}")
        status = str(summary.get("status") or "")
        if status == "failed":
            head = "执行失败"
        elif status == "partial" or fail:
            head = "部分失败"
        else:
            head = "执行结果"
        lines.append(head + ("：" + "，".join(parts) if parts else "：平台已返回结果。"))
    details = _task_log_text(logs)
    if details:
        lines.extend(("本次日志：", details))
    return "\n".join(lines)


def _qishui_login_label(connection, qishui):
    """One-line Qishui login state shown inside the merged Douyin fans task."""
    stage = str(connection.get("stage") or "")
    connected = connection.get("connected") is True
    tasks_available = connection.get("tasks_available") is True
    if connected and tasks_available and stage == "connected":
        return "已登录，任务可用。"
    if connected and stage == "pc_connected":
        return "电脑扫码已登录，但尚未接通任务会话；请点击“登录”改用手机号登录。"
    if stage == "session_expired":
        return "登录已过期，请点击“登录”重新登录。"
    if stage == "session_invalid":
        return "本机会话不可用，请点击“登录”重新登录。"
    if not qishui.get("session_configured"):
        return "未登录，请点击“登录”。"
    if stage == "configured":
        return "已保存登录信息（启动时会自动核验）。"
    if stage == "disconnected":
        return "未登录，请点击“登录”。"
    text = _qishui_connection_text(qishui)
    message = str(connection.get("message") or "").strip()
    if message and not connected:
        text += "\n" + message
    return text


def _circle_checkin_line(data):
    """Today's Douyin circle check-in line (empty when nothing is known yet)."""
    circle = data.get("circle_checkin") if isinstance(data.get("circle_checkin"), dict) else {}
    result = circle.get("result") if isinstance(circle.get("result"), dict) else {}
    message = _result_message(result).strip()
    if message:
        if circle.get("historical") is True or result.get("historical") is True:
            return "圈子签到（历史记录，非今日）：" + message
        return "圈子签到：" + message
    last_result = data.get("last_result") if isinstance(data.get("last_result"), dict) else {}
    if last_result.get("operation") == "circle_checkin":
        message = _result_message(last_result).strip()
        if message:
            return "圈子签到：" + message
    if circle.get("available") is False and str(circle.get("message") or "").strip():
        return "圈子签到：无法执行，" + str(circle.get("message") or "").strip()
    return ""


def _qishui_result_lines(job, result, qishui, probe, live=False):
    job = job if isinstance(job, dict) else {}
    result = result if isinstance(result, dict) else {}
    if not job and not result:
        return ["汽水音乐：尚未执行。"]
    status = str(job.get("status") or result.get("status") or "")
    message = ((_result_message(result) if result else "") or _job_message(job)
               or str(job.get("message") or "")).strip()
    complete = job.get("task_complete") is True or result.get("task_complete") is True
    active = status in _QISHUI_ACTIVE and bool(live)
    if complete:
        head = "今日任务完成"
    elif status in _QISHUI_ACTIVE:
        # 进程重启后旧日志里的“运行中”不会再有线程推进，不能再当作正在执行。
        head = "执行中" if active else "上次执行已中断"
    elif status == "run_blocked":
        head = "执行被阻止"
    elif status == "run_unconfirmed":
        head = "结果尚未确认"
    elif status == "run_stopped":
        head = "任务已停止"
    else:
        head = "执行结果"
    lines = ["汽水音乐：" + head + ("：" + message if message else "。")]
    parts = []
    for key, total_key, name, unit in (
        ("comment_completed", "comment_total", "评论", "条"),
        ("share_completed", "share_total", "分享", "次"),
        ("listening_seconds", "listening_total", "听歌", "秒"),
    ):
        done, total = job.get(key), job.get(total_key)
        if type(done) is int and type(total) is int:
            parts.append(f"{name} {done}/{total} {unit}")
    if parts:
        lines.append("进度：" + " · ".join(parts))
    if not active and not complete:
        notice = _qishui_access_notice(qishui if isinstance(qishui, dict) else {},
                                       probe if isinstance(probe, dict) else {})
        if notice:
            lines.append(notice)
    return lines


def _format_douyin_fans_result(data):
    """One task, two parts: Douyin circle check-in first, then Qishui free tasks."""
    data = data if isinstance(data, dict) else {}
    qishui = data.get("qishui") if isinstance(data.get("qishui"), dict) else {}
    last_result = data.get("last_result") if isinstance(data.get("last_result"), dict) else {}
    probe = data.get("http_probe") if isinstance(data.get("http_probe"), dict) else {}
    job = qishui.get("run_job") if isinstance(qishui.get("run_job"), dict) else {}
    result = last_result if isinstance(last_result.get("run_job"), dict) else {}
    if not job and isinstance(result.get("run_job"), dict):
        job = result["run_job"]
    lines = [_circle_checkin_line(data) or "圈子签到：尚未执行。"]
    if last_result.get("status") == "error" and not result:
        message = _result_message(last_result).strip()
        lines.append("汽水音乐：执行失败：" + (message or "未返回具体原因。"))
    else:
        lines.extend(_qishui_result_lines(job, result, qishui, probe,
                                          live=bool(data.get("running"))))
    return "\n".join(lines)


class HeyboxLoginDialog(QDialog):
    def __init__(self, api, parent=None):
        super().__init__(parent)
        self.setWindowTitle("小黑盒登录")
        self.setMinimumWidth(480)
        self.saved_flag = False
        self.last_message = ""
        outer = QVBoxLayout(self)
        self.widget = HeyboxLoginWidget(api, self)
        self.widget.message.connect(self._message)
        self.widget.saved.connect(self._saved)
        outer.addWidget(self.widget)
        actions = QHBoxLayout()
        actions.addStretch()
        self.close_button = QPushButton("关闭")
        self.close_button.clicked.connect(self.reject)
        actions.addWidget(self.close_button)
        outer.addLayout(actions)

    def _message(self, text):
        self.last_message = str(text or "")

    def _saved(self):
        self.saved_flag = True
        self.accept()


class SimplePlatformPage(QWidget):
    """A compact page containing only Login, Start and Result."""

    title = "平台任务"

    def __init__(self, api, parent=None):
        super().__init__(parent)
        self.api = api
        self._loaded = False
        self._refresh_inflight = False
        self._starting = False
        self._running = False
        self._login_open = False
        self._prefer_local_result = False
        self._serial = 0
        self._state = {}
        self._state_loaded = False   # 是否已读到服务端状态（用于判断配置是否完成）
        self._configured = False     # 当前账号 / 登录态是否已完成配置
        self._summary = {}
        self._last_logs = []
        self._result_text = ""
        self.task_switch = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(12)

        login_card = _Card("① 登录")
        login_row = QHBoxLayout()
        self.login_status = _label("正在读取登录状态…")
        self.login_status.setTextFormat(Qt.TextFormat.PlainText)
        login_row.addWidget(self.login_status, 1)
        self.login_button = _button("登录", self.login, login_row)
        login_card.box.addLayout(login_row)
        layout.addWidget(login_card)

        start_card = _Card("② 启动")
        start_row = QHBoxLayout()
        self.start_note = _label("使用当前登录账号执行默认免费任务。")
        start_row.addWidget(self.start_note, 1)
        self.start_row = start_row
        self.start_button = _button("启动", self.start, start_row, "primary")
        start_card.box.addLayout(start_row)
        layout.addWidget(start_card)

        result_card = _Card("③ 结果")
        self.result_view = QPlainTextEdit()
        self.result_view.setReadOnly(True)
        self.result_view.setMinimumHeight(180)
        self.result_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        result_card.box.addWidget(self.result_view, 1)
        layout.addWidget(result_card, 1)

        self._set_result("尚未启动。点击“启动”后，这里会显示结果；失败时会显示具体原因。")
        self._update_controls()

    @property
    def state(self):
        return {"running": bool(self._running or self._starting)}

    def attach_task_switch(self, group: str, key: str):
        """在任务页左上角放「一键执行」开关；真实开关由所属标签页调用挂载。"""
        if self.task_switch is None:
            self.task_switch = TaskSwitchBar(group, key, self)
            self.layout().insertWidget(0, self.task_switch)
        else:
            self.task_switch.bind(group, key)
        return self.task_switch

    def batch_enabled(self) -> bool:
        """一键执行任务是否包含本任务（未挂载开关时保持旧行为：包含）。"""
        return True if self.task_switch is None else bool(self.task_switch.isChecked())

    # ---- 侧栏「一键签到」约定 ----
    def prepare_checkin(self):
        """一键签到先刷新一次本任务的状态；状态未回来前 checkin_state() 为 loading。"""
        self.on_activate()

    def checkin_state(self) -> str:
        if not self._state_loaded:
            return "loading"
        return "ready" if self._configured else "unconfigured"

    def checkin_busy(self) -> bool:
        return bool(self._starting or self._running)

    def has_pending_account_operation(self):
        return bool(self._starting or self._running or self._login_open)

    def refresh_accounts(self):
        if self._loaded:
            self._refresh_inflight = False
            self.refresh()

    def on_activate(self):
        self._loaded = True
        self.refresh()

    def on_shown(self):
        self._loaded = True
        self.refresh()

    def poll(self):
        if self._running and not self._refresh_inflight:
            self.refresh()

    def refresh(self):
        raise NotImplementedError

    def run(self):
        return self.start()

    def start(self):
        raise NotImplementedError

    def login(self):
        if self._starting or self._running or self._login_open:
            return
        self._login_open = True
        self._update_controls()
        try:
            self._after_login()
        finally:
            self._login_open = False
            self._update_controls()

    def _after_login(self):
        pass

    def _set_result(self, text):
        previous = self.result_view.toPlainText()
        self._result_text = str(text or "")
        if previous == self._result_text:
            return
        vertical = self.result_view.verticalScrollBar()
        horizontal = self.result_view.horizontalScrollBar()
        follow_latest = vertical.value() >= vertical.maximum() - 1
        old_vertical, old_horizontal = vertical.value(), horizontal.value()
        cursor = self.result_view.textCursor()
        anchor, position = cursor.anchor(), cursor.position()
        selected = cursor.hasSelection()
        if selected:
            start = min(anchor, position)
            selection = cursor.selectedText().replace("\u2029", "\n")
            start_index = len(previous.encode("utf-16-le")[:start * 2]
                              .decode("utf-16-le", errors="ignore"))
            # The final summary changes length; keep the selected log text even
            # when its character offset moves. Match whole lines so a new
            # summary containing the same words cannot steal the selection.
            line_start = previous.rfind("\n", 0, start_index) + 1
            line_end = previous.find("\n", start_index + len(selection))
            if line_end < 0:
                line_end = len(previous)
            context = "\n" + previous[line_start:line_end] + "\n"
            original, updated = "\n" + previous + "\n", "\n" + self._result_text + "\n"
            occurrence, offset = 0, original.find(context)
            while 0 <= offset < line_start:
                occurrence += 1
                offset = original.find(context, offset + 1)
            found, offset = -1, 0
            for _ in range(occurrence + 1):
                found = updated.find(context, offset)
                if found < 0:
                    break
                offset = found + 1
            if found >= 0:
                begin = len(self._result_text[:found + start_index - line_start]
                            .encode("utf-16-le")) // 2
                end = begin + len(selection.encode("utf-16-le")) // 2
                anchor, position = ((begin, end) if anchor <= position else (end, begin))
        self.result_view.setPlainText(self._result_text)
        # Polls update the summary as well as the log; reading or copying earlier
        # output must not jump back to the end whenever new output arrives.
        if selected:
            maximum = self.result_view.document().characterCount() - 1
            cursor = self.result_view.textCursor()
            cursor.setPosition(min(anchor, maximum))
            cursor.setPosition(min(position, maximum), QTextCursor.MoveMode.KeepAnchor)
            self.result_view.setTextCursor(cursor)
        vertical.setValue(vertical.maximum() if follow_latest and not selected else old_vertical)
        horizontal.setValue(old_horizontal)

    def _result_notice(self, text):
        text = str(text or "")
        if self._last_logs:
            history = self._result_text
            if text not in history:
                self._set_result(history + "\n" + text)
        else:
            self._set_result(text)

    def _set_login_status(self, text):
        self.login_status.setText(str(text or ""))

    def _update_controls(self):
        blocked = bool(self._starting or self._running or self._login_open)
        self.login_button.setEnabled(not blocked)
        self.start_button.setEnabled(not blocked)


class SimpleApiTaskPage(SimplePlatformPage):
    """Bilibili VIP / Heybox share the same state + logs task queue contract."""

    prefix = ""

    def _task_running(self, state, logs=None):
        return bool((logs or {}).get("running") or state.get("running"))

    def refresh(self):
        if self._refresh_inflight:
            return
        self._refresh_inflight = True
        self._serial += 1
        token = self._serial

        def failed(message):
            if token != self._serial:
                return
            self._refresh_inflight = False
            text = "状态读取失败：" + str(message or "本机服务未返回原因。")
            self._set_login_status(text)
            if not self._running:
                self._result_notice(text)

        def state_loaded(data):
            if token != self._serial:
                return
            if not isinstance(data, dict):
                self._refresh_inflight = False
                text = "状态读取失败：平台返回格式异常。"
                self._set_login_status(text)
                self._result_notice(text)
                return
            self._state = data
            self._state_loaded = True
            self._render_login(data)

            def logs_loaded(logs):
                if token != self._serial:
                    return
                self._refresh_inflight = False
                if not isinstance(logs, dict):
                    logs = {}
                if isinstance(logs.get("summary"), dict):
                    self._summary = logs["summary"]
                if isinstance(logs.get("logs"), list):
                    self._last_logs = logs["logs"]
                running = self._task_running(data, logs)
                self._running = running
                self._render_result(running)
                self._update_controls()

            def logs_failed(message):
                if token != self._serial:
                    return
                self._refresh_inflight = False
                running = self._task_running(data)
                self._running = running
                if running:
                    self._result_notice("运行日志读取失败：" + str(message or "本机服务未返回原因。"))
                else:
                    self._set_login_status(
                        self.login_status.text() + "\n运行日志读取失败：" + str(message or "本机服务未返回原因。"))
                self._update_controls()

            self.api.get(self.prefix + "/api/logs", logs_loaded, params={"since": 0},
                         quiet=True, error=logs_failed)

        self.api.get(self.prefix + "/api/state", state_loaded, quiet=True, error=failed)

    def _render_login(self, data):
        overview = overview_data(self.prefix, data)
        if self.prefix == "/heybox":
            logged = data.get("app_logged_in") is True
            self._configured = logged
            text = ("App 登录态已保存，任务可用。" if logged
                    else "未登录，请点击“登录”完成小黑盒 App 短信登录。")
            metrics = " · ".join(f"{name}：{value}" for name, value in overview.get("metrics") or []
                                if value not in (None, "", "—"))
            if logged and metrics:
                text += "\n" + metrics
            self._set_login_status(text)
            return
        if self.prefix == "/bili-vip":
            config = data.get("config") if isinstance(data.get("config"), dict) else {}
            source = str(config.get("cookie_source") or "bili_chat")
            if source == "account_center":
                managed = data.get("managed_accounts") if isinstance(data.get("managed_accounts"), dict) else {}
                active_id = str(managed.get("active_id") or "")
                rows = managed.get("accounts") if isinstance(managed.get("accounts"), list) else []
                account = next((row for row in rows if isinstance(row, dict)
                                and str(row.get("id") or "") == active_id), None)
                text = ("已登录：" + str(account.get("name") or "B站账号") + "（账号管理当前账号）"
                        if account else "未登录：账号管理中没有可用的 B站账号，请点击“登录”。")
                self._configured = account is not None
            elif source == "manual":
                text = "已登录：使用手动填写 Cookie 的 B站账号"
                self._configured = True
            else:
                accounts = data.get("accounts") or {}
                rows = accounts.get("accounts") if isinstance(accounts, dict) else accounts
                rows = rows if isinstance(rows, list) else []
                active = next((row for row in rows if isinstance(row, dict) and row.get("active")), None)
                if active:
                    name = str(active.get("nickname") or active.get("name") or "B站账号")
                    text = "已登录：复用 B站聊天登录态（" + name + "）"
                else:
                    text = "未登录：没有可用的 B站聊天账号，请点击“登录”。"
                self._configured = active is not None
            metrics = " · ".join(f"{name}：{value}" for name, value in overview.get("metrics") or []
                                if value not in (None, "", "—"))
            if metrics:
                text += "\n" + metrics
            self._set_login_status(text)
            return
        text = str(overview.get("login") or "登录状态未确认。").strip()
        metrics = " · ".join(f"{name}：{value}" for name, value in overview.get("metrics") or []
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
        text = _format_task_result(self._summary, self._last_logs)
        if text:
            self._set_result(text)

    def start(self):
        if self._starting or self._running:
            return False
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

        try:
            self.api.post(self.prefix + "/api/run", started, quiet=True, error=failed)
        except Exception as exc:
            failed(str(exc))
            return False
        return True


class BiliSimplePage(SimpleApiTaskPage):
    title = "B站大会员"
    prefix = "/bili-vip"

    def _after_login(self):
        dialog = AccountManagerDialog(self.api, self, platform_id="bili_vip")
        dialog.exec()
        if not getattr(dialog, "saved_changes", False):
            self.refresh()
            return
        self._prefer_local_result = True
        self._set_result("正在保存登录信息…")

        def saved(_data):
            self._set_result("登录信息已保存。点击“启动”可执行大会员任务。")
            self.refresh()

        def failed(message):
            self._set_result("保存登录信息失败：" + str(message or "本机服务未返回原因。"))

        self.api.post(self.prefix + "/api/save", saved, body={"cookie_source": "account_center"},
                      quiet=True, error=failed)


class HeyboxSimplePage(SimpleApiTaskPage):
    title = "小黑盒"
    prefix = "/heybox"

    def _after_login(self):
        dialog = HeyboxLoginDialog(self.api, self)
        dialog.exec()
        if dialog.saved_flag:
            self._prefer_local_result = True
            self._set_result("登录成功。点击“启动”可执行每日任务。")
            self.refresh()
        elif dialog.last_message:
            self._prefer_local_result = True
            self._set_result("登录未完成：" + dialog.last_message)
            self.refresh()


class _DouyinAccountLoginPanel(QWidget):
    """抖音账号扫码登录，成功后写入共享抖音账号库。"""

    def __init__(self, api, on_saved, parent=None):
        super().__init__(parent)
        self.api = api
        self.on_saved = on_saved
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 12, 4, 4)
        layout.setSpacing(12)
        self.status = _label("抖音圈子签到使用抖音账号。点击下方按钮打开扫码登录窗口，登录成功后账号会自动保存。")
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.action_button = _button("扫码登录抖音账号", self.start, actions)
        actions.addStretch()
        layout.addLayout(actions)
        layout.addStretch()

    def start(self):
        def on_account(account):
            entry = account if isinstance(account, dict) else {}
            name = str(entry.get("name") or entry.get("id") or "")
            text = "已登录：" + name if name else "登录成功。"
            self.status.setText(text)
            self.on_saved("抖音账号", text)

        try:
            open_douyin_qr_login(self.api, self, on_account)
        except Exception as exc:
            self.status.setText("打开登录窗口失败：" + str(exc))


class _QishuiAccountLoginPanel(QWidget):
    """汽水音乐登录：只保留手机号验证码与电脑扫码两种方式。"""

    def __init__(self, api, on_saved, parent=None):
        super().__init__(parent)
        self.api = api
        self.on_saved = on_saved
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 12, 4, 4)
        layout.setSpacing(12)
        self.status = _label("汽水音乐默认任务使用汽水音乐登录。点击下方按钮打开登录窗口（手机号验证码或电脑扫码）。")
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.action_button = _button("登录汽水音乐", self.start, actions)
        actions.addStretch()
        layout.addLayout(actions)
        layout.addStretch()

    def start(self):
        saved = []

        def on_result(result):
            saved.append(result if isinstance(result, dict) else {})

        try:
            from .qishui_login import open_qishui_login

            open_qishui_login(self.api, self, on_result, show_imports=False)
        except Exception as exc:
            self.status.setText("打开登录窗口失败：" + str(exc))
            return
        if saved:
            text = "已登录，登录态已保存。"
            self.status.setText(text)
            self.on_saved("汽水音乐", text)


class FansLoginDialog(QDialog):
    """抖音粉丝团登录：抖音账号与汽水音乐分别登录，同属一个任务。"""

    def __init__(self, api, parent=None):
        super().__init__(parent)
        self.saved_messages = []
        self.setWindowTitle("抖音粉丝团登录")
        self.setMinimumWidth(520)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.setSpacing(12)
        outer.addWidget(_label("抖音粉丝团任务包含抖音圈子签到和汽水音乐默认任务："
                               "圈子签到使用抖音账号，汽水音乐任务使用汽水音乐登录，两处登录相互独立。"))
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs, 1)
        self.douyin_panel = _DouyinAccountLoginPanel(api, self._mark_saved, self)
        self.qishui_panel = _QishuiAccountLoginPanel(api, self._mark_saved, self)
        self.tabs.addTab(self.douyin_panel, "抖音账号")
        self.tabs.addTab(self.qishui_panel, "汽水音乐")
        self._tab_indexes = {"抖音账号": 0, "汽水音乐": 1}
        actions = QHBoxLayout()
        actions.addStretch()
        self.close_button = QPushButton("关闭")
        self.close_button.clicked.connect(self.accept)
        actions.addWidget(self.close_button)
        outer.addLayout(actions)

    def _mark_saved(self, label, message):
        entry = label + "：" + message
        if entry not in self.saved_messages:
            self.saved_messages.append(entry)
        index = self._tab_indexes.get(label)
        if index is not None:
            title = self.tabs.tabText(index).replace("（已登录）", "")
            self.tabs.setTabText(index, title + "（已登录）")

    @property
    def saved(self):
        return bool(self.saved_messages)

    @property
    def message(self):
        return "；".join(self.saved_messages)


class DouyinFansSimplePage(SimplePlatformPage):
    """抖音粉丝团：抖音圈子签到 + 汽水音乐默认任务，同一个三步任务。"""

    title = "抖音粉丝团"
    endpoint_prefix = "/douyin-fans/api"
    # 合并后的任务固定使用汽水任务来源：只有它同时提供圈子签到状态和汽水任务接口。
    provider = "qishui"

    def __init__(self, api, parent=None):
        super().__init__(api, parent)
        self.start_note.setText("执行抖音圈子签到与汽水音乐免费任务。评论优先选没用过默认文案的歌，再按上次评论日期轮换，同日不重发。")
        self._known_provider = ""
        self._phase = ""
        self._checkin_text = ""
        self._qishui_status = {}
        self._run_request_id = ""
        self._run_signature = None

    def refresh(self):
        if self._refresh_inflight:
            return
        self._refresh_inflight = True
        self._serial += 1
        token = self._serial

        def fetch():
            def loaded(data):
                if token != self._serial:
                    return
                self._refresh_inflight = False
                if not isinstance(data, dict):
                    text = "读取状态失败：平台返回格式异常。"
                    self._set_login_status(text)
                    if not self._running:
                        self._set_result(text)
                    return
                self._apply_state(data)

            def request_failed(message):
                if token != self._serial:
                    return
                self._refresh_inflight = False
                text = "读取状态失败：" + str(message or "本机服务未返回原因。")
                self._set_login_status(text)
                if not self._running:
                    self._set_result(text)

            self.api.get(self.endpoint_prefix + "/state", loaded, params={"shared_accounts": 1},
                         quiet=True, error=request_failed)

        if self._known_provider == self.provider:
            fetch()
            return

        def saved(data):
            if token != self._serial:
                return
            if isinstance(data, dict) and data.get("ok") is False:
                self._refresh_inflight = False
                text = "切换任务来源失败：" + str(data.get("error") or "本机服务未返回原因。")
                self._set_login_status(text)
                if not self._running:
                    self._set_result(text)
                return
            self._known_provider = self.provider
            fetch()

        def switch_failed(message):
            if token != self._serial:
                return
            self._refresh_inflight = False
            text = "切换任务来源失败：" + str(message or "本机服务未返回原因。")
            self._set_login_status(text)
            if not self._running:
                self._set_result(text)

        self.api.post(self.endpoint_prefix + "/config", saved, body={"provider": self.provider},
                      quiet=True, error=switch_failed)

    def _run_with_provider(self, action):
        if self._known_provider == self.provider:
            action()
            return

        def saved(data):
            if isinstance(data, dict) and data.get("ok") is False:
                failed(str(data.get("error") or "本机服务未返回原因。"))
                return
            self._known_provider = self.provider
            action()

        def failed(message):
            self._starting = False
            self._phase = ""
            self._set_result("启动失败：" + str(message or "本机服务未返回原因。"))
            self._update_controls()

        self.api.post(self.endpoint_prefix + "/config", saved, body={"provider": self.provider},
                      quiet=True, error=failed)

    @staticmethod
    def _douyin_login_text(data):
        shared = data.get("shared_accounts") if isinstance(data.get("shared_accounts"), dict) else {}
        rows = shared.get("accounts") if isinstance(shared.get("accounts"), list) else []
        active_id = str(shared.get("active") or "")
        account = next((row for row in rows if isinstance(row, dict)
                        and str(row.get("id") or "") == active_id), None)
        if active_id and account:
            return "已登录：" + str(account.get("name") or active_id)
        return "未登录，请点击“登录”扫码登录抖音账号。"

    def _login_text(self, data, connection, qishui):
        return ("抖音账号：" + self._douyin_login_text(data) + "\n"
                + "汽水音乐：" + _qishui_login_label(connection, qishui))

    @staticmethod
    def _qishui_blocker(connection):
        status = connection if isinstance(connection, dict) else {}
        stage = str(status.get("stage") or "")
        if (status.get("session_configured") is False
                or stage in {"disconnected", "session_expired", "session_invalid"}):
            return str(status.get("message") or "请先点击“登录”连接汽水账号。")
        if stage == "pc_connected":
            return "当前仅完成电脑扫码登录，尚未接通任务会话，请点击“登录”改用手机号登录。"
        return ""

    @staticmethod
    def _douyin_configured(data):
        shared = data.get("shared_accounts") if isinstance(data.get("shared_accounts"), dict) else {}
        rows = shared.get("accounts") if isinstance(shared.get("accounts"), list) else []
        active_id = str(shared.get("active") or "")
        return bool(active_id) and any(isinstance(row, dict) and str(row.get("id") or "") == active_id
                                       for row in rows)

    def _qishui_configured(self, connection):
        if not isinstance(connection, dict) or connection.get("session_configured") is not True:
            return False
        return not self._qishui_blocker(connection)

    def _apply_state(self, data):
        self._state = data
        qishui = data.get("qishui") if isinstance(data.get("qishui"), dict) else {}
        connection = qishui.get("connection") if isinstance(qishui.get("connection"), dict) else {}
        self._qishui_status = dict(connection)
        self._state_loaded = True
        # 圈子签到（抖音账号）或汽水音乐任一已登录，就算完成配置，可参与一键签到。
        self._configured = self._douyin_configured(data) or self._qishui_configured(connection)
        self._set_login_status(self._login_text(data, connection, qishui))

        last_result = data.get("last_result") if isinstance(data.get("last_result"), dict) else {}
        job = qishui.get("run_job") if isinstance(qishui.get("run_job"), dict) else {}
        if (not job and last_result.get("operation") != "circle_checkin"
                and isinstance(last_result.get("run_job"), dict)):
            job = last_result["run_job"]
        live = bool(data.get("running"))
        # 只有本进程确实有后台任务在跑时，日志里的运行中状态才算“执行中”；
        # 应用退出/重启后残留的 run_running 记录属于上次中断，不能再挡住新一轮启动。
        job_active = live and str(job.get("status") or "") in _QISHUI_ACTIVE
        running = live

        if self._phase == "checkin":
            if running:
                self._running = True
                self._set_result("执行中：正在执行抖音圈子签到…")
                self._update_controls()
                return
            self._checkin_text = _circle_checkin_line(data) or "圈子签到：未读取到本次签到结果。"
            blocker = self._qishui_blocker(connection)
            if blocker:
                self._phase = ""
                self._running = False
                self._set_result(self._checkin_text + "\n汽水音乐：无法启动：" + blocker)
                self._update_controls()
                return
            self._launch_qishui_run()
            return

        if self._phase == "qishui":
            if running:
                self._running = True
                self._set_result(self._running_result_text(data, job_active))
                self._update_controls()
                return
            self._phase = ""
            self._running = False
            self._set_result(_format_douyin_fans_result(data))
            self._update_controls()
            return

        if running:
            self._running = True
            self._prefer_local_result = False
            self._set_result(self._running_result_text(data, job_active))
            self._update_controls()
            return

        self._running = False
        if self._prefer_local_result:
            self._update_controls()
            return
        self._set_result(_format_douyin_fans_result(data))
        self._update_controls()

    def _running_result_text(self, data, job_active):
        if job_active:
            return _format_douyin_fans_result(data)
        if self._phase == "qishui":
            prefix = self._checkin_text + "\n" if self._checkin_text else ""
            return prefix + "汽水音乐：正在启动默认任务…"
        return "执行中：正在执行抖音圈子签到…"

    def _launch_qishui_run(self):
        self._phase = "qishui"
        self._running = True
        self._set_result(self._checkin_text + "\n汽水音乐：正在启动默认任务…")
        self._update_controls()
        today = datetime.now(_SHANGHAI).date().isoformat()
        signature = (today, _DEFAULT_QISHUI_COMMENT, "", "", "")
        if not self._run_request_id or signature != self._run_signature:
            self._run_request_id = uuid.uuid4().hex
            self._run_signature = signature
        body = {
            "request_id": self._run_request_id,
            "text": _DEFAULT_QISHUI_COMMENT,
            "comment_track_id": "",
            "share_track_id": "",
            "listening_track_id": "",
        }

        def started(data):
            if isinstance(data, dict) and data.get("ok") is False:
                self._phase = ""
                self._running = False
                self._set_result(self._checkin_text + "\n汽水音乐：启动失败："
                                 + str(data.get("error") or "平台未启动。"))
                self._update_controls()
                return
            self.poll()

        def failed(message):
            self._phase = ""
            self._running = False
            self._set_result(self._checkin_text + "\n汽水音乐：启动失败："
                             + str(message or "本机服务未返回原因。"))
            self._update_controls()

        self.api.post(self.endpoint_prefix + "/qishui-run", started, body=body, quiet=True, error=failed)

    def start(self):
        if self._starting or self._running:
            return False
        qishui = self._state.get("qishui") if isinstance(self._state.get("qishui"), dict) else {}
        job = qishui.get("run_job") if isinstance(qishui.get("run_job"), dict) else {}
        if (self._run_request_id and self._state.get("running") is False
                and job.get("request_id") == self._run_request_id
                and job.get("status") in {"run_complete", "run_blocked", "run_unconfirmed", "run_stopped"}):
            # An explicit start after an observed terminal run rechecks the
            # remaining tasks. Unknown readbacks retain the original intent.
            self._run_request_id = ""
        self._starting = True
        self._prefer_local_result = False
        self._checkin_text = ""
        # 丢弃启动前仍在途的状态读取，避免旧状态被当成签到已完成。
        self._serial += 1
        self._refresh_inflight = False
        self._set_result("正在启动…")
        self._update_controls()

        def launch():
            def started(data):
                self._starting = False
                if not isinstance(data, dict) or data.get("ok") is False:
                    detail = data.get("error") if isinstance(data, dict) else "平台未返回结果。"
                    self._phase = ""
                    self._set_result("启动失败：" + str(detail or "平台未启动。"))
                    self._update_controls()
                    return
                self._phase = "checkin"
                self._running = True
                self._set_result("执行中：正在执行抖音圈子签到…")
                self._update_controls()
                self.poll()

            def failed(message):
                self._starting = False
                self._phase = ""
                self._set_result("启动失败：" + str(message or "本机服务未返回原因。"))
                self._update_controls()

            self.api.post(self.endpoint_prefix + "/checkin", started, quiet=True, error=failed)

        self._run_with_provider(launch)
        return True

    def _after_login(self):
        dialog = FansLoginDialog(self.api, self)
        try:
            dialog.exec()
            if dialog.saved:
                self._prefer_local_result = True
                self._set_result("登录信息已更新：" + dialog.message
                                 + "。点击“启动”执行抖音粉丝团任务。")
        finally:
            dialog.deleteLater()
        self.refresh()
