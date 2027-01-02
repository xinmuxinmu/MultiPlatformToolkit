"""福利签到页面：左侧平台列表（福利平台 + 微博超话 / 吾爱破解 / 百度贴吧），右侧说明 / 配置 / 状态 / 日志。

主窗口约定：构造页面时不发请求；服务就绪并切到本页时调用 on_activate() 首次加载，
之后每 2 秒调用 poll() 增量拉取运行中任务的日志。

后端接口在 modules/welfare/routes.py：
  GET  /welfare/api/state?platform=...
  POST /welfare/api/save   {"platform", "config"}
  POST /welfare/api/run    {"platform"}
  POST /welfare/api/refresh{"platform"}
  GET  /welfare/api/logs?platform=...&since=n
  POST /welfare/api/login/qr-start {"platform"}         酷狗 App 扫码：取二维码
  GET  /welfare/api/login/qr-poll?platform=...&key=...  酷狗 App 扫码：查状态 / 写入配置
  POST /welfare/api/login/start {"platform"}            网易云快捷登录：打开专用登录窗口
  POST /welfare/api/login/grab  {"platform"}            网易云快捷登录：读取并保存
  GET  /welfare/api/login/status?platform=...           网易云快捷登录：会话状态
  POST /welfare/api/login/submit {"platform","values"}  账号密码 / App token 快捷登录：校验并写入配置
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QFormLayout, QHBoxLayout, QHeaderView, QInputDialog, QLayout, QLineEdit, QListWidget, QListWidgetItem,
    QPlainTextEdit, QPushButton, QScrollArea, QSplitter, QStackedWidget, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from app import task_switches
from .global_checkin import CheckinTask
from .log_view import RuntimeLog
from .simple_task_pages import SIGNIN_LABELS, SIGNIN_TARGETS, SigninSimplePage
from .task_components import Card, label
from .task_switch import TaskSwitchBar

_KEY_LABELS = {
    "name": "账号", "ok": "状态", "balance": "余额", "cash": "约合现金", "gain": "本次净增",
    "before": "起始", "after": "结束", "points": "积分", "points_before": "执行前积分",
    "points_after": "执行后积分", "score": "积分", "accumulated": "累计签到天数",
    "signed_today": "今日已签", "claimed": "今日已签到", "daily_cp": "今日额度",
    "remaining": "剩余额度", "message": "说明", "error": "错误", "success": "提现成功",
    "sign_msg": "签到结果", "sign_message": "签到结果", "withdraw_message": "提现说明",
    "withdraw_ok": "提现成功", "withdraw_amount": "提现积分", "tasks": "任务进度",
    "records": "积分记录", "username": "用户名", "checkin_ok": "签到", "notes": "备注",
    "pending": "未完成项", "search_earned": "搜索得分", "search_limit": "搜索上限",
    "claimable": "可领取", "song_times": "歌曲任务次数", "song_max": "歌曲任务上限",
    "song_amount": "歌曲任务累计云贝", "song_single": "单次云贝", "signed": "今日已签",
    "why": "时段", "open_at": "开窗时间", "next_open": "下次开窗", "levels": "档位",
    "day_apply_count": "今日已提次数", "max_apply_count": "每日上限", "within_window": "开窗中",
    "phone_tail": "手机尾号", "awards": "奖励", "chances": "可领奖励",
    "song_done": "歌曲任务完成", "messages": "执行记录", "has_openid": "已配置微信授权",
    "wechat_auth_message": "微信提现授权",
    "actions": "操作核验", "wallet": "当前资产", "coin_change": "金币净变化",
    "reward_verified": "新增奖励已核实", "balance_pending": "资产查询待确认",
    "sign_info": "签到状态", "errors": "失败原因",
    "points_delta": "积分余额变化", "reward_points_confirmed": "已核实的新增奖励积分",
    "withdraw_pending": "提现待确认", "withdraw_unknown": "提现请求结果未知",
    "withdraw_verified": "提现到账已核实", "withdraw_deduction_verified": "提现积分扣减已核实",
    "withdraw_points_after": "提现后积分", "identity_verified": "账号身份已核实",
    "query_ok": "查询成功", "read_only": "仅查询", "tasks_completed": "已确认完成任务数",
    "balance_observed": "当前余额已读取", "variant_label": "快手版本", "cash": "现金余额（元）",
    "diagnostics": "查询详情", "http_status": "HTTP 状态",
    "content_type": "响应类型", "response_bytes": "响应字节数",
    "response_kind": "响应分类", "error_type": "错误类别",
    "applied": "申请受理笔数", "coins": "申请金币数", "payout_verified": "到账已核验",
    "reason": "说明", "status": "当前状态", "next_open_ts": "下次开窗时间", "userid": "账号编号",
}

# 左侧平台列表里签到平台的条目标记（与福利平台 id 区分开）
_SIGNIN_ITEM_PREFIX = "signin:"


def _fmt(value) -> str:
    if isinstance(value, bool):
        return "是" if value else "否"
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:g}"
    if isinstance(value, list):
        if not value:
            return "—"
        return "；".join(_fmt_item(item) for item in value)
    if isinstance(value, dict):
        return "；".join(f"{_KEY_LABELS.get(k, k)}={_fmt(v)}" for k, v in value.items())
    return str(value)


def _fmt_item(item) -> str:
    if isinstance(item, dict):
        if item.get("name") and item.get("reason"):
            return f"{item['name']}：{item['reason']}"
        if "name" in item and ("done" in item or "cap" in item):
            return f"{item.get('name')} {item.get('done', 0)}/{item.get('cap', 0)}"
        if "coins" in item:
            return f"{item.get('coins')} 金币({item.get('tag', '')})"
        if "remark" in item:
            return f"{item.get('time', '')} {item.get('remark', '')} {item.get('value', '')}".strip()
        return "，".join(f"{k}: {_fmt(v)}" for k, v in item.items() if v not in (None, "", [], {}))
    return str(item)


def _account_status(account: dict) -> str:
    if "payout_verified" in account:
        if account.get("applied"):
            return "到账已核验" if account.get("payout_verified") else "申请已受理；到账待核验"
        text = {"waiting": "等待开窗", "pending": "暂未申请", "daily_limit": "今日次数已用满",
                "stopped": "已停止", "blocked": "授权或资格受限", "failed": "申请失败"}.get(
                    account.get("status"), "暂未申请")
        reason = str(account.get("reason") or account.get("error") or "")
        return text + ("：" + reason if reason else "")
    if account.get("ok"):
        return "成功"
    if (account.get("read_only") and account.get("query_ok") and account.get("balance_observed")
            and account.get("tasks_completed") == 0):
        return ("余额与身份已核实；任务未接入" if account.get("identity_verified") else
                "余额已读取；身份未核实；任务未接入")
    if (account.get("read_only") and account.get("identity_verified")
            and account.get("tasks_completed") == 0):
        return "身份已核实；任务未接入"
    pending = account.get("pending")
    reasons = []
    if isinstance(pending, list):
        for item in pending:
            if isinstance(item, dict) and item.get("reason"):
                name = str(item.get("name") or "")
                reasons.append((name + "：" if name else "") + str(item["reason"]))
            elif isinstance(item, str) and item:
                reasons.append(item)
    pending_reason = "；".join(reasons)
    error_reason = (str(account.get("error") or "")
                    or (_fmt(account["errors"]) if account.get("errors") else "")
                    or str(account.get("message") or ""))
    partial = account.get("partial")
    reason = (pending_reason or error_reason) if partial else (error_reason or pending_reason)
    status = "部分完成" if partial else "失败"
    return status + ("：" + reason if reason else "")


class WelfarePage(QWidget):
    def __init__(self, api, parent=None):
        super().__init__(parent)
        self.api = api
        self.platforms: list[dict] = []
        self.current = ""
        self.seq = 0
        self.state = {}
        self._inputs: dict[str, QWidget] = {}
        self._fields: list[dict] = []
        self._loaded = False     # 平台列表是否已加载
        self._loading = False    # 首次加载请求进行中
        self._running = False    # 当前平台的平台任务是否在运行
        self._login_info = {}    # 当前平台的快捷登录能力（后端 /state 返回的 login 字段）
        self._dialog = None      # 当前打开的登录弹窗
        self._fetching_logs = False  # 日志请求进行中：避免定时器/手动 poll 重叠把同一批日志贴两遍
        self._batch_pending = False  # 一键执行任务请求进行中
        self._checkin_meta_loading = False  # 侧栏一键签到前刷新平台 configured/running 标记
        self._checkin_launch: dict[str, dict] = {}  # 后台确认前不能称为已启动
        self._checkin_signin_queue: set[str] = set()  # 慢配置回包的签到项等共享任务空闲后启动
        self._batch_requested: list[str] = []
        self._batch_running: set[str] = set()  # 独立于左侧当前选择，跟踪整批任务
        self._batch_finished: dict[str, dict] = {}
        self._batch_fetching: set[str] = set()
        self._batch_sequences: dict[str, int] = {}
        self._run_generations: dict[str, int] = {}  # 丢弃上一轮迟到的日志回包

        self.setProperty("pageSurface", True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)

        # 页面顶部工具栏：一键执行任务 + 当前平台状态刷新
        top = QHBoxLayout()
        top.setSpacing(8)
        self.status_label = label("保存配置后即可执行，可在各平台配置中选择任务。", muted=True)
        top.addWidget(self.status_label, 1)
        self.run_all_button = self._button(top, "一键执行任务", self.run_all)
        self.run_all_button.setObjectName("welfareRunAll")
        self.run_all_button.setProperty("variant", "primary")
        self.run_all_button.setToolTip(
            "启动开关处于开启状态且已配置凭据的福利平台任务，并执行左侧列表末尾三个签到平台（微博超话 / 吾爱破解 / 百度贴吧）中开关处于开启状态的任务；关闭的任务会被跳过。")
        self.refresh_button = self._button(top, "刷新状态", self.refresh_status)
        outer.addLayout(top)

        page_body = QWidget()
        root = QVBoxLayout(page_body)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)
        outer.addWidget(page_body, 1)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(10)
        root.addWidget(splitter, 1)

        self.platform_list = QListWidget()
        self.platform_list.setFixedWidth(190)
        self.platform_list.currentItemChanged.connect(self._platform_changed)
        splitter.addWidget(self.platform_list)

        # 右侧内容区：福利平台详情，或微博超话 / 吾爱破解 / 百度贴吧各自的签到页
        self.content_stack = QStackedWidget()
        splitter.addWidget(self.content_stack)
        splitter.setStretchFactor(1, 1)

        right = QSplitter(Qt.Orientation.Vertical)
        right.setHandleWidth(10)
        self.content_stack.addWidget(right)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setMinimumHeight(240)
        body = QWidget()
        self.cards = QVBoxLayout(body)
        self.cards.setContentsMargins(0, 0, 0, 0)
        self.cards.setSpacing(10)
        # 让滚动区按内容的最小高度撑开并滚动，避免窗口较矮时把配置卡片压扁（固定的多行输入框会压到保存按钮上）
        self.cards.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        scroll.setWidget(body)
        right.addWidget(scroll)

        self.log = RuntimeLog()
        self.log.setMinimumHeight(120)
        self.log.setPlaceholderText("执行任务后，过程和结果会显示在这里。")
        self.log_card = Card("运行日志")
        self.log_card.content.addWidget(self.log, 1)
        right.addWidget(self.log_card)
        right.setStretchFactor(0, 3)
        right.setStretchFactor(1, 2)
        right.setCollapsible(0, False)
        right.setCollapsible(1, False)
        # 必须给初始比例：否则 QSplitter 按 sizeHint 分配，日志框会把配置区挤到只剩一条缝
        right.setSizes([510, 250])
        self.right_splitter = right

        # 一键执行开关：位于当前任务详情的最左上角，关闭后一键执行会跳过该平台
        self.platform_switch = TaskSwitchBar("welfare", "", self)
        self.cards.addWidget(self.platform_switch, 0, Qt.AlignmentFlag.AlignLeft)

        # 说明卡片
        self.desc_card = Card("说明")
        self.desc_label = label("")
        self.desc_label.setWordWrap(True)
        self.ads_label = label("")
        self.ads_label.setWordWrap(True)
        self.ads_label.setStyleSheet("color: #b45309;")
        self.notes_label = label("")
        self.notes_label.setWordWrap(True)
        self.notes_label.setProperty("role", "muted")
        for widget in (self.desc_label, self.ads_label, self.notes_label):
            self.desc_card.content.addWidget(widget)
        self.cards.addWidget(self.desc_card)

        # 配置卡片
        self.config_card = Card("配置")
        # 快捷登录行：只有支持扫码 / 浏览器登录的平台才显示按钮
        login_row = QHBoxLayout()
        self.login_button = QPushButton("快捷登录")
        self.login_button.clicked.connect(self.open_login)
        self.login_button.hide()
        self.app_login_button = QPushButton("酷狗 App 登录")
        self.app_login_button.clicked.connect(self.open_app_login)
        self.app_login_button.hide()
        self.sms_button = QPushButton("手机号登录")
        self.sms_button.clicked.connect(self.open_sms_login)
        self.sms_button.hide()
        self.wechat_button = QPushButton("微信扫码补全授权")
        self.wechat_button.clicked.connect(self.open_wechat_auth)
        self.wechat_button.hide()
        self.login_hint = label("", muted=True)
        login_row.addWidget(self.login_button)
        login_row.addWidget(self.app_login_button)
        login_row.addWidget(self.sms_button)
        login_row.addWidget(self.wechat_button)
        login_row.addWidget(self.login_hint, 1)
        self.config_card.content.addLayout(login_row)
        self.form = QFormLayout()
        self.form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        self.config_card.content.addLayout(self.form)
        row = QHBoxLayout()
        self.save_button = self._button(row, "保存配置", self.save_config)
        self.save_button.setProperty("variant", "primary")
        self.save_hint = label("", muted=True)
        row.addWidget(self.save_hint, 1)
        self.config_card.content.addLayout(row)
        self.cards.addWidget(self.config_card)

        # 执行卡片
        self.run_card = Card("执行")
        run_row = QHBoxLayout()
        self.run_button = self._button(run_row, "执行任务", self.run_task)
        self.run_button.setProperty("variant", "primary")
        self.stop_button = self._button(run_row, "停止守候", self.stop_task)
        self.stop_button.hide()
        self.run_state = label("空闲", muted=True)
        run_row.addWidget(self.run_state, 1)
        self.run_card.content.addLayout(run_row)
        self.cards.addWidget(self.run_card)

        # 状态卡片
        self.state_card = Card("最近结果")
        self.state_title = label("还没有执行记录。", muted=True)
        self.state_title.setWordWrap(True)
        self.state_tree = QTreeWidget()
        self.state_tree.setHeaderLabels(["项目", "内容"])
        self.state_tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.state_tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.state_tree.setColumnWidth(0, 220)
        self.state_tree.setRootIsDecorated(False)
        self.state_tree.setWordWrap(True)
        self.state_tree.setMinimumHeight(140)
        self.state_card.content.addWidget(self.state_title)
        self.state_card.content.addWidget(self.state_tree)
        self.cards.addWidget(self.state_card)
        self.cards.addStretch()

        # 签到平台不再占用顶部页签，选中左侧列表末尾对应条目时切换到这里的页面
        self.signin_pages: dict[str, SigninSimplePage] = {}
        for key in SIGNIN_TARGETS:
            page = SigninSimplePage(api, target=key)
            page.attach_task_switch("signin", key)
            self.signin_pages[key] = page
            self.content_stack.addWidget(page)

        # 页面构造时不发请求：主窗口在服务就绪并切到本页时调用 on_activate()，
        # 之后每 2 秒调用一次 poll() 增量拉取运行中任务的日志。

    # ------------------------------------------------------------------ 通用
    @staticmethod
    def _button(layout, text, slot):
        button = QPushButton(text)
        button.clicked.connect(slot)
        layout.addWidget(button)
        return button

    def on_activate(self):
        """主窗口在服务就绪、页面被选中时调用。只在首次进入时加载平台列表。"""
        if not self._loaded and not self._loading:
            self._load_initial()
            return
        widget = self.content_stack.currentWidget()
        if isinstance(widget, SigninSimplePage):
            if not widget._loaded:
                widget.on_activate()
            else:
                widget.refresh()

    def poll(self):
        """主窗口定时调用：只在任务运行中增量拉取日志。"""
        self._poll_batch()
        if self.current and self._loaded and self._running and self.current not in self._batch_running:
            self._fetch_logs()
        # 一键执行可能在未打开签到页时已启动它们，因此这里无条件转发轮询（空闲时不发请求）。
        for page in self.signin_pages.values():
            page.poll()
        self._launch_queued_signin()

    def has_pending_account_operation(self):
        return any(page.has_pending_account_operation() for page in self.signin_pages.values())

    def refresh_accounts(self):
        for page in self.signin_pages.values():
            if page._loaded:
                page.refresh_accounts()

    # ---- 侧栏「一键签到」约定 ----
    def prepare_checkin(self):
        self._batch_finished.clear()
        if not self._loaded and not self._loading:
            self._load_initial()
        elif self._loaded and not self._checkin_meta_loading:
            # 已打开过本页：轻量刷新一次平台列表里的 configured / running 标记
            self._checkin_meta_loading = True
            self.api.get("/welfare/api/state", self._checkin_meta_loaded,
                         params={"platform": self.current or "kkidc"}, quiet=True,
                         done=lambda: setattr(self, "_checkin_meta_loading", False))
        for page in self.signin_pages.values():
            page.on_activate()

    def _checkin_meta_loaded(self, data):
        if isinstance(data, dict) and isinstance(data.get("platforms"), list) and data["platforms"]:
            self.platforms = data["platforms"]

    def checkin_pending(self) -> bool:
        """平台列表还没读到，暂时无法枚举福利平台任务。"""
        return not self._loaded or self._checkin_meta_loading

    def checkin_tasks(self):
        tasks = []
        if self._loaded:
            for item in self.platforms:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                pid = str(item["id"])
                # 后端 platforms() 返回 configured；旧响应没有该字段时按可执行处理，由后端跳过未配置项。
                state = "unconfigured" if item.get("configured") is False else "ready"
                tasks.append(CheckinTask("welfare", pid, str(item.get("name") or pid), state,
                                         busy=item.get("running") is True))
        for key in SIGNIN_TARGETS:
            page = self.signin_pages.get(key)
            if page is None:
                continue
            tasks.append(CheckinTask("signin", key, SIGNIN_LABELS[key],
                                     page.checkin_state(), page.checkin_busy(),
                                     background_safe=page.background_safe()))
        return tasks

    def start_checkin(self, keys):
        signin_keys = list(dict.fromkeys(str(key) for key in keys if str(key) in self.signin_pages))
        for key in signin_keys:
            self._checkin_launch[key] = {"state": "pending", "error": "", "queued": True}
        self._checkin_signin_queue.update(signin_keys)
        self._launch_queued_signin()
        platform_ids = [str(key) for key in keys if str(key) not in self.signin_pages]
        if platform_ids:
            self.start_checkin_platforms(platform_ids)
        return {state: [str(key) for key in keys
                        if (self._checkin_launch.get(str(key)) or {}).get("state") == state]
                for state in ("started", "pending")}

    def _launch_queued_signin(self):
        if not self._checkin_signin_queue:
            return
        signin_keys = [key for key in SIGNIN_TARGETS
                       if key in self._checkin_signin_queue and key in self.signin_pages]
        # 只等自己正在保存配置的签到项；正在运行或保存配置的其它平台不再阻塞（分线并行）。
        ready_keys = [key for key in signin_keys
                      if not getattr(self.signin_pages[key], "_saving_settings", False)]
        if not ready_keys:
            return
        for key in ready_keys:
            self._checkin_signin_queue.discard(key)
            self._checkin_launch[key] = {"state": "pending", "error": "", "queued": False}

        def signin_started(outcome):
            accepted = set(outcome.get("started") or [])
            errors = outcome.get("errors") or {}
            for key in ready_keys:
                if SIGNIN_LABELS[key] in accepted:
                    self._checkin_launch[key] = {"state": "started", "error": ""}
                else:
                    self._checkin_launch[key] = {"state": "failed", "error": errors.get(key)
                        or ("其他签到任务正在执行，请稍后重试" if outcome.get("busy") else "签到任务未启动")}

        self._start_signin_batch(ready_keys, signin_started, notify=True)

    def _start_signin_batch(self, keys, completed=None, *, notify=False):
        """Each signer runs in its own backend thread: busy signers are skipped, others start."""
        keys = [key for key in SIGNIN_TARGETS if key in {str(item) for item in keys}
                and key in self.signin_pages]
        outcome = {"started": [], "busy": [], "refused": [], "disabled": [], "errors": {}}
        if not keys:
            if completed:
                completed(outcome)
            return []
        busy_keys = [key for key in keys if self.signin_pages[key].checkin_busy()
                     or getattr(self.signin_pages[key], "_saving_settings", False)]
        for key in busy_keys:
            page = self.signin_pages[key]
            reason = ("正在保存配置，请稍后重试" if getattr(page, "_saving_settings", False)
                      and not page.checkin_busy() else "该平台正在执行中，未重复启动")
            outcome["busy"].append(SIGNIN_LABELS[key])
            outcome["errors"][key] = reason
            if not page._starting and not getattr(page, "_saving_settings", False):
                page._prefer_local_result = True
                page._result_notice("未重复启动：" + reason)
                page._update_controls()
        keys = [key for key in keys if key not in busy_keys]
        if not keys:
            if notify:
                self.status_label.setText("签到任务正在执行，未重复启动：" + "、".join(outcome["busy"]))
            if completed:
                completed(outcome)
            return []
        pages = {key: self.signin_pages[key] for key in keys}

        drafts = {}
        try:
            for key, page in pages.items():
                if page._settings_dirty:
                    values = page.settings.value()
                    if not isinstance(values.get(key), dict):
                        raise ValueError(f"{SIGNIN_LABELS[key]}配置不完整")
                    drafts[key] = values[key]
        except Exception as exc:
            reason = "配置格式有误：" + str(exc)
            for key, page in pages.items():
                page._prefer_local_result = True
                page._result_notice("启动失败：" + reason)
                outcome["refused"].append(f"{SIGNIN_LABELS[key]}（{reason}）")
                outcome["errors"][key] = reason
            if notify:
                self.status_label.setText("签到任务启动失败：" + reason)
            if completed:
                completed(outcome)
            return []

        for page in pages.values():
            page._serial += 1
            page._refresh_inflight = False
            page._starting = True
            page._prefer_local_result = False
            page._result_notice("正在保存配置并启动签到任务…" if drafts else "正在启动签到任务…")
            page._update_controls()

        def failed(message):
            reason = str(message or "本机服务未返回原因")
            for key, page in pages.items():
                page._starting = False
                page._running = False
                page._saving_settings = False
                page.settings.setEnabled(True)
                page.save_button.setEnabled(True)
                page._prefer_local_result = True
                page._result_notice("启动失败：" + reason)
                page._update_controls()
                outcome["refused"].append(f"{SIGNIN_LABELS[key]}（{reason}）")
                outcome["errors"][key] = reason
            if notify:
                self.status_label.setText("签到任务启动失败：" + reason)
            if completed:
                completed(outcome)

        def started(data):
            if not isinstance(data, dict) or data.get("ok") is not True:
                failed(data.get("error") if isinstance(data, dict) else "响应格式异常")
                return
            accepted = data.get("targets")
            accepted_keys = ([key for key in keys if key in accepted]
                             if isinstance(accepted, list) else list(keys))
            rejected_keys = [key for key in keys if key not in accepted_keys]
            outcome["started"] = [SIGNIN_LABELS[key] for key in accepted_keys]
            for key in rejected_keys:
                page = pages[key]
                outcome["busy"].append(SIGNIN_LABELS[key])
                outcome["errors"][key] = "该平台正在执行中，未重复启动"
                page._starting = False
                page._running = False
                page._saving_settings = False
                page.settings.setEnabled(True)
                page.save_button.setEnabled(True)
                page._prefer_local_result = True
                page._result_notice("未重复启动：该平台正在执行中")
                page._update_controls()
            for key in accepted_keys:
                page = pages[key]
                page._starting = False
                page._summary = {}
                page._last_logs = []
                page._running = True
                page._set_result("已启动，正在执行…")
                page._update_controls()
                page.poll()
            if notify:
                if outcome["started"]:
                    text = "已启动签到任务：" + "、".join(outcome["started"])
                    if outcome["busy"]:
                        text += "；正在执行，未重复启动：" + "、".join(outcome["busy"])
                    self.status_label.setText(text)
                else:
                    self.status_label.setText("签到任务正在执行，未重复启动：" + "、".join(outcome["busy"]))
            if completed:
                completed(outcome)

        def submit():
            try:
                self.api.post("/signin/api/run", started, body={"targets": keys}, quiet=True, error=failed)
            except Exception as exc:
                failed(str(exc))

        def saved(data):
            if not isinstance(data, dict) or data.get("ok") is not True:
                failed("保存配置失败：" + str(data.get("error") if isinstance(data, dict) else "响应格式异常"))
                return
            for key in drafts:
                page = pages[key]
                page._saving_settings = False
                page._settings_dirty = False
                page.settings.config = {key: drafts[key]}
                page.settings.setEnabled(True)
                page.save_button.setEnabled(True)
                page.save_hint.setText("配置已保存")
            submit()

        if drafts:
            for key in drafts:
                pages[key]._saving_settings = True
                pages[key].settings.setEnabled(False)
                pages[key].save_button.setEnabled(False)
                pages[key].save_hint.setText("正在保存…")
            try:
                self.api.post("/signin/api/save", saved, body=drafts, quiet=True, error=failed)
            except Exception as exc:
                failed("保存配置失败：" + str(exc))
        else:
            submit()
        return keys if not outcome["refused"] else []

    def start_checkin_platforms(self, platform_ids) -> bool:
        """侧栏一键签到：一次提交这些福利平台，未配置 / 运行中的由后端分别跳过。"""
        platform_ids = list(dict.fromkeys(str(pid) for pid in platform_ids))
        if not platform_ids:
            return False
        if self._batch_pending or not self._loaded:
            reason = "上一批启动请求尚未完成" if self._batch_pending else "平台配置尚未读取完成"
            for pid in platform_ids:
                self._checkin_launch[pid] = {"state": "failed", "error": reason}
            return False
        self._submit_welfare_batch(platform_ids)
        return True

    def checkin_start_status(self, keys):
        return {str(key): dict(self._checkin_launch.get(str(key)) or {}) for key in keys}

    def _submit_welfare_batch(self, platform_ids, disabled_ids=None, signin_state=None):
        self._batch_requested = list(dict.fromkeys(str(pid) for pid in platform_ids))
        for pid in self._batch_requested:
            self._new_run_generation(pid)
            self._checkin_launch[pid] = {"state": "pending", "error": ""}
            self._batch_finished.pop(pid, None)
            self._batch_sequences[pid] = self.seq if pid == self.current else 0
        self._batch_pending = True
        self.run_all_button.setEnabled(False)
        self.status_label.setText("一键签到：正在启动已开启开关的福利平台任务…")
        try:
            self.api.post("/welfare/api/run-all",
                          lambda data: self._run_all_started(data, disabled_ids, signin_state),
                          body={"platforms": self._batch_requested.copy()},
                          quiet=True, error=self._run_all_failed)
        except Exception as exc:
            self._run_all_failed(str(exc))

    def checkin_busy(self) -> bool:
        return bool(self._batch_pending or self._batch_running or self._running or self._checkin_signin_queue
                    or any(page.checkin_busy() for page in self.signin_pages.values()))

    def _load_initial(self):
        self._loading = True
        self.status_label.setText("正在读取平台列表…")
        self.api.get("/welfare/api/state", self._initial_loaded,
                     params={"platform": "kkidc"}, quiet=True, error=self._load_error)

    def _load_error(self, message):
        self._loading = False
        self.status_label.setText(f"加载失败：{message}")

    def _initial_loaded(self, data):
        self._loading = False
        if not isinstance(data, dict) or not data.get("platforms"):
            self.status_label.setText("后端未返回平台列表")
            return
        self.platforms = data["platforms"]
        self.platform_list.blockSignals(True)
        self.platform_list.clear()
        for item in self.platforms:
            entry = QListWidgetItem(f"{item['name']}")
            entry.setData(Qt.ItemDataRole.UserRole, item["id"])
            entry.setToolTip(item.get("description") or item["name"])
            self.platform_list.addItem(entry)
        # 三个签到平台接在福利平台列表末尾，作为同一列表的条目
        for key in SIGNIN_TARGETS:
            entry = QListWidgetItem(SIGNIN_LABELS[key])
            entry.setData(Qt.ItemDataRole.UserRole, _SIGNIN_ITEM_PREFIX + key)
            entry.setToolTip(f"{SIGNIN_LABELS[key]}每日签到")
            self.platform_list.addItem(entry)
        self.platform_list.setCurrentRow(0)
        self.platform_list.blockSignals(False)
        self._loaded = True
        self.status_label.setText(
            f"已加载 {len(self.platforms)} 个福利平台和 {len(SIGNIN_TARGETS)} 个签到平台："
            "选择左侧平台后配置账号，执行结果会显示在右侧。")
        self._apply_state(data, reset_log=True)

    def _platform_changed(self, *_args):
        item = self.platform_list.currentItem()
        if item is None or not self._loaded:
            return
        pid = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if pid.startswith(_SIGNIN_ITEM_PREFIX):
            page = self.signin_pages.get(pid[len(_SIGNIN_ITEM_PREFIX):])
            if page is not None:
                self.content_stack.setCurrentWidget(page)
                if not page._loaded:
                    page.on_activate()
            return
        self.content_stack.setCurrentWidget(self.right_splitter)
        if pid == self.current and self.state:
            return
        self._close_dialog()
        self.current = pid
        self._running = False
        self._fetching_logs = False
        # 上一个平台的保存提示 / 刷新结果不能留在新平台页面上
        self.save_hint.setText("")
        self.status_label.setText("")
        self.api.get("/welfare/api/state", lambda d: self._apply_state(d, reset_log=True),
                     params={"platform": pid}, quiet=True, error=self._load_error)

    def _apply_state(self, data, reset_log=False):
        if not isinstance(data, dict) or not data.get("platform"):
            return
        # 切换平台后，上一个平台迟到的状态响应直接丢弃，避免把页面拽回旧平台
        if self.current and data["platform"] != self.current:
            return
        self.current = data["platform"]
        self.state = data
        # 状态响应附带最新平台列表（含 configured / running 标记），随时保持元数据新鲜
        if isinstance(data.get("platforms"), list) and data["platforms"] and all(
                isinstance(item, dict) and item.get("id") and item.get("name") for item in data["platforms"]):
            self.platforms = data["platforms"]
        self.platform_switch.bind("welfare", self.current)
        self._fields = data.get("fields") or []
        seq = int(data.get("seq") or 0)
        # 同一平台的状态回填不能把 seq 往回调（否则会把旧日志再拉一遍）；切换平台才重置
        self.seq = seq if reset_log else max(self.seq, seq)
        meta = next((p for p in self.platforms if p["id"] == self.current), {})
        self.run_button.setText(str(meta.get("run_label") or "执行任务"))
        self.desc_label.setText(meta.get("description", ""))
        ads = meta.get("ads_removed") or []
        if ads:
            self.ads_label.setText("已去除的广告相关内容：" + "；".join(ads))
            self.ads_label.show()
        else:
            self.ads_label.hide()
        notes = meta.get("notes") or []
        self.notes_label.setText("\n".join("· " + n for n in notes))
        self.notes_label.setVisible(bool(notes))
        self._apply_login(data.get("login") or {})
        self._build_form(data.get("config") or {})
        if reset_log:
            self.log.clear()
        self._render_cached(data.get("cached") or {})
        if data.get("running"):
            self._running = True
            self.run_button.setEnabled(False)
            self._render_runtime(data)
        else:
            self._running = False
            self.stop_button.hide()
            self.run_button.setEnabled(True)
            summary = data.get("summary") or {}
            cached = data.get("cached") or {}
            text = str(summary.get("summary") or "")
            if not text and isinstance(cached, dict) and cached.get("kind") == "run":
                text = str(cached.get("summary") or "")
            self.run_state.setText(text or "空闲")

    # ------------------------------------------------------------------ 配置表单
    def _build_form(self, config: dict):
        while self.form.rowCount():
            self.form.removeRow(0)
        self._inputs = {}
        for field in self._fields:
            key = field["key"]
            ftype = field.get("type", "text")
            value = config.get(key, field.get("default", ""))
            if ftype == "bool":
                widget = QCheckBox()
                widget.setChecked(bool(value))
            elif ftype == "textarea":
                widget = QPlainTextEdit()
                widget.setFixedHeight(92)
                widget.setPlaceholderText(field.get("placeholder") or "")
                if field.get("secret") and config.get("has_" + key):
                    widget.setPlaceholderText("已保存凭据，留空保持不变；如需更换请粘贴新内容")
                    widget.setPlainText("")
                else:
                    widget.setPlainText(str(value or ""))
            else:
                widget = QLineEdit()
                widget.setPlaceholderText(field.get("placeholder") or "")
                if field.get("secret") and config.get("has_" + key):
                    widget.setPlaceholderText("已保存，留空保持不变")
                    widget.setText("")
                else:
                    widget.setText("" if value is None else str(value))
            tip = field.get("help") or ""
            if tip:
                widget.setToolTip(tip)
            self._inputs[key] = widget
            caption = field.get("label", key)
            if tip:
                caption = f"{caption}\n{tip}" if len(tip) < 40 else caption
            self.form.addRow(label(caption), widget)

    def _collect_form(self) -> dict:
        values = {}
        for field in self._fields:
            key = field["key"]
            widget = self._inputs.get(key)
            if widget is None:
                continue
            if isinstance(widget, QCheckBox):
                values[key] = widget.isChecked()
            elif isinstance(widget, QPlainTextEdit):
                values[key] = widget.toPlainText()
            else:
                values[key] = widget.text()
        return values

    # ------------------------------------------------------------------ 快捷登录
    def _apply_login(self, info: dict):
        """按后端的 login 信息显示 / 隐藏快捷登录按钮。"""
        self._login_info = info if isinstance(info, dict) else {}
        supported = bool(self._login_info.get("supported"))
        self.login_button.setText(str(self._login_info.get("button") or "快捷登录"))
        self.login_button.setVisible(supported)
        self.app_login_button.setVisible(bool(self._login_info.get("app_qr_supported")))
        self.sms_button.setText(str(self._login_info.get("sms_button") or "手机号登录"))
        self.sms_button.setVisible(bool(self._login_info.get("sms_supported")))
        self.wechat_button.setVisible(self.current == "kugou_withdraw")
        self.login_hint.setText(str(self._login_info.get("hint") or ""))

    def _close_dialog(self):
        if self._dialog is not None:
            try:
                self._dialog.close()
            except RuntimeError:
                pass
            self._dialog = None

    def open_login(self):
        if not self.current:
            return
        info = self._login_info or {}
        mode = info.get("mode")
        self._close_dialog()
        if mode in ("qr", "wechat"):
            from .welfare_login import WelfareQrDialog
            dialog = WelfareQrDialog(self.api, self.current, str(info.get("title") or "扫码登录"),
                                     str(info.get("tip") or ""), self,
                                     wechat_mode="login" if mode == "wechat" else "")
            dialog.saved.connect(self._login_saved)
            if self.current == "telecom":
                dialog.not_saved.connect(
                    lambda message, platform=self.current: self._login_not_saved(platform, message))
            self._dialog = dialog
            dialog.show()
            dialog.start()
        elif mode == "browser":
            from .welfare_login import WelfareBrowserLoginDialog
            dialog = WelfareBrowserLoginDialog(self.api, self.current, str(info.get("title") or "快捷登录"),
                                               str(info.get("tip") or ""), self)
            dialog.saved.connect(self._login_saved)
            self._dialog = dialog
            dialog.show()
        elif mode == "form":
            from .welfare_login import WelfareFormLoginDialog
            dialog = WelfareFormLoginDialog(
                self.api, self.current, str(info.get("title") or "快捷登录"),
                str(info.get("tip") or ""), info.get("fields") or [],
                str(info.get("submit_label") or "登录并保存"), self)
            dialog.saved.connect(self._login_saved)
            self._dialog = dialog
            dialog.show()

    def open_app_login(self):
        if self.current != "kugou_withdraw":
            return
        from .welfare_login import WelfareQrDialog
        self._close_dialog()
        dialog = WelfareQrDialog(self.api, self.current, "酷狗概念版 App 登录",
                                 "请用酷狗概念版 App 扫码并确认登录。", self)
        dialog.saved.connect(self._login_saved)
        self._dialog = dialog
        dialog.show()
        dialog.start()

    def open_sms_login(self):
        if not self.current or not self._login_info.get("sms_supported"):
            return
        from .welfare_sms_login import WelfareSmsLoginDialog
        self._close_dialog()
        dialog = WelfareSmsLoginDialog(self.api, self.current, self)
        dialog.saved.connect(self._login_saved)
        if self.current == "telecom":
            dialog.not_saved.connect(
                lambda message, platform=self.current: self._login_not_saved(platform, message))
        self._dialog = dialog
        dialog.show()

    def open_wechat_auth(self):
        if self.current != "kugou_withdraw":
            return
        self.wechat_button.setEnabled(False)

        def loaded(data):
            if self.current != "kugou_withdraw":
                return
            accounts = (data or {}).get("accounts") or []
            if not accounts:
                self.status_label.setText("请先点「微信扫码登录」，扫码确认后自动保存账号和授权。")
                return
            target = accounts[0]
            if len(accounts) > 1:
                choices = [f"{a['name']}（{a['userid']}）" for a in accounts]
                chosen, accepted = QInputDialog.getItem(
                    self, "选择提现账号", "为哪个酷狗账号补全微信授权？", choices, 0, False)
                if not accepted:
                    return
                target = accounts[choices.index(chosen)]
            from .welfare_login import WelfareQrDialog
            self._close_dialog()
            dialog = WelfareQrDialog(
                self.api, self.current, "微信扫码补全授权",
                f"请用该账号提现时使用的微信扫码并确认，将为「{target['name']}」"
                f"（{target['userid']}）自动保存 openid，已有酷狗 token 会保留。",
                self, wechat_userid=str(target["userid"]))
            dialog.saved.connect(self._login_saved)
            self._dialog = dialog
            dialog.show()
            dialog.start()

        def failed(message):
            if self.current == "kugou_withdraw":
                self.status_label.setText(str(message or "读取提现账号失败"))

        self.api.get("/welfare/api/login/wechat/accounts", loaded, quiet=True, error=failed,
                     done=lambda: self.wechat_button.setEnabled(True))

    def _login_not_saved(self, platform, message):
        if self.current == platform:
            self.save_hint.setText("本次扫码未确认保存活动账号")
            self.status_label.setText(str(message))

    def _login_saved(self, message):
        self.save_hint.setText("已通过快捷登录写入配置")
        self.status_label.setText(str(message or "登录成功，已写入配置"))
        if not self.current:
            return
        self.api.get("/welfare/api/state", lambda d: self._apply_state(d, reset_log=False),
                     params={"platform": self.current}, quiet=True, error=self._load_error)

    # ------------------------------------------------------------------ 动作
    def _render_runtime(self, data):
        supported = bool(data.get("supported_stop", self.state.get("supported_stop")))
        self.stop_button.setVisible(supported and bool(data.get("running")))
        self.stop_button.setEnabled(data.get("phase") != "stopping")
        text = str(data.get("message") or "执行中…")
        if data.get("waiting"):
            text = "后台守候中"
            if data.get("next_open"):
                text += " · 下次开窗 " + str(data["next_open"]) + "（北京时间）"
        if data.get("phase") == "stopping":
            text = "正在停止，等待当前请求结束…"
        self.run_state.setText(text)
        if self.current == "kugou_withdraw" and data.get("phase"):
            self.state_title.setText(text)
            self.state_tree.clear()
            self.state_tree.addTopLevelItem(QTreeWidgetItem(["后台状态", text]))

    def stop_task(self):
        if not self.current or not self._running:
            return
        platform = self.current
        self.stop_button.setEnabled(False)
        self.run_state.setText("正在请求停止…")

        def stopped(data):
            if self.current != platform:
                return
            if isinstance(data, dict) and data.get("ok"):
                if data.get("running"):
                    self._render_runtime(data)
                else:
                    self._running = False
                    self.stop_button.hide()
                    self.run_button.setEnabled(True)
                    self.run_state.setText(str(data.get("message") or "已停止守候"))
            else:
                failed(str((data or {}).get("error") or "停止请求未确认"))

        def failed(message):
            if self.current == platform:
                self.stop_button.setEnabled(True)
                self.run_state.setText("停止请求未确认：" + str(message or "请稍后重试"))

        self.api.post("/welfare/api/stop", stopped, body={"platform": platform},
                      quiet=True, error=failed)

    def save_config(self):
        if not self.current:
            return
        self.save_button.setEnabled(False)
        self.save_hint.setText("保存中…")
        self.api.post("/welfare/api/save", self._saved,
                      body={"platform": self.current, "config": self._collect_form()},
                      quiet=True, error=self._save_failed)

    def _saved(self, data):
        self.save_button.setEnabled(True)
        if isinstance(data, dict) and data.get("ok"):
            self.save_hint.setText("配置已保存")
            config = data.get("config") or {}
            if self.current == "telecom" and not (config.get("has_accounts") or config.get("has_sessions")):
                self.save_hint.setText("选项已保存；尚未保存电信活动账号")
            self.api.get("/welfare/api/state", lambda d: self._apply_state(d, reset_log=False),
                         params={"platform": self.current}, quiet=True, error=self._load_error)
        else:
            self.save_hint.setText("保存失败：" + str((data or {}).get("error", "未知错误")))

    def _save_failed(self, message):
        self.save_button.setEnabled(True)
        self.save_hint.setText(f"保存失败：{message}")

    def run_task(self):
        if not self.current:
            return
        self._new_run_generation(self.current)
        self.run_button.setEnabled(False)
        self.run_state.setText("启动中…")
        self.api.post("/welfare/api/run", self._run_started,
                      body={"platform": self.current}, quiet=True, error=self._run_failed)

    def _run_started(self, data):
        if isinstance(data, dict) and data.get("ok"):
            # 不清 seq：服务端任务日志序号是累计的，从头拉会把历史运行的日志也贴出来
            self.log.clear()
            self._fetching_logs = False
            self._running = True
            self.run_state.setText("执行中…")
        else:
            self.run_button.setEnabled(True)
            self.run_state.setText("未启动：" + str((data or {}).get("error", "")))

    def _run_failed(self, message):
        self.run_button.setEnabled(True)
        self.run_state.setText(f"启动失败：{message}")

    def run_all(self):
        """一键执行：只启动开关处于开启状态的福利平台与左侧列表末尾三个签到平台对应的任务。"""
        if self._batch_pending:
            return False
        if not self._loaded:
            self.status_label.setText("平台列表尚未读取完成，请稍后再点“一键执行任务”。")
            return False
        self._batch_finished.clear()
        platform_ids = [str(item.get("id")) for item in self.platforms if isinstance(item, dict) and item.get("id")]
        enabled_ids = [pid for pid in platform_ids if task_switches.is_task_enabled("welfare", pid)]
        disabled_ids = [pid for pid in platform_ids if pid not in enabled_ids]
        signin_keys = [key for key in SIGNIN_TARGETS if task_switches.is_task_enabled("signin", key)]
        disabled_signin = [SIGNIN_LABELS[key] for key in SIGNIN_TARGETS if key not in signin_keys]
        self._batch_pending = True
        self.run_all_button.setEnabled(False)
        self.status_label.setText("一键执行任务：正在启动已开启开关的福利平台与签到任务…")
        def signin_started(signin_state):
            signin_state["disabled"] = disabled_signin
            self._submit_welfare_batch(enabled_ids, disabled_ids, signin_state)

        self._start_signin_batch(signin_keys, signin_started)
        return True

    def _run_all_failed(self, message):
        self._batch_pending = False
        for pid in self._batch_requested:
            if (self._checkin_launch.get(pid) or {}).get("state") == "pending":
                self._checkin_launch[pid] = {"state": "failed", "error": str(message)}
        self._batch_requested = []
        self.run_all_button.setEnabled(True)
        self.status_label.setText(f"一键执行失败：{message}")

    def _platform_names(self, ids):
        names = {str(item.get("id")): str(item.get("name") or item.get("id")) for item in self.platforms}
        return "、".join(names.get(str(pid), str(pid)) for pid in ids)

    def _run_all_started(self, data, disabled_ids=None, signin_state=None):
        if not isinstance(data, dict) or data.get("ok") is False:
            error = data.get("error") if isinstance(data, dict) else ""
            self._run_all_failed(str(error or "本机服务未返回原因。"))
            return
        self._batch_pending = False
        self.run_all_button.setEnabled(True)
        disabled_ids = [str(pid) for pid in (disabled_ids or [])]
        signin_state = signin_state if isinstance(signin_state, dict) else {}
        started = [str(pid) for pid in data.get("started") or []]
        skipped = [str(pid) for pid in data.get("skipped") or []]
        running = [str(pid) for pid in data.get("running") or []]
        requested = self._batch_requested.copy()
        self._batch_requested = []
        missing = []
        for pid in requested:
            state = "started" if pid in started else "running" if pid in running else "skipped" if pid in skipped else "failed"
            reason = "后台未确认该平台已启动" if state == "failed" else ""
            self._checkin_launch[pid] = {"state": state, "error": reason}
            if reason:
                missing.append(pid)
        self._batch_running.update(started + running)
        for item in self.platforms:
            if item.get("id") in self._batch_running:
                item["running"] = True
        parts = []
        if started:
            parts.append("已启动：" + self._platform_names(started))
        if running:
            parts.append("正在执行，未重复启动：" + self._platform_names(running))
        if skipped:
            parts.append("未配置凭据，已跳过：" + self._platform_names(skipped))
        if missing:
            parts.append("后台未确认启动：" + self._platform_names(missing))
        if disabled_ids:
            parts.append("已关闭开关，跳过：" + self._platform_names(disabled_ids))
        if not started and not running and not skipped and not disabled_ids:
            parts.append("没有可执行的福利平台，请先选择平台并填写保存配置")
        busy_signin = list(signin_state.get("busy") or [])
        started_signin = list(signin_state.get("started") or [])
        refused_signin = list(signin_state.get("refused") or [])
        disabled_signin = list(signin_state.get("disabled") or [])
        if busy_signin:
            parts.append("签到任务执行中，未重复启动：" + "、".join(busy_signin))
        if started_signin:
            parts.append("已启动签到任务：" + "、".join(started_signin))
        if refused_signin:
            parts.append("签到任务未启动：" + "、".join(refused_signin) + "，请到左侧列表对应的签到平台查看原因")
        if disabled_signin:
            parts.append("签到任务已关闭开关，已跳过：" + "、".join(disabled_signin))
        self.status_label.setText("一键执行任务：" + "；".join(parts) + "。")
        if self.current and (self.current in started or self.current in running):
            self.log.clear()
            self._fetching_logs = False
            self._running = True
            self.run_state.setText("执行中…")
            self.run_button.setEnabled(False)
            self._fetch_logs()

    def _poll_batch(self):
        for pid in list(self._batch_running):
            if self._batch_pending and pid in self._batch_requested:
                continue
            if pid in self._batch_fetching:
                continue
            self._batch_fetching.add(pid)
            generation = self._run_generations.get(pid, 0)
            try:
                self.api.get("/welfare/api/logs", lambda data, p=pid, g=generation: self._batch_logs_arrived(data, p, g),
                             params={"platform": pid, "since": self._batch_sequences.get(pid, 0)},
                             quiet=True, error=lambda message, p=pid, g=generation: self._batch_logs_failed(message, p, g))
            except Exception as exc:
                self._batch_logs_failed(str(exc), pid, generation)

    def _new_run_generation(self, pid):
        self._run_generations[pid] = self._run_generations.get(pid, 0) + 1
        self._batch_fetching.discard(pid)
        if pid == self.current:
            self._fetching_logs = False

    def _batch_logs_failed(self, message, pid, generation=None):
        if generation is not None and generation != self._run_generations.get(pid, 0):
            return
        self._batch_fetching.discard(pid)
        self.status_label.setText("执行结果暂未读取，将继续查询：" + self._platform_names([pid]) + "（" + str(message) + "）")

    def _batch_logs_arrived(self, data, pid, generation=None):
        if generation is not None and generation != self._run_generations.get(pid, 0):
            return
        self._batch_fetching.discard(pid)
        if not isinstance(data, dict):
            self._batch_logs_failed("后台响应格式异常", pid)
            return
        self._batch_sequences[pid] = max(self._batch_sequences.get(pid, 0), int(data.get("seq") or 0))
        if pid == self.current:
            self._logs_arrived(data, pid)
        if data.get("running"):
            return
        summary = data.get("summary")
        summary = dict(summary) if isinstance(summary, dict) else {}
        if not data.get("done"):
            summary = {"ok": False, "summary": "后台执行记录已中断，请重新执行"}
        elif "ok" not in summary:
            summary.update(ok=False, summary=summary.get("summary") or "后台未返回成功结果，请查看平台日志")
        self._batch_finished[pid] = summary
        self._batch_running.discard(pid)
        for item in self.platforms:
            if item.get("id") == pid:
                item["running"] = False
        if not self._batch_running and not self._batch_pending:
            self.status_label.setText("一键执行结果：" + self.checkin_result_summary())

    def checkin_result_summary(self):
        success, failed = [], []
        for pid, summary in self._batch_finished.items():
            name = self._platform_names([pid])
            if summary.get("ok") is True:
                success.append(name)
            else:
                reason = str(summary.get("error") or summary.get("summary") or "执行失败")
                failed.append(name + "（" + reason + "）")
        parts = []
        if success:
            parts.append("成功：" + "、".join(success))
        if failed:
            parts.append("失败：" + "、".join(failed))
        return "；".join(parts)

    def refresh_status(self):
        if not self.current:
            return
        if self.state.get("supports_status") is False:
            self.status_label.setText("当前平台暂不支持只读刷新状态，可直接执行任务。")
            return
        if self._running and not self.state.get("supported_stop"):
            self.status_label.setText("任务正在运行，等它结束后再刷新状态。")
            return
        self.refresh_button.setEnabled(False)
        self.status_label.setText("正在查询状态…")
        self.api.post("/welfare/api/refresh", self._refreshed,
                      body={"platform": self.current}, quiet=True, error=self._refresh_failed)

    def _refreshed(self, data):
        self.refresh_button.setEnabled(True)
        if isinstance(data, dict) and data.get("ok"):
            self.status_label.setText(str(data.get("message") or
                                           "状态已刷新：" + "；".join(data.get("logs") or [])[:200]))
            self.api.get("/welfare/api/state", lambda d: self._apply_state(d, reset_log=False),
                         params={"platform": self.current}, quiet=True, error=self._load_error)
        else:
            self.status_label.setText("刷新失败：" + str((data or {}).get("error", "未知错误")))

    def _refresh_failed(self, message):
        self.refresh_button.setEnabled(True)
        self.status_label.setText(f"刷新失败：{message}")

    def _fetch_logs(self):
        if not self.current or self._fetching_logs:
            return
        if self._batch_pending and self.current in self._batch_requested:
            return
        self._fetching_logs = True
        pid = self.current
        generation = self._run_generations.get(pid, 0)
        self.api.get("/welfare/api/logs", lambda d, p=pid, g=generation: self._logs_arrived(d, p, g),
                     params={"platform": pid, "since": self.seq}, quiet=True,
                     error=lambda _m, p=pid, g=generation: self._logs_failed(p, g))

    def _logs_failed(self, pid, generation=None):
        if generation is not None and generation != self._run_generations.get(pid, 0):
            return
        if pid == self.current:
            self._fetching_logs = False

    def _logs_arrived(self, data, pid=None, generation=None):
        if generation is not None and generation != self._run_generations.get(pid, 0):
            return
        if pid and pid != self.current:
            return
        self._fetching_logs = False
        if not isinstance(data, dict):
            return
        for entry in data.get("logs") or []:
            eid = int(entry.get("id") or 0)
            if eid and eid <= self.seq:
                continue
            self.log.appendPlainText(f"[{entry.get('time', '')}] {entry.get('message', '')}")
        self.seq = max(self.seq, int(data.get("seq") or 0))
        if data.get("running"):
            self._running = True
            self.run_button.setEnabled(False)
            self._render_runtime(data)
            return
        self._running = False
        self.stop_button.hide()
        self.run_button.setEnabled(True)
        summary = data.get("summary") or {}
        self.run_state.setText(str(summary.get("summary") or ("执行完成" if data.get("done") else "空闲")))
        if data.get("done"):
            self.api.get("/welfare/api/state", lambda d: self._apply_state(d, reset_log=False),
                         params={"platform": self.current}, quiet=True, error=self._load_error)

    # ------------------------------------------------------------------ 状态渲染
    def _render_cached(self, cached: dict):
        self.state_tree.clear()
        if not cached:
            self.state_title.setText("还没有执行记录。")
            return
        title = cached.get("summary") or cached.get("message") or ""
        extra = []
        if cached.get("checked_at"):
            extra.append(f"状态刷新于 {cached['checked_at']}")
        if cached.get("finished_at"):
            extra.append(f"执行于 {cached['finished_at']}")
        if cached.get("error") and not title:
            title = f"失败：{cached['error']}"
        self.state_title.setText((str(title) + ("　" if title and extra else "") + "  ".join(extra)).strip())
        accounts = cached.get("accounts")
        if isinstance(accounts, list) and accounts:
            for acc in accounts:
                if not isinstance(acc, dict):
                    continue
                top = QTreeWidgetItem([str(acc.get("name") or "账号"), _account_status(acc)])
                top.setToolTip(0, top.text(0))
                top.setToolTip(1, top.text(1))
                self.state_tree.addTopLevelItem(top)
                for key, value in acc.items():
                    if key in ("name", "ok", "error", "partial"):
                        continue
                    key_label = ("提现申请已受理" if key == "success" and "payout_verified" in acc
                                 else _KEY_LABELS.get(key, key))
                    child = QTreeWidgetItem([key_label, _fmt(value)])
                    child.setToolTip(0, child.text(0))
                    child.setToolTip(1, child.text(1))
                    top.addChild(child)
            self.state_tree.expandAll()
        else:
            for key, value in cached.items():
                if key in ("kind", "checked_at", "finished_at", "summary", "ok", "error"):
                    continue
                self.state_tree.addTopLevelItem(QTreeWidgetItem([_KEY_LABELS.get(key, key), _fmt(value)]))
