"""中国电信官方二维码诊断及 AI 奇遇授权核验（纯 HTTP）。

官网确认只是中间步骤；仅在活动独立身份和积分查询通过后保存活动会话。
二维码会话只存于内存，轮询由调用方触发，不自动刷新或启动后台循环。
"""
from __future__ import annotations

import base64
import html
import io
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urljoin, urlsplit, urlunsplit

import qrcode
import requests

LOGIN = "https://login.189.cn/web/login"
QR_ENDPOINT = "https://login.189.cn/web/qrcode/ajax"
ACTIVITY_SSO = "https://ai.imusic.cn/vapi/vue_login/sso_login_v2"
TTL = 120
MAX_SESSIONS = 16
_OFFICIAL_DOMAINS = ("189.cn", "imusic.cn")
_ACTIVITY_KEYS = frozenset({"ticket", "tokenCode", "sid", "md5Session", "actoken", "zw_token", "ygTicket"})
_lock = threading.RLock()
_sessions: dict[str, "_State"] = {}
_creating = 0


class QRError(RuntimeError):
    """面向用户的固定错误；不携带上游响应或凭据。"""


class _BridgeMissing(QRError):
    pass


class _Expired(QRError):
    pass


@dataclass
class _State:
    http: object
    uuid: str
    baseline: str
    born: float = field(default_factory=time.monotonic)
    phase: str = "01"
    result: dict | None = None
    lock: object = field(default_factory=threading.RLock)
    commit_gate: object = field(default_factory=threading.RLock)
    cancelled: object = field(default_factory=threading.Event)
    callback_meta: dict = field(default_factory=dict)
    committed: bool = False


def _answer(stage, msg, **values):
    return {"stage": stage, "msg": msg, **values}


def _close(http):
    if http is not None:
        try:
            http.cookies.clear()
        except Exception:
            pass
        try:
            http.close()
        except Exception:
            pass


def _finish(state, stage, msg, **values):
    if state.callback_meta:
        values["callback"] = dict(state.callback_meta)
        if stage in {"error", "bridge_missing"}:
            meta = state.callback_meta
            msg += f"（回调：{meta['scheme']}://{meta['hostname']}:{meta['port']}）"
    state.result = _answer(stage, msg, **values)
    _close(state.http)
    state.http, state.uuid, state.baseline = None, "", ""
    return dict(state.result)


def _interrupted(state):
    if state.cancelled.is_set():
        raise QRError("扫码已取消")
    if time.monotonic() - state.born >= TTL:
        raise _Expired("二维码已过期，请手动换一张")


def _json(response):
    if response.status_code != 200:
        raise QRError("官方登录服务暂时不可用，请稍后重新取码")
    try:
        data = response.json()
    except (ValueError, TypeError):
        raise QRError("官方登录服务返回格式异常，请重新取码") from None
    if not isinstance(data, dict):
        raise QRError("官方登录服务返回格式异常，请重新取码")
    return data


def _callback_metadata(url):
    """诊断只保留协议、主机和端口；路径也可能内嵌凭据，禁止回传。"""
    meta = {"scheme": "unknown", "hostname": "unknown", "port": "unknown"}
    try:
        p = urlsplit(url)
        if p.scheme in {"http", "https"}:
            meta["scheme"] = p.scheme
        host = p.hostname or ""
        if re.fullmatch(r"[a-zA-Z0-9.-]{1,253}", host):
            meta["hostname"] = host.lower()
        meta["port"] = p.port or (443 if p.scheme == "https" else 80 if p.scheme == "http" else "unknown")
    except (TypeError, ValueError):
        pass
    return meta


