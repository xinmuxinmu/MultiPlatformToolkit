"""Isolated prototype for the official native Qishui QR protocol.

This module is deliberately not wired into routes or the PC login adapter. A
confirmed scan stays in ``verifying``; persistence will be enabled only after
the native credential response and independent task checks are established.
QR challenge tokens and native authentication headers occupy separate fields.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import io
import json
import re
import threading
import time
import uuid

import httpx
from PIL import Image, UnidentifiedImageError

from . import qishui, qishui_login

_HOST = "https://" + qishui.API_HOST
_SERVICE = "https://luna-pc.bytedance.net/login"
_CREATE = "/passport/mobile/get_qrcode/"
_POLL = "/passport/mobile/check_qrconnect/"
NATIVE_PASSPORT_PARAMS = {
    "aid": "8478", "app_name": "luna", "scene": "0",
    "service": _SERVICE, "passport-sdk-version": "60651",
    "request_from_account_sdk": "1", "is_from_ttaccountsdk": "1",
    "account_sdk_source": "app",
}
_TTL = 180
_POLL_SECONDS = 2
_MAX_RESPONSE = 1024 * 1024
_MAX_ATTEMPTS = 8
_LOCK = threading.RLock()
_ATTEMPTS = {}
_SHANGHAI = timezone(timedelta(hours=8))
_ACTIVE = {"waiting", "scanned", "verifying"}
_REASONS = {"invalid_request", "busy", "configuration_required",
            "invalid_response", "verification_required", "request_failed",
            "context_changed", "session_unavailable"}
_FAILURE_STEPS = {"create", "poll", "verify"}
_PNG_PREFIX = "data:image/png;base64,"


class _Failure(Exception):
    def __init__(self, reason="request_failed"):
        self.reason = reason


@dataclass(repr=False)
class _Attempt:
    login_id: str
    client: httpx.Client = field(repr=False)
    signature: tuple = field(repr=False)
    qr_token: str = field(default="", repr=False)
    native_headers: dict = field(default_factory=dict, repr=False)
    stage: str = "waiting"
    reason: str = ""
    failure_step: str = ""
    phone_confirmed: bool = False
    born: float = field(default_factory=time.monotonic)
    expires_at: str = ""
    last_poll: float = -1e9
    pending: bool = True
    closed: bool = False


def _result(attempt=None, *, stage=None, reason="", failure_step="",
            ok=True, image=None):
    current = stage or (attempt.stage if attempt else "error")
    step = failure_step or (attempt.failure_step if attempt else "")
    value = {"ok": ok, "stage": current,
             "login_id": attempt.login_id if attempt else None,
             "scanner": "qishui", "session_saved": False,
             "phone_confirmed": bool(attempt and attempt.phone_confirmed),
             "failure_step": step if current == "error" and step in _FAILURE_STEPS else "",
             "expires_at": attempt.expires_at if attempt else None,
             "poll_after_ms": _POLL_SECONDS * 1000}
    if image is not None:
        value["qr_image"] = image
    selected_reason = reason or (attempt.reason if attempt else "")
    if selected_reason:
        value["reason"] = selected_reason if selected_reason in _REASONS else "request_failed"
    return value


def _close(attempt):
    attempt.qr_token = ""
    attempt.native_headers.clear()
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
            attempt.stage = "expired"
            _close(attempt)
        if not attempt.pending and now - attempt.born >= _TTL + 60:
            _close(attempt)
            _ATTEMPTS.pop(identifier, None)


def _payload(payload):
    if (not isinstance(payload, dict) or set(payload) != {"login_id"}
            or not isinstance(payload["login_id"], str)
            or not re.fullmatch(r"[a-f0-9]{32}", payload["login_id"])):
        raise _Failure("invalid_request")
    return payload["login_id"]


def _valid_secret(value, limit=32768):
    return (isinstance(value, str) and 1 <= len(value) <= limit and value.isascii()
            and not any(ord(c) < 33 or ord(c) == 127 for c in value))


def _passport(client, path, *, params=None):
    """Use only the verified native GET shape and an attempt's fresh jar."""
    with client.stream("GET", _HOST + path,
            params={**NATIVE_PASSPORT_PARAMS, **(params or {})},
            headers={"accept": "application/json"}) as response:
        if response.status_code != 200:
            raise _Failure()
        chunks, size = [], 0
        for part in response.iter_bytes(chunk_size=65536):
            size += len(part)
            if size > _MAX_RESPONSE:
                raise _Failure("invalid_response")
            chunks.append(part)
        value = json.loads(b"".join(chunks))
        headers = response.headers
    if not isinstance(value, dict) or not isinstance(value.get("data"), dict):
        raise _Failure("invalid_response")
    data = value["data"]
    for body in (value, data):
        for key in ("error_code", "status_code"):
            code = body.get(key, 0)
            if type(code) is not int or code != 0:
                raise _Failure("verification_required" if code == 2046 else "request_failed")
        if any(body.get(key) for key in ("captcha", "need_verify",
                "need_verification", "need_code", "needcode", "verify_ticket",
                "verify_center_decision_conf")):
            raise _Failure("verification_required")
    if value.get("message") != "success":
        raise _Failure()
    return data, headers


