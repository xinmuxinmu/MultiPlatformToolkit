"""微信授权凭据换取酷狗概念版登录态。

协议来源为用户提供 KuGouMusicApi 的 login_openplat.js 与 util/crypto.js。
只实现现成的正常登录及自有会话解密；安全验证交回官方 App，不重试登录。
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import string
import time
import urllib.parse
import urllib.request

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from . import core, kugou_withdraw
from ..kugou.core import KG_HEADERS, LITE_PUBKEY, UA, calc_mid, rsa_raw_hex

_APPID, _CLIENTVER = 3116, 11440
_SALT = "LnT6xpN3khm36zse0QzvmgTZ3waWdRSA"
_GUID = secrets.token_hex(16)
_DEV = "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(10))


def _fail(message):
    raise core.WelfareError(message) from None


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _encrypt(text: str, key: str, iv: str) -> str:
    padder = padding.PKCS7(128).padder()
    raw = padder.update(text.encode("utf-8")) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key.encode()), modes.CBC(iv.encode())).encryptor()
    return (encryptor.update(raw) + encryptor.finalize()).hex()


def _decrypt(ciphertext: str, seed: str):
    key = hashlib.md5(seed.encode()).hexdigest()
    decryptor = Cipher(algorithms.AES(key.encode()), modes.CBC(key[-16:].encode())).decryptor()
    padded = decryptor.update(bytes.fromhex(ciphertext)) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    text = (unpadder.update(padded) + unpadder.finalize()).decode("utf-8")
    try:
        return json.loads(text)
    except ValueError:
        return text


def _request(params: dict, body: str) -> dict:
    try:
        url = "https://gateway.kugou.com/v6/login_by_openplat?" + urllib.parse.urlencode(params)
        headers = {"Content-Type": "application/json; charset=utf-8",
                   "Accept": "application/json", "User-Agent": UA,
                   "x-router": "login.user.kugou.com", "dfid": "-",
                   "mid": params["mid"], "clienttime": str(params["clienttime"]), **KG_HEADERS}
        request = urllib.request.Request(url, data=body.encode(), headers=headers, method="POST")
        with urllib.request.urlopen(request, timeout=15) as response:
            raw = response.read(1024 * 1024 + 1)
            verification = bool(response.headers.get("ssa-code"))
        if len(raw) > 1024 * 1024:
            raise ValueError
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError
        if verification:
            _fail("微信扫码已确认，酷狗要求额外安全验证，请在官方 App 完成验证后重新登录")
        return data
    except core.WelfareError:
        raise
    except Exception:
        _fail("微信扫码已确认，酷狗登录请求未能完成，请重新扫码登录")


def login(oauth: dict) -> dict:
    """返回内部 userid/token/nickname；不持久化、不再次兑换微信 code。"""
    access_token, openid = oauth.get("access_token"), oauth.get("openid")
    if not isinstance(access_token, str) or not access_token or not isinstance(openid, str) or not openid:
        _fail("微信授权凭据不完整，请重新扫码登录")
    try:
        stamp = int(time.time() * 1000)
        seed = secrets.token_hex(8)
        aes_key = hashlib.md5(seed.encode()).hexdigest()
        encrypted = _encrypt(_json({"access_token": access_token}), aes_key, aes_key[-16:])
        pk = rsa_raw_hex(_json({"clienttime_ms": stamp, "key": seed}), LITE_PUBKEY).upper()
        t2 = _encrypt(f"{_GUID}|0f607264fc6318a92b9e13c65db7cd3c|02:00:00:00:00:00|{_DEV}|{stamp}",
                      "fd14b35e3f81af3817a20ae7adae7020", "17a20ae7adae7020")
        t1 = _encrypt(f"|{stamp}", "5e4ef500e9597fe004bd09a46d8add98", "04bd09a46d8add98")
        body = _json({"dev": _DEV, "force_login": 1, "partnerid": 36, "clienttime_ms": stamp,
                      "t1": t1, "t2": t2, "t3": "MCwwLDAsMCwwLDAsMCwwLDA=",
                      "openid": openid, "params": encrypted, "pk": pk})
        params = {"dfid": "-", "mid": calc_mid(_GUID), "uuid": "-",
                  "appid": _APPID, "clientver": _CLIENTVER, "clienttime": stamp // 1000}
        pairs = "".join(f"{key}={params[key]}" for key in sorted(params))
        params["signature"] = hashlib.md5(f"{_SALT}{pairs}{body}{_SALT}".encode()).hexdigest()
        response = _request(params, body)
        if response.get("status") != 1 or response.get("error_code") not in (None, 0):
            code = response.get("error_code", response.get("errcode"))
            suffix = f"（错误码 {code}）" if isinstance(code, int) and not isinstance(code, bool) else ""
            _fail("微信扫码已确认，酷狗登录未通过；如需安全验证，请在官方 App 完成后重试" + suffix)
        data = response.get("data")
        if not isinstance(data, dict) or any(data.get(key) for key in ("ssaCode", "need_verify", "verify_type")):
            _fail("微信扫码已确认，酷狗要求额外安全验证，请在官方 App 完成验证后重新登录")
        secured = _decrypt(data.get("secu_params", ""), seed)
        if isinstance(secured, dict) and data.get("userid") and secured.get("userid") and str(data["userid"]) != str(secured["userid"]):
            raise ValueError
        credentials = {**data, **secured} if isinstance(secured, dict) else {**data, "token": secured}
        userid, token = str(credentials.get("userid") or ""), credentials.get("token")
        if (not userid.isdigit() or int(userid) <= 0 or not isinstance(token, str)
                or token.lower() in {"", "-", "0", "null", "none", "undefined", "token"}
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,4096}", token)):
            raise ValueError
        return {"userid": userid, "token": token, "nickname": str(data.get("nickname") or "")}
    except core.WelfareError:
        raise
    except Exception:
        _fail("微信扫码已确认，酷狗登录凭据未能读取，请重新扫码登录")


def probe(token: str, userid: str) -> tuple[bool, dict]:
    """只读核验提现登录态，丢弃可能带凭据的原始异常与错误信息。"""
    try:
        ok, _error, profile = kugou_withdraw.probe_token(token, userid)
        return bool(ok), profile if isinstance(profile, dict) else {}
    except Exception:
        return False, {}
