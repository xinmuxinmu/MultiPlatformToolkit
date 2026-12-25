"""Import a signed-in Android client's own credentials through adb.

This is the only login path that yields a mobile task session: PC QR sessions
belong to ``api.qishui.com`` and the SaaS passport SMS flow rejects requests
without a registered device context (``2156 DID_EMPTY``). The client already
holds both the token and the cookies, so they are read from the app's private
storage and re-checked against the official account, artist and task services
before anything is saved. No credential value is returned to callers.
"""
from __future__ import annotations

from datetime import timedelta, timezone
import json
import os
import re
import shutil
import subprocess
import threading
import uuid

from . import native_cookie_store, qishui, qishui_login

PACKAGE = "com.luna.music"
_COOKIE_PATH = "/data/data/com.luna.music/shared_prefs/cookieStore.xml"
_TOKEN_PATH = "/data/data/com.luna.music/shared_prefs/token_shared_preference.xml"
_PORTS = ("16384", "7555", "5555", "62001", "21503")
_ADB_CANDIDATES = (
    r"C:\Program Files\i4Tools9\files\adb\adb.exe",
    r"C:\Program Files\MuMuPlayer-12.0\shell\adb.exe",
    r"C:\Program Files\Netease\MuMuPlayer-12.0\shell\adb.exe",
    r"C:\Program Files (x86)\MuMuPlayer-12.0\shell\adb.exe",
)
_TOKEN_HEADERS = {"X-Tt-Token": "x-tt-token",
                  "x-tt-token-supplement": "x-tt-token-supplement",
                  "bd-ticket-guard-key-sign": "bd-ticket-guard-key-sign",
                  "x-tt-token-timestamp": "x-tt-token-timestamp"}
_DOMAINS = ("qishui.com", "snssdk.com", "amemv.com")
_MAX_BYTES = 2 * 1024 * 1024
_TIMEOUT = 25
_LOCK = threading.RLock()
_SHANGHAI = timezone(timedelta(hours=8))
_REASONS = {"invalid_request", "adb_unavailable", "device_unavailable", "app_not_installed",
            "root_required", "credential_unavailable", "session_unavailable", "busy",
            "configuration_required", "save_failed", "context_changed"}


class _Failure(Exception):
    def __init__(self, reason="credential_unavailable", message=""):
        self.reason = reason if reason in _REASONS else "credential_unavailable"
        self.message = message


def _result(*, ok=True, stage="idle", reason="", message="", **extra):
    value = {"ok": ok, "stage": stage, "message": message, "devices": extra.pop("devices", [])}
    if reason:
        value["reason"] = reason
    value.update(extra)
    return value


def adb_binary():
    found = shutil.which("adb")
    if found:
        return found
    for candidate in _ADB_CANDIDATES:
        if os.path.isfile(candidate):
            return candidate
    return ""


