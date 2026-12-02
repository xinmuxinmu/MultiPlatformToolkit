"""Local, platform-scoped credential records shared by task integrations.

This store is an account directory, not a cookie normalizer. Platform adapters
retain their own credential formats and translate them when making requests.
"""
from __future__ import annotations

from copy import deepcopy
import json
import secrets
import threading
import time
from pathlib import Path

from app.paths import DATA_ROOT

STORE_PATH = DATA_ROOT / "account_center" / "accounts.json"
MAX_CREDENTIAL_LENGTH = 256 * 1024

PLATFORMS = {
    "qq_music": {"name": "QQ 音乐", "fields": {"cookie": "Cookie"}},
    "netease_fans": {"name": "网易云音乐", "fields": {"cookie": "Cookie", "device_id": "设备标识"}},
    "kugou": {"name": "酷狗音乐", "fields": {
        "cookie": "App 登录态", "web_cookie": "网页登录态",
        "userid": "用户标识", "token": "App 登录令牌", "mid": "设备标识",
        "dfid": "设备标识", "concept_sign_userid": "概念版签到用户标识",
        "concept_sign_token": "概念版签到令牌", "concept_sign_thash": "概念版设备校验值",
        "platform": "登录版本",
    }},
    "bili_vip": {"name": "B站大会员", "fields": {"cookie": "Cookie"}},
    "signin_weibo": {"name": "微博签到", "fields": {"cookie": "Cookie", "mtask_cookie": "每日任务 Cookie"}},
    "signin_pojie": {"name": "吾爱破解签到", "fields": {"cookie": "Cookie"}},
    "signin_tieba": {"name": "百度贴吧签到", "fields": {"cookie": "Cookie"}},
    "heybox": {"name": "小黑盒", "fields": {
        "cookie": "网页登录 Cookie", "heybox_id": "用户标识",
        "device_id": "设备标识", "app_pkey": "App 登录凭据",
        "app_x_xhh_tokenid": "App 设备令牌",
        "app_heybox_id": "App 账号标识",
        "app_device_id": "App 设备标识",
        "app_device_model": "设备型号",
        "app_os_version": "系统版本",
        "app_version": "App 版本", "app_build": "App 构建号",
        "app_shader_version": "签名版本",
    }},
}

_LOCK = threading.RLock()


class CookieAccountError(ValueError):
    """Invalid account or credential input."""


def _empty() -> dict:
    return {"version": 1, "platforms": {}}


def _read() -> dict:
    try:
        value = json.loads(STORE_PATH.read_text("utf-8"))
    except (OSError, ValueError, TypeError):
        return _empty()
    if not isinstance(value, dict) or not isinstance(value.get("platforms"), dict):
        return _empty()
    return value


def _write(value: dict) -> None:
    STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = STORE_PATH.with_suffix(STORE_PATH.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), "utf-8")
    temporary.replace(STORE_PATH)


def _platform(platform: str) -> dict:
    try:
        return PLATFORMS[platform]
    except KeyError:
        raise CookieAccountError("不支持的平台") from None


def _clean_credentials(platform: str, values) -> dict:
    spec = _platform(platform)
    if not isinstance(values, dict):
        raise CookieAccountError("登录凭据格式不正确")
    out = {}
    for key, value in values.items():
        if key not in spec["fields"]:
            continue
        if value is None:
            value = ""
        if not isinstance(value, (str, int, float, bool)):
            raise CookieAccountError("登录凭据必须是文本")
        text = str(value).strip()
        if len(text) > MAX_CREDENTIAL_LENGTH:
            raise CookieAccountError("登录凭据过长")
        out[key] = text
    return out


def _platform_data(data: dict, platform: str) -> dict:
    return data.setdefault("platforms", {}).setdefault(
        platform, {"active_id": "", "accounts": [],
                   "legacy_migrated": False})


def _find(platform_data: dict, account_id: str) -> dict | None:
    return next((row for row in platform_data["accounts"]
                 if row.get("id") == account_id), None)


