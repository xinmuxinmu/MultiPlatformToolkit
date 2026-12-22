"""雨云（rainyun）每日签到 + 自动提现。

两种模式：
- API 密钥模式（推荐）：配置「API 密钥」后走雨云官方 OpenAPI（请求头 x-api-key），
  不登录、不需 CSRF 与验证码，也不执行自动提现。
- 账号密码模式：登录 → /user/csrf → /user/reward/tasks 查状态 → 直接签到 → 需要验证码时
  调用配置的人机验证求解 API（/solve）拿 vticket / vrandstr 再签 → 按积分门槛提现。
  站点对登录/签到可能要求人机验证；未配置求解 Token 时如实报告「需要验证码」。
原脚本内嵌的本地 OpenCV / mini-racer 验证码求解器未移植（体积与依赖过重）。无广告逻辑。
"""
from __future__ import annotations

import random
import time
from urllib.parse import urlparse

import requests
import urllib3

NAME = "雨云"
GROUP = "签到"
DESCRIPTION = "雨云每日签到（支持官方 API 密钥或账密 + 人机验证求解 API）与积分自动提现。"
ADS_REMOVED: list[str] = []
NOTES = [
    "推荐填「API 密钥」：雨云账户设置 → API 密钥 创建后粘贴到这里，走官方 x-api-key 接口签到，不需要账密、CSRF 和验证码；API 密钥模式不执行自动提现。",
    "账号密码模式：直接签到不需要验证码；站点要求人机验证时，会调用配置的验证码求解 API（POST {url}/solve）。雨云也可能对账密登录本身要求验证码。",
    "原脚本的本地 OpenCV 图形库求解未移植：不填求解 Token 时，遇验证码会如实报告「需要验证码」，不会假装签到成功。",
    "自动提现默认按 60000 积分门槛执行，可在配置里关闭提现或调整积分数。",
]

FIELDS = [
    {"key": "api_key", "label": "API 密钥（推荐，填写后优先使用，不需要账密与验证码）", "type": "text", "secret": True, "default": "",
     "help": "雨云官网「账户设置 → API 密钥」创建后复制到这里；留空保存表示保持原内容。"},
    {"key": "accounts", "label": "账号（每行一个：备注#用户名#密码）", "type": "textarea", "secret": True, "default": "",
     "placeholder": "账号1#username#password", "help": "走账号密码登录时使用；两段时按 用户名#密码 解析；留空保存表示保持原内容。"},
    {"key": "withdraw_enable", "label": "达标后自动提现", "type": "bool", "default": True},
    {"key": "withdraw_points", "label": "提现积分（数字或 all）", "type": "text", "default": "60000"},
    {"key": "withdraw_min_points", "label": "最低提现门槛（all 模式）", "type": "int", "default": 60000},
    {"key": "withdraw_target", "label": "提现渠道", "type": "text", "default": "alipay"},
    {"key": "captcha_api_url", "label": "验证码求解 API 地址", "type": "text", "default": "https://mf.yinxiaoxing.dpdns.org"},
    {"key": "captcha_token", "label": "验证码求解 Token", "type": "text", "secret": True, "default": ""},
    {"key": "captcha_aid", "label": "验证码 aid", "type": "text", "default": "2039519451"},
    {"key": "captcha_method", "label": "求解方式（auto/ocr…）", "type": "text", "default": "auto"},
]
DEFAULTS = {field["key"]: field.get("default", "") for field in FIELDS}

API_BASE = "https://api.v2.rainyun.com"
APP_URL = "https://app.rainyun.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36 Edg/147.0.0.0")
TIMEOUT = 20

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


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
        self.s.verify = False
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
        return self._parse(r)

    def post(self, path: str, data=None, extra_headers=None) -> dict:
        # 所有 POST 都带上 CSRF Token（写操作接口缺这个头会直接 403 / code 10012）
        r = self.s.post(API_BASE + path, json=data, headers=self._headers(extra_headers, with_csrf=True),
                        timeout=TIMEOUT)
        return self._parse(r)


