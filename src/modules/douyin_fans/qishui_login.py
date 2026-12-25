"""Host-scoped connection and verification of Qishui credentials.

Capture connection is an explicit
credential operation, separate from historical capture import; all credentials
stay private and must pass fresh, read-only verification before being saved.
"""
from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import threading
import time
from urllib.parse import parse_qs
import uuid
import zipfile

import httpx

from . import fans_tasks, qishui, qishui_capture
from .qishui_listening_media import _request_head

_LOCK = threading.RLock()
_CACHE = {}
_AUTH_GENERATION = 0
_TTL = 300
_MAX_RESPONSE = 2 * 1024 * 1024
_SHANGHAI = timezone(timedelta(hours=8))
PC_PASSPORT_PARAMS = {"aid": "386088", "language": "zh",
    "account_sdk_source": "web", "passport_jssdk_version": "4.0.2",
    "passport_jssdk_type": "lite", "is_from_ttaccountsdk": "1",
    "is_new_login": "1", "device_platform": "PC", "version_code": "2.1.0"}
_CONFIG_FIELDS = ("provider", "qishui_session_file", "qishui_capture_file",
                  "qishui_artist_id", "qishui_anchor_uid", "qishui_room_id",
                  "qishui_execution_enabled")


class _Failure(Exception):
    def __init__(self, stage, message):
        self.stage, self.message = stage, message


def _result(*, stage="disconnected", configured=False, ok=True, api=False, tasks=False,
            connected=False, checked_at=None, message="尚未连接汽水本机会话。"):
    return {"ok": ok, "stage": stage, "connected": connected,
            "session_configured": configured, "api_available": api,
            "tasks_available": tasks, "checked_at": checked_at, "message": message,
            "identity_verified": False, "credential_connect_supported": True,
            "native_qr_login_supported": True}


def _target(config):
    artist, anchor = config.get("qishui_artist_id"), config.get("qishui_anchor_uid")
    room = config.get("qishui_room_id") or "0"
    if (config.get("provider") != "qishui" or qishui._id(artist) != artist
            or not artist or qishui._id(anchor) != anchor or not anchor
            or qishui._id(room) != room):
        raise _Failure("configuration_required", "请先保存汽水模式及有效的歌手、主播和直播间配置。")
    return artist, anchor, room


def _key(config):
    return (qishui.session_scope(config.get("qishui_session_file", "")),
            config.get("provider"), config.get("qishui_artist_id"),
            config.get("qishui_anchor_uid"), config.get("qishui_room_id") or "0")


def _signature(config):
    return tuple(config.get(field) for field in _CONFIG_FIELDS), _key(config), _AUTH_GENERATION


def _cached(config):
    item = _CACHE.get(_key(config))
    if item and 0 <= time.monotonic() - item[0] <= _TTL:
        return dict(item[1])
    return None


def _remember(config, result):
    _CACHE.clear()
    _CACHE[_key(config)] = (time.monotonic(), dict(result))


def status(*, config=None):
    """Return only local configuration and a short-lived safe check receipt."""
    from . import core
    with _LOCK:
        config = dict(config) if isinstance(config, dict) else core.load_config()
        configured = bool(config.get("qishui_session_file"))
        if not configured:
            return {**_result(), "session_kind": "unknown"}
        session_kind = "unknown"
        try:
            expected_scope = config.get("_session_scope")
            session = qishui.load_session(config["qishui_session_file"], expected_scope=expected_scope)
            services = set(session["services"])
            if services == {qishui.PC_API_HOST}:
                session_kind = "pc"
            elif {qishui.API_HOST, qishui.TASK_HOST} <= services:
                session_kind = "native"
            if services != {qishui.PC_API_HOST}:
                _target(config)
            loaded_scope = session.get("scope") or expected_scope or qishui.session_scope(config["qishui_session_file"])
            cached = _cached(config)
            if qishui.session_scope(config["qishui_session_file"]) != loaded_scope:
                raise ValueError
        except (ValueError, _Failure):
            return {**_result(stage="session_invalid", configured=True, ok=False,
                            message="本机会话尚不可用，请重新连接并检查登录状态。"),
                    "session_kind": "unknown"}
        return {**(cached or _result(stage="configured", configured=True,
            message="已配置本机会话，尚需只读检查当前登录状态。")), "session_kind": session_kind}