def _new_account(platform: str, name: str, credentials: dict, source: str) -> dict:
    now = int(time.time())
    clean_name = str(name or "").strip()[:80]
    return {"id": secrets.token_urlsafe(9), "name": clean_name or "新账号",
            "credentials": _clean_credentials(platform, credentials),
            "source": str(source or "manual")[:32], "created_at": now,
            "updated_at": now}


def _public(row: dict, active_id: str) -> dict:
    credentials = row.get("credentials") or {}
    return {"id": row.get("id", ""), "name": row.get("name", "账号"),
            "active": row.get("id") == active_id,
            "source": row.get("source", "manual"),
            "credential_fields": [key for key, value in credentials.items() if value],
            "created_at": row.get("created_at", 0),
            "updated_at": row.get("updated_at", 0)}


def list_platforms() -> list[dict]:
    with _LOCK:
        data = _read()
        result = []
        for platform, spec in PLATFORMS.items():
            value = data.get("platforms", {}).get(platform) or {"active_id": "", "accounts": []}
            accounts = value.get("accounts") if isinstance(value.get("accounts"), list) else []
            active_id = value.get("active_id") or ""
            result.append({"id": platform, "name": spec["name"],
                           "fields": spec["fields"], "active_id": active_id,
                           "accounts": [_public(row, active_id) for row in accounts]})
        return result


def list_accounts(platform: str) -> dict:
    _platform(platform)
    with _LOCK:
        value = _read().get("platforms", {}).get(platform) or {"active_id": "", "accounts": []}
        active_id = value.get("active_id") or ""
        rows = value.get("accounts") if isinstance(value.get("accounts"), list) else []
        return {"platform": platform, "name": PLATFORMS[platform]["name"],
                "active_id": active_id,
                "accounts": [_public(row, active_id) for row in rows]}


def get_credentials(platform: str, account_id: str | None = None) -> dict:
    _platform(platform)
    with _LOCK:
        data = _read()
        value = data.get("platforms", {}).get(platform) or {"active_id": "", "accounts": []}
        target = account_id or value.get("active_id") or ""
        row = _find(value, target) if target else None
        return deepcopy((row or {}).get("credentials") or {})


def active_account_id(platform: str) -> str:
    _platform(platform)
    with _LOCK:
        value = _read().get("platforms", {}).get(platform) or {}
        return str(value.get("active_id") or "")


def create_account(platform: str, name: str = "", credentials: dict | None = None,
                   *, source: str = "manual") -> dict:
    _platform(platform)
    row = _new_account(platform, name, credentials or {}, source)
    with _LOCK:
        data = _read()
        value = _platform_data(data, platform)
        value["accounts"].append(row)
        if not value.get("active_id"):
            value["active_id"] = row["id"]
        _write(data)
        return _public(row, value["active_id"])


def update_account(platform: str, account_id: str, *, name=None,
                   credentials=None, source=None) -> dict:
    _platform(platform)
    with _LOCK:
        data = _read()
        value = _platform_data(data, platform)
        row = _find(value, str(account_id or ""))
        if row is None:
            raise CookieAccountError("找不到这个账号")
        if name is not None:
            clean_name = str(name).strip()[:80]
            if clean_name:
                row["name"] = clean_name
        if credentials is not None:
            # The account dialog deliberately never fetches saved secrets. It
            # sends only fields the user filled in; blank fields leave the
            # existing value intact. Removing an account remains the explicit
            # way to remove all credentials for it.
            incoming = _clean_credentials(platform, credentials)
            current = row.get("credentials") or {}
            current.update({key: value for key, value in incoming.items() if value})
            row["credentials"] = current
        if source is not None:
            row["source"] = str(source or "manual")[:32]
        row["updated_at"] = int(time.time())
        _write(data)
        return _public(row, value.get("active_id") or "")


