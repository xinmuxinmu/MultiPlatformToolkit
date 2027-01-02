"""酷狗概念版微信收款身份授权：纯 HTTP 二维码与 OAuth 兑换。

补授权模式只保存所选账号的 openid；登录模式在微信确认后同时获取并核验酷狗登录态。
微信应用凭据由本机 kugou_wechat_client.json 提供；临时授权只留在内存。
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from . import core

APPID = "wx72b795aca60ad321"
TTL = 300
MAX_SESSIONS = 64
_lock = threading.RLock()
_sessions: dict[str, "_Session"] = {}


@dataclass
class _Session:
    uuid: str
    userid: str
    name: str
    fingerprint: str
    expires: float
    last: int = 0
    stage: str = "waiting"
    msg: str = "请用提现收款的微信扫码并确认"
    consumed: bool = False
    cancelled: bool = False
    mode: str = "auth"
    snapshot: dict = field(default_factory=dict, repr=False)
    lock: object = field(default_factory=threading.Lock, repr=False)


def _fail(message: str):
    raise core.WelfareError(message) from None


def _read_accounts(config: dict) -> list[dict]:
    rows: dict[str, dict] = {}
    for line in str(config.get("accounts") or "").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.strip().split("#", 3)
        if len(parts) < 3:
            continue
        name, token, userid = (part.strip() for part in parts[:3])
        if not token or not userid.isdigit():
            continue
        fingerprint = hashlib.sha256(token.encode()).hexdigest()
        if userid in rows and rows[userid]["fingerprint"] != fingerprint:
            _fail("同一账号存在不同登录态，请先整理账号配置")
        rows[userid] = {"userid": userid, "name": name or f"酷狗账号{userid}",
                        "fingerprint": fingerprint}
    return list(rows.values())


def _config_data() -> dict:
    try:
        if not core.CONFIG_PATH.exists():
            return {}
        data = json.loads(core.CONFIG_PATH.read_text("utf-8"))
        if not isinstance(data, dict):
            raise ValueError
        if "kugou_withdraw" in data and not isinstance(data["kugou_withdraw"], dict):
            raise ValueError
        return data
    except Exception:
        _fail("酷狗账号配置暂时无法读取，请检查本地配置后重试")


def _saved() -> list[dict]:
    with core._lock:
        data = _config_data()
        config = data.get("kugou_withdraw")
        return _read_accounts(config if isinstance(config, dict) else {})


def accounts() -> list[dict]:
    """只列出已保存账号的编号与备注，不返回登录态或授权。"""
    return [{"userid": row["userid"], "name": row["name"]} for row in _saved()]


def _target(userid: str = "") -> dict:
    rows = _saved()
    userid = str(userid or "").strip()
    if not rows:
        _fail("请先扫码登录并保存酷狗概念版提现账号")
    if not userid:
        if len(rows) != 1:
            _fail("请选择要保存微信授权的酷狗账号")
        return rows[0]
    for row in rows:
        if row["userid"] == userid:
            return row
    _fail("所选酷狗账号不存在，请刷新账号列表")


def _client() -> tuple[str, str]:
    try:
        path = core.HOME / "kugou_wechat_client.json"
        value = json.loads(path.read_text("utf-8"))
        appid, secret = value.get("appid"), value.get("secret")
        if appid != APPID or not isinstance(secret, str) or not secret.strip():
            raise ValueError
        return appid, secret.strip()
    except Exception:
        _fail("微信授权应用配置不可用，请检查本机授权配置")


def _request_json(url: str, params: dict, timeout: int = 12, method: str = "GET") -> dict:
    """统一清理传输异常，禁止异常携带含授权参数的 URL。"""
    try:
        query = urllib.parse.urlencode(params)
        request = urllib.request.Request(
            url + "?" + query, data=b"" if method == "POST" else None,
            method=method, headers={"Accept": "application/json", "User-Agent": "MultiPlatformToolkit"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read(2 * 1024 * 1024 + 1)
        if len(payload) > 2 * 1024 * 1024:
            raise ValueError
        result = json.loads(payload.decode("utf-8"))
        if not isinstance(result, dict):
            raise ValueError
        return result
    except Exception as error:
        reason = error.reason if isinstance(error, urllib.error.URLError) else error
        if url == "https://long.open.weixin.qq.com/connect/l/qrconnect" and isinstance(reason, (TimeoutError, socket.timeout)):
            return {"_poll_timeout": True}
        _fail("微信授权网络请求未能完成，请稍后重试")


def _error(message: str, value: dict) -> str:
    code = value.get("errcode")
    if isinstance(code, int) and not isinstance(code, bool):
        return f"{message}（错误码 {code}）"
    return message


def _value(value) -> str:
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if value.lower() in {"", "-", "0", "null", "none", "undefined", "openid"}:
        return ""
    return value if re.fullmatch(r"[A-Za-z0-9_-]{1,256}", value) else ""


def _image(value) -> str:
    try:
        if not isinstance(value, str):
            raise ValueError
        if value.startswith("data:"):
            value = value.split(",", 1)[1]
        decoded = base64.b64decode(value, validate=True)
        if len(decoded) > 1024 * 1024:
            raise ValueError
        if decoded.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "image/png"
        elif decoded.startswith(b"\xff\xd8\xff"):
            mime = "image/jpeg"
        else:
            raise ValueError
        return f"data:{mime};base64," + base64.b64encode(decoded).decode("ascii")
    except Exception:
        _fail("微信授权二维码图片无效，请重新获取")


def _valid_locked(key: str, session: _Session) -> bool:
    if session.cancelled or _sessions.get(key) is not session:
        return False
    if time.monotonic() >= session.expires:
        session.stage, session.msg = "expired", "微信授权二维码已过期，请重新获取"
        return False
    return True


def _result(session: _Session) -> dict:
    result = {"stage": session.stage, "msg": session.msg,
              "userid": session.userid, "who": session.name, "mode": session.mode}
    if session.stage == "success":
        result["has_openid"] = True
    return result


def create(userid: str = "", mode: str = "auth") -> dict:
    if mode not in {"auth", "login"}:
        _fail("不支持的微信授权方式")
    rows = _saved()
    if mode == "auth" or str(userid or "").strip():
        target = _target(userid)
    else:
        target = {"userid": "", "name": "微信扫码登录", "fingerprint": ""}
    appid, secret = _client()
    access = _request_json("https://api.weixin.qq.com/cgi-bin/token",
                           {"appid": appid, "secret": secret, "grant_type": "client_credential"})
    if not isinstance(access.get("access_token"), str) or not access["access_token"]:
        _fail(_error("微信授权应用凭据获取失败", access))
    ticket = _request_json("https://api.weixin.qq.com/cgi-bin/ticket/getticket",
                           {"access_token": access["access_token"], "type": 2})
    if ticket.get("errcode") != 0 or not isinstance(ticket.get("ticket"), str) or not ticket["ticket"]:
        _fail(_error("微信授权票据获取失败", ticket))
    timestamp, nonce = int(time.time() * 1000), secrets.token_hex(16)
    plain = f"appid={appid}&noncestr={nonce}&sdk_ticket={ticket['ticket']}&timestamp={timestamp}"
    signature = hashlib.sha1(plain.encode()).hexdigest()
    qr = _request_json("https://open.weixin.qq.com/connect/sdk/qrconnect",
                       {"appid": appid, "noncestr": nonce, "timestamp": timestamp,
                        "scope": "snsapi_userinfo", "signature": signature})
    if qr.get("errcode") != 0 or not _value(qr.get("uuid")):
        _fail(_error("微信授权二维码获取失败", qr))
    image_data = qr.get("qrcode")
    if not isinstance(image_data, dict):
        _fail("微信授权二维码图片无效，请重新获取")
    img = _image(image_data.get("qrcodebase64"))
    if target["userid"]:
        current = _target(target["userid"])
        if current["fingerprint"] != target["fingerprint"]:
            _fail("酷狗账号登录态已变更，请重新获取微信授权二维码")
    session = _Session(qr["uuid"], target["userid"], target["name"], target["fingerprint"],
                       time.monotonic() + TTL)
    session.mode = mode
    session.snapshot = {row["userid"]: row["fingerprint"] for row in rows}
    key = secrets.token_urlsafe(32)
    with _lock:
        for old_key, old in list(_sessions.items()):
            if old.userid == session.userid or time.monotonic() >= old.expires:
                old.cancelled = True
                del _sessions[old_key]
        while len(_sessions) >= MAX_SESSIONS:
            oldest = next(iter(_sessions))
            _sessions.pop(oldest).cancelled = True
        _sessions[key] = session
    return {**_result(session), "key": key, "img": img, "expires_in": TTL}


def cancel(key: str) -> dict:
    with _lock:
        session = _sessions.pop(str(key or ""), None)
        if session is not None:
            session.cancelled = True
    return {"stage": "cancelled", "msg": "已取消微信授权"}


def _save(key: str, session: _Session, openid: str) -> bool:
    with _lock:
        if not _valid_locked(key, session):
            return False
        with core._lock:
            data = _config_data()
            config = data.get("kugou_withdraw")
            if not isinstance(config, dict):
                _fail("酷狗账号配置已变更，请重新获取微信授权二维码")
            rows = _read_accounts(config)
            matches = [row for row in rows if row["userid"] == session.userid]
            if len(matches) != 1 or matches[0]["fingerprint"] != session.fingerprint:
                _fail("酷狗账号登录态已变更，请重新获取微信授权二维码")
            lines, replaced = [], False
            for line in str(config.get("wechat_auth") or "").splitlines():
                if line.split("#", 1)[0].strip() == session.userid:
                    if not replaced:
                        prior = line.split("#")
                        nickname = "#" + prior[2] if len(prior) == 3 else ""
                        lines.append(f"{session.userid}#{openid}{nickname}")
                        replaced = True
                else:
                    lines.append(line)
            if not replaced:
                lines.append(f"{session.userid}#{openid}")
            updated = dict(config)
            updated["wechat_auth"] = "\n".join(lines)
            data["kugou_withdraw"] = updated
            try:
                core._write_json(core.CONFIG_PATH, data)
            except Exception:
                _fail("微信授权本地保存未能完成，请重新扫码授权")
    return True


def _login_account(session: _Session, userid: str) -> dict | None:
    """在配置锁下检查扫码期间目标账号未变化，私下读取原 token。"""
    with core._lock:
        data = _config_data()
        config = data.get("kugou_withdraw")
        config = config if isinstance(config, dict) else {}
        rows = {row["userid"]: row for row in _read_accounts(config)}
        current = rows.get(userid)
        expected = session.snapshot.get(userid)
        if (current["fingerprint"] if current else None) != expected:
            _fail("酷狗账号配置已变更，请重新微信扫码登录")
        if current is None:
            return None
        for line in str(config.get("accounts") or "").splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            parts = line.split("#")
            if len(parts) >= 3 and parts[2].strip() == userid:
                return {**current, "token": parts[1].strip()}
    _fail("酷狗账号配置已变更，请重新微信扫码登录")


def _auth_lines(raw: str, userid: str, openid: str) -> str:
    lines, replaced = [], False
    for line in str(raw or "").splitlines():
        if line.split("#", 1)[0].strip() == userid:
            if not replaced:
                parts = line.split("#")
                suffix = "#" + parts[2] if len(parts) == 3 else ""
                lines.append(f"{userid}#{openid}{suffix}")
                replaced = True
        else:
            lines.append(line)
    if not replaced:
        lines.append(f"{userid}#{openid}")
    return "\n".join(lines)


def _complete_login(key: str, session: _Session, oauth: dict) -> bool:
    from . import kugou_wechat_login as client
    with _lock:
        if not _valid_locked(key, session):
            return False
    identity = client.login(oauth)
    userid, token = identity["userid"], identity["token"]
    if session.userid and session.userid != userid:
        _fail("微信登录的酷狗账号与所选账号不一致，未保存，请使用对应微信重新扫码")
    with _lock:
        if not _valid_locked(key, session):
            return False
    prior = _login_account(session, userid)
    valid, profile = client.probe(token, userid)
    if not valid:
        _fail("微信扫码已确认，但酷狗概念版提现登录态校验未通过，未保存账号")
    replace_token = False
    if prior and prior["token"] != token:
        old_valid, _ = client.probe(prior["token"], userid)
        replace_token = not old_valid
    base = profile.get("base") if isinstance(profile.get("base"), dict) else {}
    name = prior["name"] if prior else str(base.get("nickname") or identity.get("nickname") or f"酷狗账号{userid}")
    name = "".join(char for char in name if char not in "#\r\n").strip()[:100] or f"酷狗账号{userid}"
    with _lock:
        if not _valid_locked(key, session):
            return False
        with core._lock:
            _login_account(session, userid)
            data = _config_data()
            config = data.get("kugou_withdraw")
            updated = dict(config) if isinstance(config, dict) else {}
            if prior and replace_token:
                lines = []
                for line in str(updated.get("accounts") or "").splitlines(keepends=True):
                    parts = line.split("#")
                    if not line.lstrip().startswith("#") and len(parts) >= 3 and parts[2].strip() == userid:
                        parts[1] = token
                        line = "#".join(parts)
                    lines.append(line)
                updated["accounts"] = "".join(lines)
            elif prior is None:
                original = str(updated.get("accounts") or "")
                separator = "" if not original or original.endswith(("\r", "\n")) else "\n"
                updated["accounts"] = original + separator + f"{name}#{token}#{userid}"
            updated["wechat_auth"] = _auth_lines(updated.get("wechat_auth", ""), userid, oauth["openid"])
            data["kugou_withdraw"] = updated
            try:
                core._write_json(core.CONFIG_PATH, data)
            except Exception:
                _fail("微信登录结果未能保存，请重新扫码登录")
            session.userid, session.name = userid, name
            session.fingerprint = hashlib.sha256((token if replace_token or prior is None else prior["token"]).encode()).hexdigest()
            return True


def poll(key: str) -> dict:
    key = str(key or "")
    with _lock:
        session = _sessions.get(key)
        if session is None:
            _fail("微信授权会话无效或已取消，请重新获取二维码")
    with session.lock:
        with _lock:
            if not _valid_locked(key, session):
                if session.stage == "expired":
                    return _result(session)
                _fail("微信授权会话无效或已取消，请重新获取二维码")
            if session.stage in {"success", "error", "expired"} or session.consumed:
                return _result(session)
        data = _request_json("https://long.open.weixin.qq.com/connect/l/qrconnect",
                             {"f": "json", "uuid": session.uuid, "last": session.last,
                              "_": int(time.time() * 1000)}, timeout=6)
        with _lock:
            if not _valid_locked(key, session):
                if session.stage == "expired":
                    return _result(session)
                _fail("微信授权会话无效或已取消，请重新获取二维码")
            if data.get("_poll_timeout") is True:
                return _result(session)
            status = data.get("wx_errcode")
            try:
                status = int(status)
            except (TypeError, ValueError):
                status = 0
            session.last = status
            if status == 408:
                session.stage, session.msg = "waiting", "请用提现收款的微信扫码并确认"
            elif status == 404:
                session.stage, session.msg = "confirm", "已扫码，请在微信中确认授权"
            elif status == 403:
                session.stage, session.msg = "error", "微信授权已被拒绝，请重新获取二维码"
            elif status == 402:
                session.stage, session.msg = "expired", "微信授权二维码已过期，请重新获取"
            elif status != 405:
                session.stage, session.msg = "error", "微信授权状态未能确认，请重新获取二维码"
            if status != 405:
                return _result(session)
            session.consumed = True
            session.stage, session.msg = "error", "微信授权凭据未能完成兑换，请重新扫码授权"
        code = _value(data.get("wx_code"))
        if not code:
            return _result(session)
        try:
            appid, secret = _client()
            exchanged = _request_json("https://api.weixin.qq.com/sns/oauth2/access_token",
                                       {"secret": secret, "appid": appid, "code": code,
                                        "grant_type": "authorization_code"}, method="POST")
            openid = _value(exchanged.get("openid"))
            if not openid or not isinstance(exchanged.get("access_token"), str) or not exchanged["access_token"]:
                session.msg = _error("微信授权凭据兑换失败，请重新扫码授权", exchanged)
                return _result(session)
            saved = (_complete_login(key, session, exchanged) if session.mode == "login"
                     else _save(key, session, openid))
            if not saved:
                if session.stage == "expired":
                    return _result(session)
                _fail("微信授权会话已取消，请重新获取二维码")
        except core.WelfareError:
            with _lock:
                if _valid_locked(key, session):
                    session.stage, session.msg = "error", "微信授权未能保存，请重新扫码授权"
            raise
        with _lock:
            session.stage = "success"
            session.msg = ("微信登录成功，账号与微信 openid 已保存" if session.mode == "login"
                           else "已为所选账号保存概念版微信 openid")
            return _result(session)
