"""China Mobile cloud QR login, independently implemented from its public web wire format.

The QR value is created locally. Its session ID is also the password-like value
in the official thirdlogin polling request; no browser cookies are imported.
"""
from __future__ import annotations

import base64
import binascii
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import secrets
import string
import time
from urllib.parse import quote, urlencode

from cryptography.hazmat.primitives import padding, serialization
from cryptography.hazmat.primitives.asymmetric import padding as rsa_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
import requests

from modules.ai_gateway.base import GatewayError

RSA_URL = "https://yun.139.com/orchestration/auth-rebuild/key/v1.0/getRsaPublicKey"
LOGIN_URL = "https://user-njs.yun.139.com/user/thirdlogin"
_TRANSPORT_KEY = b"UqEZkrjCKfa02pP6jntzFmkzOz86zHUC"
_LOGIN_DATA_KEY = b"qPqDw263XgFgL3u8"
_ALPHABET = string.ascii_uppercase + string.ascii_lowercase + string.digits
_CHINA_TIME = timezone(timedelta(hours=8))
_MAX_RESPONSE = 1024 * 1024
_QR_FAILURES = {"200059543", "200059545", "200059546", "200059547", "200059549"}
_USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36")


def _random(length):
    return "".join(secrets.choice(_ALPHABET) for _ in range(length))


def _json(value):
    # This matches JSON.stringify for the protocol's ASCII-only request fields.
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _encrypt(payload):
    value = payload if isinstance(payload, str) else _json(payload)
    padder = padding.PKCS7(128).padder()
    plain = padder.update(value.encode("utf-8")) + padder.finalize()
    iv = secrets.token_bytes(16)
    encryptor = Cipher(algorithms.AES(_TRANSPORT_KEY), modes.CBC(iv)).encryptor()
    encrypted = encryptor.update(plain) + encryptor.finalize()
    return base64.b64encode(iv + encrypted).decode("ascii")


def _unpad_decrypt(data, key, mode):
    decryptor = Cipher(algorithms.AES(key), mode).decryptor()
    padded = decryptor.update(data) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    return (unpadder.update(padded) + unpadder.finalize()).decode("utf-8")


def _decrypt(value):
    if not isinstance(value, str) or not value or len(value) > _MAX_RESPONSE:
        raise ValueError("invalid encrypted response")
    decoded = base64.b64decode(value, validate=True)
    if len(decoded) < 32 or len(decoded) % 16:
        raise ValueError("invalid encrypted response")
    result = json.loads(_unpad_decrypt(decoded[16:], _TRANSPORT_KEY, modes.CBC(decoded[:16])))
    if not isinstance(result, dict):
        raise ValueError("invalid response object")
    return result


def _decrypt_login_data(value):
    if not isinstance(value, str) or not value or len(value) > _MAX_RESPONSE:
        raise ValueError("invalid login response")
    decoded = bytes.fromhex(value)
    if not decoded or len(decoded) % 16:
        raise ValueError("invalid login response")
    result = json.loads(_unpad_decrypt(decoded, _LOGIN_DATA_KEY, modes.ECB()))
    if not isinstance(result, dict):
        raise ValueError("invalid login response object")
    return result


def _signature(payload, timestamp, nonce):
    encoded = quote(_json(payload), safe="~!*'()-._")
    encoded = "".join(sorted(encoded))
    body_hash = hashlib.md5(base64.b64encode(encoded.encode("ascii"))).hexdigest()
    seed_hash = hashlib.md5((timestamp + ":" + nonce).encode("ascii")).hexdigest()
    return hashlib.md5((body_hash + seed_hash).encode("ascii")).hexdigest().upper()


