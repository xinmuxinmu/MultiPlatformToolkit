"""Native panel for Douyin circles and independent Qishui task records."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
import re
import time
import uuid

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QLineEdit, QPlainTextEdit,
    QInputDialog, QMessageBox, QScrollArea, QSplitter, QTabWidget, QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .service_pages import _Card, _button, _empty_stack, _label, _menu_button, _page_layout
from .client_login import open_douyin_qr_login
from .log_view import RuntimeLog


def open_qishui_login(api, parent, on_saved):
    # The connection dialog is loaded only when the user opens that entry.
    from .qishui_login import open_qishui_login as show_login
    return show_login(api, parent, on_saved)


_SOURCE_LABELS = {
    "user_screenshot": "截图参考",
    "official_http_snapshot": "接口记录",
    "official_web_snapshot": "网页记录",
    "capture_history": "抓包历史",
}
_QISHUI_FIELDS = ("qishui_session_file", "qishui_capture_file", "qishui_artist_id",
                  "qishui_anchor_uid", "qishui_room_id")
_COMMENT_LIMIT = 300
_DEFAULT_QISHUI_COMMENT = "只愿菌心似我心，定不负相思意！"
_DEFAULT_QISHUI_TRACK = "心字拼图"
_AUTO_QISHUI_TRACK = "自动选择歌手歌曲（优先《心字拼图》）"
_SHANGHAI = timezone(timedelta(hours=8))


def _display_value(value):
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def _http_attempt_lines(probe):
    """Render only public diagnostics; credentials and account IDs stay hidden."""
    lines = []
    for attempt in probe.get("attempts", []):
        endpoint = str(attempt.get("endpoint") or "").split("?", 1)[0].split("#", 1)[0]
        status = attempt.get("http_status")
        summary = str(attempt.get("method") or "GET") + " " + endpoint
        summary += "\n" + ("HTTP " + str(status) if status is not None else "未取得 HTTP 响应")
        if attempt.get("body_kind"):
            summary += " · " + str(attempt["body_kind"])
        if type(attempt.get("response_bytes")) is int and attempt["response_bytes"] >= 0:
            summary += " · 正文 " + str(attempt["response_bytes"]) + " 字节"
        if attempt.get("business_code") is not None:
            summary += " · 业务码 " + str(attempt["business_code"])
        if attempt.get("candidate"):
            summary += " · 候选路径"
        if attempt.get("message"):
            summary += "\n" + str(attempt["message"])
        lines.append(summary)
    return lines


def _job_task_date(job):
    value = job.get("observed_date")
    known = False
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            datetime.fromisoformat(value)
            known = True
        except ValueError:
            pass
    known = known and job.get("task_date_known") is not False
    today = known and value == datetime.now(_SHANGHAI).date().isoformat()
    today = today and job.get("task_date_is_today") is not False
    return value if known else "日期未确认", job.get("historical") is True or not today


def _job_message(job):
    message = str(job.get("message") or "")
    day, historical = _job_task_date(job)
    if message and historical:
        message = "历史原说明（" + day + "）：" + message.replace("今日", "当日").replace("今天", "记录当日")
    return message


def _result_message(result):
    for key in ("run_job", "comment_job", "share_action_job", "share_job", "listening_job"):
        job = result.get(key)
        if isinstance(job, dict):
            return _job_message({**job, "message": result.get("message")})
    return str(result.get("message") or "")


_TASK_ACCESS_LABELS = {
    "available": "原生任务可用",
    "login_required": "任务未登录",
    "session_expired": "原生任务会话已过期",
    "pc_only": "仅PC账号已连接，原生任务不可用",
    "unconfirmed": "任务状态尚未确认",
    "not_configured": "尚未配置任务会话",
}


def _qishui_task_access(qishui, probe):
    access = qishui.get("task_access")
    if isinstance(access, dict) and access.get("status") in _TASK_ACCESS_LABELS:
        return access
    # Older snapshots expose only the failed refresh receipt. Its message
    # cannot establish logout: an ordinary network failure is unconfirmed.
    if qishui.get("stale") and probe.get("message"):
        return {"status": "unconfirmed", "checked_at": probe.get("checked_at"),
                "message": str(probe["message"])}
    connection = qishui.get("connection")
    if isinstance(connection, dict):
        if connection.get("stage") == "pc_connected" and connection.get("connected") is True:
            status = "pc_only"
        elif connection.get("connected") is True and connection.get("tasks_available") is True:
            status = "available"
        elif connection.get("stage") == "session_expired":
            status = "session_expired"
        else:
            status = "unconfirmed"
        return {"status": status, "checked_at": connection.get("checked_at")}
    return {}


def _qishui_access_notice(qishui, probe):
    access = _qishui_task_access(qishui, probe)
    if not access or access.get("status") == "available":
        return ""
    text = ("最近任务检查：" + str(access.get("checked_at") or "时间未记录")
            + " · " + _TASK_ACCESS_LABELS[access["status"]])
    if access.get("message"):
        text += "\n" + str(access["message"])
    return text


def _qishui_connection_text(qishui):
    connection = qishui.get("connection")
    connection = connection if isinstance(connection, dict) else {}
    stage = connection.get("stage")
    if connection.get("connected") is True:
        if connection.get("session_kind") == "pc" or stage == "pc_connected":
            text = "PC账号已连接"
        elif connection.get("session_kind") == "native" or stage == "connected":
            text = "原生账号会话已连接"
        else:
            text = "账号已连接，任务权限需另行核对"
    elif stage == "session_expired":
        text = "原生会话已过期"
    elif stage == "session_invalid":
        text = "本机会话不可用"
    elif not qishui.get("session_configured"):
        text = "未配置，请先登录"
    else:
        text = "已配置，登录状态尚未确认"
    if connection.get("checked_at"):
        text += "（检查：" + str(connection["checked_at"]) + "）"
    return text


def _listening_material_summary(value):
    if not isinstance(value, dict) or value.get("status") not in {"available", "expired", "unavailable"}:
        return ""
    def count(key):
        number = value.get(key)
        return number if type(number) is int and 0 <= number <= 10000 else 0
    status = value["status"]
    if status == "expired":
        text = "抓包听歌授权已过期：当前可用 0 首，已过期 " + str(count("expired_track_count")) + " 首"
        if value.get("latest_expiry_at"):
            text += "；最晚到期：" + str(value["latest_expiry_at"])
    elif status == "available":
        text = ("抓包授权素材：有效整曲 " + str(count("valid_full_track_count"))
                + " 首，试听 " + str(count("valid_preview_track_count")) + " 首")
    else:
        text = "抓包授权素材：尚未确认可用于播放的素材"
    if status in {"expired", "unavailable"}:
        text += "；新播放可尝试实时官方试听，取得授权后仅播放试听片段"
    return text + "（检查：" + str(value.get("checked_at") or "时间未记录") + "；素材状态不代表已听时长）"


class _FansDetails(QPlainTextEdit):
    def __init__(self):
        super().__init__()
        self.setReadOnly(True)
        self.setPlainText("选择任务查看说明；任务完成以官方状态复查为准。")

    def show_data(self, data):
        lines = []
        if data.get("任务"):
            lines.append(str(data["任务"]))
            lines.append(str(data.get("状态") or "未同步"))
            source = str(data.get("来源") or "")
            if source:
                lines.append("来源：" + _SOURCE_LABELS.get(source, source))
            if data.get("观测时间"):
                lines.append(("上次记录时间：" if data.get("上次记录") else "观测时间：") + str(data["观测时间"]))
            if data.get("上次记录"):
                lines.append("上次读取的任务记录，当前状态待复查。")
            if data.get("历史记录"):
                lines.append("历史记录，不代表今日任务状态或本次操作已完成。")
            if data.get("任务规则"):
                lines.append("任务规则：" + str(data["任务规则"]))
            if data.get("任务进度") is not None:
                progress = data["任务进度"]
                if data.get("平台") == "qishui" and isinstance(progress, dict):
                    complete, total = progress.get("completed_num"), progress.get("total_num")
                    shown = (str(complete) + " / " + str(total)
                             if type(complete) is int and type(total) is int else "尚未确认")
                else:
                    shown = _display_value(progress)
                lines.append("任务进度：" + shown)
                if data.get("进度单位"):
                    lines.append("进度单位：" + str(data["进度单位"]))
            lines.append(str(data.get("处理说明") or ""))
            if data.get("观测记录"):
                label = {"official_web_snapshot": "网页记录", "user_screenshot": "截图记录"}.get(source, "接口记录")
                lines.append(label + "：" + str(data["观测记录"]))
        else:
            entry = data.get("官方小程序入口") or {}
            if data.get("平台") == "qishui":
                lines.append("汽水音乐 · 独立会话与任务记录")
                if data.get("抓包历史"):
                    lines.append("抓包历史记录，不代表今日任务状态；刷新任务才会请求官方接口。")
            elif entry:
                lines.append(str(entry.get("app_name") or "趣追") + " · " + str(entry.get("circle_title") or "圈子"))
                lines.append("分享页用于确认小程序和圈子；任务是否可读取以 HTTP 实测结果为准。")
            else:
                lines.append("选择一项任务查看说明。")
                lines.append("当前任务来自截图，可先点「更多 → 解析入口」确认圈子。")
            for media in data.get("真实播放器观测", []):
                current = media.get("current_time")
                duration = media.get("duration")
                lines.append(f"播放器：{int(current or 0)} / {int(duration or 0)} 秒 · " + ("已暂停" if media.get("paused") else "播放中"))
            if data.get("真实播放器观测"):
                lines.append("播放器时间仅供查看，累计任务时长以官方显示为准。")
        if data.get("官方入口") and data.get("平台") != "qishui":
            lines.append("官方入口：" + str(data["官方入口"]))
        if data.get("提醒"):
            lines.append("提醒：" + str(data["提醒"]))
        if data.get("平台") == "qishui":
            qishui = data.get("汽水") or {}
            probe = data.get("HTTP诊断") or {}
            access = _qishui_task_access(qishui, probe)
            notice = _qishui_access_notice(qishui, probe)
            lines.append("账号连接：" + _qishui_connection_text(qishui))
            lines.append("任务状态：" + _TASK_ACCESS_LABELS.get(access.get("status"), "尚未确认"))
            if notice:
                lines.append(notice)
            elif access.get("checked_at"):
                lines.append("最近任务检查：" + str(access["checked_at"]))
            if qishui.get("observed_at") and (notice or qishui.get("stale")):
                lines.append("上次成功读取：" + str(qishui["observed_at"]))
            artist = qishui.get("artist") or {}
            if artist:
                lines.append("目标歌手：" + str(artist.get("name") or "未返回名称"))
            tracks = qishui.get("tracks") or []
            if tracks:
                lines.append("可选歌曲：" + str(len(tracks)) + " 首")
                if qishui.get("tracks_source") == "official_public_share":
                    lines.append("曲目来源：官方公开分享页（实时部分列表）；不代表完整目录或播放权限。")
                if qishui.get("tracks_stale"):
                    lines.append("曲目沿用上次记录，尚未复查；观测时间："
                                 + str(qishui.get("tracks_observed_at") or "未记录"))
            if qishui.get("intimacy"):
                intimacy = qishui["intimacy"]
                values = []
                for key, label in (("intimacy", "亲密度"), ("level", "等级"),
                                   ("increased_intimacy_today", "今日增加")):
                    if isinstance(intimacy, dict) and type(intimacy.get(key)) is int:
                        values.append(label + "：" + str(intimacy[key]))
                if values:
                    lines.append(" · ".join(values))
                lines.append("亲密度观测时间：" + str(qishui.get("observed_at") or "日期未确认")
                             + (" · 上次记录，待复查" if notice or qishui.get("stale") or qishui.get("historical") else ""))
        result = data.get("最近操作") or {}
        if result.get("message"):
            old_result = data.get("平台") == "qishui" and _qishui_access_notice(
                data.get("汽水") or {}, data.get("HTTP诊断") or {})
            lines.append(("上次操作记录：" if old_result else "最近操作：") + _result_message(result))
        probe = data.get("HTTP诊断") or {}
        if probe:
            lines.append(("最近刷新：" if data.get("平台") == "qishui" else "HTTP 检测：")
                         + str(probe.get("checked_at") or "未记录时间"))
            if data.get("平台") != "qishui":
                lines.append("请求账号：" + str(probe.get("account_id") or "未选择已登录账号")
                             + (" · 已复用本机 Cookie" if probe.get("used_account_cookies") else " · 未使用账号 Cookie"))
            if probe.get("message"):
                lines.append(str(probe["message"]))
            if data.get("平台") != "qishui":
                lines.extend(_http_attempt_lines(probe))
        circle_checkin = data.get("独立圈子签到") or {}
        if data.get("平台") == "qishui" and circle_checkin:
            lines.append("粉丝圈独立签到")
            lines.append("会话来源：" + ("抖音聊天模块当前登录的抖音账号" if circle_checkin.get("source") == "shared_account_session"
                                      else "此前已绑定的原粉丝圈会话") + "；与汽水扫码会话独立。")
            if circle_checkin.get("message"):
                lines.append(str(circle_checkin["message"]))
            circle_result = circle_checkin.get("result") or {}
            if circle_checkin.get("historical"):
                lines.append("历史圈子记录，不能确认今日签到。")
            if circle_result:
                confirmed = circle_result.get("verified") is True and not circle_checkin.get("historical")
                lines.append("圈子签到核实：" + ("今日已确认" if confirmed else "待复查"))
            if circle_result.get("message"):
                lines.append("圈子签到结果：" + str(circle_result["message"]))
            circle_probe = circle_checkin.get("probe") or {}
            checked_at = circle_checkin.get("checked_at") or circle_probe.get("checked_at")
            if checked_at or circle_probe:
                lines.append("签到检查：" + str(checked_at or "未记录时间"))
            if circle_probe.get("message"):
                lines.append(str(circle_probe["message"]))
            lines.append("圈子签到结果不代表汽水任务 9997 奖励已确认。")
        self.setPlainText("\n".join(line for line in lines if line))


class FansPage(QWidget):
    def __init__(self, api, parent=None):
        super().__init__(parent)
        self.api = api
        self._loaded = False
        self.config_loaded = False
        self._account_refresh_pending = False
        self._pending_account_operations = 0
        self._running = False
        self._was_running = False
        self._last_logged_status = ""
        self._polling = False
        self._last_poll = 0.0
        self._tasks = {}
        self._task_rows = []
        self._http_probe = {}
        self._circle_checkin = {}
        self._saved_config = {}
        self._qishui = {}
        self._qishui_accounts = {}
        self._execution_switch_pending = False
        self._last_observed_at = None
        self._comment_request_id = ""
        self._comment_recheck_id = ""
        self._comment_config_scope = None
        self._comment_catalog_key = None
        self._share_request_id = ""
        self._share_recheck_id = ""
        self._share_catalog_key = None
        self._listening_request_id = ""
        self._listening_recheck_id = ""
        self._listening_active_id = ""
        self._listening_catalog_key = None
        self._listening_config_scope = None
        self._run_request_id = ""
        self._run_payload_signature = None
        self._run_start_pending = False
        self._run_stop_pending = False
        self._run_active_request_id = ""
        self._run_start_unconfirmed = False
        layout = _page_layout(self, 0)
        self.runtime_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.runtime_splitter.setChildrenCollapsible(False)
        layout.addWidget(self.runtime_splitter, 1)
        tabs = QTabWidget()
        self.tabs = tabs
        tabs.setMinimumWidth(0)
        self.runtime_splitter.addWidget(tabs)
        log_card = _Card("运行日志")
        log_card.setMinimumWidth(0)
        self.log_tabs = QTabWidget()
        self.log = RuntimeLog()
        self.log.setObjectName("fansRuntimeLog")
        self.log.setPlaceholderText("任务执行与刷新结果会按顺序显示在这里，最新内容在底部。")
        self.log_tabs.addTab(self.log, "最新记录")
        self.details = _FansDetails()
        self.log_tabs.addTab(self.details, "任务说明")
        log_card.box.addWidget(self.log_tabs, 1)
        self.runtime_splitter.addWidget(log_card)
        self.runtime_splitter.setStretchFactor(0, 3)
        self.runtime_splitter.setStretchFactor(1, 2)
        self.runtime_splitter.setSizes([660, 380])
        task_page = QWidget()
        task_layout = _page_layout(task_page)
        circle_card = _Card("封茗囧菌的圈子")
        self.status = _label("任务来自截图，尚未同步。")
        circle_card.box.addWidget(self.status)
        self.entry_note = _label("刷新任务和尝试签到会先发送 HTTP 请求，具体结果显示在右侧日志。", "caption")
        circle_card.box.addWidget(self.entry_note)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        toolbar.addStretch()
        secondary_toolbar = QHBoxLayout()
        secondary_toolbar.setSpacing(8)
        secondary_toolbar.addStretch()
        self.more_button = _menu_button(secondary_toolbar, [("读取本地状态", self.refresh),
            ("解析入口", lambda: self.action("resolve")), ("登录账号", lambda: self.action("login"))])
        self.qr_button = _button("扫码登录", self.qr_login, toolbar)
        self.checkin_button = _button("HTTP 免费签到", self.checkin, toolbar)
        self.refresh_button = _button("刷新任务", lambda: self.action("refresh"), toolbar)
        self.open_button = _button("打开圈子", lambda: self.action("open"), secondary_toolbar, "primary")
        circle_card.box.addLayout(toolbar)
        circle_card.box.addLayout(secondary_toolbar)
        task_layout.addWidget(circle_card)
        self.tasks = QTreeWidget()
        self.tasks.setMinimumWidth(0)
        self.tasks.setHeaderLabels(["任务", "来源与状态", "任务规则 / 奖励", "完成方式"])
        self.tasks.header().setStretchLastSection(False)
        self.tasks.header().setMinimumSectionSize(60)
        for column, width in enumerate((140, 160, 200, 120)):
            self.tasks.setColumnWidth(column, width)
        self.tasks.header().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.tasks.currentItemChanged.connect(self._selected)
        self.task_stack = _empty_stack(self.tasks, "还没有任务记录\n点「刷新任务」读取圈子状态，或在手机端确认圈子入口。")
        self.task_stack.setMinimumHeight(200)
        task_layout.addWidget(self.task_stack, 1)
        manual_row = QHBoxLayout()
        self.limitations = _label("截图仅供参考；付费任务需本人在客户端处理。", "caption")
        manual_row.addWidget(self.limitations, 1)
        self.manual_button = _button("打开官方入口", self.open_task, manual_row)
        self.manual_button.setToolTip("只打开圈子官方入口，不会直达或自动完成任务；请本人在抖音客户端操作后刷新核对。")
        self.manual_button.setEnabled(False)
        task_layout.addLayout(manual_row)
        self.task_scroll = QScrollArea()
        self.task_scroll.setWidgetResizable(True)
        self.task_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.task_scroll.setWidget(task_page)
        self.task_tab = tabs.addTab(self.task_scroll, "粉丝任务")
        self.qishui_execution_scroll = QScrollArea()
        self.qishui_execution_scroll.setWidgetResizable(True)
        execution_page = QWidget()
        execution_layout = _page_layout(execution_page)
        self.execution_status = _label("选择歌曲与内容开始任务，结果会在下方更新。")
        self.execution_status.setTextFormat(Qt.TextFormat.PlainText)
        execution_layout.addWidget(self.execution_status)
        qishui_accounts_card = _Card("汽水账号")
        qishui_account_row = QHBoxLayout()
        self.qishui_account_selector = QComboBox()
        self.qishui_account_selector.setObjectName("qishuiAccountSelector")
        self.qishui_account_selector.setMinimumContentsLength(14)
        self.qishui_account_selector.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.qishui_account_selector.currentIndexChanged.connect(self._update_qishui_account_actions)
        qishui_account_row.addWidget(self.qishui_account_selector, 1)
        self.qishui_account_add = _button("添加账号", self.qr_login, qishui_account_row)
        self.qishui_account_activate = _button("切换账号", self.activate_qishui_account, qishui_account_row)
        self.qishui_account_rename = _button("重命名", self.rename_qishui_account, qishui_account_row)
        self.qishui_account_delete = _button("删除", self.delete_qishui_account, qishui_account_row, "danger")
        qishui_accounts_card.box.addLayout(qishui_account_row)
        qishui_accounts_card.box.addWidget(_label(
            "每份登录态分别保存。切换账号会停止当前执行开关；任务设置仍保留。", "caption"))
        execution_layout.addWidget(qishui_accounts_card)
        self.qishui_accounts_card = qishui_accounts_card
        execution_access = _Card("汽水默认任务")
        execution_access.box.addWidget(_label(
            "按今日剩余量轮换同歌手有效歌曲，补足评论（4条）、歌曲分享（2次）和听歌（20分钟）。"
            "评论先选没用过这段文案的歌，再从最早有回执的歌开始轮换，同一天不重发。同等条件下优先使用所选歌曲。"
            "单项操作只执行所选的一首。", "caption"))
        run_actions = QHBoxLayout()
        self.qishui_manual_button = QToolButton()
        self.qishui_manual_button.setText("单项操作")
        self.qishui_manual_button.setCheckable(True)
        self.qishui_manual_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.qishui_manual_button.setArrowType(Qt.ArrowType.RightArrow)
        self.qishui_manual_button.toggled.connect(self._toggle_qishui_manual)
        run_actions.addWidget(self.qishui_manual_button)
        run_actions.addStretch()
        self.qishui_run_stop = _button("停止", self.stop_qishui_run, run_actions, "danger")
        self.qishui_run_start = _button("开始", self.start_qishui_run, run_actions, "primary")
        execution_access.box.addLayout(run_actions)
        self.qishui_run_result = _label("默认值已填好；开始前会核对登录、歌曲与今日进度。", "caption")
        self.qishui_run_result.setTextFormat(Qt.TextFormat.PlainText)
        execution_access.box.addWidget(self.qishui_run_result)
        self.qishui_execution_toggle = QCheckBox("允许执行汽水免费任务")
        self.qishui_execution_toggle.toggled.connect(self._set_qishui_execution)
        execution_access.box.addWidget(self.qishui_execution_toggle)
        self.qishui_execution_note = _label(
            "开启后可按所选歌曲提交评论、记录分享动作或静音播放；关闭仍可刷新、复查和停止。", "caption")
        self.qishui_execution_note.setWordWrap(True)
        execution_access.box.addWidget(self.qishui_execution_note)
        execution_layout.addWidget(execution_access)
        self.qishui_access_card = execution_access
        self.qishui_comment_card = _Card("汽水歌曲评论")
        comment_row = QHBoxLayout()
        self.qishui_comment_track = QComboBox()
        self.qishui_comment_track.addItem(_AUTO_QISHUI_TRACK, "")
        comment_row.addWidget(self.qishui_comment_track, 1)
        self.qishui_comment_count = _label(f"0 / {_COMMENT_LIMIT} 字", "caption")
        comment_row.addWidget(self.qishui_comment_count)
        self.qishui_comment_card.box.addLayout(comment_row)
        self.qishui_comment_text = QPlainTextEdit()
        self.qishui_comment_text.setPlainText(_DEFAULT_QISHUI_COMMENT)
        self.qishui_comment_text.setPlaceholderText("填写本人要发布的评论；点击提交后将发布一次，并读取任务状态复查。")
        self.qishui_comment_text.setMaximumHeight(76)
        self.qishui_comment_card.box.addWidget(self.qishui_comment_text)
        comment_actions = QHBoxLayout()
        self.qishui_comment_result = _label("尚未发布评论。", "caption")
        self.qishui_comment_result.setTextFormat(Qt.TextFormat.PlainText)
        self.qishui_comment_result.setWordWrap(True)
        comment_actions.addWidget(self.qishui_comment_result, 1)
        self.qishui_comment_recheck = _button("更新结果", self.recheck_qishui_comment, comment_actions)
        self.qishui_comment_submit = _button("发布评论", self.submit_qishui_comment, comment_actions, "primary")
        self.qishui_comment_card.box.addLayout(comment_actions)
        execution_layout.addWidget(self.qishui_comment_card)
        self.qishui_share_card = _Card("汽水歌曲分享")
        prepare_row = QHBoxLayout()
        self.qishui_share_note = _label("在任务页刷新歌曲后选择；仅记录分享动作，无需发送消息。", "caption")
        self.qishui_share_note.setTextFormat(Qt.TextFormat.PlainText)
        prepare_row.addWidget(self.qishui_share_note, 1)
        self.qishui_share_card.box.addLayout(prepare_row)
        share_form = QFormLayout()
        self.qishui_share_track = QComboBox()
        self.qishui_share_track.addItem(_AUTO_QISHUI_TRACK, "")
        self.qishui_share_track.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.qishui_share_track.setMinimumContentsLength(12)
        share_form.addRow("分享歌曲", self.qishui_share_track)
        self.qishui_share_card.box.addLayout(share_form)
        share_actions = QHBoxLayout()
        share_actions.addStretch()
        self.qishui_share_recheck = _button("更新结果", self.recheck_qishui_share, share_actions)
        self.qishui_share_submit = _button("记录分享", self.submit_qishui_share, share_actions, "primary")
        self.qishui_share_card.box.addLayout(share_actions)
        self.qishui_share_result = _label("尚未记录分享动作。", "caption")
        self.qishui_share_result.setTextFormat(Qt.TextFormat.PlainText)
        self.qishui_share_card.box.addWidget(self.qishui_share_result)
        execution_layout.addWidget(self.qishui_share_card)
        self.qishui_listening_card = _Card("汽水静音听歌")
        self.qishui_listening_note = _label("固定静音、音量为 0；真实播放后核对官方累计时长。授权素材过期时需重新获取。", "caption")
        self.qishui_listening_note.setTextFormat(Qt.TextFormat.PlainText)
        self.qishui_listening_card.box.addWidget(self.qishui_listening_note)
        listening_row = QHBoxLayout()
        self.qishui_listening_track = QComboBox()
        self.qishui_listening_track.addItem(_AUTO_QISHUI_TRACK, "")
        listening_row.addWidget(self.qishui_listening_track, 1)
        self.qishui_listening_recheck = _button("更新结果", self.recheck_qishui_listening, listening_row)
        self.qishui_listening_stop = _button("立即停止", self.stop_qishui_listening, listening_row, "danger")
        self.qishui_listening_submit = _button("开始听歌", self.submit_qishui_listening, listening_row, "primary")
        self.qishui_listening_card.box.addLayout(listening_row)
        self.qishui_listening_result = _label("尚未开始听歌。", "caption")
        self.qishui_listening_result.setTextFormat(Qt.TextFormat.PlainText)
        self.qishui_listening_result.setWordWrap(True)
        self.qishui_listening_card.box.addWidget(self.qishui_listening_result)
        execution_layout.addWidget(self.qishui_listening_card)
        execution_layout.addStretch()
        self.qishui_execution_scroll.setWidget(execution_page)
        self.qishui_execution_tab = tabs.addTab(self.qishui_execution_scroll, "汽水执行")

        settings_scroll = QScrollArea()
        settings_scroll.setWidgetResizable(True)
        settings = QWidget()
        settings_layout = _page_layout(settings)
        config_box = _Card("圈子设置")
        form = QFormLayout()
        form.setSpacing(8)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.config_form = form
        self.provider = QComboBox()
        self.provider.addItem("抖音圈子", "douyin")
        self.provider.addItem("汽水音乐（独立会话）", "qishui")
        self.artist = QLineEdit("封茗囧菌")
        self.circle_url = QLineEdit()
        self.circle_url.setPlaceholderText("粘贴官方圈子分享链接")
        self.accounts = QComboBox()
        self.accounts.addItem("当前抖音账号（HTTP复用）", "")
        self.accounts.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.accounts.setMinimumContentsLength(10)
        form.addRow("任务平台", self.provider)
        form.addRow("歌手", self.artist)
        form.addRow("圈子链接", self.circle_url)
        form.addRow("使用账号", self.accounts)
        config_box.box.addLayout(form)
        self.qishui_advanced_button = QToolButton()
        self.qishui_advanced_button.setText("高级设置")
        self.qishui_advanced_button.setCheckable(True)
        self.qishui_advanced_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.qishui_advanced_button.setArrowType(Qt.ArrowType.RightArrow)
        self.qishui_advanced_button.toggled.connect(self._toggle_qishui_advanced)
        config_box.box.addWidget(self.qishui_advanced_button)
        self.qishui_advanced = QWidget()
        advanced_layout = QVBoxLayout(self.qishui_advanced)
        advanced_layout.setContentsMargins(0, 0, 0, 0)
        self.qishui_form = QFormLayout()
        self.qishui_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self._qishui_rows = []
        for name, label, placeholder in (
            ("qishui_session_file", "汽水会话文件", "qishui_http_session_v1 格式的 JSON 文件"),
            ("qishui_capture_file", "本地抓包文件", "选择本人操作的抓包 ZIP 文件"),
            ("qishui_artist_id", "汽水歌手 ID", "目标歌手的 artist_id"),
            ("qishui_anchor_uid", "粉丝团主播 ID", "对应粉丝任务的 anchor_uid"),
            ("qishui_room_id", "直播间 ID", "无直播间时填 0"),
        ):
            field = QLineEdit("0" if name == "qishui_room_id" else "")
            field.setPlaceholderText(placeholder)
            setattr(self, name, field)
            row = field
            if name.endswith("_file"):
                row = QWidget()
                path_layout = QHBoxLayout(row)
                path_layout.setContentsMargins(0, 0, 0, 0)
                path_layout.addWidget(field, 1)
                _button("选择文件", lambda checked=False, key=name: self._choose_file(key), path_layout)
            self.qishui_form.addRow(label, row)
            self._qishui_rows.append(row)
        advanced_layout.addLayout(self.qishui_form)
        import_actions = QHBoxLayout()
        import_actions.addWidget(_label("本人抓包中的历史记录，仅供查看。", "caption"), 1)
        self.import_button = _button("导入任务记录", lambda: self.action("import-capture"), import_actions)
        advanced_layout.addLayout(import_actions)
        config_box.box.addWidget(self.qishui_advanced)
        self.qishui_advanced.hide()
        self.config_note = _label("HTTP 默认复用当前抖音账号，也可指定账号。圈子浏览器保持独立登录，请在打开后核对账号。")
        config_box.box.addWidget(self.config_note)
        save_row = QHBoxLayout()
        save_row.addStretch()
        _button("保存设置", self.save, save_row, "primary")
        config_box.box.addLayout(save_row)
        settings_layout.addWidget(config_box)
        settings_layout.addStretch()
        settings_scroll.setWidget(settings)
        self.settings_tab = tabs.addTab(settings_scroll, "圈子设置")
        self.provider.currentIndexChanged.connect(self._update_provider_ui)
        self.qishui_comment_track.currentIndexChanged.connect(self._comment_draft_changed)
        self.qishui_comment_text.textChanged.connect(self._comment_draft_changed)
        self.qishui_share_track.currentIndexChanged.connect(self._share_choice_changed)
        self.qishui_listening_track.currentIndexChanged.connect(self._listening_choice_changed)
        for widget in (self.qishui_comment_track, self.qishui_share_track, self.qishui_listening_track):
            widget.currentIndexChanged.connect(self._run_input_changed)
        self.qishui_comment_text.textChanged.connect(self._run_input_changed)
        for field in (self.artist, *(getattr(self, name) for name in _QISHUI_FIELDS)):
            field.textChanged.connect(self._update_provider_ui)
        self._update_provider_ui()

    def _toggle_qishui_advanced(self, checked):
        self.qishui_advanced.setVisible(checked and self.provider.currentData() == "qishui")
        self.qishui_advanced_button.setArrowType(Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow)

    def _toggle_qishui_manual(self, checked):
        self.qishui_manual_button.setArrowType(Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow)
        self._update_provider_ui()

    @staticmethod
    def _select_default_qishui_track(combo, selected):
        index = combo.findData(selected) if selected else -1
        if index <= 0 and combo.count() > 1:
            preferred = combo.findText(_DEFAULT_QISHUI_TRACK, Qt.MatchFlag.MatchExactly)
            index = preferred if preferred > 0 else 1
        combo.setCurrentIndex(max(0, index))

    def _choose_file(self, name):
        field = getattr(self, name)
        session = name == "qishui_session_file"
        filename, _ = QFileDialog.getOpenFileName(
            self, "选择汽水本地会话文件" if session else "选择本地抓包文件", field.text(),
            "JSON 文件 (*.json);;所有文件 (*)" if session else "抓包 ZIP 文件 (*.zip);;所有文件 (*)")
        if filename:
            field.setText(filename)

    def _form_config(self):
        provider = self.provider.currentData() or "douyin"
        value = {"provider": provider, "artist": self.artist.text().strip() or "封茗囧菌"}
        if provider == "qishui":
            value.update({name: getattr(self, name).text().strip() for name in _QISHUI_FIELDS})
            value["qishui_room_id"] = value["qishui_room_id"] or "0"
        else:
            value.update(circle_url=self.circle_url.text().strip(), account_id=self.accounts.currentData() or "")
        return value

    def _configuration_saved(self):
        defaults = {"provider": "douyin", "artist": "封茗囧菌", "qishui_room_id": "0"}
        return all(value == str(self._saved_config.get(key) or defaults.get(key, ""))
                   for key, value in self._form_config().items())

    def _update_provider_ui(self, *_):
        qishui = self.provider.currentData() == "qishui"
        available = not self._running
        self.provider.setEnabled(available)
        for field in (self.circle_url, self.accounts):
            self.config_form.setRowVisible(field, not qishui)
        self.qishui_advanced_button.setVisible(qishui)
        self.qishui_advanced.setVisible(qishui and self.qishui_advanced_button.isChecked())
        for item in self.more_button.menu().actions()[1:]:
            item.setEnabled(not qishui and available)
        self.more_button.setVisible(not qishui)
        self.open_button.setVisible(not qishui)
        self.manual_button.setVisible(not qishui)
        self.qr_button.setText("登录" if qishui else "扫码登录")
        self.qr_button.setEnabled(available)
        self.qr_button.setToolTip("在软件内使用手机号验证码连接汽水任务会话；电脑扫码单独提供。" if qishui else "扫码登录抖音账号。")
        self.qishui_access_card.setVisible(qishui)
        execution_enabled = self._qishui_execution_enabled()
        self.qishui_execution_toggle.blockSignals(True)
        self.qishui_execution_toggle.setChecked(execution_enabled)
        self.qishui_execution_toggle.blockSignals(False)
        self.qishui_execution_toggle.setEnabled(qishui and not self._execution_switch_pending
            and self._configuration_saved() and (available or execution_enabled))
        self.qishui_execution_note.setText(
            "正在保存执行开关…" if self._execution_switch_pending else
            ("执行已开启：仍需明确选曲和评论内容；听歌固定静音、音量 0。关闭将阻止后续任务并请求停止当前静音播放；‘立即停止’仍可使用。"
             if execution_enabled else
             "执行已关闭：可登录、刷新、只读复查和停止；开启后再按所选歌曲提交任务。"))
        self.open_button.setEnabled(not qishui and available)
        self.refresh_button.setEnabled(available)
        self.import_button.setEnabled(qishui and available)
        self.checkin_button.setText("签到" if qishui else "HTTP 免费签到")
        circle_available = self._circle_checkin.get("available") is True
        # The daily check-in is always available. A missing legacy circle
        # binding is reported by the backend as a readable diagnosis; it must
        # not silently disable the entry after a Qishui login succeeded.
        self.checkin_button.setEnabled(available and self._configuration_saved()
            if qishui else available and bool(self.circle_url.text().strip()))
        selected = self.tasks.currentItem()
        task = self._tasks.get(selected.data(0, Qt.ItemDataRole.UserRole), {}) if selected else {}
        can_open = task.get("can_open_entry", task.get("can_open", True))
        self.manual_button.setEnabled(not qishui and available and bool(task)
                                      and task.get("kind") != "paid" and bool(can_open))
        if qishui:
            self.entry_note.setText("登录后刷新查看今日任务；签到按钮常开，点击后按抖音账号登录态核对圈子今日状态。")
            self.config_note.setText("在任务页点击登录，使用手机号验证码连接汽水任务会话。修改目标或导入本人记录时展开高级设置；圈子认证单独核对。")
            self.limitations.setText("已预设评论、歌曲分享和静音听歌；登录后到执行页点开始。")
        else:
            is_share = "/share/microapp" in self.circle_url.text()
            self.entry_note.setText("HTTP 已认证；签到将先检查今日状态，提交后重新读取官方资料和日历确认。"
                                    if is_share and self._http_probe.get("authenticated") else
                                    "刷新会检查趣追 HTTP 登录态、圈子资料及日历；需要已登录的抖音账号。" if is_share else
                                    "任务状态以官方接口或页面实测结果为准。")
            self.config_note.setText("HTTP 默认复用当前抖音账号，也可指定账号。圈子浏览器保持独立登录，请在打开后核对账号。")
            self.limitations.setText("截图仅供参考；付费任务需本人在客户端处理。")
        self.checkin_button.setToolTip(
            ("设置有未保存修改，请先保存设置。" if not self._configuration_saved() else
             "签到常开：使用抖音账号登录态（已绑定的原生粉丝圈会话可用时优先，否则使用抖音聊天模块当前登录的抖音账号）签到，结果与汽水音乐任务独立。" if circle_available else
             "签到常开：" + (self._circle_checkin.get("message")
                 or "没有可用的抖音账号登录态（已绑定的原生粉丝圈会话或抖音聊天模块已登录账号）；汽水扫码不能替代圈子认证。")
             + " 点击后只核对并说明原因，不会提交签到。")
            if qishui else "仅对已加入圈子且今日明确未签到的账号提交免费签到；提交后复查资料和日历。")
        self._update_comment_ui()
        self._update_share_ui()
        self._update_listening_ui()
        self._update_run_ui()
        single = qishui and self.qishui_manual_button.isChecked()
        self.qishui_execution_toggle.setVisible(single)
        self.qishui_execution_note.setVisible(single)
        self.qishui_comment_submit.setVisible(single)
        self.qishui_share_submit.setVisible(single)
        self.qishui_listening_submit.setVisible(single)
        self.qishui_comment_result.setVisible(single or bool(self._comment_recheck_id))
        self.qishui_share_result.setVisible(single or bool(self._share_recheck_id))
        self.qishui_listening_result.setVisible(single or bool(self._listening_recheck_id))
        self.tabs.setTabText(self.task_tab, "任务" if qishui else "粉丝任务")
        self.tabs.setTabText(self.qishui_execution_tab, "执行" if qishui else "汽水执行")
        self.tabs.setTabText(self.settings_tab, "设置" if qishui else "圈子设置")
        self.tabs.setTabVisible(self.qishui_execution_tab, qishui or bool(self._listening_active_id))
        self._update_qishui_account_actions()

    def _qishui_execution_enabled(self):
        if "execution_enabled" in self._qishui:
            return self._qishui.get("execution_enabled") is True
        return self._saved_config.get("qishui_execution_enabled") is True

    def _new_qishui_execution_problem(self):
        return "" if self._qishui_execution_enabled() else "汽水执行开关已关闭，请先在执行页开启。"

    def _set_qishui_execution(self, enabled):
        if self._execution_switch_pending or self.provider.currentData() != "qishui":
            return
        if not self._configuration_saved():
            self._set_status("设置有未保存修改，请先保存设置。")
            self._update_provider_ui()
            return
        if self._running and enabled:
            self._set_status("任务操作正在进行，当前只允许关闭执行开关。")
            self._update_provider_ui()
            return
        self._execution_switch_pending = True
        self._update_provider_ui()
        self.api.post("/douyin-fans/api/qishui-execution", body={"enabled": bool(enabled)},
                      done=self._execution_switch_finished)

    def _execution_switch_finished(self):
        self._execution_switch_pending = False
        self.api.get("/douyin-fans/api/state", self._state_loaded, quiet=True,
                     done=self._update_provider_ui)

    def _set_status(self, text):
        self.status.setText(text)
        self.execution_status.setText(text)
        text = str(text or "").strip()
        if text and text != self._last_logged_status:
            stamp = datetime.now(_SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")
            self.log.appendPlainText(stamp + " " + text)
            self._last_logged_status = text

    def _run_input_changed(self, *_):
        self._run_request_id = ""
        self._run_payload_signature = None
        self._update_run_ui()

    def _run_context_problem(self):
        problem = self._execution_context_problem()
        if problem:
            return problem
        if self._run_start_pending:
            return "正在启动任务，请稍候。"
        if any(not re.fullmatch(r"[1-9][0-9]{0,31}", getattr(self, key).text().strip())
               for key in ("qishui_artist_id", "qishui_anchor_uid")):
            return "请先保存有效的目标歌手和粉丝团设置。"
        text = self.qishui_comment_text.toPlainText()
        if not text.strip() or len(text) > _COMMENT_LIMIT:
            return f"请填写 1 至 {_COMMENT_LIMIT} 字的评论。"
        return ""

    def _update_run_ui(self):
        qishui = self.provider.currentData() == "qishui"
        problem = self._run_context_problem()
        self.qishui_run_start.setEnabled(qishui and not problem)
        self.qishui_run_start.setToolTip(problem or "只执行今日剩余任务。评论优先选未使用当前文案的歌曲，跳过今天已发和结果不明的记录。")
        job = self._qishui.get("run_job") or {}
        active = (self._run_start_pending or
                  (self._running and bool(self._run_active_request_id)) or
                  job.get("status") in {"run_queued", "run_preflight", "run_pending", "run_running"} or
                  bool(self._listening_active_id))
        can_stop = active or self._run_start_unconfirmed
        self.qishui_run_stop.setVisible(qishui and can_stop)
        self.qishui_run_stop.setEnabled(can_stop and not self._run_stop_pending)
        self.qishui_run_start.setVisible(qishui and not active)
        message = _job_message(job) if isinstance(job, dict) else ""
        if message:
            notice = _qishui_access_notice(self._qishui, self._http_probe) if qishui else ""
            message = notice + "\n上次执行记录：" + message if notice else message
        self.qishui_run_result.setText(message)

    def start_qishui_run(self):
        problem = self._run_context_problem()
        if problem:
            self._set_status(problem)
            return
        body = {"text": self.qishui_comment_text.toPlainText(),
                "comment_track_id": self.qishui_comment_track.currentData() or "",
                "share_track_id": self.qishui_share_track.currentData() or "",
                "listening_track_id": self.qishui_listening_track.currentData() or ""}
        signature = (datetime.now(_SHANGHAI).date().isoformat(), tuple(body.items()))
        job = self._qishui.get("run_job") or {}
        if (self._run_request_id and isinstance(job, dict)
                and job.get("status") in {"run_complete", "run_blocked", "run_unconfirmed", "run_stopped"}
                and job.get("request_id") == self._run_request_id
                and not self._run_start_unconfirmed and not self._run_stop_pending
                and not self._listening_active_id):
            # An observed terminal run permits a new explicit start. Child
            # journals still prevent repeating an unresolved social request.
            # Lost readbacks retain the original run ID until it is observed.
            self._run_request_id = ""
        if not self._run_request_id or signature != self._run_payload_signature:
            self._run_request_id = uuid.uuid4().hex
            self._run_payload_signature = signature
        body["request_id"] = self._run_request_id
        self._run_active_request_id = self._run_request_id
        self._run_start_pending = True
        self._running = True
        self._set_status("正在读取今日任务并按默认设置开始…")
        self._update_provider_ui()
        self._request_qishui_run("", body)

    def stop_qishui_run(self):
        if self._run_stop_pending or self.provider.currentData() != "qishui":
            return
        self._run_stop_pending = True
        self._set_status("正在停止后续任务和当前静音播放…")
        self._update_run_ui()
        self._request_qishui_run("/stop", {})

    def _request_qishui_run(self, suffix, body):
        failed = False
        finished = False

        def error(_value):
            nonlocal failed
            failed = True

        def done():
            nonlocal finished
            if finished:
                return
            finished = True
            self._run_start_pending = False
            self._run_stop_pending = False
            read_received = False
            read_failed = False
            read_finished = False

            def unconfirmed():
                # A lost readback does not prove that the backend never
                # started. Release only the start's local optimistic busy
                # state; an explicit retry keeps the same durable request ID.
                if not suffix:
                    self._running = False
                    self._run_start_unconfirmed = True
                self._update_provider_ui()
                message = ("停止结果尚未确认，可再次停止或刷新核对。" if suffix else
                    "开始结果尚未确认，可再次开始沿用同一请求核对；不会自动重发任务。")
                self._set_status(message)
                self.qishui_run_result.setText(message)

            def loaded(value):
                nonlocal read_received
                if read_finished or read_failed or read_received:
                    return
                if (not isinstance(value, dict) or type(value.get("running")) is not bool
                        or not isinstance(value.get("config"), dict)
                        or not isinstance(value.get("qishui"), dict)):
                    return
                read_received = True
                self._state_loaded(value)
                if failed:
                    self._set_status("停止结果尚未确认，请刷新核对。" if suffix else
                        "开始结果尚未确认，请刷新核对；再次开始会沿用同一请求。")

            def read_error(_value):
                nonlocal read_failed
                if not read_finished and not read_received:
                    read_failed = True

            def read_done():
                nonlocal read_finished
                if read_finished:
                    return
                read_finished = True
                if not read_received or read_failed:
                    unconfirmed()

            try:
                self.api.get("/douyin-fans/api/state", loaded, quiet=True,
                             error=read_error, done=read_done)
            except Exception:
                read_error(None)
                read_done()

        try:
            self.api.post("/douyin-fans/api/qishui-run" + suffix, body=body, quiet=True, error=error, done=done)
        except Exception:
            error(None)
            done()

    def _execution_context_problem(self):
        if self.provider.currentData() != "qishui":
            return "请切换到汽水音乐并保存配置后执行。"
        if self._running:
            return "任务操作正在进行，请结束后再执行。"
        if not self._configuration_saved():
            return "设置有未保存修改，请先保存设置。"
        if not self.qishui_session_file.text().strip() or not self._qishui.get("session_configured"):
            return "请先配置并保存汽水独立会话文件。"
        return ""

    def _comment_context_problem(self, *, recheck=False):
        problem = self._execution_context_problem()
        if problem:
            return problem
        if recheck:
            return "" if self._comment_recheck_id else "尚无可复查的评论提交记录。"
        problem = self._new_qishui_execution_problem()
        if problem:
            return problem
        catalog_problem = self._comment_catalog_problem()
        if catalog_problem:
            return catalog_problem
        selected = self.qishui_comment_track.currentData()
        if not selected or not any(str(row.get("id") or "") == selected for row in self._qishui.get("tracks", [])):
            return "请选择本次读取的目标歌手歌曲。"
        text = self.qishui_comment_text.toPlainText()
        if not text.strip() or len(text) > _COMMENT_LIMIT:
            return f"请填写 1 至 {_COMMENT_LIMIT} 字的本人评论。"
        return ""

    def _comment_catalog_problem(self):
        if self._qishui.get("historical") or self._qishui.get("stale") or any(
                row.get("historical") or row.get("source") == "capture_history" for row in self._tasks.values()):
            return "当前为历史或待复查记录，请先刷新今日任务和歌曲。"
        if self._qishui.get("tracks_stale"):
            return "歌曲沿用上次记录，请先刷新歌曲后再提交。"
        try:
            observed = datetime.fromisoformat(str(self._qishui.get("tracks_observed_at") or ""))
            if observed.tzinfo is None or observed.astimezone(_SHANGHAI).date() != datetime.now(_SHANGHAI).date():
                return "请先刷新并读取今日歌曲，不能使用历史曲目提交。"
        except ValueError:
            return "请先刷新并读取今日歌曲，不能使用历史曲目提交。"
        return ""

    def _update_comment_ui(self, *_):
        qishui = self.provider.currentData() == "qishui"
        self.qishui_comment_card.setVisible(qishui)
        editable = qishui and not self._running
        self.qishui_comment_track.setEnabled(editable)
        self.qishui_comment_text.setEnabled(editable)
        self.qishui_comment_count.setText(f"{len(self.qishui_comment_text.toPlainText())} / {_COMMENT_LIMIT} 字")
        problem = self._comment_context_problem()
        self.qishui_comment_submit.setEnabled(not problem)
        self.qishui_comment_submit.setToolTip(problem or "仅发布当前选曲和填写内容一次；相同请求不会重复发布。")
        recheck_problem = self._comment_context_problem(recheck=True)
        self.qishui_comment_recheck.setEnabled(not recheck_problem)
        self.qishui_comment_recheck.setVisible(qishui and bool(self._comment_recheck_id))
        self.qishui_comment_recheck.setToolTip(recheck_problem or "仅查询上次提交和任务状态，不会再次发布。")

    def _comment_draft_changed(self, *_):
        self._comment_request_id = ""
        self._update_comment_ui()

    def _today_task_summary(self, task_type, label, *, seconds=False):
        prefix = "今日官方" + label + "任务："
        rows = [row for row in self._task_rows if isinstance(row, dict)
                and type(row.get("api_task_type")) is int and row["api_task_type"] == task_type]
        if len(rows) != 1:
            return prefix + "尚未读取可确认的今日进度"
        row = rows[0]
        progress = row.get("progress") or {}
        if not isinstance(progress, dict):
            return prefix + "尚未读取可确认的今日进度"
        completed, total = progress.get("completed_num"), progress.get("total_num")
        today = datetime.now(_SHANGHAI).date().isoformat()
        if (row.get("source") != "official_http_snapshot" or row.get("observed_date") != today
                or row.get("historical") is True or row.get("stale") is True
                or type(completed) is not int or type(total) is not int or completed < 0 or total <= 0
                or (task_type != 11003 and completed > total)):
            return prefix + "尚未读取可确认的今日进度"
        return (prefix + f"{completed} / {total}" + (" 秒" if seconds else "")
                + "（任务日期：" + today + "；观测：" + str(row.get("observed_at") or "时间未记录") + "）")

    def _job_heading(self, job, label, *, mismatch=False):
        day, historical = _job_task_date(job)
        if historical:
            return "历史" + label + "记录（任务日期：" + day + "，不代表今日任务）"
        return ("较早的" if mismatch else "本次") + label + "记录（任务日期：" + day + "）"

    def _load_comment_state(self):
        tracks = [] if self._comment_catalog_problem() else self._qishui.get("tracks") or []
        catalog_key = (self._qishui.get("tracks_observed_at"),
                       tuple((str(row.get("id") or ""), str(row.get("name") or ""))
                             for row in tracks))
        if catalog_key != self._comment_catalog_key:
            # Rebuilding the combo on every state poll makes an open dropdown
            # jump and loses the user's in-progress selection.
            self._comment_catalog_key = catalog_key
            selected = self.qishui_comment_track.currentData()
            self.qishui_comment_track.blockSignals(True)
            self.qishui_comment_track.clear()
            self.qishui_comment_track.addItem(_AUTO_QISHUI_TRACK, "")
            for track in tracks:
                identifier = str(track.get("id") or "")
                if re.fullmatch(r"[1-9][0-9]{0,31}", identifier):
                    self.qishui_comment_track.addItem(str(track.get("name") or "未命名歌曲"), identifier)
            self._select_default_qishui_track(self.qishui_comment_track, selected)
            self.qishui_comment_track.blockSignals(False)
            if self.qishui_comment_track.currentData() != selected:
                self._comment_request_id = ""
        job = self._qishui.get("comment_job") or {}
        request_id = job.get("request_id")
        if (not self._comment_recheck_id and isinstance(request_id, str)
                and re.fullmatch(r"[A-Za-z0-9_-]{16,80}", request_id)):
            self._comment_recheck_id = request_id
        summary = [self._today_task_summary(11004, "评论")]
        mismatch = bool(self._comment_recheck_id and self._comment_recheck_id != request_id)
        if mismatch:
            summary.append("当前评论请求结果待同步；较早的动作记录不代表当前请求结果。")
        if not job:
            summary.append("尚未发布评论。")
            self.qishui_comment_result.setText("；".join(summary))
            return
        _, historical = _job_task_date(job)
        evidence = "当日" if historical else ""
        summary.append(self._job_heading(job, "评论动作", mismatch=mismatch))
        def flag(name, yes, no):
            value = job.get(name)
            return yes if value is True else no if value is False else "未确认"
        status = {"comment_pending": "已登记，待复查", "comment_dispatching": "提交结果待确认",
                  "comment_accepted": "已取得提交回执", "comment_counter_increased": "任务计数已增加",
                  "comment_ambiguous": "提交结果待确认，禁止重发", "comment_blocked": "提交已阻止",
                  "comment_rejected": "未确认接受", "comment_not_needed": "任务已满，无需提交"}.get(
                      job.get("status"), "已记录，待核对")
        summary.extend([("历史" if historical else "较早记录" if mismatch else "") + "处理状态：" + status,
                   "提交回执：" + flag("accepted", "已确认", "未确认接受"),
                   "评论可见：" + flag("visible", "已看到", "本次页面未看到"),
                   evidence + "任务计数增加：" + flag("task_counter_increased", "是", "尚未增加"),
                   evidence + "任务完成：" + flag("task_complete", "是", "否")])
        for key, label in (("counter_before", "提交前"), ("counter_after", "复查后")):
            count = job.get(key)
            if isinstance(count, dict) and all(type(count.get(k)) is int for k in ("completed_num", "total_num")):
                summary.append(f"{evidence}{label}：{count['completed_num']} / {count['total_num']}")
        if job.get("observed_date"):
            summary.append("任务日期：" + str(job["observed_date"]))
        if job.get("message"):
            summary.append(_job_message(job))
        self.qishui_comment_result.setText("；".join(summary))

    def _start_execution_action(self, action, payload=None):
        self._running = True
        self._update_provider_ui()
        self._set_status({"qishui-comment": "正在提交当前评论并复查…",
                          "qishui-comment/recheck": "正在只读复查评论及任务状态…",
                          "qishui-share-action": "正在记录当前歌曲的分享动作并复查任务…",
                          "qishui-share-action/recheck": "正在只读复查分享动作的官方任务状态…",
                          "qishui-listen": "正在核对授权素材并静音播放所选歌曲…",
                          "qishui-listen/recheck": "正在只读复查听歌记录和官方累计时长…"}[action])
        self.api.post("/douyin-fans/api/" + action,
                      lambda _: self.api.get("/douyin-fans/api/state", self._state_loaded), body=payload,
                      done=lambda: self.api.get("/douyin-fans/api/state", self._state_loaded, quiet=True))

    def submit_qishui_comment(self):
        problem = self._comment_context_problem()
        if problem:
            self._set_status(problem)
            return
        if not self._comment_request_id:
            self._comment_request_id = uuid.uuid4().hex
        self._comment_recheck_id = self._comment_request_id
        self._start_execution_action("qishui-comment", {"request_id": self._comment_request_id,
                                   "track_id": self.qishui_comment_track.currentData(),
                                   "text": self.qishui_comment_text.toPlainText()})

    def recheck_qishui_comment(self):
        problem = self._comment_context_problem(recheck=True)
        if problem:
            self._set_status(problem)
            return
        self._start_execution_action("qishui-comment/recheck", {"request_id": self._comment_recheck_id})

    def _share_context_problem(self, *, prepare=False, recheck=False):
        problem = self._execution_context_problem()
        if problem:
            return problem
        if prepare:
            return ""
        if recheck:
            return "" if self._share_recheck_id else "尚无可复查的分享动作记录。"
        problem = self._new_qishui_execution_problem()
        if problem:
            return problem
        problem = self._comment_catalog_problem()
        if problem:
            return problem
        selected = self.qishui_share_track.currentData()
        if not selected or not any(str(row.get("id") or "") == selected
                                   for row in self._qishui.get("tracks", [])):
            return "请选择本次读取的目标歌手歌曲。"
        return ""

    def _update_share_ui(self, *_):
        qishui = self.provider.currentData() == "qishui"
        self.qishui_share_card.setVisible(qishui)
        problem = self._comment_catalog_problem()
        self.qishui_share_track.setEnabled(qishui and not self._execution_context_problem() and not problem)
        self.qishui_share_note.setText(
            ((problem + " 开始时会重新读取。") if problem else
             "开始时按今日剩余次数完成歌曲分享任务，并复查官方进度。")
            if not self.qishui_manual_button.isChecked() else problem or
            f"可选 {self.qishui_share_track.count() - 1} 首歌曲；单项操作仅记录分享动作，无需发送消息。")
        for button, reason in ((self.qishui_share_submit, self._share_context_problem()),
                               (self.qishui_share_recheck, self._share_context_problem(recheck=True))):
            button.setEnabled(not reason)
            button.setToolTip(reason)
        self.qishui_share_recheck.setVisible(qishui and bool(self._share_recheck_id))
        if self.qishui_share_submit.isEnabled():
            self.qishui_share_submit.setToolTip("仅记录当前歌曲的一次分享动作；同一请求不会重复提交。")
        if self.qishui_share_recheck.isEnabled():
            self.qishui_share_recheck.setToolTip("仅读取上次动作记录和官方任务状态，不会再次提交动作。")

    def _share_choice_changed(self, *_):
        self._share_request_id = ""
        self._update_share_ui()

    def _load_share_state(self):
        tracks = [] if self._comment_catalog_problem() else self._qishui.get("tracks") or []
        catalog_key = (self._qishui.get("tracks_observed_at"),
                       tuple((str(row.get("id") or ""), str(row.get("name") or "")) for row in tracks))
        if catalog_key != self._share_catalog_key:
            self._share_request_id = ""
            self._share_catalog_key = catalog_key
            selected = ""  # catalogue changed: keep the original default choice
            self.qishui_share_track.blockSignals(True)
            self.qishui_share_track.clear()
            self.qishui_share_track.addItem(_AUTO_QISHUI_TRACK, "")
            for row in tracks:
                identifier = str(row.get("id") or "")
                if re.fullmatch(r"[1-9][0-9]{0,31}", identifier) and self.qishui_share_track.findData(identifier) == -1:
                    self.qishui_share_track.addItem(str(row.get("name") or "未命名歌曲"), identifier)
            self._select_default_qishui_track(self.qishui_share_track, selected)
            self.qishui_share_track.blockSignals(False)
            if self.qishui_share_track.currentData() != selected:
                self._share_request_id = ""
        # Legacy conversation sends are a separate protocol and cannot restore
        # an action intent or recipient into this action-only task panel.
        job = self._qishui.get("share_action_job") or {}
        request_id = job.get("request_id")
        if (not self._share_recheck_id and isinstance(request_id, str)
                and re.fullmatch(r"[A-Za-z0-9_-]{16,80}", request_id)):
            self._share_recheck_id = request_id
        summary = [self._today_task_summary(11005, "分享")]
        mismatch = bool(self._share_recheck_id and self._share_recheck_id != request_id)
        if mismatch:
            summary.append("当前分享请求结果待同步；较早的动作记录不代表当前请求结果。")
        if not job:
            summary.append("尚未记录分享动作。")
            self.qishui_share_result.setText("；".join(summary))
            return
        _, historical = _job_task_date(job)
        evidence = "当日" if historical else ""
        summary.append(self._job_heading(job, "分享动作", mismatch=mismatch))
        def flag(name, yes, no):
            value = job.get(name)
            return yes if value is True else no if value is False else "未确认"
        status = {"share_action_pending": "已登记，待复查", "share_action_dispatching": "动作结果待确认",
                  "share_action_accepted": "接口已返回动作回执", "share_action_counter_increased": "任务计数已增加",
                  "share_action_ambiguous": "动作结果待确认，禁止重发", "share_action_blocked": "动作已阻止",
                  "share_action_rejected": "未确认接受", "share_action_not_needed": "任务已满，无需提交"}.get(
                      job.get("status"), "已记录，待核对")
        summary.extend([("历史" if historical else "较早记录" if mismatch else "") + "处理状态：" + status,
                   "动作回执：" + flag("accepted", "已确认", "未确认接受"),
                   "动作结果不明确：" + flag("ambiguous", "是，请只读复查", "否"),
                   evidence + "任务计数增加：" + flag("task_counter_increased", "是", "尚未增加"),
                   evidence + "任务完成：" + flag("task_complete", "是", "否")])
        for key, label in (("counter_before", "动作前"), ("counter_after", "复查后")):
            count = job.get(key)
            if isinstance(count, dict) and all(type(count.get(k)) is int for k in ("completed_num", "total_num")):
                summary.append(f"{evidence}{label}：{count['completed_num']} / {count['total_num']}")
        if job.get("observed_date"):
            summary.append("任务日期：" + str(job["observed_date"]))
        if job.get("message"):
            summary.append(_job_message(job))
        self.qishui_share_result.setText("；".join(summary))

    def prepare_qishui_share(self):
        problem = self._share_context_problem(prepare=True)
        if problem:
            self._set_status(problem)
            return
        self.qishui_share_track.setCurrentIndex(0)
        self._share_request_id = ""
        self.action("refresh")

    def submit_qishui_share(self):
        problem = self._share_context_problem()
        if problem:
            self._set_status(problem)
            return
        if not self._share_request_id:
            self._share_request_id = uuid.uuid4().hex
        self._share_recheck_id = self._share_request_id
        self._start_execution_action("qishui-share-action", {"request_id": self._share_request_id,
                                     "track_id": self.qishui_share_track.currentData()})

    def recheck_qishui_share(self):
        problem = self._share_context_problem(recheck=True)
        if problem:
            self._set_status(problem)
            return
        self._start_execution_action("qishui-share-action/recheck", {"request_id": self._share_recheck_id})

    @staticmethod
    def _listening_fresh(value):
        try:
            observed = datetime.fromisoformat(str(value or ""))
            now = datetime.now(_SHANGHAI)
            return (observed.tzinfo is not None and observed.astimezone(_SHANGHAI).date() == now.date()
                    and abs((now - observed).total_seconds()) <= 300)
        except (TypeError, ValueError):
            return False

    def _listening_context_problem(self, *, recheck=False):
        problem = self._execution_context_problem()
        if problem:
            return problem
        if recheck:
            return "" if self._listening_recheck_id else "尚无可复查的听歌执行记录。"
        problem = self._new_qishui_execution_problem()
        if problem:
            return problem
        if any(not re.fullmatch(r"[1-9][0-9]{0,31}", getattr(self, field).text().strip())
               for field in ("qishui_artist_id", "qishui_anchor_uid")):
            return "请先保存有效的目标歌手和粉丝团主播 ID。"
        if not self.qishui_capture_file.text().strip():
            return "请先保存本人抓包文件路径，以核对未过期的授权素材。"
        if (self._qishui.get("capabilities") or {}).get("report_fan_listening") is not True:
            return "当前后端尚未提供实际静音听歌执行能力。"
        problem = self._comment_catalog_problem()
        if problem:
            return problem
        if not self._listening_fresh(self._qishui.get("tracks_observed_at")):
            return "歌曲记录已过期，请刷新任务和歌曲后再播放。"
        task = self._tasks.get("listen") or {}
        progress = task.get("progress") or {}
        completed, total = progress.get("completed_num"), progress.get("total_num")
        if (task.get("source") != "official_http_snapshot" or task.get("historical")
                or task.get("stale") or not self._listening_fresh(task.get("observed_at"))
                or type(completed) is not int or type(total) is not int
                or completed < 0 or total <= 0):
            return "请先刷新并确认今日官方听歌任务及进度。"
        if completed >= total:
            return "听歌任务已满，无需再次播放。"
        selected = self.qishui_listening_track.currentData()
        if not selected or not any(str(row.get("id") or "") == selected
                                   for row in self._qishui.get("tracks", [])):
            return "请选择本次读取的目标歌手歌曲。"
        return ""

    def _update_listening_ui(self, *_):
        qishui = self.provider.currentData() == "qishui"
        self.qishui_listening_card.setVisible(qishui or bool(self._listening_active_id))
        self.qishui_listening_track.setEnabled(qishui and not self._running
                                                and not self._execution_context_problem())
        problem = self._listening_context_problem()
        self.qishui_listening_submit.setEnabled(not problem)
        self.qishui_listening_submit.setToolTip(problem or "核验进程静音后实际播放所选歌曲；不接受填写或补报时长。")
        recheck = self._listening_context_problem(recheck=True)
        self.qishui_listening_recheck.setEnabled(not recheck)
        self.qishui_listening_recheck.setVisible(qishui and bool(self._listening_recheck_id))
        self.qishui_listening_recheck.setToolTip(recheck or "只读取已有播放记录和官方任务，不重新播放或重发时长。")
        self.qishui_listening_stop.setEnabled(bool(self._listening_active_id))
        self.qishui_listening_stop.setVisible(bool(self._listening_active_id))
        self.qishui_listening_stop.setToolTip("立即停止本次播放；不补报未确认的播放时长。"
                                               if self._listening_active_id else "当前没有正在执行的听歌。")

    def _listening_choice_changed(self, *_):
        self._listening_request_id = ""
        self._update_listening_ui()

    def _load_listening_state(self):
        tracks = [] if self._comment_catalog_problem() else self._qishui.get("tracks") or []
        catalog_key = (self._qishui.get("tracks_observed_at"),
                       tuple((str(row.get("id") or ""), str(row.get("name") or "")) for row in tracks))
        if catalog_key != self._listening_catalog_key:
            self._listening_request_id = ""
            self._listening_catalog_key = catalog_key
            selected = ""  # catalogue changed: keep the original default choice
            self.qishui_listening_track.blockSignals(True)
            self.qishui_listening_track.clear()
            self.qishui_listening_track.addItem(_AUTO_QISHUI_TRACK, "")
            for row in tracks:
                identifier = str(row.get("id") or "")
                if re.fullmatch(r"[1-9][0-9]{0,31}", identifier) and self.qishui_listening_track.findData(identifier) == -1:
                    self.qishui_listening_track.addItem(str(row.get("name") or "未命名歌曲"), identifier)
            self._select_default_qishui_track(self.qishui_listening_track, selected)
            self.qishui_listening_track.blockSignals(False)
        job = self._qishui.get("listening_job") or {}
        request_id = job.get("request_id")
        valid_id = isinstance(request_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{16,80}", request_id)
        if not self._listening_recheck_id and self._listening_active_id:
            self._listening_recheck_id = self._listening_active_id
        if not self._listening_recheck_id and valid_id:
            self._listening_recheck_id = request_id
        mismatch = bool(self._listening_recheck_id and self._listening_recheck_id != request_id)
        if valid_id and not mismatch and self._listening_active_id in ("", request_id):
            if job.get("status") in {"listening_preparing", "listening_playing", "listening_reporting"}:
                self._listening_active_id = request_id
            elif self._listening_active_id == request_id:
                self._listening_active_id = ""
        summary = [self._today_task_summary(11003, "听歌", seconds=True)]
        material = _listening_material_summary(self._qishui.get("listening_material"))
        if material:
            summary.append(material)
        if mismatch:
            summary.append("当前听歌请求结果待同步；较早的动作记录不代表当前请求结果。")
        if not job:
            summary.append("尚未开始听歌。")
            self.qishui_listening_result.setText("；".join(summary))
            return
        _, historical = _job_task_date(job)
        evidence = "当日" if historical else ""
        summary.append(self._job_heading(job, "听歌动作", mismatch=mismatch))
        statuses = {"listening_preparing": "核对授权素材中", "listening_playing": "正在实际静音播放",
                    "listening_reporting": "核对实测结果与回执", "listening_accepted": "已取得回执，待官方复查",
                    "listening_ambiguous": "回执待确认，只读复查", "listening_cancelled": "已停止",
                    "listening_blocked": "播放已阻止", "listening_unconfirmed": "实际播放未确认",
                    "listening_counter_increased": "官方累计时长已增加", "listening_complete": "官方听歌任务已完成",
                    "listening_not_needed": "官方任务已满，无需播放"}
        summary.extend([("历史" if historical else "较早记录" if mismatch else "") + "处理状态：" + statuses.get(job.get("status"), "已记录，待核对"),
                   "播放设置：固定静音，音量 0",
                   "静音核验：" + ("已确认" if job.get("audio_muted") is True else "尚未确认")])
        if job.get("media_source") == "official_public_preview":
            summary.append("音频来源：实时官方公开试听；整曲目录时长不计为实听")
        for key, label in (("elapsed_seconds", "实耗"), ("rendered_seconds", "设备播放"),
                           ("measured_seconds", "已核验实听")):
            value = job.get(key)
            if type(value) in (int, float) and 0 <= value <= 3600:
                summary.append(f"{label}：{value:.3f} 秒")
        summary.append("上报回执：" + ("已确认" if job.get("accepted") is True else "未确认"))
        summary.append(evidence + "官方任务完成：" + ("是" if job.get("task_complete") is True else "尚未确认"))
        for key, label in (("counter_before", "播放前"), ("counter_after", "官方复查")):
            count = job.get(key)
            if isinstance(count, dict) and all(type(count.get(k)) is int for k in ("completed_num", "total_num")):
                summary.append(f"{evidence}{label}：{count['completed_num']} / {count['total_num']} 秒")
        if job.get("message"):
            summary.append(_job_message(job))
        self.qishui_listening_result.setText("；".join(summary))

    def submit_qishui_listening(self):
        problem = self._listening_context_problem()
        if problem:
            self._set_status(problem)
            return
        if not self._listening_request_id:
            self._listening_request_id = uuid.uuid4().hex
        self._listening_recheck_id = self._listening_request_id
        self._listening_active_id = self._listening_request_id
        self._start_execution_action("qishui-listen", {"request_id": self._listening_request_id,
                                     "track_id": self.qishui_listening_track.currentData()})

    def recheck_qishui_listening(self):
        problem = self._listening_context_problem(recheck=True)
        if problem:
            self._set_status(problem)
            return
        self._start_execution_action("qishui-listen/recheck", {"request_id": self._listening_recheck_id})

    def stop_qishui_listening(self):
        # Stop bypasses the global busy/context guard and its worker queue.
        if not self._listening_active_id:
            return
        self._set_status("正在立即停止当前静音播放…")
        self.api.post("/douyin-fans/api/qishui-listen/stop",
                      lambda _: self.api.get("/douyin-fans/api/state", self._state_loaded),
                      body={"request_id": self._listening_active_id},
                      done=lambda: self.api.get("/douyin-fans/api/state", self._state_loaded, quiet=True))

    def _guard_action(self, action):
        if self._running:
            return False
        if not self._configuration_saved():
            self._set_status("设置有未保存修改，请先保存设置。")
            return False
        qishui = self.provider.currentData() == "qishui"
        if qishui:
            if action == "checkin":
                # Keep the daily entry open; the backend reports a missing
                # legacy binding as an explicit, non-fatal diagnosis.
                return True
            if action not in {"refresh", "import-capture"}:
                self._set_status("请使用汽水专用读取入口，或在执行页明确提交评论和记录分享动作。")
                return False
            field = self.qishui_capture_file if action == "import-capture" else self.qishui_session_file
            if not field.text().strip():
                self._set_status("请先选择并保存本地抓包文件。" if action == "import-capture" else
                                    "请先配置并保存汽水独立会话文件。")
                return False
        elif action == "import-capture":
            self._set_status("请切换到汽水音乐并保存配置后导入抓包。")
            return False
        elif action != "login" and not self.circle_url.text().strip():
            self._set_status("请先填写并保存官方圈子链接。")
            return False
        return True

    def on_activate(self):
        if not self._loaded:
            self._loaded = True
            self.refresh()

    @property
    def state(self):
        return {"running": self._running}

    def has_pending_account_operation(self):
        return bool(self._pending_account_operations or self._run_start_pending
                    or self._execution_switch_pending)

    def _begin_account_operation(self):
        self._pending_account_operations += 1
        finished = False

        def finish():
            nonlocal finished
            if not finished:
                finished = True
                self._pending_account_operations -= 1

        return finish

    def refresh_accounts(self):
        self._account_refresh_pending = True
        load_config = not self.config_loaded or self._configuration_saved()
        self.api.get("/douyin-fans/api/state",
                     lambda value: self._state_loaded(value, load_config),
                     done=lambda: setattr(self, "_account_refresh_pending", False))

    def refresh_platform(self):
        # Refresh never discards settings the user has not saved yet.
        if not self.config_loaded:
            self.refresh()
        elif self._configuration_saved():
            self.action("refresh")
        else:
            self._set_status("设置有未保存修改，请先保存设置后刷新任务。")

    def run(self):
        """Use the existing free check-in flow from the combined task page."""
        if not self.config_loaded or self._account_refresh_pending:
            self._set_status("正在读取粉丝团设置，请稍候再执行。")
            return False
        if self.has_pending_account_operation():
            self._set_status("正在保存或启动任务，请稍候再执行。")
            return False
        return self.checkin()

    def refresh(self):
        self.api.get("/douyin-fans/api/state", lambda value: self._state_loaded(value, True))

    def _state_loaded(self, value, load_config=False):
        self.config_loaded = True
        self._run_start_unconfirmed = False
        self._running = bool(value.get("running"))
        self._was_running = self._was_running or self._running
        self._http_probe = value.get("http_probe") or {}
        self._circle_checkin = value.get("circle_checkin") or {}
        self._qishui = value.get("qishui") or {}
        self._qishui_accounts = value.get("accounts") or {}
        self._refresh_qishui_accounts()
        self._last_observed_at = value.get("last_observed_at")
        self._saved_config = dict(value.get("config") or {})
        listening_scope = tuple(str(self._saved_config.get(key) or "") for key in
                                ("provider", "artist", "qishui_session_file", "qishui_capture_file",
                                 "qishui_artist_id", "qishui_anchor_uid", "qishui_room_id"))
        if listening_scope != self._listening_config_scope:
            self._listening_request_id = ""
            self._listening_recheck_id = ""
            self._listening_catalog_key = None
            self._listening_config_scope = listening_scope
        scope = tuple(str(self._saved_config.get(key) or "") for key in
                      ("provider", "qishui_session_file", "qishui_artist_id", "qishui_anchor_uid", "qishui_room_id"))
        if scope != self._comment_config_scope:
            self._comment_request_id = ""
            self._comment_recheck_id = ""
            self._share_request_id = ""
            self._share_recheck_id = ""
            self._comment_catalog_key = None
            self._share_catalog_key = None
            self._listening_request_id = ""
            self._listening_recheck_id = ""
            self._listening_catalog_key = None
            self._comment_config_scope = scope
            self._run_request_id = ""
            self._run_payload_signature = None
        if load_config:
            config = value.get("config", {})
            self.provider.blockSignals(True)
            selected_provider = self.provider.findData(config.get("provider") or "douyin")
            self.provider.setCurrentIndex(max(0, selected_provider))
            self.provider.blockSignals(False)
            self.artist.setText(str(config.get("artist") or "封茗囧菌"))
            self.circle_url.setText(str(config.get("circle_url") or ""))
            for name in _QISHUI_FIELDS:
                getattr(self, name).setText(str(config.get(name) or ("0" if name == "qishui_room_id" else "")))
            if self.provider.currentData() != "qishui":
                self.accounts.clear()
                self.accounts.addItem("当前抖音账号（HTTP复用）", "")
                for account in value.get("accounts", {}).get("accounts", []):
                    self.accounts.addItem(str(account.get("name") or account["id"]), account["id"])
                selected = self.accounts.findData(config.get("account_id", ""))
                self.accounts.setCurrentIndex(max(0, selected))
        previous = self.tasks.currentItem()
        selected_id = previous.data(0, Qt.ItemDataRole.UserRole) if previous else None
        self.tasks.clear()
        self._task_rows = value.get("tasks", [])
        self._tasks = {task["id"]: task for task in self._task_rows}
        for task in value.get("tasks", []):
            source = _SOURCE_LABELS.get(task.get("source"), "任务记录")
            if task.get("historical") or task.get("source") == "capture_history":
                source += " · 历史，非今日状态"
            old_record = self.provider.currentData() == "qishui" and (
                task.get("stale") or self._qishui.get("stale")
                or bool(_qishui_access_notice(self._qishui, self._http_probe)))
            if old_record:
                source += " · 上次记录，待复查"
            mode = {"paid": "客户端付费", "manual": "本人提交", "playback": "实际播放", "checkin": "免费签到"}.get(task.get("kind"), "手动核对")
            status_text = task.get("status", "未同步")
            progress = task.get("progress")
            if old_record and isinstance(progress, dict):
                complete, total = progress.get("completed_num"), progress.get("total_num")
                if type(complete) is int and type(total) is int:
                    count_text = str(complete) + " / " + str(total)
                    if count_text not in status_text:
                        status_text += "（" + count_text + "）"
            if task.get("id") == "listen" and isinstance(task.get("progress"), dict) and "completed_num" in task["progress"]:
                status_text += "（单位：秒）"
            item = QTreeWidgetItem([task.get("title", ""), source + " · " + status_text,
                                   task.get("reference", ""), mode])
            item.setData(0, Qt.ItemDataRole.UserRole, task["id"])
            item.setToolTip(1, str(task.get("observed_at") or "") + "\n"
                            + (task.get("observed_text") or "尚无可确认的官方任务记录"))
            for column in (0, 2, 3):
                item.setToolTip(column, item.text(column))
            self.tasks.addTopLevelItem(item)
            if selected_id == task["id"]:
                self.tasks.setCurrentItem(item)
        self.task_stack.setCurrentIndex(0 if self.tasks.topLevelItemCount() else 1)
        self._load_comment_state()
        self._load_share_state()
        self._load_listening_state()
        observed = self._last_observed_at
        capture_history = any(task.get("source") == "capture_history" for task in self._tasks.values())
        historical = capture_history or bool(self._qishui.get("historical")) or any(
            task.get("historical") for task in self._tasks.values())
        notice = (_qishui_access_notice(self._qishui, self._http_probe)
                  if self.provider.currentData() == "qishui" else "")
        if notice:
            status = notice
            if observed:
                status += "\n" + ("上次历史记录：" if historical else "上次成功读取：") + str(observed)
            if self._running:
                status += "\n正在重新核对任务状态…"
        elif self._running:
            status = "正在读取任务记录…"
        elif historical:
            status = (("抓包历史：" if capture_history else "历史记录：")
                      + str(observed or "未记录时间") + " · 不代表今日任务状态")
        else:
            status = "最近同步：" + str(observed) if observed else "任务尚未同步"
        if self.provider.currentData() == "qishui":
            access = _qishui_task_access(self._qishui, self._http_probe)
            if access.get("status") == "available":
                status = ("最近任务检查：" + str(access.get("checked_at") or "时间未记录")
                          + " · 原生任务可用\n" + status)
        result = value.get("last_result") or {}
        if result.get("message"):
            status += "\n" + ("上次操作记录：" if notice else "") + _result_message(result)
        run_job = self._qishui.get("run_job") or {}
        if isinstance(run_job, dict) and run_job.get("message"):
            message = _job_message(run_job)
            if message and message not in status:
                status += "\n" + ("上次执行记录：" if notice else "") + message
        self._set_status(status)
        if self.tasks.currentItem() is None:
            self.details.show_data({"官方小程序入口": value.get("share_entry", {}), "页面状态": value.get("page", {}), "真实播放器观测": value.get("playback", []),
                                    "最近操作": result, "HTTP诊断": self._http_probe,
                                    "平台": self.provider.currentData(), "汽水": self._qishui,
                                    "独立圈子签到": self._circle_checkin,
                                    "抓包历史": capture_history, "限制": value.get("limitations", [])})
        self._update_provider_ui()

    def _selected(self, item, previous=None):
        task = self._tasks.get(item.data(0, Qt.ItemDataRole.UserRole), {}) if item else {}
        can_open_entry = task.get("can_open_entry", task.get("can_open", True))
        qishui = self.provider.currentData() == "qishui"
        self.manual_button.setEnabled(not qishui and bool(task) and task.get("kind") != "paid"
                                      and can_open_entry and not self._running)
        if task:
            entry_note = ("汽水模式未提供可安全打开的任务入口；请在官方客户端处理后刷新核对。" if qishui else
                          "此按钮只打开已配置的圈子官方入口，不会直达或自动执行任务；请本人在抖音客户端完成后刷新状态。"
                          if can_open_entry else "当前没有安全确认的任务入口链接。")
            self.details.show_data({"任务": task.get("title"), "来源": task.get("source"), "状态": task.get("status"),
                                    "任务规则": task.get("reference"), "观测记录": task.get("observed_text"),
                                    "任务进度": task.get("progress"), "处理说明": task.get("reason"),
                                    "进度单位": "秒（服务端累计听歌时长）" if task.get("id") == "listen"
                                                and isinstance(task.get("progress"), dict) and "completed_num" in task["progress"] else "",
                                    "观测时间": task.get("observed_at") or
                                                (self._last_observed_at if task.get("source") != "user_screenshot" else None),
                                    "历史记录": task.get("historical") or task.get("source") == "capture_history",
                                    "上次记录": qishui and (task.get("stale") or self._qishui.get("stale")
                                        or bool(_qishui_access_notice(self._qishui, self._http_probe))),
                                    "官方入口": entry_note,
                                    "HTTP诊断": self._http_probe, "平台": self.provider.currentData(), "汽水": self._qishui,
                                    "独立圈子签到": self._circle_checkin,
                                    "提醒": "抓包历史不是今日状态，歌曲时长和播放器时间不是累计任务完成证明。" if qishui else
                                            "截图奖励不是实时规则，网页播放器时间不是累计任务完成证明。"})

    def save(self):
        finish = self._begin_account_operation()
        received = False

        def saved(_value):
            nonlocal received
            if received:
                return
            received = True
            try:
                self.api.get("/douyin-fans/api/state",
                             lambda value: self._state_loaded(value, True), done=finish)
            except Exception:
                finish()
                raise

        def done():
            if not received:
                finish()

        try:
            self.api.post("/douyin-fans/api/config", saved,
                          body=self._form_config(), done=done)
        except Exception:
            finish()
            raise

    def qr_login(self):
        if self.provider.currentData() == "qishui":
            if self._running:
                self._set_status("任务操作正在进行，请结束后再连接登录态。")
                return
            if not self._configuration_saved():
                self._set_status("设置有未保存修改，请先保存设置。")
                return
            open_qishui_login(self.api, self, self._qishui_login_saved)
            return
        if self._guard_action("login"):
            open_douyin_qr_login(self.api, self, self._login_saved)

    def _qishui_login_saved(self, _result=None):
        self._run_request_id = ""
        self._run_payload_signature = None
        result = _result if isinstance(_result, dict) else {}
        receipt = result.get("connection")
        receipt = receipt if isinstance(receipt, dict) else result
        if (receipt.get("connected") is True and receipt.get("tasks_available") is True
                and receipt.get("stage") == "connected"):
            message = "原生任务会话已通过检查；点击开始会重新核对今日剩余任务。"
        elif receipt.get("stage") == "pc_connected" and receipt.get("connected") is True:
            message = "PC账号已连接；原生任务尚未接通。点击开始会实时复核任务会话。"
        elif receipt.get("stage") == "session_expired":
            message = "原生任务会话已过期，请重新连接；当前任务状态待复查。"
        elif receipt.get("stage") == "disconnected" and receipt.get("session_configured") is False:
            message = "已退出汽水登录，任务会话未配置。"
        else:
            message = "登录信息已更新；原生任务状态尚未确认，正在读取保存的连接状态…"
        self._set_status(message)
        self.qishui_run_result.clear()

        def loaded(value):
            if (not isinstance(value, dict) or not isinstance(value.get("config"), dict)
                    or not isinstance(value.get("qishui"), dict)):
                failed(None)
                return
            self._state_loaded(value, True)
            qishui = value.get("qishui") or {}
            if not isinstance(qishui.get("connection"), dict) and not isinstance(qishui.get("task_access"), dict):
                notice = _qishui_access_notice(qishui, value.get("http_probe") or {})
                self._set_status(self.status.text() + "\n" + message if notice else
                                 message + "\n" + self.status.text())

        def failed(_value):
            self._set_status(message + "\n任务状态读取未确认，可点击开始实时复核。")

        try:
            self.api.get("/douyin-fans/api/state", loaded, quiet=True, error=failed)
        except Exception:
            failed(None)
        self.tabs.setCurrentIndex(self.qishui_execution_tab)

    def _refresh_qishui_accounts(self):
        state = self._qishui_accounts
        accounts = state.get("accounts") if isinstance(state, dict) else []
        accounts = accounts if isinstance(accounts, list) else []
        active_id = str((state.get("current_id") or state.get("active") or "")
                        if isinstance(state, dict) else "")
        self.qishui_account_selector.blockSignals(True)
        self.qishui_account_selector.clear()
        for account in accounts:
            account_id = str(account.get("id") or "")
            name = str(account.get("name") or "汽水账号")
            if account_id == active_id:
                name += "（当前）"
            elif account.get("identity_verified") is not True:
                name += "（待核验）"
            self.qishui_account_selector.addItem(name, account_id)
        if not accounts:
            self.qishui_account_selector.addItem("尚无已保存账号", "")
        index = self.qishui_account_selector.findData(active_id)
        self.qishui_account_selector.setCurrentIndex(index if index >= 0 else 0)
        self.qishui_account_selector.blockSignals(False)
        self._update_qishui_account_actions()

    def _selected_qishui_account(self):
        account_id = self.qishui_account_selector.currentData() or ""
        return next((item for item in self._qishui_accounts.get("accounts", [])
                     if item.get("id") == account_id), {})

    def _update_qishui_account_actions(self, *_):
        state = self._qishui_accounts
        active_id = (state.get("current_id") or state.get("active") or "") if isinstance(state, dict) else ""
        selected_id = self.qishui_account_selector.currentData() or ""
        available = not self._running
        self.qishui_accounts_card.setVisible(self.provider.currentData() == "qishui")
        self.qishui_account_selector.setEnabled(available and bool(selected_id))
        self.qishui_account_add.setEnabled(available and self._configuration_saved())
        self.qishui_account_activate.setEnabled(available and bool(selected_id) and selected_id != active_id)
        self.qishui_account_rename.setEnabled(available and bool(selected_id))
        self.qishui_account_delete.setEnabled(available and bool(selected_id))

    def activate_qishui_account(self):
        if self._running:
            self._set_status("任务正在执行，请结束后再切换账号。")
            return
        account_id = self.qishui_account_selector.currentData() or ""
        if not account_id:
            return
        self.api.post("/douyin-fans/api/qishui-accounts/select",
                      lambda _: self._qishui_accounts_mutated("已切换汽水账号；执行开关已关闭。"),
                      body={"id": account_id})

    def rename_qishui_account(self):
        account = self._selected_qishui_account()
        if not account or self._running:
            return
        name, accepted = QInputDialog.getText(self, "重命名汽水账号", "账号名称",
                                               text=str(account.get("name") or ""))
        if not accepted:
            return
        self.api.post("/douyin-fans/api/qishui-accounts/rename",
                      lambda _: self._qishui_accounts_mutated("汽水账号名称已更新。"),
                      body={"id": account.get("id"), "name": name})

    def delete_qishui_account(self):
        account = self._selected_qishui_account()
        if not account or self._running:
            return
        answer = QMessageBox.question(
            self, "删除汽水账号",
            f"删除“{account.get('name') or '汽水账号'}”的本机登录记录？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.api.post("/douyin-fans/api/qishui-accounts/delete",
                      lambda _: self._qishui_accounts_mutated("汽水账号已删除。"),
                      body={"id": account.get("id")})

    def _qishui_accounts_mutated(self, message):
        self._set_status(message)
        self.api.get("/douyin-fans/api/state", lambda value: self._state_loaded(value, True),
                     quiet=True)

    def _login_saved(self, account):
        self._set_status("登录态已保存：" + str(account.get("name") or account.get("id")))
        if not self._running:
            self.api.post("/douyin-fans/api/config", lambda _: self.refresh(),
                          body={"account_id": account["id"]})
        else:
            self._set_status("登录态已保存，当前圈子任务结束后可在设置中选择新账号。")

    def action(self, action, body=None):
        if not self._guard_action(action):
            return False
        self._running = True
        self._was_running = True
        self._update_provider_ui()
        self._set_status("正在导入本地抓包…" if action == "import-capture" else "正在请求任务操作…")
        finish = self._begin_account_operation()
        completed = False

        def done():
            nonlocal completed
            if completed:
                return
            completed = True
            try:
                self.api.get("/douyin-fans/api/state", self._state_loaded, quiet=True, done=finish)
            except Exception:
                finish()
                raise

        try:
            self.api.post("/douyin-fans/api/" + action,
                          lambda _: self.api.get("/douyin-fans/api/state", self._state_loaded),
                          body=body, done=done)
        except Exception:
            finish()
            raise
        return True

    def checkin(self):
        if not self._guard_action("checkin"):
            if self._running:
                self._set_status("任务操作正在进行，请结束后再执行免费签到。")
            return False
        qishui = self.provider.currentData() == "qishui"
        if qishui and self._circle_checkin.get("available") is not True:
            message = ("当前没有可用的抖音账号登录态：未找到可用的原生粉丝圈绑定会话，抖音聊天模块也没有唯一已登录的抖音账号。"
                       "签到入口保持常开，点击后只核对今日条件并说明原因，不会提交签到；恢复抖音登录态后可直接签到。现在执行？")
        elif qishui:
            message = ("使用抖音账号登录态（已绑定的原生粉丝圈会话可用时优先，否则使用抖音聊天模块当前登录的抖音账号）"
                       "尝试官方免费签到；汽水扫码会话与其独立，不自动入圈。"
                       "签到后只复查圈子资料和日历，不代表汽水任务 9997 奖励已确认。现在执行？")
        else:
            message = ("将为当前已保存的账号和圈子尝试官方免费签到，并重新读取状态确认。"
                       "不会自动入圈。现在执行？")
        if QMessageBox.question(self, "免费签到确认", message,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            return self.action("checkin")
        self._set_status("已取消本次免费签到。")
        return False

    def open_task(self):
        selected = self.tasks.currentItem()
        if selected:
            self.action("open-task", {"task_id": selected.data(0, Qt.ItemDataRole.UserRole)})

    def poll(self):
        self._update_share_ui()
        self._update_listening_ui()
        if not self._loaded or not self._running or self._polling or time.monotonic() - self._last_poll < 2:
            return
        self._last_poll = time.monotonic()
        self._polling = True
        self.api.get("/douyin-fans/api/state", self._state_loaded, quiet=True,
                     done=lambda: setattr(self, "_polling", False))