def _qr_image(encoded):
    """Validate the native endpoint's PNG; never fetch a remote QR URL."""
    if not isinstance(encoded, str) or not 1 <= len(encoded) <= 240000:
        raise _Failure("invalid_response")
    if encoded.startswith(_PNG_PREFIX):
        encoded = encoded[len(_PNG_PREFIX):]
    try:
        raw = base64.b64decode(encoded, validate=True)
        if (not raw.startswith(b"\x89PNG\r\n\x1a\n")
                or not 24 <= len(raw) <= 180000 or raw[12:16] != b"IHDR"):
            raise ValueError
        width, height = int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")
        if width != height or not 21 <= width <= 2048:
            raise ValueError
        with Image.open(io.BytesIO(raw)) as picture:
            width, height = picture.size
            if (picture.format != "PNG" or width != height
                    or not 21 <= width <= 2048 or getattr(picture, "is_animated", False)):
                raise ValueError
            picture.verify()
    except (ValueError, OSError, UnidentifiedImageError, Image.DecompressionBombError):
        raise _Failure("invalid_response") from None
    return _PNG_PREFIX + base64.b64encode(raw).decode("ascii")


def _capture_native_headers(attempt, headers):
    """Capture only a fresh native-origin login header, never a QR field."""
    token = headers.get("x-tt-token")
    if not _valid_secret(token) or token == attempt.qr_token:
        return
    attempt.native_headers = {"x-tt-token": token}
    supplement = headers.get("x-tt-token-supplement")
    if _valid_secret(supplement):
        attempt.native_headers["x-tt-token-supplement"] = supplement


def start(payload, *, transport=None):
    """Create an anonymous native challenge without importing saved secrets."""
    from . import core
    if not isinstance(payload, dict) or payload:
        return _result(ok=False, reason="invalid_request", failure_step="create")
    with _LOCK:
        _expire()
        config = core.load_config()
        with core._LOCK:
            if core._BUSY:
                return _result(ok=False, reason="busy", failure_step="create")
        try:
            qishui_login._target(config)
        except qishui_login._Failure:
            return _result(ok=False, reason="configuration_required", failure_step="create")
        for old in _ATTEMPTS.values():
            if old.stage in _ACTIVE:
                old.stage = "cancelled"
                _close(old)
        if len(_ATTEMPTS) >= _MAX_ATTEMPTS:
            for identifier, old in list(_ATTEMPTS.items()):
                if not old.pending:
                    _close(old)
                    _ATTEMPTS.pop(identifier)
                    if len(_ATTEMPTS) < _MAX_ATTEMPTS:
                        break
        if len(_ATTEMPTS) >= _MAX_ATTEMPTS:
            return _result(ok=False, reason="busy", failure_step="create")
        client = httpx.Client(timeout=httpx.Timeout(18, connect=8),
                              follow_redirects=False, trust_env=False, transport=transport)
        attempt = _Attempt(uuid.uuid4().hex, client, qishui_login._signature(config),
            expires_at=(datetime.now(_SHANGHAI) + timedelta(seconds=_TTL)).isoformat(timespec="seconds"))
        _ATTEMPTS[attempt.login_id] = attempt
    image = None
    try:
        data, _ = _passport(client, _CREATE)
        token = data.get("token")
        if not _valid_secret(token, 8192):
            raise _Failure("invalid_response")
        image = _qr_image(data.get("qrcode"))
        with _LOCK:
            _expire()
            if attempt.stage == "waiting":
                if qishui_login._signature(core.load_config()) != attempt.signature:
                    raise _Failure("context_changed")
                attempt.qr_token = token
    except _Failure as exc:
        with _LOCK:
            if attempt.stage in _ACTIVE:
                attempt.stage, attempt.reason, attempt.failure_step = "error", exc.reason, "create"
    except (httpx.HTTPError, ValueError, TypeError, OSError, UnicodeError, RecursionError,
            OverflowError):
        with _LOCK:
            if attempt.stage in _ACTIVE:
                attempt.stage, attempt.reason, attempt.failure_step = "error", "request_failed", "create"
    finally:
        with _LOCK:
            attempt.pending = False
            if attempt.stage not in _ACTIVE:
                _close(attempt)
    with _LOCK:
        return _result(attempt, ok=attempt.stage != "error",
                       image=image if attempt.stage == "waiting" else None)