def _normalize_callback(url):
    """仅对官方域的标准 HTTP 回调作本地 HTTPS 升级，绝不先请求 HTTP。"""
    try:
        if not isinstance(url, str) or len(url) > 8192 or re.search(r"[\\\x00-\x20\x7f-\x9f]", url):
            raise ValueError
        p = urlsplit(url)
        host = p.hostname or ""
        labels = host.split(".")
        valid_host = len(host) <= 253 and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)
        official = any(host == domain or host.endswith("." + domain) for domain in _OFFICIAL_DOMAINS)
        if not valid_host or not official or "@" in p.netloc or p.username is not None or p.password is not None:
            raise ValueError
        if p.scheme == "http" and p.port in (None, 80):
            return urlunsplit(("https", host, p.path or "/", p.query, p.fragment))
        if p.scheme == "https" and p.port in (None, 443):
            return urlunsplit(("https", host, p.path or "/", p.query, p.fragment))
    except (TypeError, ValueError):
        pass
    raise QRError("官网返回的授权回调不在官方域与标准 HTTPS 端口范围内，已停止且未保存")


def _safe_url(url):
    try:
        _normalize_callback(url)
        return True
    except QRError:
        return False


def _prepare_callback_headers(http):
    # Login headers, explicit Cookie and auth must not cross origins. The
    # scoped cookie jar alone controls official-host cookies on each request.
    safe = {key: value for key, value in http.headers.items()
            if key.lower() in {"user-agent", "accept", "accept-language"}}
    http.headers.clear()
    http.headers.update(safe)
    http.auth = None


def _request_error_kind(exc):
    """固定分类，不回传可能包含完整 URL 的异常字符串。"""
    for exception, kind in (
        (requests.exceptions.SSLError, "tls"),
        (requests.exceptions.ProxyError, "proxy"),
        (requests.exceptions.ConnectTimeout, "connect_timeout"),
        (requests.exceptions.ReadTimeout, "read_timeout"),
        (requests.exceptions.Timeout, "timeout"),
        (requests.exceptions.ConnectionError, "connection"),
    ):
        if isinstance(exc, exception):
            return kind
    return "request"


def _callback_request(state, url):
    try:
        response = state.http.get(url, timeout=20, allow_redirects=False)
    except requests.RequestException as exc:
        kind = _request_error_kind(exc)
        state.callback_meta["error_type"] = kind
        label = {"tls": "TLS 连接或证书校验失败", "proxy": "代理连接失败",
                 "connect_timeout": "连接超时", "read_timeout": "读取超时",
                 "timeout": "请求超时", "connection": "网络连接失败",
                 "request": "网络请求失败"}[kind]
        raise QRError(f"官方授权回调{label}，已停止且未保存；不会重放本次回调或降级 HTTP") from None
    status = response.status_code
    if isinstance(status, int) and not isinstance(status, bool) and 100 <= status <= 599:
        state.callback_meta["http_status"] = status
    return response


def _cookie_values(http):
    # Shared cookies explicitly issued for the parent domain are normally
    # visible to the activity too. Host-only mobile/portal cookies are not.
    # The persisted format has no path attributes, so retain only root-path
    # cookies rather than broadening a restricted cookie during import.
    values = {}
    for domain in ("imusic.cn", "ai.imusic.cn"):
        for cookie in http.cookies:
            if (cookie.domain.lstrip(".").lower() == domain
                    and (domain == "ai.imusic.cn" or cookie.domain_specified)
                    and (cookie.path or "/") == "/" and not cookie.is_expired()):
                values[cookie.name] = cookie.value
    return values


def _rows(raw):
    if not str(raw or "").strip():
        return []
    try:
        rows = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        raise QRError("已有活动会话 JSON 格式异常，请先检查配置；本次未覆盖") from None
    if not isinstance(rows, list) or any(not isinstance(row, dict) or
            not re.fullmatch(r"1[3-9][0-9]{9}", str(row.get("phone", ""))) for row in rows):
        raise QRError("已有活动会话 JSON 格式异常，请先检查配置；本次未覆盖")
    return rows


def _same_phone(rows, phone):
    return [row for row in rows if str(row.get("phone")) == phone]


