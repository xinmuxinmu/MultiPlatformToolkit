"""快手官网已有账号短信登录；仅显式发一次短信、提交一次验证码。

采用官网 ks-web SDK 的公开业务字段。安全验证分支停止，不执行签名器、
设备指纹采集、验证码破解或账号注册。登录凭据仅由核验后的配置保存。
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import re
import secrets
import threading
import time

import httpx

from . import core, kuaishou as ks, kuaishou_login as qr

SEND = qr.ID + "/pass/kuaishou/sms/requestMobileCode"
CONFIRM = qr.ID + "/pass/kuaishou/login/mobileCode"
LOCAL_TTL = 300
MIN_SEND_INTERVAL = 60
MAX_SESSIONS = 32
_lock = threading.RLock()
_sessions: dict[str, "_Session"] = {}
_cooldowns: dict[str, float] = {}
_phone_salt = secrets.token_bytes(32)


class _Uncertain(Exception):
    pass


@dataclass(repr=False)
class _Session:
    client: httpx.Client = field(repr=False)
    phone: str = field(repr=False)
    country_code: str = field(repr=False)
    phone_key: str = field(repr=False)
    config_fingerprint: str = field(repr=False)
    expires: float
    sid: str = field(default="", repr=False)
    stage: str = "sending"
    msg: str = "正在请求快手短信验证码"
    masked_phone: str = ""
    who: str = ""
    busy: bool = True
    cancelled: bool = False
    closed: bool = False


def _close(session):
    if not session.busy and not session.closed:
        session.closed = True
        session.phone = ""
        session.client.cookies.clear()
        session.client.close()


def _active(key, session):
    if session.stage == "success":
        return False
    if session.cancelled or _sessions.get(key) is not session:
        session.stage, session.msg = "cancelled", "已取消快手手机号登录"
        return False
    if time.monotonic() >= session.expires:
        session.stage, session.msg = "expired", "本机登录窗口已过期，请重新开始"
        return False
    return session.stage in {"sending", "code_sent", "verifying"}


def _guard(key, session):
    with _lock:
        if not _active(key, session):
            raise ks.KuaishouError(session.msg)


def _result(session, key=None):
    now = time.monotonic()
    result = {"stage": session.stage, "msg": session.msg,
              "masked_phone": session.masked_phone,
              "expires_in": max(0, int(session.expires - now)),
              "retry_after": max(0, int(_cooldowns.get(session.phone_key, now) - now + 0.999)),
              "expiry_scope": "local_session", "retry_scope": "local_minimum"}
    if key is not None:
        result["key"] = key
    if session.stage == "success":
        result.update(who=session.who, session_saved=True)
    return result


def _error(msg):
    return {"stage": "error", "msg": msg}


def _post(session, url, form, step):
    # 写入结果不明时不重放；不采用错误对象中的手机号、验证码、令牌或任意提示。
    try:
        status, _headers, raw = qr._read(session.client, "POST", url, step=step, data=form)
    except ks.KuaishouError:
        raise _Uncertain from None
    if status != 200:
        raise _Uncertain from None
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError):
        raise _Uncertain from None
    if not isinstance(value, dict) or type(value.get("result")) is not int:
        raise _Uncertain from None
    code = value["result"]
    if code == 100110031:
        raise ks.KuaishouError("该手机号关联多个快手账号，本次未选择账号，请使用扫码登录（业务码 100110031）")
    protected = 400001 <= code <= 410999 or code in {100110013, 101100128}
    challenge = any(value.get(k) for k in ("captchaToken", "captchaConfig", "captchaJsSdk",
                       "needVerify", "needCaptcha", "ztIdentityVerificationType"))
    if protected or challenge:
        raise ks.KuaishouError(f"{step}要求官方安全验证（HTTP 200，业务码 {qr._code(code)}），已停止")
    if code != 1:
        raise ks.KuaishouError(f"{step}未通过（HTTP 200，业务码 {qr._code(code)}），未自动重试")
    return value


def send(phone, country_code="+86", *, transport=None):
    if not isinstance(phone, str) or not re.fullmatch(r"1[3-9][0-9]{9}", phone.strip()):
        return _error("请输入有效的中国大陆手机号")
    if country_code != "+86":
        return _error("目前仅支持中国大陆手机号（+86）")
    phone = phone.strip()
    phone_key = hashlib.sha256(_phone_salt + (country_code + phone).encode()).hexdigest()
    masked = phone[:3] + "****" + phone[-4:]
    try:
        with core._lock:
            raw = qr._config_raw()
            ks.parse_accounts(raw)
            fingerprint = qr._fingerprint(raw)
    except (ks.KuaishouError, ValueError, OSError):
        return _error("本机快手账号配置无效，未发送短信，请先检查配置")
    with _lock:
        now = time.monotonic()
        for old_key, old in list(_sessions.items()):
            if not old.busy and now >= old.expires:
                _close(old)
                del _sessions[old_key]
        for old_key, until in list(_cooldowns.items()):
            if until <= now:
                del _cooldowns[old_key]
        pending = next(((k, s) for k, s in _sessions.items()
                        if s.phone_key == phone_key and s.busy), None)
        if pending:
            key, session = pending
            return {**_result(session, key), "stage": "error",
                    "msg": "该手机号的登录请求仍在处理，请等待结果，未重复发送短信"}
        if _cooldowns.get(phone_key, 0) > now:
            retry = max(1, int(_cooldowns[phone_key] - now + 0.999))
            return {**_error("本机最小发送间隔尚未结束，未重复发送短信"),
                    "retry_after": retry, "retry_scope": "local_minimum", "masked_phone": masked}
        if len(_sessions) >= MAX_SESSIONS:
            return _error("快手登录请求过多，请稍后重试，未发送短信")
        client = httpx.Client(timeout=httpx.Timeout(12, connect=8, read=8),
                              follow_redirects=False, transport=transport,
                              headers={"Accept": "application/json", "Origin": qr.WWW, "Referer": ks.HOME_URL})
        key = secrets.token_urlsafe(32)
        session = _Session(client, phone, country_code, phone_key, fingerprint,
                           now + LOCAL_TTL, masked_phone=masked)
        _sessions[key] = session
        _cooldowns[phone_key] = now + MIN_SEND_INTERVAL
        for old_key, old in list(_sessions.items()):
            if old_key != key and old.phone_key == phone_key and not old.busy:
                old.cancelled = True
                _close(old)
                del _sessions[old_key]
    try:
        session.sid = qr._startup_sid(client)
        _guard(key, session)
        _post(session, SEND, {"sid": session.sid, "type": "53",
                             "countryCode": country_code, "phone": phone,
                             "isWebSig4": "true"}, "请求快手短信")
        with _lock:
            if _active(key, session):
                session.stage = "code_sent"
                session.msg = "官方已接受短信请求，请输入验证码；本机窗口保留5分钟，短信有效期以官方为准"
    except _Uncertain:
        with _lock:
            if _active(key, session):
                session.stage, session.msg = "unknown", "短信请求结果未知，未自动重发；请先查看手机短信并稍后重新开始"
    except ks.KuaishouError as exc:
        with _lock:
            if _active(key, session):
                session.stage, session.msg = "error", str(exc).replace("重新获取二维码", "重新开始登录")
    except (ValueError, OSError):
        with _lock:
            if _active(key, session):
                session.stage, session.msg = "error", "快手短信登录初始化失败，未自动重试"
    finally:
        with _lock:
            session.busy = False
            if not _active(key, session):
                _close(session)
    with _lock:
        return _result(session, key)


def confirm(key, sms_code):
    key = key if isinstance(key, str) else ""
    with _lock:
        session = _sessions.get(key)
        if session is None:
            return {"stage": "expired", "msg": "本机快手登录窗口已失效，请重新开始"}
        if not _active(key, session):
            _close(session)
            return _result(session)
        if session.busy:
            return _result(session)
        if session.stage != "code_sent":
            return _result(session)
        if not isinstance(sms_code, str) or not re.fullmatch(r"[0-9]{4,8}", sms_code.strip()):
            return _error("请输入4至8位数字短信验证码")
        session.busy = True
        session.stage, session.msg = "verifying", "正在核验快手网页登录身份"
    try:
        _guard(key, session)
        login = _post(session, CONFIRM, {"countryCode": session.country_code, "phone": session.phone,
                       "sid": session.sid, "createId": "false", "smsCode": sms_code.strip(),
                       "setCookie": "true", "isWebSig4": "true"}, "快手短信登录")
        _guard(key, session)
        expected_uid = ks.user_id(login.get("userId"))
        if not expected_uid:
            raise ks.KuaishouError("快手短信登录未返回有效账号身份，未保存")
        if login.get("isNewUser") not in (None, False, 0):
            raise ks.KuaishouError("官方返回新建账号标记，本次仅登录已有账号，未保存")
        qr._exchange_session(session, lambda: _guard(key, session))
        _guard(key, session)
        identity = ks.profile(session.client)
        if identity["user_id"] != expected_uid:
            raise ks.KuaishouError("短信登录账号与网页登录身份不一致，未保存")
        with _lock:
            if _active(key, session):
                qr._persist_identity(session, identity, lambda: _guard(key, session))
    except _Uncertain:
        with _lock:
            if _active(key, session):
                session.stage, session.msg = "unknown", "短信登录提交结果未知，未保存账号且未自动重试，请重新开始"
    except ks.KuaishouError as exc:
        with _lock:
            if _active(key, session):
                session.stage, session.msg = "error", str(exc).replace("重新扫码", "重新登录")
    except (ValueError, OSError):
        with _lock:
            if _active(key, session):
                session.stage, session.msg = "error", "快手短信登录数据或本机保存失败，请重新登录"
    finally:
        with _lock:
            session.busy = False
            if not _active(key, session):
                _close(session)
    with _lock:
        return _result(session)


def cancel(key):
    key = key if isinstance(key, str) else ""
    with _lock:
        session = _sessions.get(key)
        if session is not None and session.stage == "success":
            _close(session)
            return _result(session)
        session = _sessions.pop(key, None)
        if session is not None:
            session.cancelled = True
            session.stage, session.msg = "cancelled", "已取消快手手机号登录"
            _close(session)
    return {"stage": "cancelled", "msg": "已取消快手手机号登录"}
