"""Encrypted snapshots of StarSky client sessions for per-account check-in."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import threading
import time
import uuid

from app.paths import DATA_ROOT

MAX_CONFIG_BLOB = 128 * 1024
_LOCK = threading.RLock()


class AccountStoreError(ValueError):
    pass


def _path() -> Path:
    home = Path(os.environ.get("STARSKY_HOME") or DATA_ROOT / "starsky")
    return home / "accounts.json"


def _empty() -> dict:
    return {"version": 1, "active_id": "", "accounts": []}


def _read() -> dict:
    path = _path()
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _empty()
    except (OSError, ValueError, TypeError):
        raise AccountStoreError("StarSky 账号库无法读取，请检查本机数据文件") from None
    if not isinstance(value, dict) or not isinstance(value.get("accounts"), list):
        raise AccountStoreError("StarSky 账号库格式不正确")
    return value


def _write(value: dict) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, separators=(",", ":"))
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _seal(blob: str) -> str:
    # StarSky is Windows-only; reuse the toolkit's current-user DPAPI vault so
    # the copied client session is encrypted at rest and never returned by APIs.
    try:
        from modules.ai_gateway.store import seal
        return seal({"client_config": blob})
    except Exception:
        raise AccountStoreError("无法加密 StarSky 登录态；请在原 Windows 用户下重试") from None


def _unseal(value: str) -> str:
    try:
        from modules.ai_gateway.store import unseal
        result = unseal(value)
        blob = result.get("client_config") if isinstance(result, dict) else None
        if not isinstance(blob, str) or not blob or len(blob) > MAX_CONFIG_BLOB:
            raise ValueError
        return blob
    except Exception:
        raise AccountStoreError("StarSky 登录态无法解密，请使用保存它的 Windows 用户") from None


def _public(row: dict, active_id: str) -> dict:
    return {"id": str(row.get("id") or ""),
            "name": str(row.get("name") or "StarSky 账号"),
            "active": str(row.get("id") or "") == active_id,
            "created_at": int(row.get("created_at") or 0),
            "updated_at": int(row.get("updated_at") or 0)}


def list_accounts() -> dict:
    with _LOCK:
        value = _read()
        active_id = str(value.get("active_id") or "")
        rows = [row for row in value["accounts"]
                if isinstance(row, dict) and row.get("id") and row.get("credential")]
        return {"active_id": active_id,
                "accounts": [_public(row, active_id) for row in rows],
                "uses_client_login": not bool(active_id)}


def active_config_blob() -> str | None:
    with _LOCK:
        value = _read()
        active_id = str(value.get("active_id") or "")
        row = next((item for item in value["accounts"]
                    if isinstance(item, dict) and item.get("id") == active_id), None)
        return _unseal(str(row["credential"])) if row else None


def save_imported(blob: str, fingerprint: str, name: str = "") -> dict:
    if not isinstance(blob, str) or not blob.strip() or len(blob) > MAX_CONFIG_BLOB:
        raise AccountStoreError("当前客户端登录态格式不正确或过大")
    fingerprint = str(fingerprint or "").lower()
    if not re.fullmatch(r"[a-f0-9]{64}", fingerprint):
        raise AccountStoreError("无法确认当前客户端账号，请重新登录后再导入")
    encrypted = _seal(blob)
    with _LOCK:
        value = _read()
        rows = [row for row in value["accounts"] if isinstance(row, dict)]
        row = next((item for item in rows if item.get("fingerprint") == fingerprint), None)
        now = int(time.time())
        if row is None:
            row = {"id": secrets.token_urlsafe(9),
                   "name": str(name or f"StarSky 账号 {len(rows) + 1}").strip()[:80],
                   "fingerprint": fingerprint, "created_at": now}
            rows.append(row)
        elif name and str(name).strip():
            row["name"] = str(name).strip()[:80]
        row.update(credential=encrypted, updated_at=now)
        value["accounts"] = rows
        value["active_id"] = row["id"]
        _write(value)
        return _public(row, row["id"])


def activate(account_id: str) -> dict:
    with _LOCK:
        value = _read()
        row = next((item for item in value["accounts"]
                    if isinstance(item, dict) and item.get("id") == account_id), None)
        if row is None:
            raise AccountStoreError("找不到这个 StarSky 账号")
        value["active_id"] = row["id"]
        _write(value)
        return _public(row, row["id"])


def use_client_login() -> dict:
    """Clear the saved selection so background check-in follows the client login."""
    with _LOCK:
        value = _read()
        value["active_id"] = ""
        _write(value)
        return {"active_id": "", "uses_client_login": True}


def rename(account_id: str, name: str) -> dict:
    clean = str(name or "").strip()[:80]
    if not clean:
        raise AccountStoreError("账号名称不能为空")
    with _LOCK:
        value = _read()
        row = next((item for item in value["accounts"]
                    if isinstance(item, dict) and item.get("id") == account_id), None)
        if row is None:
            raise AccountStoreError("找不到这个 StarSky 账号")
        row["name"] = clean
        row["updated_at"] = int(time.time())
        _write(value)
        return _public(row, str(value.get("active_id") or ""))


def delete(account_id: str) -> dict:
    with _LOCK:
        value = _read()
        rows = [row for row in value["accounts"] if isinstance(row, dict)]
        index = next((i for i, row in enumerate(rows) if row.get("id") == account_id), -1)
        if index < 0:
            raise AccountStoreError("找不到这个 StarSky 账号")
        rows.pop(index)
        active_id = str(value.get("active_id") or "")
        if active_id == account_id:
            active_id = str(rows[0].get("id") or "") if rows else ""
        value.update(accounts=rows, active_id=active_id)
        _write(value)
        return {"ok": True, "active_id": active_id}