def _save_account(state, account, *, check_active=None):
    from . import core, telecom
    check = check_active or (lambda: _interrupted(state))
    # Read the latest config while holding the same lock used by manual saves.
    # Only the confirmed identity is replaced; other accounts/options survive.
    with core._lock:
        check()
        current = _rows(core.load_config("telecom").get("sessions"))
        baseline = _rows(state.baseline)
        phone = account["phone"]
        if _same_phone(current, phone) != _same_phone(baseline, phone):
            raise QRError("该手机号的会话配置已更新，请重新扫码；本次未覆盖新配置")
        updated, replaced = [], False
        for old in current:
            if str(old.get("phone")) == phone:
                if not replaced:
                    updated.append({**old, **account})
                    replaced = True
            else:
                updated.append(old)
        if not replaced:
            updated.append(account)
        # Cancellation and the final check/write have one ordering point.
        # Lock order is state.lock -> core._lock -> commit_gate. cancel()
        # releases commit_gate before waiting for state.lock.
        with state.commit_gate:
            check()
            try:
                core.save_config("telecom", {"sessions": json.dumps(updated, ensure_ascii=False)})
                # Use the task's own reader before reporting a durable login.
                # A successful save call alone cannot prove the session is
                # present in the file the task will consume.
                saved = next((row for row in telecom.parse_accounts(core.load_config("telecom"))
                              if row["phone"] == phone), None)
            except Exception:
                raise QRError("活动账号保存或回读失败，写入结果未确认；未报告登录成功，请检查配置") from None
            expected = next(row for row in updated if str(row.get("phone")) == phone)
            if saved is None or any((saved.get(key) or None) != (expected.get(key) or None)
                                    for key in ("token", "ticket", "cookie")):
                raise QRError("活动账号保存后未能完整读回，写入结果未确认；未报告登录成功，请检查配置")
            state.committed = True
    # The new import fingerprint makes the task adapter prefer the verified
    # session over any older cached session. Do not touch its pending guards.
    return telecom._mask(account["phone"])


def _verify_activity(state, candidates, *, check_active=None):
    from . import telecom
    check = check_active or (lambda: _interrupted(state))
    cookie = _cookie_values(state.http)
    params = {k: v for k, v in candidates.items() if k in _ACTIVITY_KEYS and v}
    if not params and not cookie:
        return None

    class VolatileClient(telecom.Client):
        def _save_session(self):
            pass

    check()
    with requests.Session() as http:
        for name, value in cookie.items():
            http.cookies.set(name, value, domain="ai.imusic.cn", path="/")
        payload = {"portal": "45", "channelId": telecom.CHANNEL, **params}
        if not params:
            payload["user118100cn"] = "user118100cn"
        data = _json(http.post(ACTIVITY_SSO, json=payload, timeout=20, allow_redirects=False))
        if str(data.get("returnCode")) != "0000" or not isinstance(data.get("token"), str) or not data["token"]:
            raise _BridgeMissing("已确认中国电信官网，AI奇遇授权尚未完成：活动交换未通过；未保存官网凭据")
        phone = str(data.get("mobile", ""))
        if not re.fullmatch(r"1[3-9][0-9]{9}", phone):
            raise QRError("活动未返回可核对的真实手机号；未保存登录态")
        account = {"phone": phone, "token": data["token"], "cookie": _cookie_values(http)}
        if params.get("ticket"):
            account["ticket"] = params["ticket"]
    check()
    client = VolatileClient(account, {"session_renew_enable": False}, {})
    try:
        client.login()
        client.score()
        check()
        account.update(token=client.token, ticket=client.ticket, cookie=_cookie_values(client.session))
        return account
    except telecom.TelecomError:
        raise QRError("AI奇遇独立身份或积分只读核验未通过；未保存登录态") from None
    finally:
        client.close()