class Signer:
    def __init__(self, username: str, password: str, log):
        self.username = username
        self.password = password
        self.log = log
        self.sess = Session()
        self.logged_in = False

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
            return int((result.get("data") or {}).get("Points") or 0)
        raise RainyunError(f"积分查询失败：{result.get('message', '')}")

    def check_sign_status(self) -> bool:
        result = self.sess.get("/user/reward/tasks")
        for task in result.get("data") or []:
            if isinstance(task, dict) and task.get("Name") == "每日签到" and task.get("Status") == 2:
                return True
        return False

    def do_checkin(self) -> tuple[bool, str]:
        if not self.fetch_csrf():
            return False, "CSRF Token 获取失败，无法签到"
        payload = {"task_name": "每日签到", "verifyCode": "", "vticket": "", "vrandstr": ""}
        try:
            result = self.sess.post("/user/reward/tasks", data=payload)
        except Exception as exc:  # noqa: BLE001
            return False, f"签到请求异常：{exc}"
        code = result.get("code")
        msg = str(result.get("message") or "")
        if code == 200:
            return True, "签到成功"
        if code == 10004:
            return False, "需要验证码"
        if code == 10012:
            return False, f"CSRF Token 校验失败：{msg or '请稍后重试'}"
        if code == 30002:
            return False, "登录已失效"
        return False, f"签到失败：code={code} {msg}".strip()

    def solve_captcha(self, config: dict) -> tuple[str, str] | None:
        base = str(config.get("captcha_api_url") or "").strip().rstrip("/")
        token = str(config.get("captcha_token") or "").strip()
        if not base or not token:
            self.log("未配置验证码求解 API / Token，无法自动过验证")
            return None
        cookies = {c.name: c.value for c in self.sess.s.cookies}
        self.log(f"调用验证码求解 API：{base}")
        try:
            resp = requests.post(
                f"{base}/solve",
                params={"token": token},
                headers={"Authorization": f"Bearer {token}"},
                json={"token": token, "api_token": token, "cookies": cookies,
                      "aid": str(config.get("captcha_aid") or ""),
                      "method": str(config.get("captcha_method") or "auto")},
                timeout=180,
            ).json()
        except Exception as exc:  # noqa: BLE001
            self.log(f"验证码求解 API 调用异常：{exc}")
            return None
        if not resp.get("success"):
            self.log(f"验证码求解失败：{resp.get('error', '')}")
            return None
        ticket, randstr = str(resp.get("ticket") or ""), str(resp.get("randstr") or "")
        if not ticket:
            self.log("验证码求解响应缺少 ticket")
            return None
        self.log(f"验证码求解成功：ticket={ticket[:20]}... randstr={randstr}")
        return ticket, randstr

    def sign_with_captcha(self, config: dict) -> tuple[bool, str]:
        solved = self.solve_captcha(config)
        if not solved:
            return False, "需要验证码，自动求解失败"
        ticket, randstr = solved
        if not self.fetch_csrf():
            return False, "CSRF Token 获取失败，无法签到"
        time.sleep(random.uniform(5, 8))  # 与脚本一致：求解后稍等，避免行为异常
        payload = {"task_name": "每日签到", "verifyCode": "", "vticket": ticket, "vrandstr": randstr}
        try:
            result = self.sess.post("/user/reward/tasks", data=payload)
        except Exception as exc:  # noqa: BLE001
            return False, f"签到请求异常：{exc}"
        code = result.get("code")
        if code == 200:
            return True, "签到成功（验证码已通过）"
        if code == 10004:
            return False, "签到失败：验证码校验未通过"
        return False, f"签到失败：code={code} {result.get('message') or ''}".strip()

    def withdraw(self, config: dict) -> tuple[bool, int, str]:
        points = self.get_points()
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
            self.log("CSRF Token 获取失败，仍尝试提现")
        result = self.sess.post("/user/reward/withdraw", data={"points": amount, "target": target},
                                extra_headers={"X-CSRF-Token": self.sess.csrf_token})
        if result.get("code") == 200:
            return True, amount, f"已申请提现 {amount} 积分到 {target}"
        return False, 0, f"提现失败：{result.get('message', '未知错误')}"


