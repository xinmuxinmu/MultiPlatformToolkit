"""快手网页账号核验及已有 App 会话的只读余额查询。"""
from __future__ import annotations

import json
import math
import re
import time

import httpx

NAME = "快手"
RUN_LABEL = "查询账号与余额"
GROUP = "视频"
DESCRIPTION = "支持已有快手 App 会话查询金币和现金余额；扫码、短信登录后续账号核验仍未接通。"
ADS_REMOVED: list[str] = []
NOTES = [
    "扫码和短信入口已实现；真实账号核验返回业务码50，登录尚未完成，不保存未经核实的账号。",
    "App 活动会话支持普通版与极速版，需已有 Cookie；不会把网页会话自动转换为 App 授权。",
    "当前执行按钮只查询账号和余额；广告与直播任务尚未接入，余额不算本次新增奖励。",
    "遇到官方安全验证或授权限制会停止并显示错误码，不处理验证码或伪造播放。",
]
FIELDS = [{"key": "accounts", "label": "已连接账号（登录自动保存）",
           "type": "textarea", "secret": True, "default": "",
           "placeholder": "请点击登录按钮；留空保存会保留已有账号"},
          {"key": "app_accounts", "label": "App 活动会话（已有 Cookie）",
           "type": "textarea", "secret": True, "default": "",
           "placeholder": "备注#Cookie，每行一个；需含 userId、kuaishou.api_st、kpn；仅用于余额查询，留空保留"}]
DEFAULTS = {field["key"]: field.get("default", "") for field in FIELDS}
HOME_URL = "https://www.kuaishou.com/"
PROFILE_URL = "https://www.kuaishou.com/rest/v/profile/get"
_COOKIE_DOMAINS = {"kuaishou.com", "www.kuaishou.com", "id.kuaishou.com", "passport.kuaishou.com"}
_PENDING = [
    {"name": "宝箱广告、看广告、搜索广告", "reason": "未接入真实广告播放及官方完成凭据"},
    {"name": "精彩直播", "reason": "未接入真实直播播放及官方完成凭据"},
    {"name": "签到与其他奖励", "reason": "当前附件未提供独立签到或可核验领奖协议"},
]


class KuaishouError(Exception):
    pass


def user_id(value) -> str:
    if type(value) not in (str, int):
        return ""
    text = str(value)
    return text if re.fullmatch(r"[1-9][0-9]{0,31}", text) else ""


def parse_accounts(raw) -> list[dict]:
    if not raw:
        return []
    try:
        rows = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError):
        raise KuaishouError("已保存快手账号格式无效，请重新扫码连接") from None
    if not isinstance(rows, list):
        raise KuaishouError("已保存快手账号格式无效，请重新扫码连接")
    result, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or not user_id(row.get("user_id")):
            raise KuaishouError("已保存快手账号缺少有效身份标识")
        uid = user_id(row["user_id"])
        if uid in seen or not isinstance(row.get("cookies"), list):
            raise KuaishouError("已保存快手账号重复或登录态格式无效")
        seen.add(uid)
        result.append({**row, "user_id": uid})
    return result


def has_credentials(config: dict) -> bool:
    from . import kuaishou_activity as activity

    try:
        if parse_accounts(config.get("accounts", "")):
            return True
    except KuaishouError:
        pass
    try:
        return bool(activity.parse_app_accounts(config.get("app_accounts", "")))
    except activity.ActivityError:
        return False


def cookie_rows(jar) -> list[dict]:
    rows = []
    for cookie in jar.jar:
        if cookie.domain.lstrip(".").lower() not in _COOKIE_DOMAINS:
            continue
        if cookie.expires is not None and cookie.expires <= time.time():
            continue
        rows.append({"name": cookie.name, "value": cookie.value, "domain": cookie.domain,
                     "path": cookie.path or "/", "secure": bool(cookie.secure),
                     "expires": cookie.expires})
    return rows


