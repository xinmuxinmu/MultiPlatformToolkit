"""Local labels and lifecycle for saved Qishui sessions.

The registry never stores credential contents. Session paths remain local and
are returned only to the service layer when an account is selected or deleted.
"""
from __future__ import annotations

import json
from pathlib import Path
import threading
import time
import uuid

from app.file_io import replace_file

_LOCK = threading.RLock()


def _registry_path(home):
    return Path(home) / "qishui_accounts.json"


def _read(home):
    try:
        value = json.loads(_registry_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        value = None
    if (not isinstance(value, dict) or value.get("version") != 1
            or not isinstance(value.get("accounts"), list)):
        return {"version": 1, "migration_complete": False, "active_id": "", "accounts": []}
    accounts = [row for row in value["accounts"] if isinstance(row, dict)
                and isinstance(row.get("id"), str) and isinstance(row.get("session_file"), str)]
    value["accounts"] = accounts
    value["active_id"] = str(value.get("active_id") or "")
    value["migration_complete"] = value.get("migration_complete") is True
    return value


def _write(home, value):
    path = _registry_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        replace_file(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _path_key(value):
    try:
        return str(Path(value).expanduser().resolve()) if value else ""
    except (OSError, RuntimeError, ValueError):
        return ""


def _managed(home, session_file):
    try:
        base = (Path(home) / "qishui_sessions").resolve()
        path = Path(session_file).resolve()
        path.relative_to(base)
        return True
    except (OSError, RuntimeError, ValueError):
        return False


def _new_account(home, registry, session_file, *, legacy=False):
    session_key = _path_key(session_file)
    for row in registry["accounts"]:
        if _path_key(row["session_file"]) == session_key:
            return row
    number = len(registry["accounts"]) + 1
    row = {"id": uuid.uuid4().hex, "name": "已有汽水会话" if legacy else f"汽水账号 {number}",
           "session_file": session_key, "managed": _managed(home, session_key),
           "created_at": int(time.time()), "identity_verified": False}
    registry["accounts"].append(row)
    return row


def _safe(row, active_id):
    active = row.get("id") == active_id
    return {"id": row["id"], "name": str(row.get("name") or "汽水账号"),
            "status": "当前使用" if active else "已保存",
            "active": active, "identity_verified": False}


def sync_active_session(home, session_file, *, legacy=False):
    """Register a newly saved session, or clear the active selection."""
    with _LOCK:
        registry = _read(home)
        path = str(session_file or "")
        if path:
            account = _new_account(home, registry, path, legacy=legacy)
            registry["active_id"] = account["id"]
        else:
            registry["active_id"] = ""
        registry["migration_complete"] = True
        _write(home, registry)


def list_accounts(home, session_file=""):
    """Migrate one pre-registry session and return credential-free summaries."""
    with _LOCK:
        registry = _read(home)
        if not registry["migration_complete"]:
            if session_file:
                account = _new_account(home, registry, session_file, legacy=True)
                registry["active_id"] = account["id"]
            registry["migration_complete"] = True
            _write(home, registry)
        active_id = registry["active_id"]
        # Reconcile config after a prior process shutdown or an older version.
        current_key = _path_key(session_file)
        if current_key:
            current = next((row for row in registry["accounts"]
                            if _path_key(row["session_file"]) == current_key), None)
            if current is None:
                current = _new_account(home, registry, session_file, legacy=True)
                registry["active_id"] = current["id"]
                active_id = current["id"]
                _write(home, registry)
            elif current["id"] != active_id:
                registry["active_id"] = current["id"]
                active_id = current["id"]
                _write(home, registry)
        elif active_id:
            registry["active_id"] = ""
            active_id = ""
            _write(home, registry)
        return {"active": active_id, "current_id": active_id,
                "accounts": [_safe(row, active_id) for row in registry["accounts"]]}


def _account(home, account_id):
    registry = _read(home)
    row = next((item for item in registry["accounts"] if item.get("id") == account_id), None)
    return registry, row


def select_account(account_id):
    """Activate a saved local session and disable task execution."""
    from . import core, qishui
    if not isinstance(account_id, str) or not account_id:
        raise ValueError("请选择汽水账号。")
    with _LOCK:
        registry, row = _account(core.HOME, account_id)
        if row is None:
            raise ValueError("汽水账号不存在，请刷新账号列表。")
        path = row["session_file"]
    try:
        qishui.load_session(path)
    except (OSError, ValueError, TypeError):
        raise ValueError("该汽水会话已不可用，请重新登录或删除此账号。") from None
    with core._LOCK:
        if core._BUSY:
            raise ValueError("任务正在执行，请结束后再切换账号。")
        core.save_config({"provider": "qishui", "qishui_session_file": path,
                          "qishui_execution_enabled": False})
    return list_accounts(core.HOME, path)


def rename_account(account_id, name):
    from . import core
    if not isinstance(account_id, str) or not account_id:
        raise ValueError("请选择要重命名的汽水账号。")
    if not isinstance(name, str):
        raise ValueError("账号标签需要是文字。")
    name = name.strip()
    if not name or len(name) > 40 or any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise ValueError("账号标签需要为 1 到 40 个可显示字符。")
    with _LOCK:
        registry, row = _account(core.HOME, account_id)
        if row is None:
            raise ValueError("汽水账号不存在，请刷新账号列表。")
        if any(item is not row and str(item.get("name", "")).casefold() == name.casefold()
               for item in registry["accounts"]):
            raise ValueError("已有同名汽水账号，请换一个标签。")
        row["name"] = name
        _write(core.HOME, registry)
    return list_accounts(core.HOME, core.load_config().get("qishui_session_file", ""))


def delete_account(account_id):
    from . import core
    if not isinstance(account_id, str) or not account_id:
        raise ValueError("请选择要删除的汽水账号。")
    with _LOCK:
        registry, row = _account(core.HOME, account_id)
        if row is None:
            raise ValueError("汽水账号不存在，请刷新账号列表。")
        target_path = row["session_file"]
        managed = row.get("managed") is True and _managed(core.HOME, target_path)
    config = core.load_config()
    if _path_key(config.get("qishui_session_file", "")) == _path_key(target_path):
        with core._LOCK:
            if core._BUSY:
                raise ValueError("任务正在执行，请结束后再删除当前汽水账号。")
            core.save_config({"qishui_session_file": "", "qishui_execution_enabled": False})
    if managed:
        try:
            Path(target_path).unlink(missing_ok=True)
        except OSError:
            raise ValueError("账号记录已断开，但本地会话文件无法删除。") from None
    with _LOCK:
        registry, row = _account(core.HOME, account_id)
        if row is None:
            raise ValueError("汽水账号记录已变化，请刷新后重试。")
        registry["accounts"] = [item for item in registry["accounts"] if item.get("id") != account_id]
        if registry.get("active_id") == account_id:
            registry["active_id"] = ""
        _write(core.HOME, registry)
    return list_accounts(core.HOME, core.load_config().get("qishui_session_file", ""))