def _local_file(value):
    if (not isinstance(value, str) or not value or len(value) > 4096
            or any(ord(char) < 32 or ord(char) == 127 for char in value)
            or value.startswith(("\\", "//")) or "://" in value):
        raise _Failure("invalid_request", "请选择有效的本机会话 JSON 或抓包 ZIP 文件。")
    try:
        path = Path(value)
        if not path.is_absolute():
            raise ValueError
        path = path.resolve(strict=True)
        if not path.is_file():
            raise ValueError
        return path
    except (OSError, ValueError, RuntimeError):
        raise _Failure("invalid_request", "本机文件无法读取，请重新选择。") from None


def _session_document(path):
    raw = qishui._read_session_bytes(str(path))
    session = qishui.load_session(str(path), expected_scope=hashlib.sha256(raw).hexdigest())
    document = {"format": qishui.SESSION_FORMAT, "services": session["services"]}
    original = json.loads(raw.decode("utf-8-sig"))
    if original.get("expires_at") is not None:
        document["expires_at"] = original["expires_at"]
    if set(document["services"]) not in ({qishui.API_HOST, qishui.TASK_HOST}, {qishui.PC_API_HOST}):
        raise _Failure("session_invalid", "连接需要分别提供汽水 API 与粉丝任务服务的有效会话。")
    return document


def _capture_document(path, target):
    artist, anchor, room = target
    services, tokens, omitted_optional = {}, set(), set()
    try:
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
            if len(members) > qishui_capture.MAX_MEMBERS:
                raise ValueError
            total = 0
            for member in members:
                parts = PurePosixPath(member.filename.replace("\\", "/")).parts
                if member.is_dir() or "__MACOSX" in parts or not member.filename.lower().endswith(".txt"):
                    continue
                total += member.file_size
                if (member.flag_bits & 1 or member.file_size > qishui_capture.MAX_RECORD_BYTES
                        or total > qishui_capture.MAX_TOTAL_BYTES
                        or member.file_size > max(1, member.compress_size) * qishui_capture.MAX_COMPRESSION_RATIO):
                    raise ValueError
                with archive.open(member) as stream:
                    raw = stream.read(qishui_capture.MAX_RECORD_BYTES + 1)
                if len(raw) != member.file_size or len(raw) > qishui_capture.MAX_RECORD_BYTES:
                    raise ValueError
                try:
                    text = raw.decode("utf-8-sig")
                except UnicodeError:
                    continue
                url, headers = _request_head(text)
                if url is None or url.hostname not in (qishui.API_HOST, qishui.TASK_HOST):
                    continue
                record = qishui_capture._record(raw, 0)
                if not record or record["status"] != 200 or not qishui_capture._business_ok(record["response"]):
                    continue
                if url.hostname == qishui.TASK_HOST:
                    query = record["query"]
                    if (record["method"] != "GET" or url.path != fans_tasks.TASK_PATH
                            or query.get("source") != ["12"] or query.get("object_id") != [artist]
                            or query.get("anchor_id") != [anchor] or query.get("room_id") != [room]):
                        continue
                token = headers.get("x-tt-token")
                if not token:
                    continue
                params = parse_qs(url.query, max_num_fields=200)
                common = {}
                for key, values in params.items():
                    if key in qishui._COMMON_PARAMS:
                        if len(values) != 1:
                            raise ValueError
                        common[key] = values[0]
                cleaned = qishui._clean_service({"headers": headers, "cookies": [],
                    "common_params": common}, url.hostname)
                if not cleaned or cleaned["headers"].get("x-tt-token") != token:
                    continue
                tokens.add(token)
                if len(tokens) != 1:
                    raise _Failure("capture_ambiguous", "抓包含多个登录上下文，未选择或混合账号，请提供单一会话文件。")
                existing = services.get(url.hostname)
                if existing:
                    for category in ("headers", "common_params"):
                        for key, value in cleaned[category].items():
                            context_key = (url.hostname, category, key)
                            if context_key in omitted_optional:
                                continue
                            if key in existing[category] and existing[category][key] != value:
                                # A capture can span rotation of this optional
                                # API hint without changing the login token.
                                # Omit all versions; only live checks can prove
                                # the remaining complete context is usable.
                                if context_key == (qishui.API_HOST, "headers", "x-ss-cookie"):
                                    existing[category].pop(key)
                                    omitted_optional.add(context_key)
                                    continue
                                raise _Failure("capture_ambiguous", "抓包的客户端上下文存在冲突，未混合连接。")
                            existing[category][key] = value
                else:
                    services[url.hostname] = cleaned
    except _Failure:
        raise
    except (OSError, ValueError, TypeError, RuntimeError, NotImplementedError, zipfile.BadZipFile):
        raise _Failure("capture_invalid", "抓包文件无效或超过安全读取限制，未连接登录态。") from None
    if len(tokens) != 1 or set(services) != {qishui.API_HOST, qishui.TASK_HOST}:
        raise _Failure("capture_invalid", "抓包未提供目标匹配且同一登录上下文的两个服务会话。")
    return {"format": qishui.SESSION_FORMAT, "services": services}