def _follow_callback(state, start_url, *, check_active=None):
    check = check_active or (lambda: _interrupted(state))
    url, seen, candidates = start_url, set(), {}
    _prepare_callback_headers(state.http)
    for _ in range(10):
        check()
        state.callback_meta = _callback_metadata(url)
        normalized = _normalize_callback(url)
        if normalized != url:
            upgraded = state.callback_meta.get("scheme") == "http"
            state.callback_meta = _callback_metadata(normalized)
            if upgraded:
                state.callback_meta["https_upgraded"] = True
        url = normalized
        if url in seen:
            raise QRError("官方授权回调出现循环，已停止且未保存")
        seen.add(url)
        parsed = urlsplit(url)
        if parsed.hostname == "ai.imusic.cn":
            query = parse_qs(parsed.query)
            candidates.update({key: values[0] for key, values in query.items() if key in _ACTIVITY_KEYS and values})
        response = _callback_request(state, url)
        check()
        if 300 <= response.status_code < 400 and response.headers.get("Location"):
            url = urljoin(url, response.headers["Location"])
            continue
        if response.status_code != 200:
            status = state.callback_meta.get("http_status", "unknown")
            state.callback_meta["error_type"] = ("redirect_missing_location" if 300 <= response.status_code < 400 else "http_status")
            if status in (401, 403, 412, 429):
                raise QRError(f"官方服务拒绝授权回调（HTTP {status}），已停止且未保存；AI奇遇授权尚未完成")
            raise QRError(f"官方授权回调访问失败（HTTP {status}），已停止且未保存；不会重放本次回调")
        # Follow only literal official navigation; do not evaluate JavaScript
        # or submit forms. Every destination passes the allowlist above.
        text = response.text[:2_000_000]
        match = re.search(r'''<meta[^>]+http-equiv=["']?refresh["']?[^>]+content=["'][^"']*?url=([^"']+)''', text, re.I)
        if not match:
            match = re.search(r'''(?:window\.)?location(?:\.href)?\s*=\s*["']([^"']+)["']''', text)
        if match:
            url = urljoin(url, html.unescape(match.group(1)))
            continue
        if check_active is not None:
            return _verify_activity(state, candidates, check_active=check_active)
        return _verify_activity(state, candidates)
    raise QRError("官方授权回调超过安全跳转次数，已停止且未保存")


def _cleanup():
    now = time.monotonic()
    for key, state in list(_sessions.items()):
        if not state.lock.acquire(blocking=False):
            continue
        try:
            if state.result is None and now - state.born >= TTL:
                _finish(state, "expired", "二维码已过期，请手动换一张")
            if now - state.born >= TTL + 600:
                _sessions.pop(key, None)
        finally:
            state.lock.release()


def create():
    """创建真实官方二维码，返回本地随机 key，不回传上游 uuid。"""
    from . import core
    global _creating
    http = None
    with _lock:
        _cleanup()
        if _creating + sum(state.result is None for state in _sessions.values()) >= MAX_SESSIONS:
            raise QRError("等待扫码的会话过多，请关闭旧二维码后重试")
        _creating += 1
    try:
        baseline = core.load_config("telecom").get("sessions") or ""
        _rows(baseline)
        http = requests.Session()
        http.headers.update({"User-Agent": "Mozilla/5.0", "Referer": LOGIN, "X-Requested-With": "XMLHttpRequest"})
        response = http.get(LOGIN, timeout=20, allow_redirects=False)
        if response.status_code != 200:
            raise QRError("中国电信官方登录页暂时不可用，请稍后重试")
        data = _json(http.post(QR_ENDPOINT, data={"m": "create"}, timeout=20, allow_redirects=False))
        uuid, text = data.get("uuid"), data.get("text")
        if str(data.get("result")) != "0" or not isinstance(uuid, str) or not uuid or len(uuid) > 512 or not isinstance(text, str) or not text or len(text) > 8192:
            raise QRError("中国电信未返回有效二维码，请重新取码")
        parsed = urlsplit(text)
        if parsed.scheme not in ("http", "https") or parsed.hostname not in ("a.189.cn", "login.189.cn") or parsed.username or parsed.password or parsed.port not in (None, 80, 443) or re.search(r"[\\\x00-\x20]", text):
            raise QRError("官方二维码地址异常，已停止")
        image = io.BytesIO()
        qrcode.make(text).save(image, format="PNG")
        http.cookies.set("qrLoginSerial", uuid, domain="login.189.cn", path="/")
        key = secrets.token_urlsafe(32)
        with _lock:
            _sessions[key] = _State(http, uuid, baseline)
        return {"key": key, "img": base64.b64encode(image.getvalue()).decode("ascii"), "expires_in": TTL,
                "msg": "此入口为官网扫码诊断，AI奇遇活动授权尚未接通。用中国电信 App 扫码确认后仍需活动授权核验；官网确认不代表活动账号已保存。"}
    except QRError:
        _close(http)
        raise
    except Exception:
        _close(http)
        raise QRError("中国电信二维码获取失败，请检查网络后重试") from None
    finally:
        with _lock:
            _creating -= 1


