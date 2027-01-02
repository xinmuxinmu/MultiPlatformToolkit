"""爱音乐官方活动短信登录：显式发送、一次确认、活动身份核对后保存。

本机登录窗口有效期五分钟；发送和确认结果不明时不重放，不执行安全挑战。
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import re
import secrets
import threading
import time
from urllib.parse import urlsplit

import requests

from . import core, telecom, telecom_qr as qr

MOBILE = "https://m.imusic.cn"
SEND = MOBILE + "/vapi/vue_login/send_validcode"
CONFIRM = MOBILE + "/vapi/vue_login/match_validcode_v2"
PROFILE = MOBILE + "/vapi/new_member/get_user_info"
ACTIVITY = telecom.BASE_URL + "/h5v/fusion/ai-luck-winnew?cc=" + telecom.CHANNEL
LOCAL_TTL = 300
MIN_SEND_INTERVAL = 60
MAX_SESSIONS = 32
_lock = threading.RLock()
_sessions: dict[str, "_Session"] = {}
_cooldowns: dict[str, float] = {}
_phone_salt = secrets.token_bytes(32)


class _Uncertain(Exception):
    pass


class _Rejected(Exception):
    pass


class _BridgeMissing(_Rejected):
    pass


@dataclass(repr=False)
class _Session:
    http: object
    phone: str
    phone_key: str
    baseline: str
    expires: float
    stage: str = "sending"
    msg: str = "正在请求电信活动短信验证码"
    masked_phone: str = ""
    who: str = ""
    busy: bool = True
    closed: bool = False
    lock: object = field(default_factory=threading.RLock)
    commit_gate: object = field(default_factory=threading.RLock)
    cancelled: object = field(default_factory=threading.Event)
    committed: bool = False
    callback_meta: dict = field(default_factory=dict)
    diagnostics: dict = field(default_factory=dict)
    mobile_token: str = ""


def _close(session):
    if not session.closed:
        session.closed = True
        qr._close(session.http)
        session.http = None
        session.phone = session.baseline = session.mobile_token = ""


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
    if session.diagnostics:
        result["diagnostics"] = dict(session.diagnostics)
    return result


def _error(msg, **extra):
    return {"stage": "error", "msg": msg, **extra}


def _guard(session):
    if session.cancelled.is_set():
        raise _Rejected("已取消电信手机号登录")
    if time.monotonic() >= session.expires:
        raise _Rejected("本机登录窗口已过期，请重新开始")


def _finish(session, stage, msg):
    session.stage, session.msg = stage, msg
    _close(session)


def _failure(session, stage, msg):
    if session.cancelled.is_set():
        _finish(session, "cancelled", "已取消电信手机号登录")
    elif time.monotonic() >= session.expires:
        _finish(session, "expired", "本机登录窗口已过期，请重新开始")
    else:
        if session.diagnostics.get("error_type"):
            detail = session.diagnostics
            status = f"HTTP {detail['http_status']}，" if "http_status" in detail else ""
            msg += f"（{status}{detail['error_type']}）"
        _finish(session, stage, msg)


def _has_challenge(value, depth=0):
    if depth > 4:
        return False
    if isinstance(value, dict):
        for key, item in value.items():
            key = str(key).lower()
            if item and ("captcha" in key or "challenge" in key or key in
                         {"verifyurl", "needverify", "qrcode", "slidetoken"}):
                return True
            if _has_challenge(item, depth + 1):
                return True
    if isinstance(value, list):
        return any(_has_challenge(item, depth + 1) for item in value[:32])
    return False


def _post(session, url, payload, step):
    """复用活动已实现的正常请求封装；只请求一次，异常细节不回传。"""
    headers = telecom.encryption_context()
    session.diagnostics = {"step": "send" if url == SEND else "confirm"}
    try:
        response = session.http.post(url, params={"formData": telecom.encrypt_payload(payload, headers)},
                                     headers=headers, timeout=20, allow_redirects=False)
        if type(response.status_code) is int and 100 <= response.status_code <= 599:
            session.diagnostics["http_status"] = response.status_code
        if response.status_code != 200:
            session.diagnostics["error_type"] = "http_status"
            raise _Uncertain
        try:
            data = response.json()
        except ValueError:
            data = response.text.strip()
        if isinstance(data, str):
            data = telecom.decrypt_payload(data, headers)
        if not isinstance(data, dict):
            session.diagnostics["error_type"] = "format"
            raise _Uncertain
    except requests.RequestException as exc:
        session.diagnostics["error_type"] = qr._request_error_kind(exc)
        raise _Uncertain from None
    except (ValueError, TypeError, KeyError):
        session.diagnostics["error_type"] = "format"
        raise _Uncertain from None
    if _has_challenge(data):
        session.diagnostics["error_type"] = "challenge"
        raise _Rejected(f"{step}要求官方安全验证，已停止且未自动重试")
    code = data.get("code")
    if not isinstance(code, str) or not re.fullmatch(r"-?[0-9]{4,8}", code):
        session.diagnostics["error_type"] = "format"
        raise _Uncertain
    if code != "0000":
        session.diagnostics.update(error_type="business", business_code=code)
        raise _Rejected(f"{step}未通过（业务码 {code}），未自动重试")
    return data


def _verify_activity(session, login):
    """仅消费官方登录签发的活动回跳，随后独立核对活动身份。"""
    back = login.get("backUrl")
    if not isinstance(back, str) or not back:
        raise _BridgeMissing("短信已确认，但未取得AI奇遇活动授权回跳；未保存活动账号")
    try:
        parsed = urlsplit(back)
        if parsed.hostname != "ai.imusic.cn":
            raise ValueError
        qr._normalize_callback(back)
    except (ValueError, TypeError, qr.QRError):
        raise _Rejected("短信已确认，但活动授权回跳不符合官方活动范围；未保存活动账号") from None
    account = qr._follow_callback(session, back, check_active=lambda: _guard(session))
    _guard(session)
    if not isinstance(account, dict):
        raise _BridgeMissing("短信已确认，但AI奇遇活动授权尚未完成；未保存活动账号")
    if account.get("phone") != session.phone:
        raise _Rejected("活动登录身份与输入手机号不一致；未保存活动账号")
    return account


def _mobile_profile(session, token):
    """官方页面在回跳前等待的只读前置；移动Bearer只用于移动域。"""
    session.diagnostics = {"step": "profile"}
    authorization = token if token.lower().startswith("bearer ") else "Bearer " + token
    session.mobile_token = authorization
    try:
        response = session.http.post(PROFILE, params={"channelId": telecom.CHANNEL, "portal": "45",
                                     "mobile": session.phone}, headers={"Authorization": authorization},
                                     timeout=20, allow_redirects=False)
        if type(response.status_code) is int and 100 <= response.status_code <= 599:
            session.diagnostics["http_status"] = response.status_code
        if response.status_code != 200:
            session.diagnostics["error_type"] = "http_status"
            raise _Uncertain
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError
    except requests.RequestException as exc:
        session.diagnostics["error_type"] = qr._request_error_kind(exc)
        raise _Uncertain from None
    except (ValueError, TypeError):
        session.diagnostics["error_type"] = "format"
        raise _Uncertain from None
    if _has_challenge(data):
        session.diagnostics["error_type"] = "challenge"
        raise _Rejected("移动登录信息查询要求官方安全验证，已停止且未保存活动账号")
    if data.get("code") == "0007" or data.get("returnCode") == "0007":
        session.diagnostics.update(error_type="business", business_code="0007")
        raise _Rejected("移动登录会话已失效（业务码 0007），未保存活动账号")
    body = data.get("data")
    if not isinstance(body, dict) or any(not isinstance(body.get(key), dict)
                                        for key in ("userInfo", "memberInfo", "volteUserInfo")):
        session.diagnostics["error_type"] = "format"
        raise _Uncertain
    for row in (data, body, body["userInfo"]):
        if any(row.get(key) and str(row[key]) != session.phone for key in ("mobile", "phone")):
            session.diagnostics["error_type"] = "identity"
            raise _Rejected("移动登录身份与输入手机号不一致，未保存活动账号")
    rotated = response.headers.get("Authorization")
    if isinstance(rotated, str) and rotated.strip():
        session.mobile_token = rotated if rotated.lower().startswith("bearer ") else "Bearer " + rotated


def send(phone, *, agreed=False):
    if agreed is not True:
        return _error("请先阅读并同意爱音乐用户协议和隐私政策，未发送短信")
    if not isinstance(phone, str) or not re.fullmatch(r"1[3-9][0-9]{9}", phone.strip()):
        return _error("请输入有效的中国大陆手机号")
    phone = phone.strip()
    phone_key = hashlib.sha256(_phone_salt + phone.encode()).hexdigest()
    try:
        with core._lock:
            config = core.load_config("telecom")
            telecom.parse_accounts(config)
            baseline = config.get("sessions") or ""
            qr._rows(baseline)
    except Exception:
        return _error("本机电信账号配置无效，未发送短信，请先检查配置")
    with _lock:
        now = time.monotonic()
        for old_key, old in list(_sessions.items()):
            if not old.busy and now >= old.expires:
                _close(old)
                del _sessions[old_key]
        for old_key, until in list(_cooldowns.items()):
            if until <= now:
                del _cooldowns[old_key]
        pending = next(((key, old) for key, old in _sessions.items()
                        if old.phone_key == phone_key and old.busy), None)
        if pending:
            key, old = pending
            return {**_result(old, key), "stage": "error",
                    "msg": "该手机号的登录请求仍在处理，请等待结果，未重复发送短信"}
        if _cooldowns.get(phone_key, 0) > now:
            return _error("本机最小发送间隔尚未结束，未重复发送短信",
                          retry_after=max(1, int(_cooldowns[phone_key] - now + 0.999)),
                          retry_scope="local_minimum", masked_phone=telecom._mask(phone))
        if len(_sessions) >= MAX_SESSIONS:
            return _error("电信登录请求过多，请稍后重试，未发送短信")
        http = requests.Session()
        http.headers.update({"Accept": "application/json, text/plain, */*", "Origin": MOBILE,
                             "Content-Type": "application/json;charset=UTF-8",
                             "Referer": MOBILE + "/h5v/vmusic/loginPhone"})
        expires = now + LOCAL_TTL
        session = _Session(http, phone, phone_key, baseline, expires,
                           masked_phone=telecom._mask(phone))
        key = secrets.token_urlsafe(32)
        _sessions[key] = session
        _cooldowns[phone_key] = now + MIN_SEND_INTERVAL
        for old_key, old in list(_sessions.items()):
            if old_key != key and old.phone_key == phone_key and not old.busy:
                old.cancelled.set()
                _close(old)
                del _sessions[old_key]
    with session.lock:
        try:
            _guard(session)
            _post(session, SEND, {"channelId": telecom.CHANNEL, "portal": "45",
                                 "mobile": phone, "msgType": "login"}, "请求电信活动短信")
            _guard(session)
            session.stage, session.msg = "code_sent", "官方已接受短信请求，请输入验证码；本机窗口保留5分钟，短信有效期以官方为准"
        except _Uncertain:
            _failure(session, "unknown", "短信请求结果未知，未自动重发；请先查看手机短信并稍后重新开始")
        except _Rejected as exc:
            _failure(session, "error", str(exc))
        except Exception:
            _failure(session, "error", "电信短信登录初始化失败，未自动重试")
        finally:
            with _lock:
                session.busy = False
        return _result(session, key)


def confirm(key, sms_code):
    with _lock:
        session = _sessions.get(key) if isinstance(key, str) else None
        if session is None:
            return {"stage": "expired", "msg": "本机电信登录窗口已失效，请重新开始"}
        if session.busy or session.stage != "code_sent":
            return _result(session)
        if not isinstance(sms_code, str) or not re.fullmatch(r"[0-9]{4,6}", sms_code.strip()):
            return _error("请输入4至6位数字短信验证码")
        # Reserve the phone before releasing the registry lock, so a new
        # send cannot retire this session while its confirmation starts.
        session.busy = True
    with session.lock:
        session.stage, session.msg = "verifying", "正在核验电信活动登录身份"
        try:
            _guard(session)
            login = _post(session, CONFIRM, {"channelId": telecom.CHANNEL, "portal": "45",
                          "mobile": session.phone, "validCode": sms_code.strip(), "msgType": "login",
                          "backUrl": ACTIVITY, "loginType": "1"}, "电信活动短信登录")
            _guard(session)
            if not isinstance(login.get("result"), str) or not login["result"].strip():
                raise _Rejected("短信确认未返回有效登录结果，未保存活动账号")
            _mobile_profile(session, login["result"])
            _guard(session)
            account = _verify_activity(session, login)
            _guard(session)
            session.who = qr._save_account(session, account, check_active=lambda: _guard(session))
            _finish(session, "success", f"AI奇遇身份和积分已只读核验，已保存活动账号（{session.who}）")
        except _Uncertain:
            _failure(session, "unknown", "短信登录请求结果未知，未重复提交验证码，也未报告保存成功；请稍后重新开始")
        except (_BridgeMissing, qr._BridgeMissing):
            _failure(session, "bridge_missing", "短信已确认，但AI奇遇活动授权尚未完成；未保存活动账号")
        except _Rejected as exc:
            _failure(session, "error", str(exc))
        except requests.RequestException as exc:
            session.diagnostics = {"step": "activity", "error_type": qr._request_error_kind(exc)}
            _failure(session, "unknown", "活动授权核验网络中断，结果未确认，未自动重试")
        except (qr.QRError, telecom.TelecomError):
            if session.callback_meta:
                session.diagnostics = {"step": "activity", **{key: value for key, value in session.callback_meta.items()
                                      if key in {"http_status", "error_type"}}}
            _failure(session, "error", "AI奇遇活动身份、积分或本机保存核验未通过，未报告保存成功；请检查配置后重新开始")
        except Exception:
            _failure(session, "error", "电信活动登录核验异常，未报告保存成功，未自动重试")
        finally:
            with _lock:
                session.busy = False
        return _result(session)


def cancel(key):
    with _lock:
        session = _sessions.get(key) if isinstance(key, str) else None
    if session is None:
        return {"stage": "cancelled", "msg": "已取消电信手机号登录"}
    with session.commit_gate:
        if not session.committed:
            session.cancelled.set()
    with session.lock:
        if session.stage != "success":
            _finish(session, "cancelled", "已取消电信手机号登录")
        return _result(session)