def poll(payload):
    """Observe scan state; confirmation alone never saves a session."""
    from . import core
    try:
        identifier = _payload(payload)
    except _Failure as exc:
        return _result(ok=False, reason=exc.reason, failure_step="poll")
    with _LOCK:
        _expire()
        attempt = _ATTEMPTS.get(identifier)
        if attempt is None:
            return _result(stage="expired")
        if attempt.stage not in _ACTIVE:
            return _result(attempt, ok=attempt.stage != "error")
        if qishui_login._signature(core.load_config()) != attempt.signature:
            attempt.stage, attempt.reason, attempt.failure_step = "error", "context_changed", "poll"
            _close(attempt)
            return _result(attempt, ok=False)
        now = time.monotonic()
        if attempt.pending or attempt.stage == "verifying" or now - attempt.last_poll < _POLL_SECONDS:
            return _result(attempt)
        attempt.pending, attempt.last_poll = True, now
        token = attempt.qr_token
    try:
        data, headers = _passport(attempt.client, _POLL, params={"token": token})
        status = data.get("status")
        with _LOCK:
            _expire()
            if attempt.stage not in _ACTIVE:
                return _result(attempt)
            if qishui_login._signature(core.load_config()) != attempt.signature:
                raise _Failure("context_changed")
            if status in ("new", "scanned"):
                attempt.stage = "scanned" if status == "scanned" else "waiting"
            elif status == "expired":
                attempt.stage = "expired"
            elif status == "confirmed":
                attempt.phone_confirmed = True
                _capture_native_headers(attempt, headers)
                attempt.stage = "verifying"
            else:
                raise _Failure("invalid_response")
    except _Failure as exc:
        with _LOCK:
            if attempt.stage in _ACTIVE:
                attempt.stage, attempt.reason, attempt.failure_step = "error", exc.reason, "poll"
    except (httpx.HTTPError, ValueError, TypeError, OSError, UnicodeError, RecursionError, OverflowError):
        with _LOCK:
            if attempt.stage in _ACTIVE:
                attempt.stage, attempt.reason, attempt.failure_step = "error", "request_failed", "poll"
    finally:
        with _LOCK:
            attempt.pending = False
            if attempt.stage not in _ACTIVE:
                _close(attempt)
    with _LOCK:
        return _result(attempt, ok=attempt.stage != "error")


def cancel(payload):
    try:
        identifier = _payload(payload)
    except _Failure as exc:
        return _result(ok=False, reason=exc.reason)
    with _LOCK:
        _expire()
        attempt = _ATTEMPTS.get(identifier)
        if attempt is None:
            return _result(stage="cancelled") | {"login_id": identifier}
        attempt.stage, attempt.reason = "cancelled", ""
        _close(attempt)
        return _result(attempt)
