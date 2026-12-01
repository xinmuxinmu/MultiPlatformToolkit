"""Official Qishui PC QR authentication; pending credentials stay in memory.

Creating a QR does not import an old session or run any fan task. A confirmed
scan is successful only after a fresh official account check and local save.
PC cookies are never relabelled as mobile/Webcast credentials.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
import re
import threading
import time
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlsplit
import uuid

import httpx
import qrcode

from . import qishui, qishui_login

_HOST = "https://api.qishui.com"
_NEXT = "https://api.qishui.com"
_SCAN = "https://bff-pc.qishui.com/light/invoke/scan_login"
_CREATE = "/passport/web/get_qrcode/"
_POLL = "/passport/web/check_qrconnect/"
_TTL = 180
_POLL_SECONDS = 2
_MAX_TRANSIENT_POLL_FAILURES = 3
_TRANSIENT_HTTP_STATUSES = {408, 425, 429, 500, 502, 503, 504}
_MAX_RESPONSE = 1024 * 1024
_LOCK = threading.RLock()
_ATTEMPTS = {}
_SHANGHAI = timezone(timedelta(hours=8))
_ACTIVE = {"waiting", "scanned", "confirming", "verifying"}
_REDIRECT_HOSTS = {"api.qishui.com", "bff-pc.qishui.com", "luna-pc.bytedance.net"}
_REASONS = {"invalid_request", "busy", "configuration_required", "invalid_response",
            "verification_required", "request_failed", "invalid_redirect",
            "session_unavailable", "context_changed", "save_failed"}
_FAILURE_STEPS = {"create", "poll", "callback", "verify", "save"}
_CONNECTION_MESSAGE = "汽水扫码会话已通过官方账号检查并连接；任务凭据尚未通过核验。"


class _Failure(Exception):
    def __init__(self, reason="request_failed", failure_step=""):
        self.reason, self.failure_step = reason, failure_step


class _TransientPoll(_Failure):
    """An explicit temporary upstream response; safe to retry within budget."""


@dataclass(repr=False)
class _Attempt:
    login_id: str
    client: httpx.Client = field(repr=False)
    signature: tuple = field(repr=False)
    token: str = field(default="", repr=False)
    frontier: bool = False
    stage: str = "waiting"
    reason: str = ""
    phone_confirmed: bool = False
    failure_step: str = ""
    transient_poll_failures: int = 0
    saved_signature: tuple | None = field(default=None, repr=False)
    connection: dict = field(default_factory=dict, repr=False)
    born: float = field(default_factory=time.monotonic)
    expires_at: str = ""
    last_poll: float = -1e9
    pending: bool = True
    closed: bool = False


def _connection(checked):
    """Keep only the PC check receipt; never return an account or credential."""
    if (not isinstance(checked, dict) or checked.get("connected") is not True
            or checked.get("stage") != "pc_connected"):
        return {}
    stamp = checked.get("checked_at")
    try:
        if not isinstance(stamp, str) or len(stamp) > 40:
            raise ValueError
        parsed = datetime.fromisoformat(stamp)
        if parsed.tzinfo is None:
            raise ValueError
        stamp = parsed.isoformat(timespec="seconds")
    except ValueError:
        stamp = None
    return {"ok": True, "stage": "pc_connected", "connected": True,
            "session_configured": True, "api_available": checked.get("api_available") is True,
            "tasks_available": False, "checked_at": stamp, "message": _CONNECTION_MESSAGE,
            "identity_verified": False, "credential_connect_supported": True,
            "native_qr_login_supported": True}


def _result(attempt=None, *, stage=None, reason="", failure_step="", ok=True, image=None):
    current = stage or (attempt.stage if attempt else "error")
    saved = current == "success" and attempt is not None and attempt.saved_signature is not None
    step = failure_step or (attempt.failure_step if attempt else "")
    value = {"ok": ok, "stage": current,
             "login_id": attempt.login_id if attempt else None,
             "scanner": "qishui", "session_saved": saved,
             "phone_confirmed": attempt is not None and attempt.phone_confirmed is True,
             "failure_step": step if current == "error" and step in _FAILURE_STEPS else "",
             "expires_at": attempt.expires_at if attempt else None,
             "poll_after_ms": 2000}
    if saved:
        value["connection"] = _connection(attempt.connection)
    if image is not None:
        value["qr_image"] = image
    if reason or attempt and attempt.reason:
        selected_reason = reason or attempt.reason
        value["reason"] = selected_reason if selected_reason in _REASONS else "request_failed"
    return value


def _close(attempt):
    attempt.token = ""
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


def _passport(client, method, path, *, params=None, form=None):
    headers = {"accept": "application/json, text/javascript"}
    for cookie in client.cookies.jar:
        if cookie.name in {"passport_csrf_token", "passport_csrf_token_default"}:
            if cookie.domain.lstrip(".") in {"qishui.com", "api.qishui.com"}:
                headers["x-tt-passport-csrf-token"] = cookie.value
                if cookie.name == "passport_csrf_token":
                    break
    kwargs = {"params": {**qishui_login.PC_PASSPORT_PARAMS, **(params or {})}, "headers": headers}
    if form is not None:
        body = urlencode(form).encode("ascii")
        headers.update({"content-type": "application/x-www-form-urlencoded",
                        "x-ss-stub": hashlib.md5(body).hexdigest().upper()})
        kwargs["content"] = body
    with client.stream(method, _HOST + path, **kwargs) as response:
        if response.status_code != 200:
            if (method == "POST" and path == _POLL
                    and response.status_code in _TRANSIENT_HTTP_STATUSES):
                # Do not read or expose an error body. Poll may retry this
                # explicit transient status a small, bounded number of times.
                raise _TransientPoll()
            raise _Failure()
        chunks, size = [], 0
        for part in response.iter_bytes(chunk_size=65536):
            size += len(part)
            if size > _MAX_RESPONSE:
                raise _Failure("invalid_response")
            chunks.append(part)
        value = json.loads(b"".join(chunks))
    if not isinstance(value, dict) or not isinstance(value.get("data"), dict):
        raise _Failure("invalid_response")
    data = value["data"]
    for body in (value, data):
        for key in ("error_code", "status_code"):
            code = body.get(key, 0)
            if type(code) is not int or code != 0:
                raise _Failure("verification_required" if code == 2046 else "request_failed")
        if any(body.get(key) for key in ("need_verify", "need_verification", "need_code",
                                       "needcode", "verify_ticket", "verify_center_decision_conf")):
            raise _Failure("verification_required")
    if value.get("message") != "success":
        raise _Failure()
    return data


def _qr_image(index_url):
    if not isinstance(index_url, str) or len(index_url) > 8192:
        raise _Failure("invalid_response")
    parsed = urlsplit(index_url)
    if (parsed.scheme != "https" or parsed.hostname != "bff-pc.qishui.com"
            or parsed.port not in (None, 443) or parsed.username or parsed.password
            or parsed.path != "/ucenter_web/app/sdk-next" or parsed.fragment):
        raise _Failure("invalid_response")
    query = parse_qs(parsed.query, max_num_fields=30)
    tokens = query.get("token")
    if (not tokens or len(tokens) != 1 or not 1 <= len(tokens[0]) <= 1024
            or not tokens[0].isascii() or any(ord(c) < 32 or ord(c) == 127 for c in tokens[0])):
        raise _Failure("invalid_response")
    scan = _SCAN + "?" + urlencode({"token": tokens[0], "os": "Windows",
                                    "computer_name": "MultiPlatformToolkit"}, quote_via=quote)
    code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=5, border=4)
    code.add_data(scan)
    code.make(fit=True)
    output = io.BytesIO()
    code.make_image(fill_color="black", back_color="white").save(output, format="PNG")
    raw = output.getvalue()
    if len(raw) > 180000:
        raise _Failure("invalid_response")
    return "data:image/png;base64," + base64.b64encode(raw).decode("ascii")


def start(payload, *, transport=None):
    """Create a real QR in an anonymous, isolated HTTP cookie jar."""
    from . import core
    if not isinstance(payload, dict) or payload:
        return _result(ok=False, reason="invalid_request", failure_step="create")
    with _LOCK:
        _expire()
        config = core.load_config()
        with core._LOCK:
            if core._BUSY:
                return _result(ok=False, reason="busy", failure_step="create")
        if config.get("provider") != "qishui":
            return _result(ok=False, reason="configuration_required", failure_step="create")
        # One active attempt per local account settings; refresh cancels the old
        # QR before issuing another. Pending network calls cannot commit later.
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
            return _result(ok=False, reason="busy", failure_step="create")
        client = httpx.Client(timeout=httpx.Timeout(18, connect=8),
                              follow_redirects=False, transport=transport)
        attempt = _Attempt(uuid.uuid4().hex, client, qishui_login._signature(config),
            expires_at=(datetime.now(_SHANGHAI) + timedelta(seconds=_TTL)).isoformat(timespec="seconds"))
        _ATTEMPTS[attempt.login_id] = attempt
    image = None
    try:
        data = _passport(client, "GET", _CREATE, params={"next": _NEXT,
            "need_logo": "false", "need_short_url": "false"})
        token = data.get("token")
        if not isinstance(token, str) or not 1 <= len(token) <= 8192 or not token.isascii():
            raise _Failure("invalid_response")
        frontier = data.get("is_frontier", False)
        if type(frontier) is not bool:
            raise _Failure("invalid_response")
        image = _qr_image(data.get("qrcode_index_url"))
        with _LOCK:
            _expire()
            if attempt.stage == "waiting":
                attempt.token, attempt.frontier = token, frontier
    except _Failure as exc:
        with _LOCK:
            if attempt.stage in _ACTIVE:
                attempt.stage, attempt.reason = "error", exc.reason
                attempt.failure_step = "create"
    except (httpx.HTTPError, ValueError, TypeError, OSError, UnicodeError, RecursionError,
            OverflowError, qrcode.exceptions.DataOverflowError):
        with _LOCK:
            if attempt.stage in _ACTIVE:
                attempt.stage, attempt.reason = "error", "request_failed"
                attempt.failure_step = "create"
    finally:
        with _LOCK:
            attempt.pending = False
            if attempt.stage not in _ACTIVE:
                _close(attempt)
    with _LOCK:
        return _result(attempt, ok=attempt.stage != "error",
                       image=image if attempt.stage == "waiting" else None)


def _redirects(attempt, destination):
    if not destination:
        return
    current = destination
    for _ in range(5):
        if (not isinstance(current, str) or len(current) > 8192
                or any(ord(c) < 32 or ord(c) == 127 for c in current)):
            raise _Failure("invalid_redirect")
        parsed = urlsplit(current)
        if (parsed.scheme != "https" or parsed.hostname not in _REDIRECT_HOSTS
                or parsed.port not in (None, 443) or parsed.username or parsed.password
                or parsed.fragment):
            raise _Failure("invalid_redirect")
        with _LOCK:
            if attempt.stage not in _ACTIVE:
                return
        with attempt.client.stream("GET", current) as response:
            # Only consume headers: callback pages may contain credentials and
            # are not needed for identity verification or display.
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("location")
                if not location:
                    raise _Failure("invalid_redirect")
                current = urljoin(current, location)
            elif response.status_code == 200:
                return
            else:
                raise _Failure("session_unavailable")
    raise _Failure("invalid_redirect")


def _document(attempt):
    cookies = []
    for row in attempt.client.cookies.jar:
        if (row.domain.lstrip(".") not in {qishui.PC_API_HOST, "qishui.com"}
                or row.path != "/" or row.is_expired()):
            continue
        cookies.append({"name": row.name, "value": row.value,
                        "domain": row.domain, "path": "/"})
    service = qishui._clean_service({"headers": {"accept": "application/json"},
        "cookies": cookies, "common_params": {}}, qishui.PC_API_HOST)
    if not service:
        raise _Failure("session_unavailable")
    return {"format": qishui.SESSION_FORMAT, "services": {qishui.PC_API_HOST: service}}


def _verify_save(attempt):
    from . import core
    document = _document(attempt)
    checked = qishui_login._check_pc(document, client=attempt.client)
    connection = _connection(checked)
    if not connection:
        raise _Failure("session_unavailable", "verify")
    # Keep cookies rotated by the independent account check, not a stale copy
    # taken before verification. The same isolated jar owns the entire login.
    document = _document(attempt)
    created = None
    try:
        with _LOCK, qishui_login._LOCK, core._LOCK:
            _expire()
            if attempt.stage not in _ACTIVE:
                return
            current_config = core.load_config()
            if qishui_login._signature(current_config) != attempt.signature:
                raise _Failure("context_changed", "save")
            if core._BUSY:
                raise _Failure("busy", "save")
            folder = core.HOME / "qishui_sessions"
            folder.mkdir(parents=True, exist_ok=True)
            created = folder / ("session-" + uuid.uuid4().hex + ".json")
            descriptor = os.open(created, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(document, stream, ensure_ascii=False, separators=(",", ":"))
            loaded = qishui.load_session(str(created))
            if set(loaded["services"]) != {qishui.PC_API_HOST}:
                raise _Failure("save_failed", "save")
            changes = {"qishui_session_file": str(created.resolve()),
                       "qishui_execution_enabled": False}
            # Resolve the committed binding before changing config so a local
            # signature failure cannot leave a path to a cleaned-up file. The
            # new file and auth generation stay protected by the same locks.
            saved_signature = qishui_login._signature({**current_config, **changes})
            config = core.save_config(changes)
            qishui_login._remember(config, connection)
            attempt.saved_signature = saved_signature
            attempt.connection = connection
            created = None
            attempt.stage = "success"
    except (OSError, ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        raise _Failure("save_failed", "save") from None
    finally:
        if created is not None:
            try:
                created.unlink(missing_ok=True)
            except OSError:
                raise _Failure("save_failed", "save") from None


def poll(payload):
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
            if attempt.stage == "success":
                with qishui_login._LOCK, core._LOCK:
                    try:
                        same_context = qishui_login._signature(core.load_config()) == attempt.saved_signature
                    except (OSError, ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
                        same_context = False
                    if not same_context:
                        attempt.stage, attempt.reason = "error", "context_changed"
                        attempt.failure_step = "poll"
                        attempt.connection = {}
            return _result(attempt, ok=attempt.stage != "error")
        if qishui_login._signature(core.load_config()) != attempt.signature:
            attempt.stage, attempt.reason = "error", "context_changed"
            attempt.failure_step = "poll"
            _close(attempt)
            return _result(attempt, ok=False)
        now = time.monotonic()
        if attempt.pending or now - attempt.last_poll < _POLL_SECONDS:
            return _result(attempt)
        attempt.pending, attempt.last_poll = True, now
        token = attempt.token
    step = "poll"
    try:
        # This form endpoint was HTTP-verified independently; the packaged JS
        # SDK also exposes a GET variant. The same fresh jar owns both calls.
        data = _passport(attempt.client, "POST", _POLL, form={"need_logo": "false",
            "need_short_url": "false", "is_frontier": str(attempt.frontier).lower(),
            "token": token, "is_new_login": "1", "next": _NEXT})
        status = data.get("status")
        with _LOCK:
            _expire()
            if status == "confirmed":
                attempt.phone_confirmed = True
            if attempt.stage not in _ACTIVE:
                return _result(attempt)
            if status in ("new", "scanned"):
                attempt.stage = "scanned" if status == "scanned" else "waiting"
            elif status == "expired":
                attempt.stage = "expired"
            elif status == "confirmed":
                attempt.stage = "verifying"
            else:
                raise _Failure("invalid_response")
        if status == "confirmed":
            # The official PC SDK supplies a success callback and verifies the
            # account directly; its SSO-only redirect branch is not used. A
            # poll redirect is therefore neither requested nor a login gate.
            with _LOCK:
                if attempt.stage not in _ACTIVE:
                    return _result(attempt)
            step = "verify"
            _verify_save(attempt)
    except _Failure as exc:
        with _LOCK:
            if attempt.stage in _ACTIVE:
                if isinstance(exc, _TransientPoll):
                    attempt.transient_poll_failures += 1
                    if attempt.transient_poll_failures >= _MAX_TRANSIENT_POLL_FAILURES:
                        attempt.stage, attempt.reason = "error", "request_failed"
                        attempt.failure_step = "poll"
                else:
                    attempt.stage, attempt.reason = "error", exc.reason
                    attempt.failure_step = exc.failure_step or step
    except (httpx.TimeoutException, httpx.NetworkError):
        with _LOCK:
            if attempt.stage in _ACTIVE:
                attempt.transient_poll_failures += 1
                if attempt.transient_poll_failures >= _MAX_TRANSIENT_POLL_FAILURES:
                    attempt.stage, attempt.reason = "error", "request_failed"
                    attempt.failure_step = "poll"
    except (httpx.HTTPError, ValueError, TypeError, OSError, UnicodeError, RecursionError, OverflowError):
        with _LOCK:
            if attempt.stage in _ACTIVE:
                attempt.stage, attempt.reason = "error", "request_failed"
                attempt.failure_step = step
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
        if attempt.stage != "success":
            attempt.stage, attempt.reason = "cancelled", ""
            _close(attempt)
        return _result(attempt)

