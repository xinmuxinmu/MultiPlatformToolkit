"""Read an existing, account-bound native circle session without copying it."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re
import time


def _load_verified_metadata(path, *, account_id, expected_uid):
    """Read bounded identity metadata only when it matches the selection."""
    if not isinstance(path, str) or not path or not account_id or not expected_uid:
        return None
    try:
        source = Path(path)
        if source.stat().st_size > 1_048_576:
            return None
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    if not isinstance(data, dict):
        return None
    if (data.get("verified") is not True or data.get("identity_match") is not True
            or str(data.get("account_id") or "") != str(account_id)
            or str(data.get("uid") or "") != str(expected_uid)):
        return None
    return data


def load_circle_session(path, *, account_id, expected_uid):
    """Return only credentials scoped to the fixed fandom host, or None.

    The path is explicitly configured locally. Historical identity metadata
    must bind this session to the selected account; live GETs still determine
    whether the session is currently authenticated. No file is ever written.
    """
    data = _load_verified_metadata(path, account_id=account_id, expected_uid=expected_uid)
    if data is None:
        return None
    return _circle_session_from_metadata(data)


def _circle_session_from_metadata(data):
    """Filter one already-bound metadata snapshot to its native host."""
    cookies = []
    rows = data.get("cookies")
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict):
            continue
        domain = str(row.get("domain") or "").lower().lstrip(".")
        if domain != "fandom.starplaylet.com":
            continue
        name, value = row.get("name"), row.get("value")
        if (not isinstance(name, str) or not name or not isinstance(value, str) or not value
                or any(c in name + value for c in "\r\n;")):
            continue
        expires = row.get("expires", row.get("expirationDate", -1))
        if (type(expires) not in (int, float)
                or (isinstance(expires, float) and not math.isfinite(expires))):
            continue
        if isinstance(expires, (int, float)) and 0 < expires <= time.time():
            continue
        cookie = {"name": name, "value": value, "domain": row["domain"],
                  "path": row.get("path") if isinstance(row.get("path"), str)
                  and row["path"].startswith("/") else "/"}
        if isinstance(expires, (int, float)) and expires > 0:
            cookie["expires"] = expires
        cookies.append(cookie)
    if not cookies:
        return None
    headers = {}
    raw_headers = data.get("headers")
    for key, value in raw_headers.items() if isinstance(raw_headers, dict) else ():
        if (isinstance(key, str) and key.lower() in {"user-agent", "accept", "x-scm-version"}
                and isinstance(value, str) and "\r" not in value and "\n" not in value):
            headers[key] = value
    params = {}
    raw_params = data.get("common_params")
    for key, value in raw_params.items() if isinstance(raw_params, dict) else ():
        if key in {"aid", "device_platform", "scm_version", "from_app"} and type(value) in (str, int):
            params[key] = value
    return {"cookies": cookies, "headers": headers, "common_params": params,
            "source": "account_bound_native_circle_session"}


def resolve_circle_binding(path, accounts):
    """Resolve only the native file's unique, verified account binding.

    This is independent of the selected Qishui account and of any active
    Douyin account. Identity and credentials are derived from the same bounded
    read, so a replaced file cannot mix one account's metadata with another
    account's cookie jar. The opaque scope changes with the filtered session.
    """
    if (not isinstance(path, str) or not path or len(path) > 4096
            or any(ord(char) < 32 for char in path)
            or not isinstance(accounts, list)):
        return None
    try:
        source = Path(path)
        if source.stat().st_size > 1_048_576:
            return None
        with source.open("rb") as stream:
            raw = stream.read(1_048_577)
        if len(raw) > 1_048_576:
            return None
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    if (not isinstance(data, dict) or data.get("verified") is not True
            or data.get("identity_match") is not True):
        return None
    account_id = data.get("account_id")
    raw_uid = data.get("uid")
    if (not isinstance(account_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", account_id)
            or type(raw_uid) not in (str, int)):
        return None
    uid = str(raw_uid)
    if not re.fullmatch(r"[0-9]{1,32}", uid):
        return None
    candidates = [row for row in accounts
                  if isinstance(row, dict) and row.get("id") == account_id]
    if (len(candidates) != 1 or not isinstance(candidates[0].get("uid"), str)
            or candidates[0]["uid"] != uid):
        return None
    session = _circle_session_from_metadata(data)
    if session is None:
        return None
    scope_data = {"account_id": account_id, "uid": uid, "session": session}
    scope = hashlib.sha256(json.dumps(scope_data, sort_keys=True,
                                     ensure_ascii=False, separators=(",", ":"))
                           .encode("utf-8")).hexdigest()
    return {"account_id": account_id, "uid": uid, "session": session, "scope": scope}


def _load_store_session(auth_path, store_path, *, account_id, expected_uid,
                        allowed_domains, source):
    metadata = _load_verified_metadata(auth_path, account_id=account_id, expected_uid=expected_uid)
    if metadata is None or not isinstance(store_path, str) or not store_path:
        return None
    from .native_cookie_store import CookieFormatError, decode_store

    try:
        path = Path(store_path)
        if path.stat().st_size > 2 * 1024 * 1024:
            return None
        cookies = decode_store(path.read_bytes(), allowed_domains=allowed_domains)
    except (OSError, ValueError, CookieFormatError):
        return None
    if not cookies:
        return None
    return {"cookies": cookies, "headers": metadata["headers"],
            "common_params": metadata["common_params"],
            "source": source}


def load_aweme_session(auth_path, store_path, *, account_id, expected_uid):
    """Read original Aweme-domain cookies; never re-scope them."""
    return _load_store_session(
        auth_path, store_path, account_id=account_id, expected_uid=expected_uid,
        allowed_domains=("snssdk.com", "aweme.snssdk.com"),
        source="account_bound_native_aweme_session",
    )


def load_webcast_session(auth_path, store_path, *, account_id, expected_uid):
    """Read original Webcast-domain cookies; never re-scope them."""
    return _load_store_session(
        auth_path, store_path, account_id=account_id, expected_uid=expected_uid,
        allowed_domains=("webcast.amemv.com", "amemv.com"),
        source="account_bound_native_webcast_session",
    )
