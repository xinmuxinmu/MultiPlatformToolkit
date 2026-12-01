"""Explicit native SMS authentication; never send a code on window open.

The official SaaS mobile protocol is kept separate from PC QR authentication.
Phone numbers and verification codes stay in memory, and a fresh native token
is saved only after independent API, artist and current-day task checks.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
import re
import threading
import time
from urllib.parse import parse_qs, urlencode
import uuid

import httpx

from . import qishui, qishui_login as login

_HOST = "https://" + qishui.API_HOST
_SEND = "/passport/mobile/send_code/"
_CONFIRM = "/passport/mobile/sms_login/"
# The SaaS passport server builds its device context from the client's own
# common parameters; six bare fields are not enough and answer DID_EMPTY.
_PARAMS = {"aid": "8478", "app_name": "luna",
    "passport-sdk-version": "60651", "request_from_account_sdk": "1",
    "is_from_ttaccountsdk": "1", "account_sdk_source": "app"}
_CONTEXT_KEYS = ("device_id", "iid", "cdid", "openudid", "clientudid", "device_platform",
    "device_type", "os_version", "os_api", "version_code", "version_name", "channel",
    "ac", "language", "tz_name", "resolution", "build_mode", "os_region",
    "sim_region", "carrier_region", "geo_region")
_TTL = 300
_SEND_INTERVAL = 60
_MAX_RESPONSE = 1024 * 1024
_LOCK = threading.RLock()
_ATTEMPTS = {}
_NEXT_SEND_AT = 0.0
_SHANGHAI = timezone(timedelta(hours=8))
_ACTIVE = {"sending", "code_sent", "verifying"}
_REASONS = {"invalid_request", "busy", "configuration_required",
    "rate_limited", "verification_required", "code_invalid", "code_expired",
    "request_failed", "invalid_response", "context_changed",
    "session_unavailable", "save_failed", "protocol_unavailable", "device_context_required"}


class _Failure(Exception):
    def __init__(self, reason="request_failed", *, http_status=None, business_code=None, failure_step=""):
        self.reason = reason
        self.http_status = http_status if type(http_status) is int and 100 <= http_status <= 599 else None
        self.business_code = business_code if type(business_code) is int and -(2**31) <= business_code < 2**31 else None
        self.failure_step = failure_step if failure_step in {"send", "confirm", "verify", "save"} else ""


@dataclass(repr=False)
class _Attempt:
    login_id: str
    client: httpx.Client = field(repr=False)
    signature: tuple = field(repr=False)
    mobile: str = field(repr=False)
    stage: str = "sending"
    reason: str = ""
    failure_step: str = ""
    http_status: int | None = None
    business_code: int | None = None
    born: float = field(default_factory=time.monotonic)
    expires_at: str = ""
    pending: bool = True
    closed: bool = False
    saved_signature: tuple | None = field(default=None, repr=False)
    connection: dict = field(default_factory=dict, repr=False)
    params: dict = field(default_factory=dict, repr=False)


def _result(attempt=None, *, stage=None, reason="", ok=True):
    selected = stage or (attempt.stage if attempt else "error")
    if selected in {"sending", "verifying"}:
        selected, reason, ok = "error", "busy", False
    result = {"ok": ok, "stage": selected,
        "login_id": attempt.login_id if attempt else None,
        "session_saved": bool(attempt and selected == "success"
                              and attempt.saved_signature is not None),
        "retry_after_seconds": min(300, max(0, math.ceil(_NEXT_SEND_AT - time.monotonic()))),
        "expires_at": attempt.expires_at if attempt else None}
    why = reason or (attempt.reason if attempt else "")
    if why:
        result["reason"] = why if why in _REASONS else "request_failed"
    if attempt and selected == "error":
        result["failure_step"] = attempt.failure_step
        if attempt.http_status is not None:
            result["http_status"] = attempt.http_status
        if attempt.business_code is not None:
            result["business_code"] = attempt.business_code
    if result["session_saved"]:
        result["connection"] = dict(attempt.connection)
    return result


def _failed(attempt, exc, step):
    """Persist only bounded numeric diagnostics, never request/response text."""
    from . import core
    attempt.stage, attempt.reason = "error", exc.reason
    attempt.failure_step = exc.failure_step or step
    attempt.http_status, attempt.business_code = exc.http_status, exc.business_code
    record = {key: value for key, value in _result(attempt, ok=False).items()
              if key in {"reason", "failure_step", "http_status", "business_code"}}
    record["observed_at"] = datetime.now(_SHANGHAI).isoformat(timespec="seconds")
    try:
        core.HOME.mkdir(parents=True, exist_ok=True)
        fd = os.open(core.HOME / "qishui-sms-last-failure.local.json",
                     os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(record, stream, ensure_ascii=False, separators=(",", ":"))
    except (OSError, ValueError):
        pass


def _close(attempt):
    attempt.mobile = ""
    if not attempt.pending and not attempt.closed:
        attempt.closed = True
        try:
            attempt.client.close()
        except (httpx.HTTPError, OSError, RuntimeError):
            pass
        finally:
            attempt.client.cookies.clear()


def _expire():
    now = time.monotonic()
    for identifier, attempt in list(_ATTEMPTS.items()):
        if now - attempt.born >= _TTL and attempt.stage in _ACTIVE:
            attempt.stage, attempt.reason = "expired", ""
            _close(attempt)
        if not attempt.pending and now - attempt.born >= _TTL + 60:
            _close(attempt)
            _ATTEMPTS.pop(identifier, None)


def _mix(value):
    """Official SDK wire encoding, not encryption or a request signature."""
    return bytes(byte ^ 5 for byte in value.encode("utf-8")).hex()


def _context(config):
    """Reuse the pinned client's own common parameters; never invent device values."""
    try:
        session = qishui.load_session(str(config.get("qishui_session_file") or ""))
        service = session["services"].get(qishui.API_HOST) or {}
        raw = (service.get("headers") or {}).get("x-common-params-v2", "")
    except (ValueError, OSError, TypeError, KeyError, AttributeError):
        return {}
    if not isinstance(raw, str) or not 1 <= len(raw) <= 8192:
        return {}
    parsed = parse_qs(raw, keep_blank_values=True, max_num_fields=64)
    selected = {}
    for key in _CONTEXT_KEYS:
        values = parsed.get(key)
        if not values or len(values) != 1:
            continue
        value = values[0]
        if (isinstance(value, str) and len(value) <= 200
                and not any(ord(char) < 32 or ord(char) == 127 for char in value)):
            selected[key] = value
    return selected


