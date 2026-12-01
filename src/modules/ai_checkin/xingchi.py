"""星驰 API 公益站每日签到，使用该站网页的登录令牌。"""
from __future__ import annotations

import json
import math
import urllib.error
import urllib.request
from typing import Callable

API_BASE = "https://api.xingchiapi.com/api/v1"
TIMEOUT = 20


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A login redirect must never forward the bearer token to another URL.
        return None


_OPENER = urllib.request.build_opener(_NoRedirect())


class _ApiError(Exception):
    def __init__(self, status: int = 0, reason: str = ""):
        self.status = status
        self.reason = reason
        # Do not retain response messages or request objects containing tokens.
        super().__init__("星驰接口请求失败")


def _request(path: str, token: str = "", body: dict | None = None) -> dict:
    headers = {"Accept": "application/json", "Content-Type": "application/json",
               "X-User-UI-Request": "1", "Accept-Language": "zh-CN",
               "User-Agent": "MultiPlatformToolkit/ai-checkin"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        API_BASE + path, headers=headers,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        method="POST" if body is not None else "GET")
    status = 200
    try:
        with _OPENER.open(req, timeout=TIMEOUT) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            raw = exc.read()
        except OSError:
            raw = b""
    except (urllib.error.URLError, OSError, ValueError):
        raise _ApiError() from None
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError):
        raise _ApiError(status, "INVALID_RESPONSE") from None
    if not isinstance(payload, dict):
        raise _ApiError(status, "INVALID_RESPONSE")
    if status != 200 or type(payload.get("code")) is not int or payload["code"] != 0:
        reason = str(payload.get("reason") or payload.get("code") or "")
        raise _ApiError(status, reason)
    data = payload.get("data")
    if not isinstance(data, dict):
        raise _ApiError(status, "INVALID_RESPONSE")
    return data


def _result(status: str, message: str) -> dict:
    return {"ok": status != "failed", "status": status, "message": message}


def _failure(action: str, error: _ApiError) -> dict:
    if error.status == 401:
        detail = "网页登录态已过期，请重新添加该账号或更新手动凭据"
    elif error.status == 403:
        detail = "访问被拒绝，请在网页检查账号或验证要求"
    elif error.status == 429:
        detail = "请求过于频繁，请稍后重试"
    elif error.reason == "SAVE_FAILED":
        detail = "令牌已续期，但本地保存失败，请重新添加该账号或更新手动凭据"
    elif error.reason == "INVALID_RESPONSE":
        detail = "接口响应格式异常，无法确认签到结果"
    elif not error.status:
        detail = "网络请求失败，请检查网络后重试"
    else:
        detail = "接口未确认成功"
    suffix = f"（HTTP {error.status}）" if error.status else ""
    return _result("failed", f"{action}失败：{detail}{suffix}")


def _amount(value) -> str:
    try:
        number = float(value)
        if math.isfinite(number) and number >= 0:
            return f"{number:,.2f}".rstrip("0").rstrip(".")
    except (ValueError, TypeError, OverflowError):
        pass
    return ""


def checkin(token: str, refresh_token: str = "", dry: bool = False,
            on_refresh: Callable[[str, str], None] | None = None) -> dict:
    token = str(token or "").strip()
    refresh_token = str(refresh_token or "").strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    if not token and not refresh_token:
        return _result("failed", "请先添加星驰账号或填写网页登录 auth_token；API 密钥不能用于签到")
    if any(char in token or char in refresh_token for char in ("\r", "\n")):
        return _result("failed", "网页登录令牌格式无效，请只粘贴令牌值")
    if dry:
        return _result("skipped", "预览：将查询星驰今日签到状态，未签到时领取；本次不联网、不领取或续期")

    refreshed = False

    def renew() -> None:
        nonlocal token, refresh_token, refreshed
        refreshed = True
        data = _request("/auth/refresh", body={"refresh_token": refresh_token})
        access = data.get("access_token")
        refresh = data.get("refresh_token")
        if not isinstance(access, str) or not access.strip() or not isinstance(refresh, str) or not refresh.strip():
            raise _ApiError(200, "INVALID_RESPONSE")
        token, refresh_token = access.strip(), refresh.strip()
        if any(char in token or char in refresh_token for char in ("\r", "\n")):
            raise _ApiError(200, "INVALID_RESPONSE")
        if on_refresh is not None:
            try:
                on_refresh(token, refresh_token)
            except Exception:  # Saving a rotated token must finish before claiming.
                raise _ApiError(reason="SAVE_FAILED") from None

    def send(path: str, body: dict | None = None) -> dict:
        try:
            return _request(path, token, body)
        except _ApiError as exc:
            if exc.status != 401 or not refresh_token or refreshed:
                raise
            renew()
            return _request(path, token, body)

    try:
        if not token:
            renew()
        state = send("/user/checkin")
    except _ApiError as exc:
        return _failure("查询星驰签到状态", exc)
    if state.get("enabled") is False:
        return _result("skipped", "星驰站点当前未开放每日签到")
    if state.get("claimed_today") is True:
        return _result("already", "今日已签到")
    if state.get("enabled") is not True or state.get("claimed_today") is not False:
        return _failure("查询星驰签到状态", _ApiError(200, "INVALID_RESPONSE"))
    try:
        claimed = send("/user/checkin", {})
    except _ApiError as exc:
        if exc.reason == "CHECKIN_ALREADY_CLAIMED":
            return _result("already", "今日已签到")
        # A timeout or server error may happen after the server has committed.
        # Query once to resolve ambiguity; never blindly repeat the claim.
        if not exc.status or exc.status >= 500:
            try:
                confirmed = send("/user/checkin")
            except _ApiError:
                pass
            else:
                if confirmed.get("claimed_today") is True:
                    return _result("success", "已确认今日签到成功")
        return _failure("星驰签到", exc)
    status = claimed.get("status")
    if not isinstance(status, dict) or status.get("claimed_today") is not True:
        return _failure("星驰签到", _ApiError(200, "INVALID_RESPONSE"))
    amount = _amount(claimed.get("amount"))
    return _result("success", f"签到成功，领取 {amount} 额度" if amount else "签到成功")
