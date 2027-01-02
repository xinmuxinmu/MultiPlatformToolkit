"""快手官方网页扫码的 HTTP 状态机；临时授权只在内存中保留。

协议来源为官网页面直接引用的 ks-web SSO SDK。只发送公开业务参数，
不运行网页签名器、不处理安全验证；服务端要求额外验证时终止本次登录。
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
import hashlib
import json
import math
import re
import secrets
import threading
import time
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

import httpx

from . import core, kuaishou as ks

ID = "https://id.kuaishou.com"
WWW = "https://www.kuaishou.com"
PASSPORT = "https://passport.kuaishou.com"
STARTUP = WWW + "/rest/v/system/startup"
START = ID + "/rest/c/infra/ks/qr/start"
SCAN = ID + "/rest/c/infra/ks/qr/scanResult"
ACCEPT = ID + "/rest/c/infra/ks/qr/acceptResult"
CALLBACK = ID + "/pass/kuaishou/login/qr/callback"
PASS_TOKEN = ID + "/pass/kuaishou/login/passToken"
STS = WWW + "/rest/infra/sts"
TERMINAL = PASSPORT + "/pc/account/passToken/result"
MAX_BODY = 2 * 1024 * 1024
MAX_SESSIONS = 32
MAX_TTL = 300
_lock = threading.RLock()
_sessions: dict[str, "_Session"] = {}


class _Waiting(Exception):
    pass


@dataclass(repr=False)
class _Session:
    client: httpx.Client = field(repr=False)
    sid: str = field(repr=False)
    token: str = field(repr=False)
    signature: str = field(repr=False)
    config_fingerprint: str = field(repr=False)
    expires: float
    stage: str = "waiting"
    msg: str = "请用快手 App 扫码并在手机确认"
    who: str = ""
    busy: bool = False
    cancelled: bool = False
    last_poll: float = -1e9
    closed: bool = False


def _code(value) -> str:
    return str(value) if type(value) is int and abs(value) < 10**12 else "缺失或无效"


def _read(client, method, url, *, step, data=None, wait=False, headers=None):
    try:
        with client.stream(method, url, data=data, headers=headers, follow_redirects=False) as response:
            raw, size = [], 0
            for part in response.iter_bytes(chunk_size=65536):
                size += len(part)
                if size > MAX_BODY:
                    raise ks.KuaishouError(step + "响应过大，已停止")
                raw.append(part)
            return response.status_code, response.headers, b"".join(raw)
    except httpx.ReadTimeout:
        if wait:
            raise _Waiting from None
        raise ks.KuaishouError(step + "请求超时，未自动重试") from None
    except httpx.HTTPError as exc:
        raise ks.KuaishouError(step + "请求未完成（" + type(exc).__name__ + "），未自动重试") from None


def request_json(client, method, url, *, step, data=None, wait=False, headers=None):
    status, _headers, raw = _read(client, method, url, step=step, data=data, wait=wait, headers=headers)
    if status != 200:
        raise ks.KuaishouError(f"{step}失败（HTTP {status}），已停止")
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError):
        raise ks.KuaishouError(step + "返回非 JSON 内容，已停止") from None
    if not isinstance(value, dict):
        raise ks.KuaishouError(step + "响应格式无效，已停止")
    result = value.get("result")
    if type(result) is int and result == 50:
        raise ks.KuaishouError(f"{step}被官方请求校验拒绝（HTTP {status}，业务码 50）；登录链路未完成，未保存账号")
    if type(result) is not int or result != 1:
        protected = (type(result) is int and (400001 <= result <= 410999
                     or result in {100110013, 101100128}))
        detail = "要求官方安全验证" if protected else "未通过"
        raise ks.KuaishouError(f"{step}{detail}（HTTP {status}，业务码 {_code(result)}），已停止")
    if any(value.get(key) for key in ("captchaToken", "captchaConfig", "captchaJsSdk",
                                      "needVerify", "needCaptcha", "ztIdentityVerificationType")):
        raise ks.KuaishouError(step + "要求官方安全验证（HTTP 200），已停止")
    return value


def _config_raw():
    saved = core._read_json(core.CONFIG_PATH).get("kuaishou")
    value = saved.get("accounts", "") if isinstance(saved, dict) else ""
    if not isinstance(value, str):
        raise ks.KuaishouError("已保存快手账号格式无效，请先整理配置")
    return value


def _fingerprint(raw):
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _startup_sid(client):
    # 官网 ABTestModel 直接使用此公开初始化接口；首页可能返回业务 JSON，
    # 因此不再从 HTML 的通用状态对象收集或推断 sid。
    data = request_json(client, "POST", STARTUP, step="获取快手登录配置",
                        headers={"Accept": "application/json", "Content-Type": "application/json",
                                 "kpn": "KUAISHOU_VISION", "kpf": "PC_WEB"})
    sid = data.get("sid")
    if not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", sid):
        raise ks.KuaishouError("快手官网未返回有效登录配置，请稍后重新获取二维码")
    return sid


def _text(value, label):
    if (not isinstance(value, str) or not value or len(value) > 8192
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ks.KuaishouError("扫码接口缺少有效" + label)
    return value


def _image(value):
    try:
        if not isinstance(value, str) or len(value) > 1400000:
            raise ValueError
        if value.startswith("data:"):
            value = value.split(",", 1)[1]
        raw = base64.b64decode(value, validate=True)
        if len(raw) > 1024 * 1024:
            raise ValueError
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "image/png"
        elif raw.startswith(b"\xff\xd8\xff"):
            mime = "image/jpeg"
        else:
            raise ValueError
        return "data:" + mime + ";base64," + base64.b64encode(raw).decode("ascii")
    except (ValueError, IndexError):
        raise ks.KuaishouError("快手官方二维码图片无效，请重新获取") from None


def _close(session):
    if not session.busy and not session.closed:
        session.closed = True
        session.token = session.signature = ""
        session.client.cookies.clear()
        session.client.close()


def _active(key, session):
    if session.cancelled or _sessions.get(key) is not session:
        session.stage, session.msg = "cancelled", "已取消快手登录"
        return False
    if time.monotonic() >= session.expires:
        session.stage, session.msg = "expired", "快手二维码已过期，请重新获取"
        return False
    return session.stage in {"waiting", "confirm", "verifying"}


def _guard(key, session):
    with _lock:
        if not _active(key, session):
            raise ks.KuaishouError(session.msg)


def _result(session):
    result = {"stage": session.stage, "msg": session.msg}
    if session.stage == "success":
        result.update(who=session.who, session_saved=True)
    return result


def create(*, transport=None):
    with core._lock:
        raw = _config_raw()
        ks.parse_accounts(raw)
        fingerprint = _fingerprint(raw)
    client = httpx.Client(timeout=httpx.Timeout(12, connect=8, read=8),
                          follow_redirects=False, transport=transport,
                          headers={"Accept": "application/json", "Origin": WWW, "Referer": ks.HOME_URL})
    try:
        sid = _startup_sid(client)
        data = request_json(client, "POST", START, step="获取快手二维码",
                            data={"sid": sid, "isWebSig4": "true"})
        token = _text(data.get("qrLoginToken"), "登录令牌")
        signature = _text(data.get("qrLoginSignature"), "扫码凭据")
        image = _image(data.get("imageData"))
        if data.get("sid") is not None and data["sid"] != sid:
            raise ks.KuaishouError("扫码服务标识发生变化，请重新获取")
        # SDK 的 expireTime 由服务端提供；不把本地默认时长当作有效凭据。
        expires = data.get("expireTime")
        if type(expires) not in (int, float) or not math.isfinite(expires) or expires <= 0:
            raise ks.KuaishouError("扫码接口未提供有效期限，请重新获取")
        if expires > 10**12:
            ttl = expires / 1000 - time.time()
        elif expires > 10**9:
            ttl = expires - time.time()
        elif expires >= 1000:
            ttl = expires / 1000
        else:
            ttl = expires
        ttl = min(MAX_TTL, int(ttl))
        if ttl <= 0:
            raise ks.KuaishouError("服务端二维码已经过期，请重新获取")
        session = _Session(client, sid, token, signature, fingerprint, time.monotonic() + ttl)
        key = secrets.token_urlsafe(32)
        with _lock:
            for old_key, old in list(_sessions.items()):
                old.cancelled = True
                _close(old)
                del _sessions[old_key]
            if len(_sessions) >= MAX_SESSIONS:
                raise ks.KuaishouError("快手登录请求过多，请稍后重新获取")
            _sessions[key] = session
        return {**_result(session), "key": key, "img": image, "expires_in": ttl}
    except Exception:
        client.cookies.clear()
        client.close()
        raise


def cancel(key):
    with _lock:
        key = str(key or "")
        session = _sessions.get(key)
        if session is not None and session.stage == "success":
            # 成功保存后，迟到取消不能撤回本机已提交的账号配置。
            _close(session)
            return _result(session)
        session = _sessions.pop(key, None)
        if session is not None:
            session.cancelled = True
            session.stage, session.msg = "cancelled", "已取消快手登录"
            _close(session)
    return {"stage": "cancelled", "msg": "已取消快手登录"}


def _exchange(key, session):
    return _exchange_session(session, lambda: _guard(key, session))


def _exchange_session(session, guard):
    """兑换同一临时客户端的网页登录态；调用方负责取消与到期检查。"""
    stamp = secrets.token_hex(12)
    success = TERMINAL + "?" + urlencode({"successful": "true", "id": stamp})
    failure = TERMINAL + "?" + urlencode({"successful": "false", "id": stamp})
    callback = STS + "?" + urlencode({"followUrl": success + "&for=passTokenSuccess",
                                         "failUrl": failure + "&for=passTokenSuccess", "setRootDomain": "false"})
    url = PASS_TOKEN + "?" + urlencode({"callback": callback,
                                           "__loginPage": failure + "&for=pullTokenFail", "sid": session.sid})
    allowed = {("id.kuaishou.com", "/pass/kuaishou/login/passToken"),
               ("www.kuaishou.com", "/rest/infra/sts"),
               ("passport.kuaishou.com", "/pc/account/passToken/result")}
    for _ in range(6):
        guard()
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.port not in (None, 443) or parsed.username
                or parsed.password or (parsed.hostname, parsed.path) not in allowed):
            raise ks.KuaishouError("快手授权回调地址未通过检查，已停止")
        if (parsed.hostname, parsed.path) == ("passport.kuaishou.com", "/pc/account/passToken/result"):
            query = parse_qs(parsed.query)
            if query.get("successful") != ["true"] or query.get("id") != [stamp]:
                raise ks.KuaishouError("快手网页登录授权未完成，请重新扫码")
            return
        status, headers, _raw = _read(session.client, "GET", url, step="快手网页授权兑换")
        if status in {301, 302, 303, 307, 308} and headers.get("location"):
            url = urljoin(url, headers["location"])
            continue
        if status == 200 and parsed.hostname == "www.kuaishou.com" and parsed.path == "/rest/infra/sts":
            # Cookie 是否有效仍必须由独立 profile GET 判定。
            return
        raise ks.KuaishouError(f"快手网页授权兑换未完成（HTTP {status}），已停止")
    raise ks.KuaishouError("快手授权回调次数超出限制，已停止")


def _save(key, session, identity):
    with _lock:
        if not _active(key, session):
            return False
        return _persist_identity(session, identity, lambda: _guard(key, session))


def _persist_identity(session, identity, guard=None):
    """须在调用方会话锁与有效性检查内调用，使取消和保存具有确定先后。"""
    with core._lock:
        if guard is not None:
            guard()
        raw = _config_raw()
        if _fingerprint(raw) != session.config_fingerprint:
            raise ks.KuaishouError("快手账号配置已变化，请重新登录，未覆盖现有配置")
        accounts = ks.parse_accounts(raw)
        cookies = ks.cookie_rows(session.client.cookies)
        if not cookies:
            raise ks.KuaishouError("网页账号虽已核验，但没有可保存的官方登录态")
        prior = next((row for row in accounts if row["user_id"] == identity["user_id"]), {})
        account = {**prior, **identity, "sid": session.sid, "cookies": cookies}
        accounts = [account if row["user_id"] == identity["user_id"] else row for row in accounts]
        if not prior:
            accounts.append(account)
        data = core._read_json(core.CONFIG_PATH)
        config = data.get("kuaishou")
        config = dict(config) if isinstance(config, dict) else {}
        config["accounts"] = json.dumps(accounts, ensure_ascii=False)
        data["kuaishou"] = config
        core.HOME.mkdir(parents=True, exist_ok=True)
        try:
            if guard is not None:
                guard()
            core._write_json(core.CONFIG_PATH, data)
        except OSError:
            raise ks.KuaishouError("快手账号未能保存到本机，请检查数据目录后重新登录") from None
        session.who = identity["name"]
        session.stage, session.msg = "success", "快手网页账号已独立核验并保存；奖励任务尚未接入"
        return True


def poll(key):
    key = str(key or "")
    with _lock:
        session = _sessions.get(key)
        if session is None:
            return {"stage": "expired", "msg": "快手登录请求已失效，请重新获取二维码"}
        if not _active(key, session):
            _close(session)
            return _result(session)
        if session.busy or time.monotonic() - session.last_poll < 1.5:
            return _result(session)
        session.busy, session.last_poll = True, time.monotonic()
    try:
        form = {"qrLoginToken": session.token, "qrLoginSignature": session.signature, "isWebSig4": "true"}
        if session.stage == "waiting":
            request_json(session.client, "POST", SCAN, step="查询快手扫码", data=form, wait=True)
            _guard(key, session)
            session.stage, session.msg = "confirm", "已扫码，请在快手 App 中确认登录"
            return _result(session)
        _guard(key, session)
        accepted = request_json(session.client, "POST", ACCEPT, step="查询快手确认",
                                data={**form, "sid": session.sid}, wait=True)
        _guard(key, session)
        qr_token = _text(accepted.get("qrToken"), "确认凭据")
        session.stage, session.msg = "verifying", "手机确认已返回，正在核验网页账号"
        callback = request_json(session.client, "POST", CALLBACK, step="兑换快手登录",
                                data={"qrToken": qr_token, "sid": session.sid, "isWebSig4": "true"})
        _guard(key, session)
        expected_uid = ks.user_id(callback.get("userId"))
        if not expected_uid:
            raise ks.KuaishouError("快手登录兑换未返回有效账号身份，未保存")
        _exchange(key, session)
        _guard(key, session)
        identity = ks.profile(session.client)
        if identity["user_id"] != expected_uid:
            raise ks.KuaishouError("手机确认账号与网页登录身份不一致，未保存")
        _save(key, session, identity)
    except _Waiting:
        pass
    except ks.KuaishouError as exc:
        with _lock:
            if _active(key, session):
                session.stage, session.msg = "error", str(exc)
    except (ValueError, OSError):
        with _lock:
            if _active(key, session):
                session.stage, session.msg = "error", "快手登录数据处理或本机保存失败，请重新扫码"
    finally:
        with _lock:
            session.busy = False
            if not _active(key, session):
                _close(session)
    return _result(session)