def _lookup(key):
    with _lock:
        return _sessions.get(key) if isinstance(key, str) else None


def poll(key):
    """推进一次官方两阶段轮询；确认后只读核验活动并安全保存。"""
    state = _lookup(key)
    if state is None:
        return _answer("expired", "二维码会话不存在或已过期，请重新取码")
    with state.lock:
        if state.result is not None:
            return dict(state.result)
        if state.cancelled.is_set():
            return _finish(state, "cancelled", "扫码已取消")
        if time.monotonic() - state.born >= TTL:
            return _finish(state, "expired", "二维码已过期，请手动换一张")
        try:
            data = _json(state.http.post(QR_ENDPOINT, data={"m": "querystatus", "pageType": "", "way": "00",
                               "uuid": state.uuid, "status": state.phase}, timeout=12, allow_redirects=False))
            _interrupted(state)
            result = str(data.get("result", ""))
            if result == "102":
                stage = "expired" if state.phase == "01" else "cancelled"
                return _finish(state, stage, "二维码已过期，请手动换一张" if stage == "expired" else "手机端已取消确认，请重新取码")
            if state.phase == "01" and result == "0":
                state.phase = "02"
                return _answer("confirm", "已扫码，请在中国电信 App 确认登录")
            if state.phase == "02" and result == "0000":
                state.phase = "verified_callback"
                callback = data.get("resUrl")
                account = _follow_callback(state, callback) if isinstance(callback, str) and callback else None
                _interrupted(state)
                if account is None:
                    return _finish(state, "bridge_missing", "已确认中国电信官网，AI奇遇授权尚未完成；未保存官网凭据。请使用账密或已有活动会话。")
                who = _save_account(state, account)
                return _finish(state, "success", f"AI奇遇身份和积分已只读核验，已保存活动账号（{who}）", who=who)
            if result in ("100", "101", "0"):
                return _answer("waiting", "请用中国电信 App 扫一扫") if state.phase == "01" else _answer("confirm", "已扫码，请在中国电信 App 确认登录")
            return _finish(state, "error", "官方返回未知扫码状态，请手动换一张；未保存登录态")
        except requests.RequestException:
            if state.cancelled.is_set():
                return _finish(state, "cancelled", "扫码已取消")
            # Do not repeat a possibly consumed callback or activity exchange.
            if state.phase == "verified_callback":
                return _finish(state, "error", "活动授权核验网络中断，结果未确认且未保存，请重新扫码")
            return _answer("confirm" if state.phase == "02" else "waiting", "扫码状态查询暂时失败，将在下次轮询重试")
        except _Expired as exc:
            return _finish(state, "expired", str(exc))
        except _BridgeMissing as exc:
            return _finish(state, "cancelled" if state.cancelled.is_set() else "bridge_missing", "扫码已取消" if state.cancelled.is_set() else str(exc))
        except QRError as exc:
            return _finish(state, "cancelled" if state.cancelled.is_set() else "error",
                           "扫码已取消" if state.cancelled.is_set() else str(exc))
        except Exception:
            return _finish(state, "cancelled" if state.cancelled.is_set() else "error", "扫码已取消" if state.cancelled.is_set() else "扫码核验异常，未保存登录态，请重新取码")


def cancel(key):
    state = _lookup(key)
    if state is None:
        return _answer("cancelled", "扫码已取消")
    with state.commit_gate:
        if not state.committed:
            state.cancelled.set()
    with state.lock:
        if state.result is not None:
            return dict(state.result)
        return _finish(state, "cancelled", "扫码已取消")