def _run(adb, *args, timeout=_TIMEOUT):
    """Run adb without a shell; PATH conversion of device paths is avoided."""
    environment = {**os.environ, "MSYS_NO_PATHCONV": "1", "MSYS2_ARG_CONV_EXCL": "*"}
    try:
        completed = subprocess.run([adb, *args], capture_output=True, text=True,
                                   timeout=timeout, encoding="utf-8", errors="replace",
                                   env=environment,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        raise _Failure("adb_unavailable", "未能执行 adb，请确认已安装并加入 PATH。") from None
    return completed.stdout or ""


def _devices(adb):
    _run(adb, "start-server")
    seen = []
    for port in _PORTS:
        serial = "127.0.0.1:" + port
        if "connected" in _run(adb, "connect", serial):
            seen.append(serial)
    listing = _run(adb, "devices")
    for line in listing.splitlines()[1:]:
        serial = line.split("\t")[0].strip()
        if serial and serial not in seen and line.rstrip().endswith("device"):
            seen.append(serial)
    live = []
    for serial in seen:
        state = _run(adb, "-s", serial, "get-state").strip()
        if state == "device":
            model = _run(adb, "-s", serial, "shell", "getprop ro.product.model").strip()
            live.append({"serial": serial, "model": model[:60]})
    return live


def scan():
    """Report adb, devices and whether the client is installed; read no data."""
    from . import core
    adb = adb_binary()
    if not adb:
        return _result(ok=False, stage="error", reason="adb_unavailable",
                       message="未找到 adb，请安装后重试。")
    try:
        devices = _devices(adb)
    except _Failure as exc:
        return _result(ok=False, stage="error", reason=exc.reason, message=exc.message)
    for device in devices:
        installed = PACKAGE in _run(adb, "-s", device["serial"], "shell",
                                    "pm list packages " + PACKAGE)
        device["app_installed"] = installed
    if not devices:
        return _result(ok=False, stage="error", reason="device_unavailable",
                       message="没有连接到已启动的模拟器或设备。")
    return _result(stage="scanned", message="已发现可用的 Android 设备。", devices=devices)


def _token_values(adb, serial):
    raw = _run(adb, "-s", serial, "shell", "cat " + _TOKEN_PATH)
    if not isinstance(raw, str) or not 1 <= len(raw) <= _MAX_BYTES:
        raise _Failure("credential_unavailable", "未能读取客户端 token，请确认已登录并已开启 root。")
    values = {}
    for name, value in re.findall(r'name="([^"]+)"[^>]*>([^<]*)<', raw):
        values[name] = "".join(value.split())
    token = values.get("X-Tt-Token", "")
    if not token or not token.isascii() or len(token) > 8192:
        raise _Failure("credential_unavailable", "客户端尚未登录，未找到有效 token。")
    return values


def _cookie_rows(adb, serial):
    raw = _run(adb, "-s", serial, "shell", "cat " + _COOKIE_PATH)
    if not isinstance(raw, str) or not raw.strip():
        raise _Failure("credential_unavailable", "未能读取客户端 Cookie 存储，请确认已登录并已开启 root。")
    try:
        rows = native_cookie_store.decode_store(raw.encode("utf-8"), _DOMAINS,
                                                include_expired=False)
    except (native_cookie_store.CookieFormatError, UnicodeError):
        raise _Failure("credential_unavailable", "客户端 Cookie 存储无法解析。") from None
    if not rows:
        raise _Failure("credential_unavailable", "客户端 Cookie 存储里没有有效登录凭据。")
    return rows


def build_document(rows, values, *, model="", version_name="", version_code=""):
    """Compose the native session exactly as the client itself would send it."""
    headers = {"accept": "application/json",
               "user-agent": f"Luna/{version_name or '21.9.0'} (Linux; U; Android; zh_CN; "
                             f"{model or 'android'}) Cronet"}
    for source, header in _TOKEN_HEADERS.items():
        value = values.get(source)
        if value:
            headers[header] = value
    api_cookies = [{"name": row["name"], "value": row["value"], "domain": ".qishui.com", "path": "/"}
                   for row in rows if row["domain"].lstrip(".").endswith("qishui.com")]
    # The client shares its cookie jar across its own hosts; the task service
    # needs the same values under its own domain.
    task_cookies = [{"name": row["name"], "value": row["value"], "domain": ".amemv.com", "path": "/"}
                    for row in rows]
    if not api_cookies:
        raise _Failure("credential_unavailable", "客户端 Cookie 中没有汽水站点凭据。")
    common = {"channel": "official", "ac": "wifi", "language": "zh"}
    if model:
        common["device_type"] = model[:60]
    if version_name:
        common["version_name"] = version_name[:40]
    if version_code:
        common["version_code"] = version_code[:40]
        common["build_number"] = version_code[:40]
    return {"format": qishui.SESSION_FORMAT, "services": {
        qishui.API_HOST: {"headers": dict(headers), "cookies": api_cookies, "common_params": {}},
        qishui.TASK_HOST: {"headers": dict(headers), "cookies": task_cookies,
                           "common_params": common}}}


def _package_version(adb, serial):
    dump = _run(adb, "-s", serial, "shell", "dumpsys package " + PACKAGE)
    version_name = re.search(r"versionName=([0-9A-Za-z._-]{1,40})", dump)
    version_code = re.search(r"versionCode=(\d{1,12})", dump)
    return (version_name.group(1) if version_name else "",
            version_code.group(1) if version_code else "")


def import_session(payload, *, transport=None):
    """Read the client's credentials for one explicit device, verify, then save."""
    from . import core
    if (not isinstance(payload, dict) or set(payload) != {"serial"}
            or not isinstance(payload["serial"], str)
            or not re.fullmatch(r"[0-9A-Za-z.:_-]{1,64}", payload["serial"])):
        return _result(ok=False, stage="error", reason="invalid_request",
                       message="请提供本次要导入的设备序列号。")
    with _LOCK:
        config = core.load_config()
        try:
            qishui_login._target(config)
        except qishui_login._Failure:
            return _result(ok=False, stage="error", reason="configuration_required",
                           message="请先保存汽水模式与目标歌手设置。")
        with core._LOCK:
            if core._BUSY:
                return _result(ok=False, stage="error", reason="busy",
                               message="任务正在执行，请结束后再导入登录。")
        adb = adb_binary()
        if not adb:
            return _result(ok=False, stage="error", reason="adb_unavailable",
                           message="未找到 adb，无法读取客户端凭据。")
        serial = payload["serial"]
        try:
            if _run(adb, "-s", serial, "get-state").strip() != "device":
                raise _Failure("device_unavailable", "该设备当前不可用。")
            if PACKAGE not in _run(adb, "-s", serial, "shell", "pm list packages " + PACKAGE):
                raise _Failure("app_not_installed", "该设备未安装汽水音乐客户端。")
            identity = _run(adb, "-s", serial, "shell", "id").strip()
            if "uid=0" not in identity:
                _run(adb, "-s", serial, "root")
                if "uid=0" not in _run(adb, "-s", serial, "shell", "id").strip():
                    raise _Failure("root_required", "读取客户端凭据需要该设备的 root 权限。")
            values = _token_values(adb, serial)
            rows = _cookie_rows(adb, serial)
            model = _run(adb, "-s", serial, "shell", "getprop ro.product.model").strip()
            version_name, version_code = _package_version(adb, serial)
            document = build_document(rows, values, model=model,
                                      version_name=version_name, version_code=version_code)
        except _Failure as exc:
            return _result(ok=False, stage="error", reason=exc.reason, message=exc.message)
        signature = qishui_login._signature(config)
        checked = qishui_login._check(document, config, transport=transport)
        if (checked.get("stage") != "connected"
                or not all(checked.get(key) is True
                           for key in ("ok", "connected", "api_available", "tasks_available"))):
            return _result(ok=False, stage="error", reason="session_unavailable",
                           message="客户端凭据未能通过账号与今日任务核验，未保存。",
                           checked_at=checked.get("checked_at"))
        created = None
        try:
            with qishui_login._LOCK, core._LOCK:
                if qishui_login._signature(core.load_config()) != signature:
                    raise _Failure("context_changed", "导入期间配置已变化，请重新导入。")
                folder = core.HOME / "qishui_sessions"
                folder.mkdir(parents=True, exist_ok=True)
                created = folder / ("session-" + uuid.uuid4().hex + ".json")
                fd = os.open(created, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    json.dump(document, stream, ensure_ascii=False, separators=(",", ":"))
                loaded = qishui.load_session(str(created))
                if set(loaded["services"]) != {qishui.API_HOST, qishui.TASK_HOST}:
                    raise _Failure("save_failed", "会话保存后无法回读。")
                saved = core.save_config({"qishui_session_file": str(created.resolve()),
                                          "qishui_execution_enabled": False,
                                          "qishui_client_serial": serial})
                qishui_login._remember(saved, checked)
                created = None
        except _Failure as exc:
            return _result(ok=False, stage="error", reason=exc.reason, message=exc.message)
        except (OSError, ValueError, TypeError):
            return _result(ok=False, stage="error", reason="save_failed",
                           message="登录信息未能保存，请稍后重试。")
        finally:
            if created is not None:
                try:
                    created.unlink(missing_ok=True)
                except OSError:
                    pass
        return _result(stage="connected", connected=True, api_available=True, tasks_available=True,
                       checked_at=checked.get("checked_at"),
                       message="已导入客户端登录态并通过账号与今日任务核验；执行开关需单独开启。")