def _headers(payload, device_id, secret_key, *, encrypted=False):
    timestamp = datetime.fromtimestamp(time.time(), _CHINA_TIME).strftime("%Y-%m-%d %H:%M:%S")
    nonce = _random(16)
    info = f"||9|7.18.3|chrome|130.0.0.0|{device_id}||windows 10||zh-CN|||"
    headers = {
        "caller": "web", "Content-Type": "application/json;charset=UTF-8",
        "Accept": "application/json", "Origin": "https://yun.139.com",
        "Referer": "https://yun.139.com/w/", "User-Agent": _USER_AGENT, "Cookie": "",
        "X-Deviceinfo": info, "CMS-DEVICE": "default",
        "x-yun-channel-source": "10000034", "x-huawei-channelSrc": "10000034",
        "x-yun-svc-type": "1", "x-SvcType": "1",
        "x-m4c-caller": "PC", "x-m4c-src": "10002", "x-inner-ntwk": "2",
        "mcloud-route": "001", "mcloud-version": "7.18.3",
        "mcloud-channel": "1000101", "mcloud-client": "10701",
        "mcloud-sign": timestamp + "," + nonce + "," + _signature(payload, timestamp, nonce),
        "mcloud-skey": secret_key, "INNER-HCY-ROUTER-HTTPS": "1",
        "x-yun-module-type": "100", "x-yun-app-channel": "10000034",
        "x-yun-client-info": info + "dW5kZWZpbmVk||", "x-yun-api-version": "v1",
    }
    if encrypted:
        headers["hcy-cool-flag"] = "1"
    return headers


def _result_code(result, data=None):
    nested = data.get("result") if isinstance(data, dict) else None
    values = [nested.get("resultCode") if isinstance(nested, dict) else None]
    status = result.get("statusCode")
    if status not in (None, "", 200, "200"):
        values.append(status)
    values.extend(result.get(key) for key in ("code", "resultCode", "mcsCode"))
    codes = [str(value) for value in values if value not in (None, "")]
    # An explicit failure at either envelope level must not be hidden by a
    # success code elsewhere, or by the transport-like statusCode=200.
    return next((code for code in codes if code not in ("0", "0000")),
                codes[0] if codes else "")


def _success(result, data=None):
    if result.get("success") is False:
        return False
    code = _result_code(result, data)
    if code:
        return code in ("0", "0000")
    return result.get("statusCode") in (200, "200")