def set_credentials(platform: str, credentials: dict, *, account_id=None,
                    name="", source="login") -> dict:
    _platform(platform)
    clean = _clean_credentials(platform, credentials)
    with _LOCK:
        data = _read()
        value = _platform_data(data, platform)
        target = str(account_id or value.get("active_id") or "")
        row = _find(value, target) if target else None
        if row is None:
            row = _new_account(platform, name or "默认账号", clean, source)
            value["accounts"].append(row)
            if not value.get("active_id"):
                value["active_id"] = row["id"]
        else:
            current = row.get("credentials") or {}
            current.update(clean)
            row["credentials"] = current
            row["source"] = str(source or row.get("source") or "login")[:32]
            row["updated_at"] = int(time.time())
        _write(data)
        return _public(row, value.get("active_id") or "")


def save_login_account(platform: str, credentials: dict, *, name="",
                       identity="", source="login") -> dict:
    """Save a completed login without replacing a different active account.

    When an adapter can identify the signed-in user, repeat logins update that
    account in place. Otherwise each completed login creates a separate entry.
    The newly saved account becomes active so the platform can use it at once.
    """
    _platform(platform)
    clean = _clean_credentials(platform, credentials)
    if not any(clean.values()):
        raise CookieAccountError("登录凭据不能为空")
    identity = str(identity or "").strip()[:160]
    with _LOCK:
        data = _read()
        value = _platform_data(data, platform)
        row = next((item for item in value["accounts"]
                    if identity and item.get("identity") == identity), None)
        if row is None:
            row = _new_account(platform, name, clean, source)
            row["identity"] = identity
            value["accounts"].append(row)
        else:
            row["credentials"] = {**(row.get("credentials") or {}), **clean}
            if name and str(name).strip():
                row["name"] = str(name).strip()[:80]
            row["source"] = str(source or "login")[:32]
            row["updated_at"] = int(time.time())
        value["active_id"] = row["id"]
        _write(data)
        return _public(row, row["id"])


def migrate_legacy(platform: str, credentials: dict, *, name="默认账号",
                   identity="") -> dict | None:
    """Import a legacy credential once; leave the source untouched.

    The marker also prevents a user deleting the last migrated account from
    having the old config silently recreate it on the next application start.
    """
    _platform(platform)
    clean = _clean_credentials(platform, credentials)
    with _LOCK:
        data = _read()
        value = _platform_data(data, platform)
        if value.get("legacy_migrated"):
            return None
        if value["accounts"]:
            if not value.get("active_id"):
                value["active_id"] = value["accounts"][0].get("id", "")
            value["legacy_migrated"] = True
            _write(data)
            return None
        value["legacy_migrated"] = True
        if not any(clean.values()):
            _write(data)
            return None
        row = _new_account(platform, name, clean, "legacy")
        row["identity"] = str(identity or "").strip()[:160]
        value["accounts"].append(row)
        value["active_id"] = row["id"]
        _write(data)
        return _public(row, value["active_id"])


def activate_account(platform: str, account_id: str) -> dict:
    _platform(platform)
    with _LOCK:
        data = _read()
        value = _platform_data(data, platform)
        row = _find(value, str(account_id or ""))
        if row is None:
            raise CookieAccountError("找不到这个账号")
        value["active_id"] = row["id"]
        _write(data)
        return _public(row, row["id"])


def delete_account(platform: str, account_id: str) -> dict:
    _platform(platform)
    with _LOCK:
        data = _read()
        value = _platform_data(data, platform)
        rows = value["accounts"]
        index = next((i for i, row in enumerate(rows)
                      if row.get("id") == str(account_id or "")), -1)
        if index < 0:
            raise CookieAccountError("找不到这个账号")
        removed = rows.pop(index)
        if value.get("active_id") == removed.get("id"):
            value["active_id"] = rows[0].get("id", "") if rows else ""
        _write(data)
        return {"ok": True, "active_id": value.get("active_id") or ""}