def _json_get(client, path, params, *, headers=None):
    with client.stream("GET", path, params=params, headers=headers) as response:
        if response.status_code != 200:
            raise ValueError
        chunks, total = [], 0
        for chunk in response.iter_bytes(chunk_size=65536):
            total += len(chunk)
            if total > _MAX_RESPONSE:
                raise ValueError
            chunks.append(chunk)
        value = json.loads(b"".join(chunks))
        if (not isinstance(value, dict) or "status_code" in value
                and (type(value["status_code"]) is not int or value["status_code"] != 0)):
            raise ValueError
        return value, response.headers


def _check_pc(document, *, transport=None, client=None):
    """Verify PC passport cookies without converting them into mobile tokens."""
    stamp = datetime.now(_SHANGHAI).isoformat(timespec="seconds")
    out = _result(stage="verification_failed", configured=True, ok=False, checked_at=stamp,
                  message="扫码会话尚未通过官方账号检查，原配置保持不变。")
    service = qishui._clean_service(document.get("services", {}).get(qishui.PC_API_HOST),
                                    qishui.PC_API_HOST)
    if not service:
        return out
    jar = httpx.Cookies()
    for row in service["cookies"]:
        jar.set(row["name"], row["value"], domain=row["domain"], path="/")
    headers = dict(service["headers"])
    for row in service["cookies"]:
        if row["name"] in {"passport_csrf_token", "passport_csrf_token_default"}:
            headers["x-tt-passport-csrf-token"] = row["value"]
            if row["name"] == "passport_csrf_token":
                break
    try:
        context = nullcontext(client) if client is not None else httpx.Client(
                          base_url="https://" + qishui.PC_API_HOST, headers=headers,
                          cookies=jar, timeout=httpx.Timeout(18, connect=8),
                          follow_redirects=False, transport=transport)
        with context as active_client:
            value, _ = _json_get(active_client, "https://" + qishui.PC_API_HOST
                                + "/passport/account/info/v2/", PC_PASSPORT_PARAMS, headers=headers)
        data = value.get("data")
        if (value.get("message") != "success" or not isinstance(data, dict)
                or any("error_code" in body and (type(body["error_code"]) is not int
                    or body["error_code"] != 0) for body in (value, data))
                or ("is_login" in data and not (data["is_login"] is True
                    or type(data["is_login"]) is int and data["is_login"] == 1))
                or any(body.get(key) for body in (value, data) for key in
                    ("need_verify", "need_verification", "need_code", "needcode",
                     "verify_ticket", "verify_center_decision_conf"))):
            return out
        uid = qishui._id(data.get("user_id_str") or data.get("user_id"))
        if not uid or int(uid) <= 0:
            return out
        out.update(ok=True, stage="pc_connected", connected=True, api_available=True,
            message="汽水扫码会话已通过官方账号检查并连接；任务凭据尚未通过核验。")
        return out
    except (httpx.HTTPError, ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        return out


def _native_session_expired(client, params, headers):
    """Diagnose one explicit logout; never adopt a heartbeat's credentials."""
    query = {**params, "is_from_ttaccountsdk": 1}
    sdk = headers.get("passport-sdk-version")
    if (isinstance(sdk, str) and 0 < len(sdk) <= 128 and sdk.isascii()
            and not any(ord(char) < 32 or ord(char) == 127 for char in sdk)):
        query["passport-sdk-version"] = sdk
    value, _ = _json_get(client, "/passport/token/beat/v2/", query)
    data = value.get("data")
    return (value.get("message") == "error" and isinstance(data, dict)
            and type(data.get("error_code")) is int and data["error_code"] == 401
            and data.get("error_name") == "session_expired")


def _check(document, config, *, transport=None):
    if set(document.get("services", {})) == {qishui.PC_API_HOST}:
        return _check_pc(document, transport=transport)
    artist, anchor, room = _target(config)
    api = document["services"].get(qishui.API_HOST)
    task = document["services"].get(qishui.TASK_HOST)
    stamp = datetime.now(_SHANGHAI).isoformat(timespec="seconds")
    out = _result(stage="verification_failed", configured=True, ok=False, checked_at=stamp,
                  message="汽水会话检查未通过，原配置保持不变。")
    if not api or not task:
        return out
    jar = httpx.Cookies()
    for row in api["cookies"]:
        jar.set(row["name"], row["value"], domain=row["domain"], path="/")
    params = {**api["common_params"], "aid": 8478, "app_name": "luna", "device_platform": "iphone"}
    try:
        with httpx.Client(base_url="https://" + qishui.API_HOST, headers=api["headers"],
                          cookies=jar, timeout=httpx.Timeout(18, connect=8),
                          follow_redirects=False, transport=transport) as client:
            settings, headers = _json_get(client, "/luna/user/settings", params)
            if not isinstance(settings.get("luna_user_settings"), dict):
                return out
            if headers.get("x-tt-agw-login") != "1":
                if (headers.get("x-tt-agw-login") == "0"
                        and _native_session_expired(client, params, api["headers"])):
                    out.update(stage="session_expired",
                        message="官方已确认汽水原生会话过期，请重新登录后更新任务会话；原配置与执行记录保持不变。")
                # A heartbeat response, including a success or token headers,
                # is not a login check or permission to save new credentials.
                return out
            # The account is logged in. A transient empty artist page does not
            # imply logout, and must never substitute for matching the target.
            out.update(stage="artist_unavailable",
                       message="汽水账号已通过登录检查，暂时无法核对歌手资料，请稍后重试。")
            status, body, _ = qishui._read_artist_page(client, artist, params, limit=_MAX_RESPONSE)
            if status != 200 or not body or len(body) > _MAX_RESPONSE:
                return out
            metadata = json.loads(body)
            if (not isinstance(metadata, dict) or "status_code" in metadata
                    and (type(metadata["status_code"]) is not int or metadata["status_code"] != 0)):
                return out
            info = qishui.parse_artist(metadata, artist, secrets=qishui._service_secrets(api))
            if info.get("id") != artist or info.get("anchor_uid") != anchor:
                out.update(stage="artist_mismatch", message="歌手资料与粉丝团目标未能匹配，请核对设置。")
                return out
        out.update(api_available=True, stage="verification_failed",
                   message="汽水账号和歌手资料已核对，暂时无法确认今日粉丝任务，请稍后重试。")
        listed = fans_tasks.fetch_tasks({"artist_id": artist, "anchor_uid": anchor, "room_id": room},
            app_context="qishui", headers=task["headers"], cookies=task["cookies"],
            common_params=task["common_params"], transport=transport)
        observed = datetime.fromisoformat(listed.get("observed_at") or "")
        now = datetime.now(_SHANGHAI)
        if (not listed.get("ok") or observed.tzinfo is None
                or listed.get("observed_date") != now.date().isoformat()
                or observed.astimezone(_SHANGHAI).date() != now.date()
                or not -30 <= (now - observed).total_seconds() <= _TTL):
            return out
        out.update(ok=True, stage="connected", connected=True, tasks_available=True,
                   message="汽水 API 与今日粉丝任务会话已通过只读检查；执行开关由本人单独开启。")
        return out
    except (httpx.HTTPError, ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        return out


def connect(payload, *, transport=None):
    """Verify explicitly selected local credentials, then save a new private copy."""
    from . import core
    with _LOCK:
        config = core.load_config()
        configured = bool(config.get("qishui_session_file"))
        created = None
        try:
            if (not isinstance(payload, dict) or len(payload) != 1
                    or not set(payload) <= {"session_file", "capture_file"}):
                raise _Failure("invalid_request", "请只提供一个本机会话 JSON 或本人授权抓包 ZIP。")
            if config.get("provider") != "qishui":
                raise _Failure("configuration_required", "请先保存汽水模式。")
            with core._LOCK:
                if core._BUSY:
                    raise _Failure("busy", "任务正在执行，请结束后再连接或更换会话。")
            signature = _signature(config)
            kind = next(iter(payload))
            path = _local_file(payload[kind])
            document = (_session_document(path) if kind == "session_file"
                        else _capture_document(path, _target(config)))
            checked = _check(document, config, transport=transport)
            if not checked["connected"]:
                checked["session_configured"] = configured
                return checked
            folder = core.HOME / "qishui_sessions"
            folder.mkdir(parents=True, exist_ok=True)
            created = folder / ("session-" + uuid.uuid4().hex + ".json")
            fd = os.open(created, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(document, stream, ensure_ascii=False, separators=(",", ":"))
            saved = qishui.load_session(str(created))
            if set(saved["services"]) != set(document["services"]):
                raise ValueError
            with core._LOCK:
                if _signature(core.load_config()) != signature:
                    raise _Failure("context_changed", "检查期间配置或原会话已变化，请重新连接。")
                update = {"qishui_session_file": str(created), "qishui_execution_enabled": False}
                if kind == "capture_file":
                    update["qishui_capture_file"] = str(path)
                saved_config = core.save_config(update)
            _remember(saved_config, checked)
            created = None
            return checked
        except _Failure as exc:
            return _result(stage=exc.stage, configured=configured, ok=False, message=exc.message)
        except (OSError, ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
            return _result(stage="connection_failed", configured=configured, ok=False,
                           message="汽水会话未能连接或保存，原配置保持不变。")
        finally:
            if created is not None:
                try:
                    created.unlink(missing_ok=True)
                except OSError:
                    pass


def verify(*, transport=None):
    """Run fixed, read-only checks for the current saved native session."""
    from . import core
    with _LOCK:
        config = core.load_config()
        configured = bool(config.get("qishui_session_file"))
        try:
            signature = _signature(config)
            if not configured:
                return _result(ok=False, message="请先连接汽水本机会话。")
            document = _session_document(_local_file(config["qishui_session_file"]))
            checked = _check(document, config, transport=transport)
            if _signature(core.load_config()) != signature:
                return _result(stage="context_changed", configured=True, ok=False,
                               message="检查期间配置或会话已变化，请重新检查。")
            _remember(config, checked)
            return checked
        except _Failure as exc:
            return _result(stage=exc.stage, configured=configured, ok=False, message=exc.message)
        except (OSError, ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
            return _result(stage="session_invalid", configured=configured, ok=False,
                           message="本机会话无效或已过期，请重新连接。")


def disconnect():
    """Forget the configured credential path; do not delete existing credentials."""
    from . import core
    global _AUTH_GENERATION
    with _LOCK:
        try:
            core.save_config({"qishui_session_file": "", "qishui_execution_enabled": False})
        except (OSError, ValueError):
            return _result(stage="busy", configured=bool(core.load_config().get("qishui_session_file")),
                           ok=False, message="当前任务或本地保存尚未结束，未断开原会话。")
        _CACHE.clear()
        # Invalidate even a pending QR created while already disconnected.
        # Its config signature would otherwise remain byte-for-byte identical.
        _AUTH_GENERATION += 1
        return _result(message="已断开本机会话并关闭汽水执行开关。")
