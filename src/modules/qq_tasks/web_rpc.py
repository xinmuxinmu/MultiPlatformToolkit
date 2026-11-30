"""Experimental current-web encrypted transport for two fixed read RPCs.

This does not send playback, advertising, condition or reward reports. Cookie
headers remain in Python; the isolated crypto subprocess sees the RPC payload
only, and has no network or native-client access. Public assets must be supplied
explicitly and pass the pinned hash before any account request is attempted.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import urllib.parse
import urllib.request

from .core import VERSION, norm_cookie, parse_cookie


PUBLIC_VENDOR_URL = "https://y.qq.com/ryqq/js/vendor.chunk.ef7c4b48b7b99ac2c352.js"
PUBLIC_VENDOR_SHA256 = "bc3bc1d4d9edd9dc78ee40177f9b6b05881572630e9f9a66a51b7ae958d22228"
WEB_READ_URL = "https://u6.y.qq.com/cgi-bin/musics.fcg"
MAX_RESPONSE = 1024 * 1024
_BAR = ("music.individuation.ListenReportSvr", "GetBar")
_MEDALS = ("music.medalHall.MedalHallBaseDataSrv", "GetUserAllMedalByModuleID")
_BAR_PARAM = {"type": 1, "optionType": 1, "token": "", "uin": "", "version": "v2"}
_MEDALS_PARAM = {"ModuleID": 2, "SortType": 2, "FirstDisplayPageSize": 20, "Limit": 0}


class WebReadError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _identity(value):
    if type(value) is int and value > 0:
        value = str(value)
    if type(value) is not str or not re.fullmatch(r"[0-9]{1,24}", value):
        raise WebReadError("网页读取账号未确认")
    result = value.lstrip("0")
    if not result:
        raise WebReadError("网页读取账号未确认")
    return result


def _web_cookie(cookies, key):
    value = cookies.get(key, "")
    if len(value) > 8192:
        raise WebReadError("网页登录字段格式未经确认")
    for _ in range(20):
        if re.search(r"%(?![0-9a-fA-F]{2})", value):
            raise WebReadError("网页登录字段格式未经确认")
        try:
            decoded = urllib.parse.unquote(value, encoding="utf-8", errors="strict")
        except (ValueError, UnicodeError):
            raise WebReadError("网页登录字段格式未经确认") from None
        if decoded == value:
            break
        value = decoded
    else:
        raise WebReadError("网页登录字段格式未经确认")
    # Exact public getCookie escaping, after repeated URI-component decoding.
    for old, new in zip(
        ("<", ">", "'", '"', "%3c", "%3e", "%27", "%22", "%253c", "%253e", "%2527", "%2522"),
        ("&#x3c;", "&#x3e;", "&#x27;", "&#x22;", "%26%23x3c%3B", "%26%23x3e%3B", "%26%23x27%3B", "%26%23x22%3B",
         "%2526%2523x3c%253B", "%2526%2523x3e%253B", "%2526%2523x27%253B", "%2526%2523x22%253B"),
    ):
        value = re.sub(re.escape(old), lambda match: new, value, flags=re.I)
    return value


def _csrf(cookies, keys):
    value = next((value for key in keys if (value := _web_cookie(cookies, key))), "")
    h = 5381
    raw = value.encode("utf-16-le")
    for offset in range(0, len(raw), 2):
        h = (33 * h + int.from_bytes(raw[offset:offset + 2], "little")) & 0xFFFFFFFF
    return h & 0x7FFFFFFF


def web_comm(client):
    """Use the actual public web Cookie priorities, never Android identity."""
    cookies = parse_cookie(client.cookie)
    cookie_key = "wxuin" if _web_cookie(cookies, "wxopenid") else "uin"
    uin = _web_cookie(cookies, cookie_key) or _web_cookie(cookies, "p_uin")
    if uin.startswith("o"):
        uin = uin[1:]
    if _identity(uin) != _identity(client.uin):
        raise WebReadError("网页与保存会话的账号选择不一致")
    return {
        "cv": 4747474, "ct": 24, "format": "json", "inCharset": "utf-8",
        "outCharset": "utf-8", "notice": 0, "platform": "yqq.json", "needNewCode": 1,
        "uin": int(uin) if len(uin) < 14 else uin,
        "g_tk_new_20200303": _csrf(cookies, ("qqmusic_key", "p_skey", "skey", "p_lskey", "lskey")),
        "g_tk": _csrf(cookies, ("skey", "qqmusic_key")),
    }


class WebReadClient:
    def __init__(self, client, public_asset_path):
        self.uin = _identity(client.uin)
        self.cookie = norm_cookie(client.cookie)
        if not self.cookie or "\r" in self.cookie or "\n" in self.cookie:
            raise WebReadError("缺少可用的已保存网页登录")
        self._comm = web_comm(self)
        self._asset = Path(public_asset_path)
        try:
            if (not self._asset.is_file() or self._asset.stat().st_size > 2 * MAX_RESPONSE
                    or hashlib.sha256(self._asset.read_bytes()).hexdigest() != PUBLIC_VENDOR_SHA256):
                raise ValueError
        except Exception:
            raise WebReadError("官方网页安全资源缺失或版本校验失败") from None

    def _crypto(self, request):
        node = shutil.which("node")
        if not node:
            raise WebReadError("缺少网页加密所需的计算运行时")
        runner = Path(__file__).with_name("web_crypto_runner.js")
        try:
            result = subprocess.run(
                [node, str(runner), str(self._asset.resolve())],
                input=json.dumps(request, ensure_ascii=False, separators=(",", ":"), allow_nan=False),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                timeout=12, check=False, cwd=str(runner.parent),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
            if result.returncode != 0 or len(result.stdout) > 2 * MAX_RESPONSE:
                raise ValueError
            data = json.loads(result.stdout)
            if not isinstance(data, dict) or data.get("ok") is not True:
                raise ValueError
            return data
        except Exception:
            raise WebReadError("网页请求加解密失败，未发送或重试请求") from None

    @staticmethod
    def _read_request(module, method, param):
        expected = {_BAR: _BAR_PARAM, _MEDALS: _MEDALS_PARAM}.get((module, method))
        # JSON type equality is stricter than Python's True == 1 equality.
        try:
            matches = (expected is not None and type(param) is dict
                       and json.dumps(param, sort_keys=True, allow_nan=False)
                       == json.dumps(expected, sort_keys=True, allow_nan=False))
        except (TypeError, ValueError, OverflowError):
            matches = False
        if not matches:
            raise WebReadError("网页实验传输只允许已核对的固定只读请求")
        return {"module": module, "method": method, "param": dict(param)}

    def _request(self, requests):
        # Enforce the read allowlist at the final send boundary as well as in
        # the convenience wrapper; callers cannot inject another RPC method.
        if type(requests) is not list or not 1 <= len(requests) <= 2:
            raise WebReadError("网页实验传输只允许一至两条固定只读请求")
        validated = []
        for request in requests:
            if type(request) is not dict or set(request) != {"module", "method", "param"}:
                raise WebReadError("网页实验传输只允许已核对的固定只读请求")
            validated.append(self._read_request(request["module"], request["method"], request["param"]))
        payload = {"comm": dict(self._comm)}
        payload.update({f"req_{index + 1}": request for index, request in enumerate(validated)})
        encoded = self._crypto({"op": "encode", "payload": payload})
        sign, body = encoded.get("sign"), encoded.get("body")
        if (type(sign) is not str or not re.fullmatch(r"zzc[A-Za-z0-9]{8,128}", sign)
                or type(body) is not str or len(body) > MAX_RESPONSE):
            raise WebReadError("网页加密请求格式未确认")
        try:
            base64.b64decode(body, validate=True)
        except Exception:
            raise WebReadError("网页加密请求格式未确认") from None
        query = urllib.parse.urlencode({"_": int(time.time() * 1000), "encoding": "ag-1", "sign": sign})
        req = urllib.request.Request(WEB_READ_URL + "?" + query, data=body.encode("ascii"), method="POST", headers={
            "Content-Type": "text/plain", "Accept": "application/octet-stream",
            "Origin": "https://y.qq.com", "Referer": "https://y.qq.com/n/ryqq_v2/",
            "User-Agent": "MultiPlatformToolkit/" + VERSION, "Cookie": self.cookie,
        })
        try:
            with urllib.request.build_opener(_NoRedirect()).open(req, timeout=20) as response:
                if response.status != 200:
                    raise ValueError
                content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                if content_type != "application/octet-stream":
                    raise ValueError
                raw = response.read(MAX_RESPONSE + 1)
                if len(raw) > MAX_RESPONSE:
                    raise ValueError
                if response.headers.get("Content-Encoding", "").lower() == "gzip":
                    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as compressed:
                        raw = compressed.read(MAX_RESPONSE + 1)
                    if len(raw) > MAX_RESPONSE:
                        raise ValueError
        except Exception:
            raise WebReadError("网页加密 HTTP 读取失败，未重试或跟随跳转") from None
        decoded = self._crypto({"op": "decode", "body_b64": base64.b64encode(raw).decode("ascii")})
        try:
            text = decoded["text"]
            if type(text) is not str or len(text.encode("utf-8")) > MAX_RESPONSE:
                raise ValueError
            response = json.loads(text)
            if type(response) is not dict or type(response.get("code")) is not int or response["code"] != 0:
                raise ValueError
            result = []
            for index in range(len(validated)):
                item = response.get(f"req_{index + 1}")
                if type(item) is not dict or type(item.get("code")) is not int:
                    raise ValueError
                result.append((item["code"], self._project_data(
                    validated[index]["module"], item["code"], item.get("data"))))
            return result
        except Exception:
            raise WebReadError("网页加密读取响应结构或业务状态未确认") from None

    def _project_data(self, module, code, data):
        if type(code) is not int or code != 0 or type(data) is not dict:
            return None
        if module == _BAR[0]:
            user_info = data.get("userInfo")
            try:
                bound = (type(user_info) is dict
                         and _identity(user_info.get("uin")) == _identity(self.uin))
            except WebReadError:
                bound = False
            projected = {"account_binding_verified": bound}
            if bound and type(data.get("listenTime")) is dict:
                counters = {}
                for key in ("listenTimeSec", "listenCnt", "activeHour"):
                    value = data["listenTime"].get(key)
                    if type(value) is int and 0 <= value <= 2**53 - 1:
                        counters[key] = value
                projected["listenTime"] = counters
            return projected
        # A normal account RPC is a useful transport/auth control, but its user
        # profile and medal lists are intentionally not returned.
        return {"response_object_present": True}

    def _medal_call(self, module, method, param):
        return self._request([self._read_request(module, method, param)])[0]

    def read_control_and_bar(self):
        """Query a known working account read and the candidate in one request."""
        (control_code, _), (report_code, report) = self._request([
            {"module": _MEDALS[0], "method": _MEDALS[1], "param": dict(_MEDALS_PARAM)},
            {"module": _BAR[0], "method": _BAR[1], "param": dict(_BAR_PARAM)},
        ])
        result = {"control_rpc_succeeded": type(control_code) is int and control_code == 0,
                  "report_rpc_succeeded": type(report_code) is int and report_code == 0,
                  "account_binding_verified": bool(
                      isinstance(report, dict) and report.get("account_binding_verified") is True)}
        if result["account_binding_verified"]:
            counters = report.get("listenTime")
            if isinstance(counters, dict):
                for source, target in (("listenTimeSec", "listen_seconds"),
                                       ("listenCnt", "listen_count"),
                                       ("activeHour", "active_hour")):
                    if source in counters:
                        result[target] = counters[source]
        result["track_attributed"] = False
        result["medal_verified"] = False
        return result