def _secret(value):
    return (isinstance(value, str) and 1 <= len(value) <= 32768
            and value.isascii() and all(32 < ord(char) < 127 for char in value))


def _post(client, path, form, params):
    headers = {"accept": "application/json",
               "content-type": "application/x-www-form-urlencoded"}
    for cookie in client.cookies.jar:
        if (cookie.name in {"passport_csrf_token", "passport_csrf_token_default"}
                and cookie.domain.lstrip(".") in {qishui.API_HOST, "qishui.com"}):
            headers["x-tt-passport-csrf-token"] = cookie.value
            if cookie.name == "passport_csrf_token":
                break
    # BaseAccountApi.executePost adds this to the body as well as SDK query.
    body = urlencode({**form, "account_sdk_source": "app"}).encode("ascii")
    headers["x-ss-stub"] = hashlib.md5(body).hexdigest().upper()
    with client.stream("POST", _HOST + path, params=params,
                       headers=headers, content=body) as response:
        if response.status_code == 429:
            raise _Failure("rate_limited", http_status=429)
        if response.status_code != 200:
            raise _Failure(http_status=response.status_code)
        chunks, total = [], 0
        for chunk in response.iter_bytes(chunk_size=65536):
            total += len(chunk)
            if total > _MAX_RESPONSE:
                raise _Failure("invalid_response", http_status=200)
            chunks.append(chunk)
        value = json.loads(b"".join(chunks))
        reply_headers = response.headers
    if not isinstance(value, dict) or not isinstance(value.get("data"), dict):
        raise _Failure("invalid_response", http_status=200)
    data = value["data"]
    for part in (value, data):
        for key in ("error_code", "status_code"):
            code = part.get(key, 0)
            if type(code) is not int or code != 0:
                # AccountErrorCode in the supplied official APK: DID_EMPTY=2156.
                reason = ({2046: "verification_required", 2156: "device_context_required"}
                          .get(code, "request_failed") if type(code) is int else "request_failed")
                raise _Failure(reason, http_status=200, business_code=code)
        if any(part.get(key) for key in ("captcha", "need_verify", "need_verification",
                "need_code", "needcode", "verify_ticket", "verify_center_decision_conf")):
            raise _Failure("verification_required", http_status=200)
    if value.get("message") != "success":
        raise _Failure(http_status=200)
    return data, reply_headers


