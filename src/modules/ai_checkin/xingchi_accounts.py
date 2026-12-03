"""Local Xingchi accounts; public summaries never contain login credentials."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time

from app.file_io import replace_file
from modules.ai_checkin import core

_LOCK = threading.RLock()
_STATUSES = {"success", "already", "failed", "skipped"}


def _path() -> Path:
    return core.BASE_DIR / "xingchi_accounts.json"


def _text(value, limit: int = 200) -> str:
    return " ".join(str(value or "").split())[:limit]


def _user_id(user: dict) -> str:
    value = user.get("id")
    if value is None:
        value = user.get("user_id")
    if type(value) is int and value > 0:
        return str(value)
    if (isinstance(value, str) and value.strip() and len(value) <= 128
            and all(ord(char) >= 32 and ord(char) != 127 for char in value)):
        return value.strip()
    raise ValueError("星驰账号身份无效，请重新登录")


def _summary(row: dict) -> dict:
    return {key: row.get(key, "") for key in
            ("id", "name", "enabled", "status", "message", "at")}


def _read() -> list[dict]:
    try:
        raw = json.loads(_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError, UnicodeError):
        raise RuntimeError("星驰账号文件读取失败，请检查本机账号文件") from None
    if (not isinstance(raw, dict) or raw.get("version") != 1
            or not isinstance(raw.get("accounts"), list)):
        raise RuntimeError("星驰账号文件格式无效，请检查本机账号文件")
    rows, seen = [], set()
    for row in raw["accounts"]:
        if (not isinstance(row, dict) or not isinstance(row.get("id"), str)
                or not row["id"] or row["id"] in seen
                or not isinstance(row.get("token"), str)
                or not isinstance(row.get("refresh_token"), str)
                or not isinstance(row.get("enabled"), bool)):
            raise RuntimeError("星驰账号文件格式无效，请检查本机账号文件")
        seen.add(row["id"])
        rows.append(dict(row))
    return rows


def _write(rows: list[dict]) -> None:
    destination = _path()
    temporary = None
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                         prefix=".xingchi-", suffix=".tmp",
                                         dir=destination.parent, delete=False) as handle:
            temporary = Path(handle.name)
            json.dump({"version": 1, "accounts": rows}, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        replace_file(temporary, destination)
    except (OSError, TypeError, ValueError):
        raise RuntimeError("星驰账号保存失败，请检查本机数据目录") from None
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def accounts() -> list[dict]:
    with _LOCK:
        return _read()


def is_managed() -> bool:
    """Whether this account list has been managed, including after deletion.

    The account file itself is the durable marker that the user has managed the
    account list. Keep that marker after the last account is removed so a later
    check-in cannot silently restore a legacy login. If the path cannot be
    inspected, fail closed.
    """
    try:
        _path().stat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def migrate_legacy(cfg: dict) -> bool:
    """Import a legacy config token once after confirming its profile.

    Returns True only when a verified account was added. Validation or network
    failures leave the account file absent so callers can keep using the legacy
    config token as a fallback.
    """
    if not isinstance(cfg, dict):
        return False
    token = cfg.get("xingchi_token")
    refresh_token = cfg.get("xingchi_refresh_token") or ""
    if not isinstance(token, str) or not isinstance(refresh_token, str):
        return False
    token = token.strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    refresh_token = refresh_token.strip()
    if (not token or any(char in token or char in refresh_token for char in ("\r", "\n"))):
        return False

    destination = _path()
    with _LOCK:
        try:
            destination.stat()
        except FileNotFoundError:
            pass
        except OSError:
            return False
        else:
            # Existing account data, including an empty list left by deletion,
            # means the user has taken control of account management.
            return False

    from modules.ai_checkin import xingchi
    try:
        profile = xingchi._request("/auth/me", token)
        _user_id(profile)
    except Exception:
        # Preserve the legacy config pair as the fallback when the network or
        # the official profile endpoint cannot verify the account.
        return False

    # Login or deletion can race the profile request. Recheck under the store
    # lock, then persist before releasing it so an in-flight login is not
    # overwritten and an emptied managed list is never resurrected.
    with _LOCK:
        try:
            destination.stat()
        except FileNotFoundError:
            pass
        except OSError:
            return False
        else:
            return False
        upsert(profile, token, refresh_token)
        return True


def summaries() -> list[dict]:
    with _LOCK:
        return [_summary(row) for row in _read()]


def upsert(user: dict, token: str, refresh: str = "") -> dict:
    identifier = _user_id(user)
    if (not isinstance(token, str) or not token.strip()
            or not isinstance(refresh, str)
            or any(char in token or char in refresh for char in ("\r", "\n"))):
        raise ValueError("星驰登录态无效，请重新登录")
    account_id = "xc_" + hashlib.sha256(identifier.encode("utf-8")).hexdigest()[:24]
    name = next((_text(user.get(key), 80) for key in
                 ("username", "name", "display_name", "email") if _text(user.get(key), 80)), "")
    name = name or "星驰账号 " + identifier
    with _LOCK:
        rows = _read()
        row = next((item for item in rows if item["id"] == account_id), None)
        if row is None:
            row = {"id": account_id, "enabled": True, "status": "", "message": "", "at": ""}
            rows.append(row)
        row.update(user_id=identifier, name=name, token=token.strip(), refresh_token=refresh.strip())
        _write(rows)
        return _summary(row)


def set_enabled(account_id: str, enabled: bool) -> bool:
    if not isinstance(enabled, bool):
        raise ValueError("账号启用状态必须为布尔值")
    with _LOCK:
        rows = _read()
        row = next((item for item in rows if item["id"] == account_id), None)
        if row is None:
            return False
        row["enabled"] = enabled
        _write(rows)
        return True


def remove(account_id: str) -> bool:
    with _LOCK:
        rows = _read()
        remaining = [row for row in rows if row["id"] != account_id]
        if len(remaining) == len(rows):
            return False
        _write(remaining)
        return True


def persist_tokens(account_id: str, original: tuple[str, str], access: str, refresh: str) -> None:
    with _LOCK:
        rows = _read()
        row = next((item for item in rows if item["id"] == account_id), None)
        if row is None or (row["token"], row["refresh_token"]) != original:
            raise RuntimeError("星驰账号登录态已更改，请重新运行")
        row.update(token=access, refresh_token=refresh)
        _write(rows)


def persist_legacy_tokens(original: tuple[str, str], access: str, refresh: str) -> None:
    """Save a legacy rotation only while its original login remains current."""
    # Import/deletion writes take _LOCK. Hold it through the legacy config write
    # so a newer managed login cannot race the ownership check below.
    with core.CONFIG_LOCK, _LOCK:
        if is_managed():
            raise RuntimeError("星驰账号已由账号管理接管，请重新运行")
        latest = core.load_config()
        current = (str(latest.get("xingchi_token") or ""),
                   str(latest.get("xingchi_refresh_token") or ""))
        if current != original:
            raise RuntimeError("星驰登录态已更改，请重新运行")
        latest.update(xingchi_token=access, xingchi_refresh_token=refresh)
        core.save_config(latest)


def record_result(account_id: str, result: dict) -> None:
    with _LOCK:
        rows = _read()
        row = next((item for item in rows if item["id"] == account_id), None)
        if row is None:
            return
        status = result.get("status")
        message = _text(result.get("message"), 500)
        for credential in (row["token"], row["refresh_token"]):
            if credential:
                message = message.replace(credential, "[已隐藏]")
        row.update(status=status if status in _STATUSES else "failed", message=message,
                   at=time.strftime("%Y-%m-%d %H:%M"))
        _write(rows)