def cookie_jar(rows) -> httpx.Cookies:
    jar = httpx.Cookies()
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        name, value, domain = row.get("name"), row.get("value"), row.get("domain")
        if (not isinstance(domain, str) or domain.lstrip(".").lower() not in _COOKIE_DOMAINS
                or not isinstance(name, str) or not name or not isinstance(value, str) or not value
                or any(c in name + value for c in "\r\n;")):
            continue
        expires = row.get("expires")
        if expires is not None and (type(expires) not in (int, float)
                                    or not math.isfinite(expires) or expires <= time.time()):
            continue
        path = row.get("path")
        jar.set(name, value, domain=domain, path=path if isinstance(path, str) and path.startswith("/") else "/")
    return jar


def profile(client: httpx.Client) -> dict:
    from . import kuaishou_login as login

    data = login.request_json(client, "GET", PROFILE_URL, step="账号核验")
    value = data.get("data") if isinstance(data.get("data"), dict) else data
    uid = user_id(value.get("userId"))
    if not uid:
        raise KuaishouError("官方账号接口未确认登录身份，请重新扫码")
    name = value.get("userName") or value.get("name") or value.get("nickname")
    if not isinstance(name, str) or not name.strip():
        name = "快手账号" + uid[-4:]
    name = "".join(c for c in name.strip() if ord(c) >= 32)[:80]
    return {"user_id": uid, "name": name}


def _execute(config, log):
    from . import kuaishou_activity as activity

    base = {"ok": False, "query_ok": False, "identity_verified": False, "read_only": True,
            "partial": False, "tasks_completed": 0, "reward_verified": False,
            "pending": [dict(item) for item in _PENDING]}
    results = []
    try:
        accounts = parse_accounts(config.get("accounts", ""))
    except KuaishouError as exc:
        accounts = []
        results.append({**base, "name": "网页账号配置", "error": str(exc)})
    try:
        app_accounts = activity.parse_app_accounts(config.get("app_accounts", ""))
    except activity.ActivityError as exc:
        app_accounts = []
        results.append({**base, "name": "App 活动会话配置", "error": str(exc)})
    if not accounts and not app_accounts and not results:
        return {**base, "summary": "尚未配置快手账号；App 余额查询需要已有活动 Cookie，扫码登录仍未接通"}
    for row in accounts:
        name = str(row.get("name") or "快手账号")[:80]
        item = {**base, "name": name, "pending": [dict(item) for item in _PENDING]}
        try:
            with httpx.Client(cookies=cookie_jar(row["cookies"]),
                              headers={"Referer": HOME_URL, "Accept": "application/json"},
                              timeout=httpx.Timeout(12, connect=8), follow_redirects=False) as client:
                identity = profile(client)
            if identity["user_id"] != row["user_id"]:
                raise KuaishouError("登录态身份与保存账号不一致，请重新扫码")
            item.update(query_ok=True, identity_verified=True, partial=True,
                        message="网页账号身份已核验；本次仅查询账号状态，福利任务与新增奖励未确认")
            log(name + "：账号身份核验通过，未执行奖励任务")
        except KuaishouError as exc:
            item["error"] = str(exc)
            log(name + "：" + item["error"])
        except httpx.HTTPError:
            item["error"] = "账号状态查询未完成，请稍后刷新"
            log(name + "：" + item["error"])
        results.append(item)
    for row in app_accounts:
        name = row["name"]
        item = {**base, "name": name, "pending": [dict(value) for value in _PENDING]}
        try:
            observed = activity.query_account(row)
            item.update(observed, query_ok=True)
            item["message"] = ("已读取 App 活动余额并核对账号 ID；任务与新增奖励未确认"
                               if observed["identity_verified"] else
                               "已读取 App 活动余额；接口未返回可核对的账号 ID，登录身份与新增奖励未确认")
            log(name + "：" + item["message"])
        except activity.ActivityError as exc:
            item["error"] = str(exc)
            log(name + "：" + item["error"])
        results.append(item)
    count = sum(bool(row["query_ok"]) for row in results)
    return {**base, "query_ok": count == len(results),
            "identity_verified": all(row["identity_verified"] for row in results),
            "balance_observed": any(row.get("balance_observed") for row in results),
            "partial": count > 0, "accounts": results,
            "summary": f"账号与余额查询 {count}/{len(results)}；本次只读，奖励任务尚未接入"}


def status(config, log):
    return _execute(config, log)


def run(config, log):
    return _execute(config, log)