def send(payload, *, transport=None):
    """Send one code after an explicit user click. No automatic retries."""
    from . import core
    global _NEXT_SEND_AT
    if (not isinstance(payload, dict) or set(payload) != {"phone"}
            or not isinstance(payload["phone"], str)
            or not re.fullmatch(r"1[3-9][0-9]{9}", payload["phone"])):
        return _result(ok=False, reason="invalid_request")
    with _LOCK:
        _expire()
        config = core.load_config()
        try:
            login._target(config)
        except login._Failure:
            return _result(ok=False, reason="configuration_required")
        context = _context(config)
        if not context.get("device_id"):
            return _result(ok=False, reason="device_context_required")
        with core._LOCK:
            if core._BUSY:
                return _result(ok=False, reason="busy")
        if time.monotonic() < _NEXT_SEND_AT:
            return _result(ok=False, reason="rate_limited")
        for old in _ATTEMPTS.values():
            if old.stage in _ACTIVE:
                old.stage = "cancelled"
                _close(old)
        if len(_ATTEMPTS) >= 8:
            for identifier, old in list(_ATTEMPTS.items()):
                if not old.pending:
                    _close(old)
                    _ATTEMPTS.pop(identifier)
                    if len(_ATTEMPTS) < 8:
                        break
        if len(_ATTEMPTS) >= 8:
            return _result(ok=False, reason="busy")
        client = httpx.Client(timeout=httpx.Timeout(18, connect=8), trust_env=False,
                              follow_redirects=False, transport=transport)
        attempt = _Attempt(uuid.uuid4().hex, client, login._signature(config),
            "+86" + payload["phone"], expires_at=(datetime.now(_SHANGHAI)
                + timedelta(seconds=_TTL)).isoformat(timespec="seconds"),
            params={**_PARAMS, **context})
        _ATTEMPTS[attempt.login_id] = attempt
        _NEXT_SEND_AT = time.monotonic() + _SEND_INTERVAL
    try:
        _post(client, _SEND, {"mobile": attempt.mobile, "type": _mix("24"),
            "mix_mode": "1", "auto_read": "0",
            # The official 21.9.0 SaaS mapper serializes default false too.
            "unbind_exist": _mix("0"), "is_from_iesaccountsaas": "1"}, attempt.params)
        with _LOCK:
            _expire()
            if attempt.stage == "sending":
                if login._signature(core.load_config()) != attempt.signature:
                    raise _Failure("context_changed")
                attempt.stage = "code_sent"
    except _Failure as exc:
        with _LOCK:
            if attempt.stage in _ACTIVE:
                _failed(attempt, exc, "send")
    except (httpx.HTTPError, ValueError, TypeError, OSError, UnicodeError, RecursionError, OverflowError):
        with _LOCK:
            if attempt.stage in _ACTIVE:
                _failed(attempt, _Failure(), "send")
    finally:
        with _LOCK:
            attempt.pending = False
            if attempt.stage not in _ACTIVE:
                _close(attempt)
    with _LOCK:
        return _result(attempt, ok=attempt.stage != "error")


def _document(attempt, headers, code):
    token = headers.get("x-tt-token")
    if (not _secret(token) or token in {attempt.mobile, code, _mix(attempt.mobile), _mix(code)}):
        raise _Failure("session_unavailable", failure_step="verify")
    native_headers = {"accept": "application/json", "x-tt-token": token}
    supplement = headers.get("x-tt-token-supplement")
    if _secret(supplement):
        native_headers["x-tt-token-supplement"] = supplement
    cookies = []
    for cookie in attempt.client.cookies.jar:
        if (cookie.domain.lstrip(".") in {qishui.API_HOST, "qishui.com"}
                and cookie.path == "/" and not cookie.is_expired()):
            cookies.append({"name": cookie.name, "value": cookie.value,
                            "domain": cookie.domain, "path": cookie.path})
    return {"format": qishui.SESSION_FORMAT, "services": {
        qishui.API_HOST: {"headers": dict(native_headers), "cookies": cookies, "common_params": {}},
        qishui.TASK_HOST: {"headers": dict(native_headers), "cookies": [], "common_params": {}}}}