class MCloudQrLogin:
    def __init__(self, http):
        self.http = http

    def _request(self, url, payload, state, *, encrypted=False):
        if url not in (RSA_URL, LOGIN_URL):
            raise GatewayError("中国移动云盘登录接口无效", 500, "invalid_login_endpoint")
        headers = _headers(payload, state["device_id"], state.get("secret_key", ""), encrypted=encrypted)
        response = None
        try:
            # Send the same serialized bytes that were signed. The CBC envelope is
            # bare base64, despite the official endpoint's JSON content type.
            body = _encrypt(payload) if encrypted else _json(payload)
            response = self.http.request("POST", url, headers=headers, data=body,
                                         timeout=(15, 25), allow_redirects=False)
            if not 200 <= response.status_code < 300:
                status = response.status_code
                raise GatewayError("中国移动云盘扫码接口暂时不可用",
                                   429 if status == 429 else 502, "upstream_error")
            try:
                value = response.json()
            except ValueError:
                value = response.text
            if isinstance(value, str):
                value = _decrypt(value.strip())
            if not isinstance(value, dict):
                raise ValueError("invalid login response")
            return value
        except requests.Timeout:
            raise GatewayError("中国移动云盘扫码接口请求超时，请重试", 504, "upstream_timeout") from None
        except requests.RequestException:
            raise GatewayError("中国移动云盘扫码接口连接失败", 502, "upstream_unavailable") from None
        except (ValueError, TypeError, UnicodeError, binascii.Error):
            raise GatewayError("中国移动云盘扫码接口响应无效", 502, "invalid_upstream_response") from None
        finally:
            if response is not None:
                response.close()

    @staticmethod
    def _check_error(code):
        if code == "429999001":
            raise GatewayError("中国移动云盘扫码请求过于频繁，请稍后重试", 429, "rate_limited")
        if code == "429999006":
            raise GatewayError("中国移动云盘限制了当前网络，请更换网络后重新扫码", 403, "login_network_rejected")

    def start(self):
        state = {"session_id": _random(16), "device_id": secrets.token_hex(16),
                 "created_at": time.time(), "secret_key": ""}
        result = self._request(RSA_URL, {"clientCode": "10701", "type": 1}, state)
        data = result.get("data")
        self._check_error(_result_code(result, data))
        if not _success(result, data):
            raise GatewayError("中国移动云盘扫码初始化失败，请重试", 502, "login_init_failed")
        public_key = data.get("publicKey") if isinstance(data, dict) else data
        try:
            if not isinstance(public_key, str) or not public_key or len(public_key) > 16384:
                raise ValueError("missing RSA key")
            if "-----BEGIN" not in public_key:
                public_key = "-----BEGIN PUBLIC KEY-----\n" + public_key + "\n-----END PUBLIC KEY-----"
            key = serialization.load_pem_public_key(public_key.encode("ascii"))
            state["secret_key"] = base64.b64encode(
                key.encrypt(_random(16).encode("ascii"), rsa_padding.PKCS1v15())).decode("ascii")
        except (ValueError, TypeError, AttributeError, UnicodeError):
            raise GatewayError("中国移动云盘扫码密钥无效，请重试", 502, "invalid_upstream_response") from None
        url = "https://yun.139.com/w/#/qrcLogin?" + urlencode({
            "sID": state["session_id"], "dID": state["device_id"], "cType": 9})
        return {"auth_url": url, "expires_in": 300, "state": state,
                "login_hint": "请使用中国移动云盘 App 或微信扫码，并在手机上确认登录；二维码有效期 5 分钟"}

    def poll(self, session):
        state = session.get("state", session) if isinstance(session, dict) else None
        if not isinstance(state, dict):
            raise GatewayError("中国移动云盘扫码会话无效", 400, "invalid_login_session")
        created = state.get("created_at")
        if not isinstance(created, (int, float)) or isinstance(created, bool):
            raise GatewayError("中国移动云盘扫码会话无效", 400, "invalid_login_session")
        if time.time() - created >= 300:
            return {"status": "expired"}
        if (not re.fullmatch(r"[A-Za-z0-9]{16}", str(state.get("session_id", ""))) or
                not re.fullmatch(r"[a-f0-9]{32}", str(state.get("device_id", ""))) or
                not isinstance(state.get("secret_key"), str) or not state["secret_key"]):
            raise GatewayError("中国移动云盘扫码会话无效", 400, "invalid_login_session")
        session_id = state["session_id"]
        payload = {"msisdn": "", "random": "", "dycpwd": session_id, "cpid": 292,
                   "clienttype": 670, "version": "mCloud_4.3.0_536", "pintype": 21,
                   "secinfo": hashlib.sha1(("fetion.com.cn:" + session_id).encode("ascii")).hexdigest().upper(),
                   "loginMode": "0", "extInfo": {}}
        result = self._request(LOGIN_URL, payload, state, encrypted=True)
        data = result.get("data")
        if isinstance(data, str):
            try:
                data = _decrypt_login_data(data)
            except (ValueError, TypeError, UnicodeError):
                raise GatewayError("中国移动云盘登录结果无效", 502, "invalid_upstream_response") from None
        code = _result_code(result, data)
        self._check_error(code)
        if code == "200059541":
            return {"status": "pending"}
        if code == "200059548":
            return {"status": "scanned"}
        if code == "200059542":
            return {"status": "expired"}
        if code in _QR_FAILURES:
            return {"status": "denied"}
        if not _success(result, data):
            raise GatewayError("中国移动云盘未确认扫码登录，请刷新二维码重试", 400, "login_rejected")
        if not isinstance(data, dict):
            raise GatewayError("中国移动云盘登录结果缺少账号", 502, "invalid_upstream_response")
        account, token = data.get("account"), data.get("token")
        if (not isinstance(account, str) or not re.fullmatch(r"1[3-9]\d{9}", account) or
                not isinstance(token, str) or not token or len(token) > 8192 or
                any(ord(char) < 32 or ord(char) == 127 for char in token)):
            raise GatewayError("中国移动云盘登录凭据不完整", 502, "invalid_upstream_response")
        return {"status": "authorized", "account": account, "token": token}
