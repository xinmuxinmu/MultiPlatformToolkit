"""Local Xingchi accounts; public summaries never contain login credentials."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time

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
        os.replace(temporary, destination)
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
