"""GPT 中转站（gpt.api456.me）每日自动签到领取公益算力。

移植自《gpt中转站每日自动签到白嫖50算力.py》：
POST /api/user/login → GET /api/portal/summary → POST /api/portal/daily-public-quota/claim。
无广告逻辑。
"""
from __future__ import annotations

import json
import time

import requests

NAME = "GPT 中转站"
GROUP = "签到"
DESCRIPTION = "gpt.api456.me 每日签到领取公益额度（50 算力），已签到自动跳过。"
ADS_REMOVED: list[str] = []
NOTES = ["账号格式：username----password（也支持 & / :: 分隔或 JSON 数组）。"]

FIELDS = [
    {"key": "base_url", "label": "站点地址", "type": "text", "default": "https://gpt.api456.me"},
    {"key": "accounts", "label": "账号（每行一个）", "type": "textarea", "secret": True, "default": "",
     "placeholder": "username----password", "help": "留空保存表示保持已保存的内容不变。"},
    {"key": "gap_seconds", "label": "账号间隔（秒）", "type": "int", "default": 5},
]
DEFAULTS = {field["key"]: field.get("default", "") for field in FIELDS}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36",
    "Accept": "*/*",
    "Content-Type": "application/json",
    "Origin": "https://gpt.api456.me",
    "Referer": "https://gpt.api456.me/dashboarda/",
    "sec-ch-ua-platform": '"Windows"',
    "sec-ch-ua": '"Not A(Brand";v="8", "Chromium";v="132", "Google Chrome";v="132"',
    "sec-ch-ua-mobile": "?0",
    "Accept-Language": "zh-CN,zh;q=0.9",
}


def parse_accounts(raw: str) -> list[dict]:
    text = str(raw or "").strip()
    if not text:
        return []
    accounts: list[dict] = []
    if text.startswith("[") or text.startswith("{"):
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                data = [data]
            for item in data:
                if not isinstance(item, dict):
                    continue
                accounts.append({
                    "username": str(item.get("username", "")).strip(),
                    "password": str(item.get("password", "")).strip(),
                    "base_url": str(item.get("base_url") or "https://gpt.api456.me").strip().rstrip("/"),
                    "name": str(item.get("name", "")).strip(),
                })
            return accounts
        except Exception:
            pass
    for index, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        for sep in ("----", "::", "&"):
            if sep in line:
                username, password = line.split(sep, 1)
                accounts.append({"username": username.strip(), "password": password.strip(),
                                 "base_url": "https://gpt.api456.me", "name": f"账号{index}"})
                break
    return accounts


class Client:
    def __init__(self, username: str, password: str, base_url: str = "https://gpt.api456.me", name: str = ""):
        self.username = username
        self.password = password
        self.base_url = (base_url or "https://gpt.api456.me").rstrip("/")
        self.name = name or username
        self.session = requests.Session()
        self.session.headers.update(HEADERS)
        self.user_id = ""

    def _api(self, path: str, method: str = "GET", **kwargs):
        return self.session.request(method, self.base_url + path, timeout=30, **kwargs)

    def login(self) -> tuple[bool, str]:
        try:
            data = self._api("/api/user/login", method="POST",
                             json={"username": self.username, "password": self.password}).json()
        except Exception as exc:  # noqa: BLE001
            return False, f"登录异常：{exc}"
        if not data.get("success"):
            return False, f"登录失败：{data.get('message', '未知错误')}"
        user = data.get("data") or {}
        self.user_id = str(user.get("id", ""))
        self.session.headers["new-api-user"] = self.user_id
        return True, f"登录成功（uid={self.user_id}, group={user.get('group')}）"

    def summary(self) -> dict | None:
        try:
            data = self._api("/api/portal/summary", method="GET").json()
        except Exception:
            return None
        if not data.get("success"):
            return None
        d = data.get("data") or {}
        daily = d.get("daily_public_quota") or {}
        quota = d.get("quota") or {}
        user = d.get("user") or {}
        return {
            "claimed": bool(daily.get("claimed", False)),
            "claimable_cp": daily.get("claimable_compute_points", 0),
            "daily_cp": daily.get("daily_compute_points", 0),
            "remaining_cp": daily.get("quota_remaining_compute_points", 0),
            "date": daily.get("date", ""),
            "balance_cp": quota.get("display", 0),
            "used_cp": quota.get("used_display", 0),
            "username": user.get("username", ""),
            "email": user.get("email", ""),
        }

    def claim(self) -> tuple[dict | None, str]:
        try:
            data = self._api("/api/portal/daily-public-quota/claim", method="POST").json()
        except Exception as exc:  # noqa: BLE001
            return None, f"签到异常：{exc}"
        if not data.get("success"):
            return None, f"签到失败：{data.get('message', '未知错误')}"
        d = data.get("data") or {}
        return {
            "claimed": d.get("claimed"),
            "daily_cp": d.get("daily_compute_points", 0),
            "remaining_cp": d.get("quota_remaining_compute_points", 0),
            "claimable_cp": d.get("claimable_compute_points", 0),
        }, ""

    def logout(self) -> None:
        try:
            self._api("/api/user/logout", method="GET")
        except Exception:
            pass


