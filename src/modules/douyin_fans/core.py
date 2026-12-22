"""Observe Douyin circles and Qishui tasks without inventing completion.

Screenshots and imported captures are references, never current account state.
Free Douyin check-ins and explicit Qishui comments/shares have separate write paths.
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import hashlib
from html import unescape
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import queue
import re
import threading
import time
import uuid
from urllib.parse import parse_qs, unquote, urljoin, urlsplit, urlunsplit

from app.paths import DATA_ROOT, DOUYIN_CHAT_HOME

HOME = DATA_ROOT / "douyin_fans"
DEFAULT_CIRCLE_URL = "https://www.iesdouyin.com/share/microapp/?token=QzI5NEM4QkJEQjhDNzZqdHpmazQ2&share_channel=copy"
DEFAULT_CONFIG = {"artist": "封茗囧菌", "circle_url": DEFAULT_CIRCLE_URL, "account_id": "",
                  "native_auth_file": "", "native_cookie_store_file": "",
                  "provider": "douyin", "qishui_session_file": "", "qishui_capture_file": "",
                  "qishui_execution_enabled": False,
                  "qishui_artist_id": "6797607257627428865",
                  "qishui_anchor_uid": "78087831246", "qishui_room_id": "0"}
_LOCK = threading.RLock()
_WORKER = None
_BUSY = False
_LAST_RESULT = None
_LAST_RESULT_SCOPE = None
_SHANGHAI = timezone(timedelta(hours=8))
_HTTP_COOKIE_NAMES = ("sessionid", "sessionid_ss", "sid_tt", "sid_guard", "uid_tt", "uid_tt_ss")

REFERENCE_TASKS = [
    {"id": "listen", "title": "听 TA 的歌", "reference": "听歌 20 分钟；每 5 分钟 50 亲密度", "pattern": r"听.{0,8}(?:歌|音乐)", "kind": "playback", "reason": "需要真实播放；网页播放器时间只作观测，不等于平台累计任务时长，不上报或伪造时长。"},
    {"id": "comment", "title": "评论歌曲", "reference": "评论 4 次；每条 5 亲密度", "pattern": r"评论", "kind": "manual", "reason": "评论需要本人选择内容并在官方页面明确提交。"},
    {"id": "share", "title": "分享", "reference": "分享 2 次；每次 5 亲密度", "pattern": r"分享", "kind": "manual", "reason": "分享需要本人选择接收对象与渠道，程序不会自动发送。"},
    {"id": "publish", "title": "投稿", "reference": "投稿 1 条；审核后 60 亲密度", "pattern": r"投稿", "kind": "manual", "reason": "需要本人创作、发布并经平台审核，不能自动宣称完成。"},
    {"id": "discussion", "title": "圈子讨论", "reference": "讨论 1 条；审核后 10 亲密度", "pattern": r"(?:圈子.{0,5})?讨论", "kind": "manual", "reason": "需要本人撰写与提交讨论，审核结果以客户端为准。"},
    {"id": "invite", "title": "邀请好友签到", "reference": "邀请 2 人签到；每人 5 亲密度", "pattern": r"邀.{0,6}好友", "kind": "manual", "reason": "需要好友本人接受邀请并签到，程序不自动邀请或替他人签到。"},
    {"id": "light", "title": "点亮灯牌", "reference": "1 钻；100 亲密度（截图）", "pattern": r"灯牌", "kind": "paid", "reason": "涉及钻石消费，程序不执行。"},
    {"id": "heat_checkin", "title": "团热度打卡签到", "reference": "签到 5 亲密度", "pattern": r"(?:团热度|打卡|签到)", "kind": "checkin", "reason": "仅在真实官方网页明确显示免费签到按钮，并能刷新复查已签到时支持执行。"},
    {"id": "gift", "title": "礼物任务", "reference": "礼物 4000 钻（按截图文字记录）", "pattern": r"礼物", "kind": "paid", "reason": "涉及送礼与钻石消费，程序不执行。"},
    {"id": "live", "title": "观看直播", "reference": "观看 20 分钟 190；再看 5 分钟 +50（截图）", "pattern": r"(?:看|观看).{0,6}直播", "kind": "playback", "reason": "需要真实观看且由官方计时；不刷时长、不伪造完成或奖励。"},
]
_REFERENCE_BY_ID = {task["id"]: task for task in REFERENCE_TASKS}
_SIGN_LABELS = {"签到", "立即签到", "每日签到", "打卡签到", "签到打卡", "团热度打卡", "团热度打卡签到"}
_SIGNED_RE = re.compile(r"今日已签到|今日已打卡|已签到|签到成功|打卡成功")
_PAID_RE = re.compile(r"(?:\d\s*钻|钻石|金币|充值|购买|支付|兑换|送礼|礼物|灯牌|付费)")
_CHECKIN_CONTEXT_RE = re.compile(r"免费|团热度|每日签到|打卡签到|签到打卡|签到.{0,15}亲密|亲密.{0,15}签到")
_QISHUI_WRITE_ACTIONS = frozenset({"qishui-comment", "qishui-share",
                                   "qishui-share-action", "qishui-listen", "qishui-run"})


def official_url(value: str, *, allow_empty=False) -> str:
    value = str(value or "").strip()
    if not value and allow_empty:
        return ""
    if any(ord(char) < 32 or char == "\\" for char in value):
        raise ValueError("圈子链接包含不支持的字符")
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        valid_host = any(host == domain or host.endswith("." + domain) for domain in ("douyin.com", "iesdouyin.com"))
        if parsed.scheme != "https" or not valid_host or parsed.username or parsed.password or parsed.port not in (None, 443):
            raise ValueError
        if re.search(r"/(?:im|chat|messages?)(?:/|$)", unquote(parsed.path + "/" + parsed.fragment), re.I):
            raise ValueError("请提供官方圈子任务链接，不要填写聊天页面")
    except (ValueError, TypeError) as exc:
        if isinstance(exc, ValueError) and str(exc).startswith("请提供"):
            raise
        raise ValueError("只接受 HTTPS 的 douyin.com / iesdouyin.com 官方圈子链接") from exc
    return urlunsplit(("https", parsed.netloc, parsed.path or "/", parsed.query, parsed.fragment))


def _read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return copy.deepcopy(default)


def _write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        # Retry only this local replacement if a Windows reader/scanner briefly
        # holds the destination. Never repeat the operation that produced it.
        for attempt in range(4):
            try:
                os.replace(temporary, path)
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in (5, 32, 33) or attempt == 3:
                    raise
                time.sleep((0.02, 0.05, 0.1)[attempt])
    finally:
        temporary.unlink(missing_ok=True)


def shared_accounts():
    """Only account metadata is read here; no chat database or message page."""
    index = _read_json(DOUYIN_CHAT_HOME / "accounts" / "index.json", {})
    metas = index.get("accounts", {}) if isinstance(index, dict) else {}
    if not isinstance(metas, dict):
        return {"active": "", "accounts": []}
    accounts = [{"id": account_id, "name": str(meta.get("name") or account_id),
                 "uid": str(meta.get("uid") or ""), "status": str(meta.get("status") or "")}
                for account_id, meta in metas.items()
                if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", account_id) and isinstance(meta, dict)]
    return {"active": str(index.get("active") or ""), "accounts": accounts}


def load_config():
    value = _read_json(HOME / "config.json", {})
    config = dict(DEFAULT_CONFIG)
    if isinstance(value, dict):
        config.update({key: str(value.get(key) or default) for key, default in DEFAULT_CONFIG.items()
                       if key != "qishui_execution_enabled"})
        config["qishui_execution_enabled"] = value.get("qishui_execution_enabled") is True
        for key in ("qishui_artist_id", "qishui_anchor_uid"):
            if key in value:
                config[key] = str(value[key] or "")
    try:
        config["circle_url"] = official_url(config["circle_url"], allow_empty=True)
    except ValueError:
        config["circle_url"] = ""
    if config["account_id"] and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", config["account_id"]):
        config["account_id"] = ""
    if config["provider"] not in {"douyin", "qishui"}:
        config["provider"] = "douyin"
    return config


def save_config(value):
    if not isinstance(value, dict):
        raise ValueError("配置需要 JSON 对象")
    if "qishui_execution_enabled" in value and type(value["qishui_execution_enabled"]) is not bool:
        raise ValueError("汽水执行开关需要布尔值。")
    with _LOCK:
        if _BUSY:
            raise ValueError("正在执行任务，请结束后再保存配置")
        config = load_config()
        previous_qishui_session_file = config.get("qishui_session_file", "")
        if "qishui_execution_enabled" in value:
            config["qishui_execution_enabled"] = value["qishui_execution_enabled"]
        if "provider" in value:
            if value["provider"] not in {"douyin", "qishui"}:
                raise ValueError("不支持的任务来源")
            config["provider"] = value["provider"]
        if "artist" in value:
            config["artist"] = str(value["artist"]).strip()[:80] or DEFAULT_CONFIG["artist"]
        if "circle_url" in value:
            config["circle_url"] = official_url(value["circle_url"], allow_empty=True)
        if "account_id" in value:
            account_id = str(value["account_id"] or "")
            valid_ids = ({account["id"] for account in shared_accounts()["accounts"]}
                         if config["provider"] == "douyin" else set())
            if config["provider"] == "douyin" and account_id and account_id not in valid_ids:
                raise ValueError("所选共享抖音账号不存在，请刷新账号列表")
            config["account_id"] = account_id if config["provider"] == "douyin" else ""
        for field in ("native_auth_file", "native_cookie_store_file",
                      "qishui_session_file", "qishui_capture_file"):
            if field in value:
                path = str(value[field] or "")
                if len(path) > 4096 or any(ord(char) < 32 for char in path):
                    raise ValueError("原生圈子会话文件路径无效")
                config[field] = str(Path(path).resolve()) if path else ""
        for field in ("qishui_artist_id", "qishui_anchor_uid", "qishui_room_id"):
            if field in value:
                item = str(value[field] or "").strip()
                if item and not re.fullmatch(r"\d{1,32}", item):
                    raise ValueError("汽水目标 ID 只能包含数字")
                config[field] = item
        _write_json(HOME / "config.json", config)
        if config.get("provider") == "qishui":
            from .qishui_accounts import sync_active_session

            sync_active_session(HOME, config.get("qishui_session_file", ""),
                                legacy=(config.get("qishui_session_file", "")
                                        == previous_qishui_session_file))
        return config


def set_qishui_execution_enabled(enabled):
    """Persist only the execution switch, including disabling while busy.

    Disabling also requests a stop for this connection's active playback.
    Already dispatched social actions cannot be recalled.
    """
    if type(enabled) is not bool:
        raise ValueError("汽水执行开关需要布尔值。")
    with _LOCK:
        if enabled and _BUSY:
            raise ValueError("正在执行任务，请结束后再开启汽水执行开关。")
        config = _read_json(HOME / "config.json", {})
        config = config if isinstance(config, dict) else {}
        config["qishui_execution_enabled"] = enabled
        _write_json(HOME / "config.json", config)
        stop_config = load_config() if not enabled else None
        if stop_config is not None and stop_config.get("provider") == "qishui":
            stop_config = _effective_config(stop_config)
    stopped = 0
    stop_confirmed = True
    if stop_config is not None and stop_config.get("provider") == "qishui":
        try:
            from .qishui_listening_jobs import stop_for_config

            reply = stop_for_config(stop_config)
            if isinstance(reply, dict) and type(reply.get("stopped")) is int and reply["stopped"] >= 0:
                stopped = reply["stopped"]
            else:
                stop_confirmed = False
        except Exception:
            stop_confirmed = False
    return {"ok": True, "enabled": enabled, "stopped": stopped, "stop_confirmed": stop_confirmed,
            "message": "汽水执行已开启；每项操作仍需明确提交。" if enabled else
                       "汽水执行已关闭；不会启动新的执行任务，只读复查和停止仍可使用。"
                       + (" 活跃听歌任务已请求停止。" if stopped else
                          " 如仍有播放，请使用听歌停止入口确认。" if not stop_confirmed else "")}


def qishui_execution_allowed(config):
    """Recheck the persistent switch and the queued session/target binding."""
    if not isinstance(config, dict) or config.get("provider") != "qishui":
        return False
    current = load_config()
    if current.get("provider") != "qishui" or current.get("qishui_execution_enabled") is not True:
        return False
    fields = ("qishui_session_file", "qishui_artist_id", "qishui_anchor_uid", "qishui_room_id")
    if any(current.get(field) != config.get(field) for field in fields):
        return False
    from .qishui import session_scope

    scope = config.get("_session_scope")
    return bool(isinstance(scope, str) and scope
                and scope == session_scope(current.get("qishui_session_file", "")))


def _snapshot_path(config):
    config = _effective_config(config)
    if config.get("provider") == "qishui":
        identity = "\n".join(("qishui", config["_session_scope"], config.get("artist", ""),
                              config.get("qishui_artist_id", ""), config.get("qishui_anchor_uid", ""),
                              config.get("qishui_room_id", "0")))
        return HOME / "snapshots" / (hashlib.sha256(identity.encode()).hexdigest()[:20] + ".json")
    identity = config["account_id"] + "\n" + config["artist"] + "\n" + config["circle_url"]
    return HOME / "snapshots" / (hashlib.sha256(identity.encode()).hexdigest()[:20] + ".json")


def _effective_config(config):
    """Pin the account before queueing work, including the anonymous case."""
    if config.get("provider") == "qishui":
        from .qishui import session_scope

        value = dict(config)
        value.update(account_id="", _account_resolved=True)
        if "_session_scope" not in value:
            value["_session_scope"] = session_scope(value.get("qishui_session_file", ""))
        return value
    if config.get("_account_resolved"):
        return dict(config)
    value = dict(config)
    accounts = shared_accounts()
    account_id = str(value.get("account_id") or accounts.get("active") or "")
    if account_id not in {item["id"] for item in accounts["accounts"]}:
        account_id = ""
    value.update(account_id=account_id, _account_resolved=True)
    return value


class _RenderDataParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.active = False
        self.parts = []

    def handle_starttag(self, tag, attrs):
        self.active = tag.lower() == "script" and dict(attrs).get("id") == "RENDER_DATA"

    def handle_endtag(self, tag):
        if tag.lower() == "script":
            self.active = False

    def handle_data(self, data):
        if self.active:
            self.parts.append(data)


def parse_microapp_share(html, source_url):
    """Decode only public SSR metadata; omit sharer Uid, Did and tracking fields."""
    source_url = official_url(source_url)
    parser = _RenderDataParser()
    parser.feed(html)
    raw = unescape("".join(parser.parts)).strip()
    for _ in range(3):
        if raw.startswith(("{", "[")):
            break
        raw = unquote(raw)
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ValueError("官方分享页未提供可解析的小程序信息；链接可能已失效或需要在客户端打开") from exc
    if not isinstance(data, dict) or data.get("isRightToken") is False:
        raise ValueError("官方分享页提示链接无效，请重新从趣追圈子分享入口复制链接")
    share, app = data.get("shareInfo", {}), data.get("appInfo", {})
    if not isinstance(share, dict) or not isinstance(app, dict) or not share.get("AppId"):
        raise ValueError("官方分享页没有小程序标识，不能推断圈子任务接口")
    start_page = str(share.get("Query") or "")[:2048]
    for _ in range(2):
        decoded = unquote(start_page)
        if decoded == start_page:
            break
        start_page = decoded
    parsed = urlsplit(start_page)
    if parsed.scheme or parsed.netloc or ".." in parsed.path.split("/"):
        raise ValueError("官方页面返回了不支持的小程序路径")
    params = parse_qs(parsed.query)
    return {"source": "official_public_share_ssr", "resolved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "source_url": source_url, "app_name": str(app.get("Name") or data.get("title") or "")[:100],
            "circle_title": str(share.get("Title") or "")[:200], "app_id": str(share["AppId"])[:100],
            "host_app": str(data.get("appName") or "")[:50], "host_id": share.get("HostId"),
            "page_path": parsed.path, "start_page": start_page,
            "fandom_id": str(params.get("fandom_id", [""])[0])[:100],
            "music_aid": str(params.get("music_aid", [""])[0])[:100],
            "entry_type": "client_miniapp_share", "web_tasks_exposed": False,
            "note": "此入口是趣追小程序的官方分享落地页，显示“打开小程序”；没有在分享页提供任务进度或签到按钮。请用手机抖音/分享页对应宿主打开小程序完成任务，程序不会猜测私有接口。"}


def resolve_share_url(url):
    """Public, unauthenticated HTTPS GET; validate every redirect before sending."""
    import httpx
    current = official_url(url)
    with httpx.Client(timeout=15, follow_redirects=False,
                      headers={"User-Agent": "Mozilla/5.0", "Accept": "text/html"}) as client:
        for _ in range(5):
            response = client.get(current)
            if response.status_code in (301, 302, 303, 307, 308):
                current = official_url(urljoin(current, response.headers.get("location", "")))
                continue
            response.raise_for_status()
            if len(response.content) > 1024 * 1024:
                raise ValueError("官方分享页过大，停止解析；请在客户端打开")
            return parse_microapp_share(response.text, current)
    raise ValueError("官方分享链接跳转次数过多，请复制直接圈子链接")


def _save_share_snapshot(config, entry):
    snapshot = _read_json(_snapshot_path(config), {})
    if not isinstance(snapshot, dict):
        snapshot = {}
    snapshot.setdefault("observed_at", None)
    snapshot.setdefault("tasks", initial_tasks())
    snapshot["share_entry"] = entry
    snapshot.setdefault("page", {"entry_type": "client_miniapp_share", "matched_tasks": 0,
                                 "note": entry["note"]})
    snapshot.setdefault("playback", [])
    _write_json(_snapshot_path(config), snapshot)


def initial_tasks():
    return [{**copy.deepcopy(task), "source": "user_screenshot", "status": "未同步",
             "observed_text": "", "progress": None, "manual_url": "", "can_auto_checkin": False}
            for task in REFERENCE_TASKS]


def _qishui_task_access(probe, connection):
    """Project the latest safe task-access evidence without a network check."""
    from .fans_tasks import BASE_URL, TASK_PATH, TASK_LOGIN_REQUIRED_MESSAGE

    messages = {
        "available": "今日任务会话已确认；点击开始时仍会重新核对登录与进度。",
        "login_required": TASK_LOGIN_REQUIRED_MESSAGE,
        "session_expired": "官方已确认汽水原生会话过期，请重新登录后更新任务会话。",
        "pc_only": "当前本机会话仅含 PC 登录信息，尚未确认原生音乐任务会话。",
        "unconfirmed": "当前任务会话尚未确认，请检查登录后刷新任务状态。",
        "not_configured": "请先扫码登录或连接汽水会话。",
    }

    def checked(value):
        if not isinstance(value, str) or len(value) > 48:
            return None
        try:
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo is None or stamp.utcoffset() is None:
                return None
            stamp = stamp.astimezone(_SHANGHAI)
            if stamp > datetime.now(_SHANGHAI) + timedelta(seconds=30):
                return None
            return stamp
        except (ValueError, TypeError, OverflowError):
            return None

    connection = connection if isinstance(connection, dict) else {}
    probe = probe if isinstance(probe, dict) else {}
    if connection.get("session_configured") is not True:
        return {"status": "not_configured", "checked_at": None,
                "message": messages["not_configured"]}
    candidates = []
    stamp = checked(probe.get("checked_at")) if probe.get("provider") == "qishui" else None
    if stamp is not None:
        legacy_login_required = probe.get("message") == TASK_LOGIN_REQUIRED_MESSAGE
        if ("authentication_required" not in probe
                and probe.get("task_list_available") is False and not legacy_login_required):
            # Old child-job probes used the action summary as their message.
            # Only the final exact task-endpoint receipt can recover logout.
            attempts = probe.get("attempts")
            task_attempts = [row for row in attempts[-500:] if isinstance(row, dict)
                and row.get("endpoint") == BASE_URL + TASK_PATH and row.get("method") == "GET"] \
                if isinstance(attempts, list) else []
            last_task = task_attempts[-1] if task_attempts else {}
            legacy_login_required = (last_task.get("http_status") == 200
                and type(last_task.get("business_code")) is int
                and last_task["business_code"] == 20003
                and last_task.get("message") == TASK_LOGIN_REQUIRED_MESSAGE)
        auth_required = (probe.get("authentication_required") is True or
            ("authentication_required" not in probe and legacy_login_required))
        status = ("login_required" if auth_required else
                  "available" if probe.get("task_list_available") is True else "unconfirmed")
        candidates.append((stamp, 1, status))
    stamp = checked(connection.get("checked_at"))
    if stamp is not None:
        status = ("session_expired" if connection.get("stage") == "session_expired" else
                  "available" if (connection.get("connected") is True
                                  and connection.get("tasks_available") is True
                                  and connection.get("session_kind") == "native") else "unconfirmed")
        candidates.append((stamp, 0, status))
    selected = max(candidates) if candidates else None
    status = selected[2] if selected else "unconfirmed"
    if status == "available":
        now = datetime.now(_SHANGHAI)
        if (connection.get("session_kind") != "native"
                or connection.get("stage") == "session_invalid"
                or selected[0].date() != now.date()
                or not -30 <= (now - selected[0]).total_seconds() <= 300):
            status = "unconfirmed"
    if connection.get("session_kind") == "pc":
        status = "pc_only"
    return {"status": status, "checked_at": selected[0].isoformat(timespec="seconds") if selected else None,
            "message": messages[status]}


def state(*, include_shared_accounts=False):
    config = load_config()
    effective = _effective_config(config)
    path = _snapshot_path(effective)
    snapshot = _read_json(path, {})
    if not isinstance(snapshot, dict):
        snapshot = {}
    tasks = copy.deepcopy(snapshot.get("tasks") or initial_tasks())
    with _LOCK:
        busy = _BUSY
        result = copy.deepcopy(_LAST_RESULT) if _LAST_RESULT_SCOPE == path.name else snapshot.get("last_result")
    if (snapshot.get("http_observed_date") and
            snapshot["http_observed_date"] != datetime.now(_SHANGHAI).date().isoformat()):
        for task in tasks:
            if task.get("source") == "official_http_snapshot":
                task.update(status="历史接口记录 · 请刷新今日状态", can_auto_checkin=False,
                            historical=True, stale=True)
        if (isinstance(result, dict) and result.get("verified")
                and result.get("operation") != "circle_checkin"):
            result = {**result, "verified": False, "historical": True,
                      "message": "上次确认的签到记录不是今天，请刷新官方接口核对今日状态。"}
    qishui = copy.deepcopy(snapshot.get("qishui") or {})
    circle_checkin = {}
    if config.get("provider") == "qishui":
        from .circle_checkin import public_state
        from .qishui_jobs import public_job_dates
        from .qishui_login import status as connection_status

        # No core lock is held here: login operations acquire their lock before
        # the core lock when saving a connection. This is a local read only.
        qishui["connection"] = connection_status(config=effective)
        qishui["task_access"] = _qishui_task_access(snapshot.get("http_probe"), qishui["connection"])
        circle_checkin = public_state(effective, snapshot.get("circle_checkin"))
        today = datetime.now(_SHANGHAI).date().isoformat()
        queued_run = result.get("run_job") if isinstance(result, dict) else None
        observed_run = qishui.get("run_job")
        if (isinstance(queued_run, dict) and queued_run.get("status") == "run_queued"
                and isinstance(observed_run, dict)
                and observed_run.get("request_id") == queued_run.get("request_id")
                and observed_run.get("status") != "run_queued"):
            # The worker persists progress before its final global result. Keep
            # that live progress instead of replacing it with the queue notice.
            saved_result = snapshot.get("last_result")
            saved_run = saved_result.get("run_job") if isinstance(saved_result, dict) else None
            if (isinstance(saved_run, dict)
                    and saved_run.get("request_id") == queued_run.get("request_id")):
                result = copy.deepcopy(saved_result)
            else:
                result = {**result, "status": observed_run.get("status"),
                          "message": observed_run.get("message") or result.get("message"),
                          "run_job": copy.deepcopy(observed_run)}
        for key in ("comment_job", "share_job", "share_action_job", "listening_job", "run_job"):
            if isinstance(qishui.get(key), dict):
                qishui[key] = public_job_dates(qishui[key], today=today)
            if isinstance(result, dict) and isinstance(result.get(key), dict):
                result = {**result, key: public_job_dates(result[key], today=today)}
                result["historical"] = result[key]["historical"]
        if isinstance(result, dict) and isinstance(result.get("run_job"), dict):
            qishui["run_job"] = copy.deepcopy(result["run_job"])
        if isinstance(result, dict) and result.get("operation") == "circle_checkin":
            result = circle_checkin.get("result") or {
                **result, "verified": False, "historical": True,
                "message": "抖音账号登录态或圈子目标已变化，既有签到记录不作为当前结果。"}
        qishui["capabilities"] = _qishui_capabilities()
        qishui["execution_enabled"] = config.get("qishui_execution_enabled") is True
        qishui.setdefault("session_configured", bool(config.get("qishui_session_file")))
        qishui.setdefault("identity_verified", False)
        if snapshot.get("http_observed_date"):
            qishui["historical"] = snapshot["http_observed_date"] != today
        if not snapshot.get("http_observed_date"):
            for task in tasks:
                if task.get("source") == "official_http_snapshot":
                    task.update(status="服务端日期未确认 · " + str(task.get("status") or "待复查"),
                                can_auto_checkin=False)
    if config.get("provider") == "qishui":
        from .qishui_accounts import list_accounts as qishui_accounts

        account_state = qishui_accounts(HOME, config.get("qishui_session_file", ""))
    else:
        account_state = shared_accounts()
    payload = {"ok": True, "config": config,
               "accounts": account_state,
               "running": busy,
               "effective_account_id": effective["account_id"],
               "reference": {"source": "user_screenshot", "circle": "封茗囧菌的圈子", "fans_at_capture": 1095,
                             "note": "任务与数值来自用户截图，未同步时不代表当前账号或当前平台规则。"},
               "tasks": tasks, "last_observed_at": snapshot.get("observed_at"),
               "page": snapshot.get("page", {}), "playback": snapshot.get("playback", []),
               "share_entry": snapshot.get("share_entry", {}),
               "http_probe": snapshot.get("http_probe", {}),
               "circle": snapshot.get("circle", {}),
               "discussion_context": snapshot.get("discussion_context", {}),
               "qishui": qishui,
               "circle_checkin": circle_checkin,
               "last_result": result,
               "limitations": ["汽水会话按精确主机隔离，不需要抖音账号；会话标签不是本人身份验证。",
                               "抓包导入仅供历史核对，不重放请求；HTTP 刷新须另行配置可用的汽水会话。",
                               "601832 是听歌金币任务，不用于粉丝亲密度11003；整曲时长也不作为已听时长。",
                               "明确指定曲目和内容的评论支持一次提交及只读复查；超时不重发，创建回执不等于任务奖励。",
                               "分享动作只需明确选曲，无需接收对象或实际发送；动作回执与官方任务计数分开核对。",
                               "听歌固定静音并以设备实际渲染与真实用时共同测量；授权素材过期即停止，不保证长期可用。",
                               "尚未实现登录续期或通用签名；尚未验证两服务的本人数字身份关联。"]
                              if config.get("provider") == "qishui" else
                              ["已默认填入用户提供的官方分享链接；分享页元数据不等于任务同步。",
                               "分享入口用于确认圈子；HTTP 状态以本次认证和官方接口复查为准。",
                               "评论、分享、投稿、讨论、邀请由本人在官方页面提交；钻石、礼物、灯牌不自动执行。",
                               "播放器的当前时间不等于官方累计任务时长，程序不刷时长或伪造任务完成。"]}
    if include_shared_accounts:
        # Opt-in only: the independent Qishui view never reads Douyin accounts.
        payload["shared_accounts"] = (account_state if config.get("provider") == "douyin"
                                      else shared_accounts())
    return payload


def _account_cookies(account_id):
    if not account_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", account_id):
        return []
    raw = _read_json(DOUYIN_CHAT_HOME / "accounts" / account_id / "cookies_backup.json", [])
    result = []
    if not isinstance(raw, list):
        return result
    for cookie in raw:
        if not isinstance(cookie, dict):
            continue
        domain = str(cookie.get("domain") or "").lstrip(".").lower()
        if not any(domain == suffix or domain.endswith("." + suffix) for suffix in ("douyin.com", "iesdouyin.com")):
            continue
        expiry = cookie.get("expires", cookie.get("expiry", -1))
        if isinstance(expiry, (int, float)) and 0 < expiry < time.time():
            continue
        item = {key: cookie[key] for key in ("name", "value", "domain", "path", "secure", "httpOnly") if key in cookie}
        if not item.get("name") or "value" not in item:
            continue
        item.setdefault("path", "/")
        if isinstance(expiry, (int, float)) and expiry > 0:
            item["expires"] = expiry
        if cookie.get("sameSite") in ("Strict", "Lax", "None"):
            item["sameSite"] = cookie["sameSite"]
        result.append(item)
    return result


def _http_credentials(config):
    """Explicitly send only required account cookies to the pinned service.

    A browser jar correctly retains the douyin.com domain and would therefore
    send nothing to fandom.starplaylet.com. The official native service also
    accepts these six host-session cookies. Keep the shared jar unchanged and
    construct this header only for the HTTP client's fixed official target.
    """
    values = {}
    cookies = _account_cookies(config["account_id"])
    for cookie in cookies:
        if str(cookie.get("domain") or "").lstrip(".").lower() != "douyin.com":
            continue
        name, value = cookie.get("name"), cookie.get("value")
        if (name in _HTTP_COOKIE_NAMES and isinstance(value, str) and value
                and not any(character in value for character in ";\r\n")):
            values[name] = value
    header = "; ".join(f"{name}={values[name]}" for name in _HTTP_COOKIE_NAMES if name in values)
    return {"cookies": [], "headers": {"Cookie": header} if header else {},
            "source": "shared_account_session" if header else "anonymous"}


def _retained_tasks(snapshot):
    """Keep the previous observation on failure, without making it current."""
    tasks = copy.deepcopy(snapshot.get("tasks") or initial_tasks())
    for task in tasks:
        if task.get("source") in {"official_http_snapshot", "capture_history"}:
            task.update(stale=True, can_auto_checkin=False)
            task.setdefault("observed_at", snapshot.get("observed_at"))
            task.setdefault("observed_date", snapshot.get("http_observed_date"))
            prefix = "历史抓包 · " if task.get("source") == "capture_history" else "上次接口记录 · "
            if not str(task.get("status", "")).startswith(prefix):
                task["status"] = prefix + str(task.get("status") or "待复查")
    return tasks


def _merge_official_tasks(items, *, observed_at=None, observed_date=None, historical=False):
    tasks = initial_tasks()
    by_id = {task["id"]: index for index, task in enumerate(tasks)}
    for raw in items:
        item = {**raw, "observed_at": observed_at, "observed_date": observed_date,
                "historical": historical, "stale": False}
        if historical:
            item.update(source="capture_history", can_auto_checkin=False, can_open=False,
                        can_open_entry=False, status="历史抓包 · " + str(item.get("status") or "待核对"))
        if item["id"] in by_id:
            index = by_id[item["id"]]
            tasks[index] = {**tasks[index], **item}
        else:
            tasks.append(item)
    return tasks


def _qishui_capabilities():
    return {"read_tasks": True, "read_content": True, "capture_import": True,
            "execution_control": True, "run_defaults": True, "run_stop": True,
            "report_fan_listening": True, "listening_recheck": True, "listening_stop": True,
            "public_preview_listening": True,
            "publish_comments": True,
            "comment_recheck": True, "send_share": True, "share_prepare": True, "share_recheck": True,
            "share_action": True, "report_share_action": True, "share_action_recheck": True}


def _perform_qishui_comment(config, payload, *, recheck=False):
    from .qishui_jobs import execute_comment

    try:
        outcome = execute_comment(config, payload, journal_root=HOME / "qishui_jobs", recheck=recheck,
            **({} if recheck else {"execution_allowed": lambda: qishui_execution_allowed(config)}))
    except ValueError as exc:
        return {"status": "comment_blocked", "verified": False, "message": str(exc)}
    return _save_qishui_outcome(config, outcome)


def _perform_qishui_share(config, action, payload):
    from .qishui_share_jobs import execute_share, prepare_share

    try:
        if action == "qishui-share-prepare":
            outcome = prepare_share(config, journal_root=HOME / "qishui_jobs")
        else:
            outcome = execute_share(config, payload, journal_root=HOME / "qishui_jobs",
                recheck=action == "qishui-share-recheck",
                **({} if action == "qishui-share-recheck" else
                   {"execution_allowed": lambda: qishui_execution_allowed(config)}))
    except ValueError as exc:
        return {"status": "share_blocked", "verified": False, "message": str(exc)}
    return _save_qishui_outcome(config, outcome)


def _perform_qishui_share_action(config, payload, *, recheck=False):
    from .qishui_share_action_jobs import execute_share_action

    try:
        outcome = execute_share_action(config, payload, journal_root=HOME / "qishui_jobs", recheck=recheck,
            **({} if recheck else {"execution_allowed": lambda: qishui_execution_allowed(config)}))
    except ValueError as exc:
        return {"status": "share_action_blocked", "verified": False, "message": str(exc)}
    return _save_qishui_outcome(config, outcome)


def _perform_qishui_listening(config, payload, *, recheck=False):
    from .qishui_listening_jobs import execute_listening

    try:
        outcome = execute_listening(config, payload, journal_root=HOME / "qishui_jobs", recheck=recheck,
            on_update=lambda update: _save_qishui_outcome(config, update),
            **({} if recheck else {"execution_allowed": lambda: qishui_execution_allowed(config)}))
    except ValueError:
        return {"status": "listening_blocked", "verified": False,
                "message": "听歌请求、执行记录或会话未能确认，未重新播放或上报。"}
    return _save_qishui_outcome(config, outcome)


def stop_qishui_listening(payload):
    from .qishui_listening_jobs import request_stop
    return request_stop(payload)


def stop_qishui_run():
    """Stop future steps and active audio without waiting for the worker."""
    result = set_qishui_execution_enabled(False)
    # A restart loses the in-memory worker while its run journal may still read
    # "running". Close that stale record so the UI stops offering an endless
    # stop button; a live worker will write its own final state shortly after.
    try:
        current = _effective_config(load_config())
        path = _snapshot_path(current)
        snapshot = _read_json(path, {})
        qishui = snapshot.get("qishui") if isinstance(snapshot, dict) else None
        job = qishui.get("run_job") if isinstance(qishui, dict) else None
        if (isinstance(job, dict) and job.get("status")
                in {"run_queued", "run_preflight", "run_pending", "run_running"}):
            closed = {**job, "status": "run_stopped", "active_listening_request_id": "",
                      "message": "已请求停止；上次执行结果未确认，未确认的时长不补报。",
                      "updated_at": datetime.now(_SHANGHAI).isoformat(timespec="seconds")}
            qishui["run_job"] = closed
            last = snapshot.get("last_result")
            if isinstance(last, dict) and isinstance(last.get("run_job"), dict):
                snapshot["last_result"] = {**last, "run_job": closed, "status": "run_stopped",
                                           "verified": False, "message": closed["message"]}
            _write_json(path, snapshot)
            result = {**result, "run_job": closed}
    except Exception:
        pass
    return {**result, "message": "已请求停止；不再启动后续任务，正在播放的听歌也已请求停止。"
            if result.get("stop_confirmed") else
            "已关闭执行开关，后续任务已阻止；当前播放停止结果尚未确认。"}


def _perform_qishui_run(config, payload):
    from .qishui_run import run

    try:
        outcome = run(config, payload, journal_root=HOME / "qishui_jobs",
            on_update=lambda update: _save_qishui_outcome(config, update),
            execution_allowed=lambda: qishui_execution_allowed(config))
    except ValueError:
        return {"status": "run_blocked", "verified": False,
                "message": "预设任务、执行记录或登录状态未能确认，未继续提交。"}
    return _save_qishui_outcome(config, outcome)


def _save_qishui_outcome(config, outcome):
    """Save only public action fields; private selections/cards stay in jobs."""
    path = _snapshot_path(config)
    previous = _read_json(path, {})
    previous = previous if isinstance(previous, dict) else {}
    content, listed = outcome["content"], outcome["listed"]
    qishui = copy.deepcopy(previous.get("qishui") or {})
    for key in ("comment_job", "share_job", "share_prepare", "share_action_job", "listening_job", "run_job"):
        if key in outcome:
            qishui[key] = outcome[key]
    qishui.update(capabilities=_qishui_capabilities(),
                  identity_verified=False, session_configured=bool(config.get("qishui_session_file")))
    checked_at = datetime.now(_SHANGHAI).isoformat(timespec="seconds")
    for field in ("artist", "tracks"):
        if content.get(field + "_available") or content.get(field):
            qishui.update({field: content[field], field + "_stale": False,
                           field + "_observed_at": checked_at})
        elif content:
            qishui[field + "_stale"] = True
    if content.get("tracks_available") or content.get("tracks"):
        qishui.update(tracks_source=content.get("tracks_source") or "official_native_catalogue",
                      catalogue_complete=content.get("catalogue_complete") is True)
    snapshot = {**previous, "qishui": qishui, "last_result": outcome["result"]}
    if listed.get("ok"):
        observed_at, observed_date = listed.get("observed_at"), listed.get("observed_date")
        snapshot.update(tasks=_merge_official_tasks(listed.get("tasks") or [],
            observed_at=observed_at, observed_date=observed_date),
            observed_at=observed_at, http_observed_date=observed_date)
        qishui.update(intimacy=listed.get("user_info") or {}, observed_at=observed_at,
                      historical=observed_date != datetime.now(_SHANGHAI).date().isoformat(),
                      stale=False, has_live_observation=True)
    elif outcome["attempts"]:
        snapshot["tasks"] = _retained_tasks(previous)
        qishui["stale"] = True
    if outcome["attempts"]:
        snapshot["http_probe"] = {"checked_at": checked_at, "provider": "qishui",
            "account_id": "", "identity_verified": False, "attempts": outcome["attempts"],
            "task_list_available": bool(listed.get("ok")),
            "authentication_required": listed.get("authentication_required") is True,
            "credential_source": "qishui_independent_session",
            "message": outcome["result"]["message"]}
    _write_json(path, snapshot)
    return outcome["result"]


def _perform_qishui(config, action, payload=None):
    """Independent HTTP jobs; no Douyin account or browser initialization."""
    config = _effective_config(config)
    if action == "qishui-run":
        return _perform_qishui_run(config, payload)
    if action == "checkin":
        from .circle_checkin import execute

        receipt = execute(config)
        path = _snapshot_path(config)
        snapshot = _read_json(path, {})
        snapshot = snapshot if isinstance(snapshot, dict) else {}
        snapshot.update(circle_checkin=receipt, last_result=receipt["result"])
        _write_json(path, snapshot)
        return receipt["result"]
    if action in {"qishui-listen", "qishui-listen-recheck"}:
        return _perform_qishui_listening(config, payload, recheck=action.endswith("-recheck"))
    if action in {"qishui-comment", "qishui-comment-recheck"}:
        return _perform_qishui_comment(config, payload, recheck=action.endswith("-recheck"))
    if action in {"qishui-share", "qishui-share-prepare", "qishui-share-recheck"}:
        return _perform_qishui_share(config, action, payload)
    if action in {"qishui-share-action", "qishui-share-action-recheck"}:
        return _perform_qishui_share_action(config, payload, recheck=action.endswith("-recheck"))
    path = _snapshot_path(config)
    previous = _read_json(path, {})
    previous = previous if isinstance(previous, dict) else {}
    checked_at = datetime.now(_SHANGHAI).isoformat(timespec="seconds")
    if action == "import-capture":
        from .qishui_capture import analyze_capture

        report = analyze_capture(config.get("qishui_capture_file", ""),
                                 artist_id=config.get("qishui_artist_id", ""),
                                 anchor_uid=config.get("qishui_anchor_uid", ""))
        if not report.get("ok"):
            return {"status": "capture_unavailable", "verified": False,
                    "message": report.get("message") or "抓包文件未能确认目标任务。"}
        latest = report.get("latest_snapshot") or {}
        qishui = copy.deepcopy(previous.get("qishui") or {})
        qishui.update(capture=report, identity_verified=False,
                      session_configured=bool(config.get("qishui_session_file")))
        snapshot = {**previous, "qishui": qishui}
        # Historical import is an independent evidence view; it cannot replace
        # a live task observation for this same local session.
        has_live_tasks = bool(qishui.get("has_live_observation")
                              or (previous.get("http_probe") or {}).get("task_list_available")) or any(
            task.get("source") == "official_http_snapshot" for task in previous.get("tasks", []))
        if not has_live_tasks and latest:
            snapshot.update(
                tasks=_merge_official_tasks(latest.get("tasks") or [],
                    observed_at=latest.get("observed_at"), observed_date=latest.get("observed_date"), historical=True),
                observed_at=latest.get("observed_at"), http_observed_date=None,
                page={"entry_type": "capture_history", "historical": True, "note": report["message"]})
            qishui.update(tracks=report.get("tracks") or [], intimacy=latest.get("intimacy") or {},
                          observed_at=latest.get("observed_at"), historical=True,
                          artist={"id": (report.get("target") or {}).get("artist_id", "")})
        result = {"status": "capture_imported", "verified": False, "historical": True,
                  "message": report["message"]}
        snapshot["last_result"] = result
        _write_json(path, snapshot)
        return result
    if action != "refresh":
        raise ValueError("汽水模式支持 HTTP 刷新和本地抓包导入。")
    from .qishui import API_HOST, TASK_HOST, fetch_content_with_fallback, load_session
    from .fans_tasks import fetch_tasks

    qishui = copy.deepcopy(previous.get("qishui") or {})
    probe = {"checked_at": checked_at, "provider": "qishui", "account_id": "",
             "identity_verified": False, "attempts": [], "task_list_available": False,
             "authentication_required": False,
             "credential_source": "qishui_independent_session"}
    listed = {}
    content = {}
    try:
        session = load_session(config.get("qishui_session_file", ""),
                               expected_scope=config["_session_scope"])
        qishui.update(session_configured=True, session_label=session["session_label"], identity_verified=False)
        artist_id = config.get("qishui_artist_id", "")
        anchor_uid = config.get("qishui_anchor_uid", "")
        from .qishui_listening_media import inspect_capture_authorization

        qishui["listening_material"] = inspect_capture_authorization(
            config.get("qishui_capture_file", ""), session["services"].get(API_HOST), artist_id)
        content = fetch_content_with_fallback(artist_id, session["services"].get(API_HOST),
            capture_path=config.get("qishui_capture_file"), anchor_uid=anchor_uid)
        probe["attempts"].extend(content.get("attempts") or [])
        artist = content.get("artist") or {}
        if artist.get("anchor_uid") and artist["anchor_uid"] != anchor_uid:
            raise ValueError("歌手资料的主播 ID 与配置不一致，未混合读取其他人的任务。")
        task_session = session["services"].get(TASK_HOST)
        if task_session is None:
            raise ValueError("汽水会话没有 Webcast 主机凭据，不能确认音乐任务。")
        listed = fetch_tasks({"artist_id": artist_id, "anchor_uid": anchor_uid,
                              "room_id": config.get("qishui_room_id") or "0"},
                             app_context="qishui", headers=task_session["headers"],
                             cookies=task_session["cookies"], common_params=task_session["common_params"])
        probe["attempts"].extend(listed.get("attempts") or [])
        probe.update(task_list_available=bool(listed.get("ok")),
                     authentication_required=listed.get("authentication_required") is True,
                     task_list_availability=listed.get("availability"), message=listed.get("message"))
    except ValueError as exc:
        probe["message"] = str(exc)
    available = bool(listed.get("ok"))
    artist_available = bool(content.get("artist_available") or content.get("artist"))
    tracks_available = bool(content.get("tracks_available") or content.get("tracks"))
    if available and (not artist_available or not tracks_available):
        missing_content = []
        if not artist_available:
            missing_content.append("歌手资料")
        if not tracks_available:
            missing_content.append("歌曲目录")
        probe["message"] = ((probe.get("message") or "已读取官方任务状态。")
                            + " " + "、".join(missing_content)
                            + "未能实时核对，相关新任务执行暂不可用。")
    if (available and isinstance(qishui.get("listening_material"), dict)
            and qishui["listening_material"].get("status") == "expired"):
        probe["message"] = ((probe.get("message") or "已读取官方任务状态。")
                            + " 抓包中的听歌授权素材已过期；新播放将尝试实时官方试听，仅记录实际试听时长。")
    if artist_available:
        qishui["artist"] = content["artist"]
        qishui["artist_observed_at"] = checked_at
    if tracks_available:
        qishui["tracks"] = content["tracks"]
        qishui["tracks_observed_at"] = checked_at
        qishui.update(tracks_source=content.get("tracks_source") or "official_native_catalogue",
                      catalogue_complete=content.get("catalogue_complete") is True)
    qishui.update(artist_stale=not artist_available, tracks_stale=not tracks_available)
    if available:
        observed_at, observed_date = listed.get("observed_at"), listed.get("observed_date")
        tasks = _merge_official_tasks(listed.get("tasks") or [], observed_at=observed_at,
                                      observed_date=observed_date)
        qishui.update(intimacy=listed.get("user_info") or {}, observed_at=observed_at,
                      historical=observed_date != datetime.now(_SHANGHAI).date().isoformat(), stale=False,
                      has_live_observation=True)
    else:
        observed_at, observed_date = previous.get("observed_at"), previous.get("http_observed_date")
        tasks = _retained_tasks(previous)
        qishui.update(stale=True)
    qishui.update(identity_verified=False,
        capabilities=_qishui_capabilities())
    result = {"status": "qishui_observed" if available else "qishui_unconfirmed",
              "verified": False, "message": probe.get("message") or "未能确认汽水任务状态。"}
    snapshot = {"tasks": tasks, "observed_at": observed_at, "http_observed_date": observed_date,
                "qishui": qishui, "http_probe": probe, "last_result": result,
                "page": {"entry_type": "qishui_http", "matched_tasks": len(listed.get("tasks") or []),
                         "note": "汽水独立 HTTP 会话；响应可读不等于本人身份或任务完成验证。"}}
    if "circle_checkin" in previous:
        snapshot["circle_checkin"] = previous["circle_checkin"]
    _write_json(path, snapshot)
    return result


def _perform_http(config, entry, *, checkin=False):
    from .http_client import fetch_circle

    fandom_id = str(entry.get("fandom_id") or "")
    if not re.fullmatch(r"\d{1,32}", fandom_id):
        return {"status": "invalid_circle", "verified": False,
                "message": "官方分享入口没有有效圈子 ID，未请求任务或签到。"}
    credentials = _http_credentials(config)
    circle_credentials = credentials
    if config.get("native_auth_file"):
        from .credentials import load_circle_session

        account = next((item for item in shared_accounts()["accounts"]
                        if item["id"] == config["account_id"]), {})
        native = load_circle_session(config["native_auth_file"], account_id=config["account_id"],
                                     expected_uid=account.get("uid"))
        if native:
            circle_credentials = native
    circle_options = {"account_id": config["account_id"],
                      "cookies": circle_credentials["cookies"],
                      "headers": circle_credentials["headers"], "checkin": checkin}
    if "common_params" in circle_credentials:
        circle_options["common_params"] = circle_credentials["common_params"]
    response = fetch_circle(fandom_id, **circle_options)
    probe = response["probe"]
    probe["credential_source"] = circle_credentials["source"]
    probe["authenticated"] = bool(response.get("authenticated"))
    probe["message"] = response["result"]["message"]
    tasks = initial_tasks()
    matched = bool(response.get("authenticated") and response.get("circle"))
    task_count = 0
    live = (response.get("circle") or {}).get("live_fans_club_info") or {}
    if matched and live.get("anchor_uid"):
        from .fans_tasks import fetch_tasks

        task_credentials = credentials
        if config.get("native_auth_file") and config.get("native_cookie_store_file"):
            from .credentials import load_webcast_session

            account = next((item for item in shared_accounts()["accounts"]
                            if item["id"] == config["account_id"]), {})
            native = load_webcast_session(config["native_auth_file"], config["native_cookie_store_file"],
                                          account_id=config["account_id"], expected_uid=account.get("uid"))
            if native:
                task_credentials = native
        listed = fetch_tasks(live, cookies=task_credentials["cookies"],
                             headers=task_credentials["headers"])
        probe["task_credential_source"] = task_credentials["source"]
        probe["attempts"].extend(listed.get("attempts") or [])
        probe["task_list_available"] = bool(listed.get("ok"))
        if listed.get("ok"):
            by_id = {item["id"]: index for index, item in enumerate(tasks)}
            for item in listed.get("tasks") or []:
                if item["id"] in by_id:
                    index = by_id[item["id"]]
                    tasks[index] = {**tasks[index], **item}
                else:
                    tasks.append(item)
            task_count = len(listed.get("tasks") or [])
        else:
            previous = _read_json(_snapshot_path(config), {})
            if isinstance(previous, dict):
                tasks = _retained_tasks(previous)
        probe["task_list_message"] = listed.get("message") or ""
    probe["task_count"] = task_count
    discussion_context = {}
    if matched and response["circle"].get("discuss_group_id"):
        from .discussion import fetch_discussion_context

        discussion_credentials = credentials
        if config.get("native_auth_file") and config.get("native_cookie_store_file"):
            from .credentials import load_aweme_session

            account = next((item for item in shared_accounts()["accounts"]
                            if item["id"] == config["account_id"]), {})
            native = load_aweme_session(config["native_auth_file"], config["native_cookie_store_file"],
                                        account_id=config["account_id"], expected_uid=account.get("uid"))
            if native:
                discussion_credentials = native
        discussion_options = {"headers": discussion_credentials["headers"]}
        if "common_params" in discussion_credentials:
            discussion_options.update(cookies=discussion_credentials["cookies"],
                                      common_params=discussion_credentials["common_params"])
        discussion = fetch_discussion_context(response["circle"], **discussion_options)
        probe["attempts"].extend(discussion.get("attempts") or [])
        probe["discussion_credential_source"] = discussion_credentials["source"]
        probe["discussion_context_available"] = bool(discussion.get("ok"))
        probe["discussion_context_message"] = discussion.get("message") or ""
        if discussion.get("ok"):
            discussion_context = discussion["context"]
    if matched:
        task = next(item for item in tasks if item["id"] == "heat_checkin")
        signed = response.get("signed_today")
        join_status = response.get("join_status")
        confirmed = signed is True and join_status == 2
        task.update(source="official_http_snapshot",
                    status="接口确认今日已签到" if confirmed else
                           ("接口确认今日未签到" if signed is False and join_status == 1 else
                            "接口显示未加入圈子" if join_status == 0 else "接口签到状态待核对"),
                    observed_text="官方圈子资料和今日日历复查：" + response["result"]["message"],
                    progress={"signed_today": signed, "user_join_status": join_status},
                    can_auto_checkin=signed is False and join_status == 1)
    snapshot = {"observed_at": probe["checked_at"] if matched else None,
                "http_observed_date": datetime.now(_SHANGHAI).date().isoformat() if matched else None,
                "tasks": tasks, "share_entry": entry, "playback": [],
                "http_probe": probe, "circle": response.get("circle") or {},
                "discussion_context": discussion_context,
                "last_result": response["result"],
                "page": {"entry_type": "official_http", "matched_tasks": sum(
                    item.get("source") == "official_http_snapshot" for item in tasks),
                         "authenticated": bool(response.get("authenticated")),
                         "note": "通过官方 HTTP 接口读取圈子资料和签到日历；其他截图任务仍需分别验证。"}}
    _write_json(_snapshot_path(config), snapshot)
    return response["result"]


DOM_INSPECT = r"""(input) => {
  const specs=Array.isArray(input)?input:input.specs;
  const visible = el => {const r=el.getBoundingClientRect();return r.width>0&&r.height>0&&getComputedStyle(el).visibility!=='hidden'};
  const text = el => (el.innerText||'').replace(/\s+/g,' ').trim();
  const buttons = [...document.querySelectorAll('button,a,[role="button"]')];
  const nodes = [...document.querySelectorAll('li,article,section,div')].filter(visible);
  const rows = specs.map(spec => {
    const re=new RegExp(spec.pattern,'i');
    const choices=nodes.map(el=>({el,t:text(el)})).filter(x=>x.t.length>=4&&x.t.length<=550&&re.test(x.t));
    choices.sort((a,b)=>{
      const score=x=>(x.el.querySelector('button,a,[role="button"]')?1000:0)+(/\d+\s*\/\s*\d+/.test(x.t)?100:0)-x.t.length;
      return score(b)-score(a);
    });
    if(!choices.length)return {id:spec.id,found:false};
    const row=choices[0];
    const controls=buttons.map((el,index)=>({el,index})).filter(x=>row.el.contains(x.el)&&visible(x.el)).map(x=>({index:x.index,text:text(x.el),disabled:!!x.el.disabled||x.el.getAttribute('aria-disabled')==='true'}));
    const links=[...row.el.querySelectorAll('a[href]')].map(a=>a.href).slice(0,5);
    return {id:spec.id,found:true,text:row.t,controls,links};
  });
  const playback=[...document.querySelectorAll('audio,video')].filter(visible).map(el=>({kind:el.tagName.toLowerCase(),current_time:Number.isFinite(el.currentTime)?el.currentTime:null,duration:Number.isFinite(el.duration)?el.duration:null,paused:el.paused,ended:el.ended,playback_rate:el.playbackRate}));
  const body=text(document.body).slice(0,50000);
  return {title:document.title,rows,playback,login_prompt:/登录后|请先登录|扫码登录/.test(body),circle_marker:/圈子|粉丝团|亲密度|趣追/.test(body),artist_marker:!!input.artist&&body.includes(input.artist)};
}"""


def interpret_page(observed, config):
    """Pure interpretation: screenshot data is kept distinct from observed DOM."""
    tasks = initial_tasks()
    found_rows = {row["id"]: row for row in observed.get("rows", []) if row.get("found")}
    for task in tasks:
        row = found_rows.get(task["id"])
        if not row:
            task["status"] = "网页未找到"
            continue
        excerpt = str(row.get("text") or "")[:550]
        valid_checkin_context = (bool(observed.get("circle_marker")) and bool(observed.get("artist_marker"))
                                 and bool(_CHECKIN_CONTEXT_RE.search(excerpt))
                                 and not _PAID_RE.search(excerpt)
                                 and not re.search(r"邀请|好友|助力", excerpt))
        task.update(source="official_web_snapshot", observed_text=excerpt, status="网页已识别，完成状态未知")
        progress = re.search(r"(\d+)\s*/\s*(\d+)", excerpt)
        if progress:
            task["progress"] = {"current": int(progress[1]), "target": int(progress[2])}
        if _SIGNED_RE.search(excerpt) and task["id"] == "heat_checkin" and valid_checkin_context:
            task["status"] = "网页显示已签到"
        elif re.search(r"已完成|今日已完成|已领取", excerpt):
            task["status"] = "网页显示已完成"
        elif re.search(r"去完成|未完成|立即完成", excerpt):
            task["status"] = "网页显示待完成"
        for url in row.get("links", []):
            try:
                task["manual_url"] = official_url(url)
                break
            except ValueError:
                continue
        if (task["id"] == "heat_checkin" and valid_checkin_context
                and not _PAID_RE.search(excerpt) and not observed.get("login_prompt")):
            controls = [control for control in row.get("controls", [])
                        if str(control.get("text") or "").strip() in _SIGN_LABELS and not control.get("disabled")]
            if len(controls) == 1 and observed.get("circle_marker"):
                task["can_auto_checkin"] = True
                task["button_index"] = controls[0]["index"]
    return {"observed_at": time.strftime("%Y-%m-%d %H:%M:%S"), "tasks": tasks,
            "page": {"title": str(observed.get("title") or "")[:200],
                     "login_prompt": bool(observed.get("login_prompt")),
                     "circle_marker": bool(observed.get("circle_marker")),
                     "artist_marker": bool(observed.get("artist_marker")),
                     "matched_tasks": len(found_rows)},
            "playback": [{**media, "note": "网页播放器当前状态；不代表平台累计任务时长或已完成"}
                         for media in observed.get("playback", [])]}


def _inspect(page, config):
    official_url(page.url)
    observed = page.evaluate(DOM_INSPECT, {"artist": config["artist"],
                             "specs": [{"id": task["id"], "pattern": task["pattern"]} for task in REFERENCE_TASKS]})
    snapshot = interpret_page(observed, config)
    if not snapshot["page"]["circle_marker"]:
        snapshot["page"]["note"] = "当前网页没有可确认的圈子任务标记；可能需要抖音客户端或登录。"
    return snapshot


class BrowserWorker(threading.Thread):
    """Own all Playwright objects on one thread, keeping a visible login window."""
    def __init__(self):
        super().__init__(name="douyin-fans-browser", daemon=True)
        self.jobs = queue.Queue()
        self.context = None
        self.page = None
        self.identity = None

    def _ensure_browser(self, playwright, config):
        identity = config["account_id"] or "local"
        if self.context is not None and self.identity != identity:
            self.context.close()
            self.context = self.page = None
        if self.context is None:
            from modules.signin.core import find_browser
            browser = find_browser()
            options = {"headless": False, "viewport": {"width": 1200, "height": 850}, "locale": "zh-CN"}
            if browser:
                options["executable_path"] = browser
            profile = HOME / "profiles" / identity
            profile.mkdir(parents=True, exist_ok=True)
            self.context = playwright.chromium.launch_persistent_context(str(profile), **options)
            self.identity = identity
            cookies = _account_cookies(config["account_id"])
            if cookies:
                self.context.add_cookies(cookies)
            self.context.on("close", self._closed)
        if self.page is None or self.page.is_closed():
            self.page = self.context.new_page()
            self.page.route("**/*", self._route)
        return self.page

    def _closed(self, *args):
        self.context = self.page = None

    def _route(self, route):
        request = route.request
        if request.is_navigation_request() and request.frame == self.page.main_frame:
            try:
                official_url(request.url)
            except ValueError:
                route.abort()
                return
        route.continue_()

    def _navigate(self, page, url):
        page.goto(official_url(url), wait_until="domcontentloaded", timeout=45000)
        official_url(page.url)  # Validate short-link redirects as well.
        page.bring_to_front()

    def _perform(self, playwright, action, config, task_id):
        if config.get("provider") == "qishui":
            if action in _QISHUI_WRITE_ACTIONS and not qishui_execution_allowed(config):
                return {"status": "execution_disabled", "verified": False,
                        "message": "汽水执行开关已关闭，未启动执行；刷新、只读复查和停止仍可使用。"}
            return _perform_qishui(config, action, payload=task_id if isinstance(task_id, dict) else None)
        is_share = "/share/microapp" in urlsplit(config["circle_url"]).path
        if action == "resolve" or (is_share and action in ("refresh", "checkin")):
            try:
                entry = resolve_share_url(config["circle_url"])
            except ValueError as exc:
                return {"status": "share_unavailable", "verified": False, "message": str(exc)}
            _save_share_snapshot(config, entry)
            if action in ("refresh", "checkin"):
                return _perform_http(config, entry, checkin=action == "checkin")
            return {"status": "client_miniapp_entry", "verified": False,
                    "message": f"已解析官方入口：{entry['app_name']} · {entry['circle_title']}。可刷新任务，通过官方 HTTP 接口核对圈子及签到状态。"}
        page = self._ensure_browser(playwright, config)
        if action == "login":
            self._navigate(page, "https://www.douyin.com/")
            return {"status": "manual_login", "verified": False,
                    "message": "请在圈子专用浏览器中完成抖音登录并核对账号，完成后打开圈子并刷新任务。登录态保留在本机圈子 profile。"}
        url = config["circle_url"]
        if action == "open-task":
            snapshot = _read_json(_snapshot_path(config), {})
            task = next((item for item in snapshot.get("tasks", []) if item.get("id") == task_id), None)
            if task and task.get("manual_url"):
                url = official_url(task["manual_url"])
        self._navigate(page, url)
        if action in ("open", "open-task"):
            return {"status": "opened", "verified": False,
                    "message": "已打开官方圈子入口；这不是任务直达页或完成确认。请本人在抖音客户端操作后刷新核对进度。"}
        page.wait_for_timeout(1200)
        snapshot = _inspect(page, config)
        if action == "refresh":
            _write_json(_snapshot_path(config), snapshot)
            count = snapshot["page"]["matched_tasks"]
            return {"status": "observed" if count else "web_unavailable", "verified": False,
                    "message": f"读取到 {count} 类任务的网页文字；状态仅为本次网页快照。" if count else "未找到圈子任务，可能仅客户端开放，请在抖音客户端核对。"}
        if action != "checkin":
            raise ValueError("不支持的任务操作")
        task = next(item for item in snapshot["tasks"] if item["id"] == "heat_checkin")
        if task["status"] == "网页显示已签到":
            _write_json(_snapshot_path(config), snapshot)
            return {"status": "already", "verified": True, "message": "官方圈子网页显示今日已签到。"}
        if not task["can_auto_checkin"]:
            _write_json(_snapshot_path(config), snapshot)
            return {"status": "manual_required", "verified": False,
                    "message": "没有唯一且明确免费的签到按钮，未执行点击。请在官方客户端/网页手动核对；不会执行礼物、钻石或灯牌任务。"}
        control = page.locator('button,a,[role="button"]').nth(task["button_index"])
        if not control.is_visible() or not control.is_enabled() or control.inner_text().strip() not in _SIGN_LABELS:
            return {"status": "manual_required", "verified": False, "message": "签到按钮已变化，未执行点击，请刷新后核对。"}
        control.click(timeout=10000)
        page.wait_for_timeout(1500)
        # Reload the official page to verify persisted state, not only a toast.
        self._navigate(page, config["circle_url"])
        page.wait_for_timeout(1200)
        after = _inspect(page, config)
        _write_json(_snapshot_path(config), after)
        checked = next(item for item in after["tasks"] if item["id"] == "heat_checkin")
        verified = checked["status"] == "网页显示已签到"
        return {"status": "success" if verified else "unconfirmed", "verified": verified,
                "message": "签到后刷新官方网页，已确认显示已签到。" if verified else "已点击免费签到，但刷新后未能确认已签到，不记为成功，请在官方页面核对。"}

    def run(self):
        global _BUSY, _LAST_RESULT, _LAST_RESULT_SCOPE
        playwright = None
        while True:
            action, config, task_id = self.jobs.get()
            try:
                is_share = "/share/microapp" in urlsplit(config["circle_url"]).path
                http_only = (config.get("provider") == "qishui" or action == "resolve"
                             or (is_share and action in ("refresh", "checkin")))
                if not http_only and playwright is None:
                    from playwright.sync_api import sync_playwright
                    playwright = sync_playwright().start()
                result = self._perform(playwright, action, config, task_id)
            except Exception as exc:
                result = {"status": "error", "verified": False,
                          "message": "圈子操作未完成，请检查官方入口、登录态和 HTTP 诊断。",
                          "error_type": type(exc).__name__}
            path = _snapshot_path(config)
            snapshot = _read_json(path, {})
            if isinstance(snapshot, dict):
                snapshot["last_result"] = result
                try:
                    _write_json(path, snapshot)
                except OSError:
                    result = {"status": "error", "verified": False,
                              "message": "结果未能保存到本机，请检查数据目录写入权限。"}
            with _LOCK:
                _LAST_RESULT = result
                _LAST_RESULT_SCOPE = path.name
                _BUSY = False
            self.jobs.task_done()


def start(action, task_id="", *, payload=None):
    global _WORKER, _BUSY, _LAST_RESULT, _LAST_RESULT_SCOPE
    if action not in ("login", "open", "refresh", "checkin", "open-task", "resolve", "import-capture",
                      "qishui-comment", "qishui-comment-recheck",
                      "qishui-share", "qishui-share-prepare", "qishui-share-recheck",
                      "qishui-share-action", "qishui-share-action-recheck",
                      "qishui-listen", "qishui-listen-recheck", "qishui-run"):
        raise ValueError("不支持的操作")
    config = _effective_config(load_config())
    if config.get("provider") == "qishui":
        if action in _QISHUI_WRITE_ACTIONS - {"qishui-run"} and config.get("qishui_execution_enabled") is not True:
            raise ValueError("汽水执行开关已关闭，请先开启；刷新和只读复查仍可使用。")
        if action not in {"refresh", "checkin", "import-capture", "qishui-comment", "qishui-comment-recheck",
                          "qishui-share", "qishui-share-prepare", "qishui-share-recheck",
                          "qishui-share-action", "qishui-share-action-recheck",
                          "qishui-listen", "qishui-listen-recheck", "qishui-run"}:
            raise ValueError("汽水模式使用独立 HTTP 会话，不使用抖音登录或浏览器。")
        if action == "checkin":
            from .circle_checkin import pin_config

            # The daily check-in entry stays open. A missing historical binding
            # is diagnosed by the worker instead of blocking the queue here.
            config = pin_config(config, required=False)
        elif action != "import-capture":
            if not config.get("qishui_session_file"):
                raise ValueError("请先保存本机汽水会话文件路径。")
            for field in ("qishui_artist_id", "qishui_anchor_uid"):
                if not re.fullmatch(r"\d{1,32}", config.get(field, "")):
                    raise ValueError("请保存有效的汽水歌手 ID 和主播 ID。")
            if action == "qishui-run":
                from .qishui_run import validate_run_request
                task_id = validate_run_request(payload)
            if action.startswith("qishui-comment"):
                from .qishui_jobs import validate_comment_request
                task_id = validate_comment_request(payload, recheck=action.endswith("-recheck"))
            if action.startswith("qishui-listen"):
                from .qishui_listening_jobs import validate_listening_request
                task_id = validate_listening_request(payload, recheck=action.endswith("-recheck"))
                if action == "qishui-listen" and not config.get("qishui_capture_file"):
                    raise ValueError("请先保存本机授权抓包路径；过期素材不能播放。")
            if action in {"qishui-share", "qishui-share-recheck"}:
                from .qishui_share_jobs import validate_share_request
                task_id = validate_share_request(payload, recheck=action.endswith("-recheck"))
            if action in {"qishui-share-action", "qishui-share-action-recheck"}:
                from .qishui_share_action_jobs import validate_share_action_request
                task_id = validate_share_action_request(payload, recheck=action.endswith("-recheck"))
        elif not config.get("qishui_capture_file"):
            raise ValueError("请先保存本地抓包 ZIP 路径。")
    elif action == "import-capture" or action.startswith(("qishui-comment", "qishui-share", "qishui-listen", "qishui-run")):
        raise ValueError("请先在设置中选择汽水任务来源。")
    elif action != "login" and not config["circle_url"]:
        raise ValueError("请先从抖音/趣追圈子分享入口复制官方圈子任务链接并保存；截图无法确定实际地址")
    if action == "open-task":
        task = _REFERENCE_BY_ID.get(task_id)
        if task is None:
            raise ValueError("未知任务")
        if task["kind"] == "paid":
            raise ValueError("钻石、礼物和灯牌任务不提供自动执行或消费入口")
    with _LOCK:
        if _BUSY:
            raise ValueError("已有任务操作正在进行，请稍后刷新状态")
        if action == "qishui-run":
            # Pressing Start is the explicit permission for this displayed
            # preset. Validate it first; background reads never open the switch.
            current = _effective_config(load_config())
            if any(current.get(key) != config.get(key) for key in
                   ("provider", "qishui_session_file", "qishui_artist_id",
                    "qishui_anchor_uid", "qishui_room_id", "_session_scope")):
                raise ValueError("登录或目标已变化，请刷新后重新开始。")
            set_qishui_execution_enabled(True)
            config["qishui_execution_enabled"] = True
        if config.get("provider") == "qishui" and action in _QISHUI_WRITE_ACTIONS and not qishui_execution_allowed(config):
            raise ValueError("汽水执行开关已关闭，未加入执行队列。")
        _BUSY = True
        _LAST_RESULT_SCOPE = _snapshot_path(config).name
        _LAST_RESULT = {"status": "running", "verified": False,
                        "message": ("正在导入本地抓包…" if action == "import-capture" else
                                    "正在核对今日任务并按预设执行评论、转发和静音听歌…"
                                    if action == "qishui-run" else
                                    "正在核对今日免费签到条件与圈子状态，绑定不可用时会说明原因…"
                                    if action == "checkin" and config.get("provider") == "qishui" else
                                    "正在只读复查官方听歌进度，不会重新播放或补报…" if action == "qishui-listen-recheck" else
                                    "正在核对授权素材并准备静音实际播放，可随时停止…" if action == "qishui-listen" else
                                    "正在只读复查分享动作的官方任务状态…" if action == "qishui-share-action-recheck" else
                                    "正在核对歌曲、记录分享动作并复查任务…" if action == "qishui-share-action" else
                                    "正在只读准备分享歌曲和接收会话…" if action == "qishui-share-prepare" else
                                    "正在只读复查分享任务…" if action == "qishui-share-recheck" else
                                    "正在核对并发送所选歌曲卡片…" if action == "qishui-share" else
                                    "正在只读复查评论…" if action == "qishui-comment-recheck" else
                                    "正在核对曲目、提交评论并复查…" if action == "qishui-comment" else
                                    "正在读取官方任务…")}
        if action == "qishui-run":
            _LAST_RESULT["run_job"] = {"request_id": task_id["request_id"],
                "status": "run_queued", "stage": "preflight",
                "observed_date": datetime.now(_SHANGHAI).date().isoformat(),
                "message": _LAST_RESULT["message"]}
        if _WORKER is None or not _WORKER.is_alive():
            _WORKER = BrowserWorker()
            _WORKER.start()
        _WORKER.jobs.put((action, copy.deepcopy(config), task_id))
    return {"ok": True, "started": True, "action": action}