def _verify_save(attempt, document, *, transport=None):
    from . import core
    config = core.load_config()
    checked = login._check(document, config, transport=transport)
    if (checked.get("stage") != "connected" or not all(checked.get(key) is True
            for key in ("ok", "connected", "api_available", "tasks_available"))):
        raise _Failure("session_unavailable")
    # Do not expose the raw response, account identity or credential path.
    connection = login._result(stage="connected", configured=True, api=True, tasks=True,
        connected=True, checked_at=checked.get("checked_at"),
        message="汽水手机会话与今日粉丝任务已通过核验。")
    created = None
    try:
        with _LOCK, login._LOCK, core._LOCK:
            _expire()
            if attempt.stage != "verifying":
                return
            config = core.load_config()
            if login._signature(config) != attempt.signature:
                raise _Failure("context_changed")
            if core._BUSY:
                raise _Failure("busy")
            folder = core.HOME / "qishui_sessions"
            folder.mkdir(parents=True, exist_ok=True)
            created = folder / ("session-" + uuid.uuid4().hex + ".json")
            fd = os.open(created, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(document, stream, ensure_ascii=False, separators=(",", ":"))
            loaded = qishui.load_session(str(created))
            if set(loaded["services"]) != {qishui.API_HOST, qishui.TASK_HOST}:
                raise _Failure("save_failed")
            changes = {"qishui_session_file": str(created.resolve()), "qishui_execution_enabled": False}
            signature = login._signature({**config, **changes})
            saved = core.save_config(changes)
            login._remember(saved, connection)
            attempt.saved_signature, attempt.connection = signature, connection
            attempt.stage, created = "success", None
    except (OSError, ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        raise _Failure("save_failed", failure_step="save") from None
    finally:
        if created is not None:
            created.unlink(missing_ok=True)


def confirm(payload, *, transport=None):
    """Consume a user-entered code once, then independently verify before save."""
    from . import core
    if (not isinstance(payload, dict) or set(payload) != {"login_id", "code"}
            or not isinstance(payload["login_id"], str)
            or not re.fullmatch(r"[a-f0-9]{32}", payload["login_id"])
            or not isinstance(payload["code"], str)
            or not re.fullmatch(r"[0-9]{4,8}", payload["code"])):
        return _result(ok=False, reason="invalid_request")
    with _LOCK:
        _expire()
        attempt = _ATTEMPTS.get(payload["login_id"])
        if attempt is None:
            return _result(stage="expired")
        if attempt.stage == "success":
            if login._signature(core.load_config()) != attempt.saved_signature:
                return _result(stage="error", reason="context_changed", ok=False)
            return _result(attempt)
        if attempt.stage not in _ACTIVE:
            return _result(attempt, ok=attempt.stage != "error")
        if attempt.pending or attempt.stage != "code_sent":
            return _result(attempt, stage="error", reason="busy", ok=False)
        if login._signature(core.load_config()) != attempt.signature:
            attempt.stage, attempt.reason = "error", "context_changed"
            _close(attempt)
            return _result(attempt, ok=False)
        with core._LOCK:
            if core._BUSY:
                return _result(attempt, stage="error", reason="busy", ok=False)
        attempt.pending, attempt.stage = True, "verifying"
    code = payload["code"]
    document = None
    phase = "confirm"
    try:
        _, headers = _post(attempt.client, _CONFIRM, {"mobile": _mix(attempt.mobile),
            "code": _mix(code), "mix_mode": "1", "user_api_need_combine": "0",
            "is_vcd_multi_account": "0", "is_from_iesaccountsaas": "1"}, attempt.params)
        with _LOCK:
            _expire()
            if attempt.stage != "verifying":
                return _result(attempt)
            if login._signature(core.load_config()) != attempt.signature:
                raise _Failure("context_changed")
            document = _document(attempt, headers, code)
        phase = "verify"
        _verify_save(attempt, document, transport=transport)
    except _Failure as exc:
        with _LOCK:
            if attempt.stage in _ACTIVE:
                _failed(attempt, exc, phase)
    except (httpx.HTTPError, ValueError, TypeError, OSError, UnicodeError, RecursionError, OverflowError):
        with _LOCK:
            if attempt.stage in _ACTIVE:
                _failed(attempt, _Failure(), phase)
    finally:
        code, document = "", None
        with _LOCK:
            attempt.pending = False
            if attempt.stage not in _ACTIVE:
                _close(attempt)
    with _LOCK:
        return _result(attempt, ok=attempt.stage != "error")


def cancel(payload):
    if (not isinstance(payload, dict) or set(payload) != {"login_id"}
            or not isinstance(payload["login_id"], str)
            or not re.fullmatch(r"[a-f0-9]{32}", payload["login_id"])):
        return _result(ok=False, reason="invalid_request")
    with _LOCK:
        _expire()
        attempt = _ATTEMPTS.get(payload["login_id"])
        if attempt is None:
            return {**_result(stage="cancelled"), "login_id": payload["login_id"]}
        if attempt.stage != "success":
            attempt.stage, attempt.reason = "cancelled", ""
            _close(attempt)
        return _result(attempt)