def _run_account(acc: dict, gap: float, log) -> dict:
    label = acc.get("name") or acc.get("username") or "账号"
    client = Client(acc["username"], acc["password"], acc.get("base_url", ""), label)
    ok, message = client.login()
    log(f"[{label}] {message}")
    if not ok:
        return {"name": label, "ok": False, "message": message}
    info = client.summary()
    if info:
        log(f"[{label}] 余额 {info['balance_cp']} 算力点（已用 {info['used_cp']}），今日额度 {info['daily_cp']}，已签到：{'是' if info['claimed'] else '否'}")
    if info and info["claimed"]:
        client.logout()
        return {"name": label, "ok": True, "claimed": True, "balance": info["balance_cp"],
                "daily_cp": info["daily_cp"], "message": "今日已签到，跳过领取"}
    time.sleep(2)
    result, err = client.claim()
    if result:
        log(f"[{label}] 签到成功，本次领取 {result['daily_cp']} 算力点，剩余额度 {result['remaining_cp']}")
    else:
        log(f"[{label}] {err}")
    time.sleep(1)
    latest = client.summary()
    balance = latest["balance_cp"] if latest else (info["balance_cp"] if info else None)
    if latest:
        log(f"[{label}] 最新余额 {balance} 算力点")
    client.logout()
    return {"name": label, "ok": bool(result), "claimed": bool(result), "balance": balance,
            "daily_cp": (result or {}).get("daily_cp", 0),
            "message": "签到成功" if result else (err or "签到未成功")}


def run(config: dict, log) -> dict:
    accounts = parse_accounts(config.get("accounts", ""))
    if not accounts:
        return {"ok": False, "summary": "未配置账号", "error": "请先填写 GPT 中转站账号（username----password）", "accounts": []}
    gap = config.get("gap_seconds", 5)
    try:
        gap = max(0, int(gap))
    except (TypeError, ValueError):
        gap = 5
    log(f"共 {len(accounts)} 个账号")
    results = []
    for index, acc in enumerate(accounts, 1):
        if not acc["username"] or not acc["password"]:
            results.append({"name": acc.get("name") or f"账号{index}", "ok": False, "message": "账号或密码为空"})
            continue
        if index > 1 and gap:
            time.sleep(gap)
        try:
            results.append(_run_account(acc, gap, log))
        except Exception as exc:  # noqa: BLE001
            log(f"[{acc.get('name') or acc['username']}] 执行异常：{exc}")
            results.append({"name": acc.get("name") or acc["username"], "ok": False, "message": str(exc)})
    success = sum(1 for row in results if row.get("ok"))
    return {"ok": success > 0, "summary": f"成功 {success}，失败 {len(results) - success}", "accounts": results}


def status(config: dict, log) -> dict:
    accounts = parse_accounts(config.get("accounts", ""))
    if not accounts:
        raise ValueError("未配置账号")
    rows = []
    for index, acc in enumerate(accounts, 1):
        label = acc.get("name") or acc.get("username") or f"账号{index}"
        client = Client(acc["username"], acc["password"], acc.get("base_url", ""), label)
        ok, message = client.login()
        if not ok:
            rows.append({"name": label, "ok": False, "message": message})
            log(f"[{label}] {message}")
            continue
        info = client.summary() or {}
        client.logout()
        rows.append({"name": label, "ok": True, "claimed": info.get("claimed"),
                     "balance": info.get("balance_cp"), "daily_cp": info.get("daily_cp"),
                     "remaining": info.get("remaining_cp"), "date": info.get("date", "")})
        log(f"[{label}] 余额 {info.get('balance_cp')}，今日已签到：{'是' if info.get('claimed') else '否'}")
    return {"accounts": rows}