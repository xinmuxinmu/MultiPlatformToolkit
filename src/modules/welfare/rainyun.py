"""雨云每日签到与积分提现，支持新版 reward / cap_token 请求格式。

只提交用户已有的有效验证凭据，不运行挑战求解器或调用计费求解服务。
写入后分别回读签到状态与积分；写入结果未知时不自动重发。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import hashlib
import random
import threading
import time

import requests

NAME = "雨云"
GROUP = "签到"
DESCRIPTION = "雨云新版每日签到（积分或券）、有效 Cap 验证凭据提交与积分自动提现。"
ADS_REMOVED: list[str] = []
NOTES = [
    "API 密钥优先于账密，使用 x-api-key 接口；服务端仍可能要求验证。API 密钥模式不执行自动提现。",
    "新版签到支持 point（积分）或 ticket（券）。需要验证时，可填写自行完成验证后取得的有效 cap_token；不会自动求解挑战或调用计费服务。",
    "旧版验证码 API 配置继续保存，但不再自动请求。验证码凭据不会输出到日志；写入超时后只查询状态，不重放签到。",
    "签到操作按账号和服务端日期（缺失时用北京时间）保存本地记录；同日结果未确认时，重新运行也不会重复提交。",
    "签到完成以任务状态回读为准，余额变化单独记录；附件没有本次奖励金额回执或关联积分记录，积分奖励与券库存均保留未核验。",
    "自动提现默认按 60000 积分门槛执行，可在配置里关闭提现或调整积分数。",
    "提现已受理或响应未知时保留待确认，后续阻止重复申请；当前缺少同账号、金额及渠道的提现记录查询，积分扣减不会标成现金到账。",
]

FIELDS = [
    {"key": "api_key", "label": "API 密钥（填写后优先使用，不需要账密）", "type": "text", "secret": True, "default": "",
     "help": "雨云官网「账户设置 → API 密钥」创建后复制到这里；留空保存表示保持原内容。"},
    {"key": "accounts", "label": "账号（每行一个：备注#用户名#密码）", "type": "textarea", "secret": True, "default": "",
     "placeholder": "账号1#username#password", "help": "走账号密码登录时使用；两段时按 用户名#密码 解析；留空保存表示保持原内容。"},
    {"key": "sign_reward", "label": "签到奖励（point 积分 / ticket 券）", "type": "text", "default": "point"},
    {"key": "cap_token", "label": "有效 Cap 验证凭据（自行完成验证后填写）", "type": "text", "secret": True, "default": "",
     "help": "留空先尝试普通签到；凭据必须与当前账号匹配且未失效。不会请求计费求解接口。"},
    {"key": "withdraw_enable", "label": "达标后自动提现", "type": "bool", "default": True},
    {"key": "withdraw_points", "label": "提现积分（数字或 all）", "type": "text", "default": "60000"},
    {"key": "withdraw_min_points", "label": "最低提现门槛（all 模式）", "type": "int", "default": 60000},
    {"key": "withdraw_target", "label": "提现渠道", "type": "text", "default": "alipay"},
    {"key": "captcha_api_url", "label": "旧验证码 API 地址（仅保留配置）", "type": "text", "default": "https://mf.yinxiaoxing.dpdns.org"},
    {"key": "captcha_token", "label": "旧验证码服务 Token（仅保留配置）", "type": "text", "secret": True, "default": ""},
    {"key": "captcha_aid", "label": "旧验证码 aid（仅保留配置）", "type": "text", "default": "2039519451"},
    {"key": "captcha_method", "label": "旧求解方式（仅保留配置）", "type": "text", "default": "auto"},
    {"key": "captcha_ticket", "label": "旧版有效验证 ticket（选填）", "type": "text", "secret": True, "default": ""},
    {"key": "captcha_randstr", "label": "旧版有效验证 randstr（选填）", "type": "text", "secret": True, "default": ""},
]
DEFAULTS = {field["key"]: field.get("default", "") for field in FIELDS}

API_BASE = "https://api.v2.rainyun.com"
APP_URL = "https://app.rainyun.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36 Edg/147.0.0.0")
TIMEOUT = 20
CST = timezone(timedelta(hours=8))
_JOURNAL_LOCK = threading.Lock()
_ACCOUNT_LOCKS = {}
_EXPLICIT_REJECTIONS = {10001, 10004, 40003, 10012, 30002}


def _observe_date(signer, response):
    try:
        stamp = parsedate_to_datetime(response.headers.get("Date", ""))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        signer.server_day = stamp.astimezone(CST).date().isoformat()
    except (AttributeError, TypeError, ValueError, OverflowError):
        pass


def _task_day(signer):
    value = signer.__dict__.get("server_day")
    if not isinstance(value, str):
        session = signer.__dict__.get("sess")
        value = getattr(session, "server_day", "") if session is not None else ""
    if isinstance(value, str):
        try:
            return datetime.strptime(value, "%Y-%m-%d").date().isoformat()
        except ValueError:
            pass
    return datetime.now(CST).date().isoformat()


def _remember_account(signer, data):
    if isinstance(data, dict):
        for key in ("ID", "Id", "id", "UserID", "user_id"):
            value = data.get(key)
            if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
                signer.journal_identity = "user-id:" + str(value).strip()
                break


def _journal_key(signer, name=""):
    identity = signer.__dict__.get("journal_identity")
    if not isinstance(identity, str) or not identity:
        identity = "configured-account:" + str(name)
    return hashlib.sha256(identity.encode()).hexdigest()


class Journal:
    """Pending writes survive process exit; the file contains no credentials."""
    def __init__(self, signer, name=""):
        from .core import HOME
        self.key = _journal_key(signer, name)
        self.path = HOME / ("rainyun_" + self.key[:24] + ".json")
        with _JOURNAL_LOCK:
            self.lock = _ACCOUNT_LOCKS.setdefault(str(self.path.resolve()), threading.RLock())

    def read(self):
        from .core import _read_json
        if not self.path.exists():
            return {}
        data = _read_json(self.path)
        if not data or data.get("account") != self.key:
            raise RainyunError("雨云操作记录无法核验，已停止写入，请检查本地记录")
        return data

    def save(self, data):
        from .core import _write_json
        _write_json(self.path, {**data, "account": self.key})

    def sign(self, day):
        return (self.read().get("sign") or {}).get(day)

    def save_sign(self, day, value):
        data = self.read()
        signs = data.setdefault("sign", {})
        if value is None:
            signs.pop(day, None)
        else:
            signs[day] = value
        self.save(data)

    def pending_withdraw(self):
        return self.read().get("withdraw")

    def save_withdraw(self, value):
        data = self.read()
        if value is None:
            data.pop("withdraw", None)
        else:
            data["withdraw"] = value
        self.save(data)

def _reward(config: dict) -> str:
    value = str(config.get("sign_reward") or "point").strip().lower()
    if value not in {"point", "ticket"}:
        raise ValueError("签到奖励配置无效：只能填写 point 或 ticket")
    return value


def _signed(result: dict) -> bool:
    if result.get("code") != 200:
        raise RainyunError(f"签到状态查询失败：code={result.get('code')} {result.get('message') or ''}".strip())
    tasks = result.get("data")
    if isinstance(tasks, dict):
        tasks = tasks.get("tasks", tasks.get("list"))
    if not isinstance(tasks, list):
        raise RainyunError("签到状态响应缺少任务列表")
    for task in tasks:
        if isinstance(task, dict) and task.get("Name") == "每日签到":
            return task.get("Status") in (2, "2")
    raise RainyunError("签到状态响应缺少每日签到任务")


def parse_accounts(raw: str) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    for index, line in enumerate(str(raw or "").splitlines(), 1):
        text = line.strip()
        if not text:
            continue
        parts = [p.strip() for p in text.replace("｜", "#").split("#")]
        if len(parts) >= 3:
            out.append((parts[0] or f"账号{index}", parts[1], parts[2]))
        elif len(parts) == 2 and parts[0] and parts[1]:
            out.append((parts[0], parts[0], parts[1]))
    return out


class RainyunError(Exception):
    pass


class Session:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36 Edg/147.0.0.0",
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Origin": APP_URL,
            "Referer": APP_URL + "/",
            "Sec-Fetch-Site": "same-site",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
        })
        self.csrf_token = ""

    def _headers(self, extra_headers=None, with_csrf: bool = False) -> dict:
        h = dict(self.s.headers)
        if with_csrf and self.csrf_token:
            h["X-CSRF-Token"] = self.csrf_token
        if extra_headers:
            h.update(extra_headers)
        return h

    @staticmethod
    def _parse(r) -> dict:
        # 服务端出错时也会返回 JSON（如 HTTP 403 + code 10012、HTTP 400 + code 10004），
        # 先解析业务码，不能因为 HTTP 状态码直接抛异常而丢掉真正的错误信息。
        try:
            data = r.json()
        except ValueError:
            snippet = " ".join((r.text or "").split())[:200]
            reason = f" {r.reason}" if getattr(r, "reason", "") else ""
            raise RainyunError(f"HTTP {r.status_code}{reason}：{snippet or '响应不是 JSON'}") from None
        if not isinstance(data, dict):
            raise RainyunError(f"响应格式异常：{str(data)[:200]}")
        return data

    def get(self, path: str, params=None, extra_headers=None) -> dict:
        r = self.s.get(API_BASE + path, params=params, headers=self._headers(extra_headers), timeout=TIMEOUT)
        _observe_date(self, r)
        return self._parse(r)

    def post(self, path: str, data=None, extra_headers=None) -> dict:
        # 所有 POST 都带上 CSRF Token（写操作接口缺这个头会直接 403 / code 10012）
        r = self.s.post(API_BASE + path, json=data, headers=self._headers(extra_headers, with_csrf=True),
                        timeout=TIMEOUT)
        _observe_date(self, r)
        return self._parse(r)


class Signer:
    def __init__(self, username: str, password: str, log):
        self.username = username
        self.password = password
        self.log = log
        self.sess = Session()
        self.logged_in = False
        self.reward = "point"
        self.cap_token = ""
        self.write_unknown = False
        self.write_rejected = False
        self.journal_identity = "username:" + username.strip().casefold()

    def login(self) -> bool:
        result = self.sess.post("/user/login", data={"field": self.username, "password": self.password})
        code = result.get("code")
        if code == 200:
            self.logged_in = True
            return True
        if code in (10001, 10004):
            self.log("登录需要验证码，无法自动登录（请在雨云网页登录后稍后再试，或手动完成验证；推荐改用 API 密钥模式）")
            return False
        raise RainyunError(f"登录失败：code={code} {result.get('message', '')}")

    def fetch_csrf(self) -> bool:
        try:
            result = self.sess.get("/user/csrf")
        except Exception as exc:  # noqa: BLE001
            self.log(f"CSRF 请求异常：{exc}")
            return False
        token = str(result.get("data") or "")
        if result.get("code") == 200 and token:
            self.sess.csrf_token = token
            return True
        self.log(f"CSRF Token 获取失败：code={result.get('code')} {result.get('message', '')}".rstrip())
        return False

    def get_points(self) -> int:
        result = self.sess.get("/user/")
        if result.get("code") == 200:
            _remember_account(self, result.get("data"))
            return int((result.get("data") or {}).get("Points") or 0)
        raise RainyunError(f"积分查询失败：{result.get('message', '')}")

    def check_sign_status(self) -> bool:
        return _signed(self.sess.get("/user/reward/tasks"))

    def do_checkin(self) -> tuple[bool, str]:
        self.write_unknown, self.write_rejected = False, False
        if not self.fetch_csrf():
            self.write_rejected = True  # no sign-in request was sent
            return False, "CSRF Token 获取失败，无法签到"
        payload = {"task_name": "每日签到", "reward": self.reward}
        if self.cap_token:
            payload["cap_token"] = self.cap_token
        try:
            result = self.sess.post("/user/reward/tasks", data=payload)
        except Exception as exc:  # noqa: BLE001
            self.write_unknown = True
            return False, f"签到结果待确认：{type(exc).__name__}，仅查询状态，不自动重试"
        code = result.get("code")
        self.write_rejected = code in _EXPLICIT_REJECTIONS
        self.write_unknown = code != 200 and not self.write_rejected
        msg = str(result.get("message") or "")
        if code == 200:
            return True, "签到成功"
        if code in (10001, 10004, 40003):
            return False, "需要验证码"
        if code == 10012:
            return False, f"CSRF Token 校验失败：{msg or '请稍后重试'}"
        if code == 30002:
            return False, "登录已失效"
        return False, f"签到失败：code={code} {msg}".strip()

    def solve_captcha(self, config: dict) -> tuple[str, str] | None:
        """兼容旧调用名称，只读取用户提供的有效凭据，不执行求解。"""
        ticket = str(config.get("captcha_ticket") or "").strip()
        randstr = str(config.get("captcha_randstr") or "").strip()
        if ticket and randstr:
            return ticket, randstr
        self.log("需要有效验证凭据，请自行完成验证后填写 cap_token；不调用验证码求解服务")
        return None

    def sign_with_captcha(self, config: dict) -> tuple[bool, str]:
        self.write_unknown, self.write_rejected = False, False
        solved = self.solve_captcha(config)
        if not solved:
            self.write_rejected = True
            return False, "需要验证码，请提供有效 cap_token"
        ticket, randstr = solved
        if not self.fetch_csrf():
            self.write_rejected = True
            return False, "CSRF Token 获取失败，无法签到"
        payload = {"task_name": "每日签到", "reward": self.reward, "verifyCode": "", "vticket": ticket, "vrandstr": randstr}
        try:
            result = self.sess.post("/user/reward/tasks", data=payload)
        except Exception as exc:  # noqa: BLE001
            self.write_unknown = True
            return False, f"签到结果待确认：{type(exc).__name__}，仅查询状态，不自动重试"
        code = result.get("code")
        self.write_rejected = code in _EXPLICIT_REJECTIONS
        self.write_unknown = code != 200 and not self.write_rejected
        if code == 200:
            return True, "签到成功（验证码已通过）"
        if code in (10004, 40003):
            return False, "签到失败：验证码校验未通过"
        return False, f"签到失败：code={code} {result.get('message') or ''}".strip()

    def withdraw(self, config: dict) -> tuple[bool, int, str]:
        self.withdraw_details = {"withdraw_verified": False, "withdraw_pending": False,
                                 "withdraw_deduction_verified": False}
        points = self.get_points()
        journal = Journal(self)
        with journal.lock:
            previous = journal.pending_withdraw()
            if previous:
                self.withdraw_details.update(withdraw_pending=True, withdraw_points_after=points,
                    withdraw_deduction_verified=previous.get("points_before", points) - points >= previous["points"])
                return False, previous["points"], (
                    f"已有 {previous['points']} 积分到 {previous['target']} 的提现待确认；"
                    "缺少同账号、金额与渠道的提现记录核验，已阻止重复提现；积分扣减不能证明现金到账")
            return self._withdraw_guarded(config, points, journal)

    def _withdraw_guarded(self, config, points, journal):
        raw = str(config.get("withdraw_points") or "60000").strip().lower()
        min_points = int(config.get("withdraw_min_points") or 60000)
        target = str(config.get("withdraw_target") or "alipay")
        if raw == "all":
            if points < min_points:
                return False, 0, f"当前积分 {points} 未达到最低提现门槛 {min_points}，跳过提现"
            amount = points
        else:
            try:
                amount = int(raw)
            except ValueError:
                return False, 0, f"提现积分配置无效：{config.get('withdraw_points')}"
            if amount <= 0:
                return False, 0, "提现积分配置无效（必须大于 0）"
            if points < amount:
                return False, 0, f"当前积分 {points} 未达到提现积分 {amount}，跳过提现"
        if not self.fetch_csrf():
            return False, 0, "CSRF Token 获取失败，未提交提现"
        guard = {"day": _task_day(self), "points": amount, "target": target,
                 "points_before": points, "created_at": datetime.now(CST).isoformat()}
        journal.save_withdraw(guard)
        try:
            result = self.sess.post("/user/reward/withdraw", data={"points": amount, "target": target},
                                    extra_headers={"X-CSRF-Token": self.sess.csrf_token})
        except Exception:  # noqa: BLE001 - the request may have reached the server
            result = {}
        code = result.get("code") if isinstance(result, dict) else None
        rejected = isinstance(code, int) and not isinstance(code, bool) and code in _EXPLICIT_REJECTIONS
        accepted = code == 200
        if rejected:
            journal.save_withdraw(None)
            return False, 0, f"提现被明确拒绝：code={code}"
        self.withdraw_details["withdraw_pending"] = True
        self.withdraw_details["withdraw_unknown"] = not accepted
        guard["accepted"] = accepted
        try:
            after = self.get_points()
            self.withdraw_details.update(withdraw_points_after=after,
                                         withdraw_deduction_verified=points - after >= amount)
            guard["points_last"] = after
        except Exception:  # noqa: BLE001
            pass
        journal.save_withdraw(guard)
        # No withdrawal-record query is established by the supplied protocol.
        # A balance reduction cannot prove that this target received cash.
        message = f"已申请提现 {amount} 积分到 {target}" if accepted else "提现结果待确认"
        return accepted, amount, message + "；同账号、金额与渠道的提现记录及到账尚未核验，保留待确认且不重复提交"


class ApiKeySigner:
    """雨云官方 OpenAPI（请求头 x-api-key）：不登录、不带 Cookie / CSRF。"""

    def __init__(self, api_key: str, log):
        self.log = log
        self.s = requests.Session()
        self.reward = "point"
        self.cap_token = ""
        self.write_unknown = False
        self.write_rejected = False
        self.journal_identity = "api-key:" + hashlib.sha256(api_key.encode()).hexdigest()
        self.s.headers.update({
            "x-api-key": api_key,
            "User-Agent": UA,
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
        })

    def _request(self, method: str, path: str, data=None) -> dict:
        r = self.s.request(method, API_BASE + path, json=data, timeout=TIMEOUT)
        _observe_date(self, r)
        return Session._parse(r)

    def get_points(self) -> int:
        result = self._request("GET", "/user/")
        if result.get("code") == 200:
            _remember_account(self, result.get("data"))
            return int((result.get("data") or {}).get("Points") or 0)
        raise RainyunError(f"积分查询失败：{result.get('message', '')}")

    def check_sign_status(self) -> bool:
        return _signed(self._request("GET", "/user/reward/tasks"))

    def do_checkin(self) -> tuple[bool, str]:
        self.write_unknown, self.write_rejected = False, False
        payload = {"task_name": "每日签到", "reward": self.reward}
        if self.cap_token:
            payload["cap_token"] = self.cap_token
        try:
            result = self._request("POST", "/user/reward/tasks", payload)
        except Exception as exc:  # noqa: BLE001
            self.write_unknown = True
            return False, f"签到结果待确认：{type(exc).__name__}，仅查询状态，不自动重试"
        code = result.get("code")
        self.write_rejected = code in _EXPLICIT_REJECTIONS
        self.write_unknown = code != 200 and not self.write_rejected
        msg = str(result.get("message") or "")
        if code == 200:
            return True, "签到成功"
        if code in (10001, 10004, 40003):
            return False, f"需要人机验证（API 密钥未豁免验证码：{msg or '验证码校验失败'}）"
        return False, f"签到失败：code={code} {msg}".strip()


def _sign_flow(name: str, signer, config: dict, log) -> dict:
    row = {"name": name, "ok": False, "login_ok": True, "sign_ok": False,
           "sign_verified": False, "write_unknown": False, "points": None,
           "reward_verified": False, "reward_points_confirmed": 0, "points_delta": None,
           "withdraw_ok": False, "withdraw_amount": 0, "withdraw_verified": False}
    signer.reward = _reward(config)
    signer.cap_token = str(config.get("cap_token") or "").strip()
    row["reward"] = signer.reward
    try:
        points_before = signer.get_points()
        row["points"] = row["points_before"] = points_before
        already_signed = signer.check_sign_status()
    except Exception as exc:  # noqa: BLE001
        row["message"] = row["sign_message"] = f"签到前查询失败，未提交签到：{exc}"
        log(f"[{name}] {row['message']}")
        return row
    journal = Journal(signer, name)
    with journal.lock:
        return _sign_flow_guarded(name, signer, config, log, row, points_before, already_signed, journal)


def _sign_flow_guarded(name, signer, config, log, row, points_before, already_signed, journal):
    day = _task_day(signer)
    previous = journal.sign(day)
    if already_signed:
        if previous and previous.get("state") == "pending":
            journal.save_sign(day, {**previous, "state": "confirmed"})
        row.update(ok=True, sign_ok=True, sign_verified=True, signed_today=True, sign_message="今日已签到")
    elif previous:
        # The same account/day has already submitted a write. Today's false
        # status alone cannot establish that an earlier timed-out write failed.
        row.update(sign_verified=True, signed_today=False, sign_pending=True, write_unknown=True,
                   sign_message="本任务日已有签到操作记录，回读尚未确认完成，已阻止重复提交")
    else:
        guard = {"state": "pending", "day": day, "reward": signer.reward,
                 "points_before": points_before, "created_at": datetime.now(CST).isoformat()}
        journal.save_sign(day, guard)  # durable before any sign-in POST
        try:
            accepted, message = signer.do_checkin()
            # A known challenge rejection has no side effect; changing the
            # supplied credential is safe while keeping this same guard.
            if (not accepted and message == "需要验证码" and not signer.cap_token
                    and not signer.write_unknown and callable(getattr(signer, "sign_with_captcha", None))
                    and config.get("captcha_ticket") and config.get("captcha_randstr")):
                accepted, message = signer.sign_with_captcha(config)
        except Exception as exc:  # noqa: BLE001
            signer.write_unknown = True
            accepted, message = False, f"签到结果待确认：{type(exc).__name__}，未重复提交"
        row["sign_accepted"] = accepted
        row["write_unknown"] = bool(signer.write_unknown)
        row["sign_message"] = message
        try:
            signed = signer.check_sign_status()
            same_day = _task_day(signer) == day
            row.update(sign_verified=True, signed_today=signed, sign_ok=signed and same_day, ok=signed and same_day)
            if signed and same_day:
                journal.save_sign(day, {**guard, "state": "confirmed"})
                row["sign_message"] = "签到成功" if accepted else "签到状态已确认完成"
            elif accepted:
                row["sign_message"] = "签到请求已受理，回读仍未完成，未重复提交"
        except Exception as exc:  # noqa: BLE001
            row["sign_message"] = message + f"；签到状态回读失败，结果待确认：{type(exc).__name__}"
        if not row["sign_ok"]:
            if signer.__dict__.get("write_rejected") is True:
                journal.save_sign(day, None)
            else:
                row["sign_pending"] = True
        try:
            points = signer.get_points()
            row["points"] = row["points_after_sign"] = points
            row["points_delta"] = points - points_before
            # The supplied protocol only exposes a total balance and a task
            # status. Its fixed 500-point comment is not a per-claim receipt.
            # Without a same-claim award amount/ledger record, unrelated credit
            # changes must not be counted as a verified sign-in reward.
            row["reward_message"] = (
                f"积分余额变化 {row['points_delta']:+d}；缺少本次签到精确奖励金额回执或关联积分记录，奖励到账尚未核验")
        except Exception as exc:  # noqa: BLE001
            row["reward_message"] = f"积分回读失败，保留最近确认积分 {row['points']}：{type(exc).__name__}"
        if signer.reward == "ticket":
            row["reward_message"] = "券奖励库存尚未核验"
    row["message"] = row["sign_message"]
    log(f"[{name}] {row['sign_message']}")
    if row.get("reward_message"):
        log(f"[{name}] {row['reward_message']}")
    return row


def _run_api_key(api_key: str, config: dict, log) -> dict:
    name = "API密钥"
    log(f"[{name}] 使用雨云 API 密钥签到…")
    row = _sign_flow(name, ApiKeySigner(api_key, log), config, log)
    message = "API 密钥模式不执行自动提现，请在雨云网页端操作"
    row["withdraw_message"] = message
    row["message"] += "；" + message
    log(f"[{name}] {message}")
    return row


def _run_one(name: str, username: str, password: str, config: dict, log) -> dict:
    signer = Signer(username, password, log)
    log(f"[{name}] 登录…")
    try:
        if not signer.login():
            return {"name": name, "ok": False, "login_ok": False, "sign_ok": False, "points": None,
                    "message": "登录需要验证码", "error": "登录失败（需要验证码）"}
    except Exception as exc:  # noqa: BLE001
        return {"name": name, "ok": False, "login_ok": False, "sign_ok": False, "points": None,
                "message": f"登录失败：{exc}", "error": str(exc)}
    log(f"[{name}] 登录成功")
    row = _sign_flow(name, signer, config, log)
    if config.get("withdraw_enable", True):
        try:
            if row.get("sign_pending"):
                row["withdraw_message"] = "签到操作仍待确认，暂不提交提现"
            else:
                ok, amount, message = signer.withdraw(config)
                row.update(withdraw_ok=ok, withdraw_amount=amount, withdraw_message=message,
                           **signer.withdraw_details)
                if "withdraw_points_after" in row:
                    row["points"] = row["withdraw_points_after"]
        except Exception as exc:  # noqa: BLE001
            row["withdraw_message"] = f"提现结果待确认：{type(exc).__name__}，未自动重试"
        log(f"[{name}] {row['withdraw_message']}")
        row["message"] += "；" + row["withdraw_message"]
    return row


def run(config: dict, log) -> dict:
    try:
        _reward(config)
    except ValueError as exc:
        return {"ok": False, "summary": "签到奖励配置无效", "error": str(exc), "accounts": []}
    api_key = str(config.get("api_key") or "").strip()
    if api_key:
        results = [_run_api_key(api_key, config, log)]
        ok_count = sum(1 for row in results if row.get("ok"))
        return {"ok": ok_count > 0, "summary": f"{ok_count}/{len(results)} 个账号签到成功", "accounts": results}
    accounts = parse_accounts(config.get("accounts", ""))
    if not accounts:
        return {"ok": False, "summary": "未配置账号", "error": "请填写雨云 API 密钥，或填写账号（备注#用户名#密码，每行一个）", "accounts": []}
    log(f"共 {len(accounts)} 个账号")
    results = []
    for index, (name, username, password) in enumerate(accounts, 1):
        if index > 1:
            time.sleep(random.uniform(5, 10))
        results.append(_run_one(name, username, password, config, log))
    ok_count = sum(1 for row in results if row.get("ok"))
    return {"ok": ok_count > 0, "summary": f"{ok_count}/{len(results)} 个账号签到成功", "accounts": results}


def status(config: dict, log) -> dict:
    api_key = str(config.get("api_key") or "").strip()
    if api_key:
        signer = ApiKeySigner(api_key, log)
        try:
            points = signer.get_points()
            signed = signer.check_sign_status()
            log(f"[API密钥] 积分 {points}，今日{'已签' if signed else '未签'}")
            return {"accounts": [{"name": "API密钥", "ok": True, "signed_today": signed, "points": points}]}
        except Exception as exc:  # noqa: BLE001
            log(f"[API密钥] 查询失败：{exc}")
            return {"accounts": [{"name": "API密钥", "ok": False, "message": str(exc)}]}
    accounts = parse_accounts(config.get("accounts", ""))
    if not accounts:
        raise ValueError("未配置账号")
    rows = []
    for name, username, password in accounts:
        signer = Signer(username, password, log)
        try:
            if not signer.login():
                rows.append({"name": name, "ok": False, "message": "登录需要验证码"})
                log(f"[{name}] 登录需要验证码")
                continue
            points = signer.get_points()
            signed = signer.check_sign_status()
            rows.append({"name": name, "ok": True, "signed_today": signed, "points": points})
            log(f"[{name}] 积分 {points}，今日{'已签' if signed else '未签'}")
        except Exception as exc:  # noqa: BLE001
            rows.append({"name": name, "ok": False, "message": str(exc)})
            log(f"[{name}] 查询失败：{exc}")
    return {"accounts": rows}