class ApiKeySigner:
    """雨云官方 OpenAPI（请求头 x-api-key）：不登录、不带 Cookie / CSRF。"""

    def __init__(self, api_key: str, log):
        self.log = log
        self.s = requests.Session()
        self.s.verify = False
        self.s.headers.update({
            "x-api-key": api_key,
            "User-Agent": UA,
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
        })

    def _request(self, method: str, path: str, data=None) -> dict:
        r = self.s.request(method, API_BASE + path, json=data, timeout=TIMEOUT)
        return Session._parse(r)

    def get_points(self) -> int:
        result = self._request("GET", "/user/")
        if result.get("code") == 200:
            return int((result.get("data") or {}).get("Points") or 0)
        raise RainyunError(f"积分查询失败：{result.get('message', '')}")

    def check_sign_status(self) -> bool:
        result = self._request("GET", "/user/reward/tasks")
        for task in result.get("data") or []:
            if isinstance(task, dict) and task.get("Name") == "每日签到" and task.get("Status") == 2:
                return True
        return False

    def do_checkin(self) -> tuple[bool, str]:
        result = self._request("POST", "/user/reward/tasks", {"task_name": "每日签到"})
        code = result.get("code")
        msg = str(result.get("message") or "")
        if code == 200:
            return True, "签到成功"
        if code == 10004:
            return False, f"需要人机验证（API 密钥未豁免验证码：{msg or '验证码校验失败'}）"
        return False, f"签到失败：code={code} {msg}".strip()


def _run_api_key(api_key: str, config: dict, log) -> dict:
    name = "API密钥"
    signer = ApiKeySigner(api_key, log)
    try:
        log(f"[{name}] 使用雨云 API 密钥签到…")
        points = signer.get_points()
        log(f"[{name}] 当前积分 {points}")
        if signer.check_sign_status():
            log(f"[{name}] 今日已签到")
            sign_ok, sign_msg = True, "今日已签到"
        else:
            sign_ok, sign_msg = signer.do_checkin()
            log(f"[{name}] 签到结果：{sign_msg}")
        try:
            points = signer.get_points()
        except Exception:  # noqa: BLE001
            pass
        withdraw_msg = "API 密钥模式不执行自动提现，请在雨云网页端操作"
        log(f"[{name}] {withdraw_msg}")
        return {"name": name, "ok": sign_ok, "login_ok": True, "sign_ok": sign_ok, "points": points,
                "sign_message": sign_msg, "withdraw_ok": False, "withdraw_amount": 0,
                "withdraw_message": withdraw_msg,
                "message": sign_msg + "；" + withdraw_msg}
    except Exception as exc:  # noqa: BLE001
        log(f"[{name}] 执行异常：{exc}")
        return {"name": name, "ok": False, "login_ok": True, "sign_ok": False, "points": 0,
                "message": str(exc), "error": str(exc)}


def _run_one(name: str, username: str, password: str, config: dict, log) -> dict:
    signer = Signer(username, password, log)
    log(f"[{name}] 登录…")
    if not signer.login():
        return {"name": name, "ok": False, "login_ok": False, "sign_ok": False, "points": 0,
                "message": "登录需要验证码", "error": "登录失败（需要验证码）"}
    log(f"[{name}] 登录成功")
    try:
        points = signer.get_points()
        log(f"[{name}] 当前积分 {points}")
        if signer.check_sign_status():
            log(f"[{name}] 今日已签到")
            sign_ok, sign_msg = True, "今日已签到"
        else:
            time.sleep(random.uniform(1, 3))
            ok, msg = signer.do_checkin()
            if not ok and "验证码" in msg:
                log(f"[{name}] {msg}，尝试自动求解")
                ok, msg = signer.sign_with_captcha(config)
            sign_ok, sign_msg = ok, msg
            log(f"[{name}] 签到结果：{sign_msg}")
        points = signer.get_points()
        withdraw_ok, amount, withdraw_msg = False, 0, ""
        if config.get("withdraw_enable", True):
            try:
                withdraw_ok, amount, withdraw_msg = signer.withdraw(config)
                log(f"[{name}] {withdraw_msg}")
                if withdraw_ok:
                    points = signer.get_points()
            except Exception as exc:  # noqa: BLE001
                withdraw_msg = f"提现异常：{exc}"
                log(f"[{name}] {withdraw_msg}")
        return {"name": name, "ok": sign_ok, "login_ok": True, "sign_ok": sign_ok, "points": points,
                "sign_message": sign_msg, "withdraw_ok": withdraw_ok, "withdraw_amount": amount,
                "withdraw_message": withdraw_msg,
                "message": sign_msg + ("；" + withdraw_msg if withdraw_msg else "")}
    except Exception as exc:  # noqa: BLE001
        log(f"[{name}] 执行异常：{exc}")
        return {"name": name, "ok": False, "login_ok": True, "sign_ok": False, "points": 0,
                "message": str(exc), "error": str(exc)}


def run(config: dict, log) -> dict:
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