"""Read the saved session's free-light history without claiming a reward.

This is a single fixed HTTPS getter. It performs no advertisement, participation,
reward, login or task-report operation and never returns the account response.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from urllib.parse import quote


_ENDPOINT = "https://tmead.y.qq.com/mpproxy/v2/GetUserFreeLightInfo"
_REFERER = "https://y.qq.com/tmead/promotion/h5/fans-medal"
_USER_AGENT = "MultiPlatformToolkit/1.6.0"
_MAX_RESPONSE_BYTES = 1024 * 1024


class MusicPromotionError(Exception):
    """A fixed, redacted error with an optional safe numeric code."""

    def __init__(self, message, *, error_source=None, error_code=None):
        super().__init__(message)
        self.error_source = error_source
        self.error_code = _safe_code(error_code)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _safe_code(value):
    return value if type(value) is int and -(2**31) <= value <= 2**31 - 1 else None


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def _check_codes(value, keys, *, required=False):
    codes = [value[key] for key in keys if key in value]
    if (required and not codes) or any(type(code) is not int for code in codes):
        raise MusicPromotionError("音乐推历史响应状态无效", error_source="response")
    for code in codes:
        if code != 0:
            raise MusicPromotionError("音乐推历史查询未成功，未重试",
                                      error_source="business", error_code=code)


def get_user_free_light_history(client):
    """Read only the strict history boolean, never imply new reward credit."""
    try:
        cookie, uin = getattr(client, "cookie", None), getattr(client, "uin", None)
        valid_uin = (type(uin) is str and 1 <= len(uin) <= 32
                     and uin.isascii() and uin.isdecimal() and bool(uin.strip("0")))
        valid_uin = valid_uin or (type(uin) is int and 0 < uin <= 2**64 - 1)
        if (type(cookie) is not str or not 1 <= len(cookie) <= 65536
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in cookie)
                or not valid_uin):
            raise ValueError
        user = quote(json.dumps({"uin": uin, "dev": {"app_ver": "", "qimei36": ""}},
                                ensure_ascii=False, separators=(",", ":")), safe="")
        request = urllib.request.Request(
            _ENDPOINT, data=None, method="POST",
            headers={"Cookie": cookie, "User-Agent": _USER_AGENT,
                     "Accept": "application/json", "Origin": "https://y.qq.com",
                     "Referer": _REFERER, "X-MP-SOURCE": "3",
                     "X-MP-REPORT": '{"adtag":"","search_id":""}', "X-MP-User": user})
    except Exception:
        raise MusicPromotionError("音乐推现有登录参数无效", error_source="request") from None

    try:
        with urllib.request.build_opener(_NoRedirect()).open(request, timeout=20) as response:
            if type(response.status) is not int or response.status != 200:
                raise MusicPromotionError("音乐推历史 HTTP 响应未确认",
                                          error_source="http", error_code=response.status)
            if response.geturl() != _ENDPOINT:
                raise MusicPromotionError("音乐推历史响应来源未确认", error_source="http")
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
            if type(raw) is not bytes or len(raw) > _MAX_RESPONSE_BYTES:
                raise ValueError
            result = json.loads(raw, object_pairs_hook=_object)
    except urllib.error.HTTPError as exc:
        code = _safe_code(exc.code)
        try:
            exc.close()
        except Exception:
            pass
        raise MusicPromotionError("音乐推历史 HTTP 请求失败，未重试",
                                  error_source="http", error_code=code) from None
    except MusicPromotionError:
        raise
    except Exception:
        raise MusicPromotionError("音乐推历史响应未确认，未重试",
                                  error_source="transport") from None

    if type(result) is not dict:
        raise MusicPromotionError("音乐推历史响应结构无效", error_source="response")
    _check_codes(result, ("ret_code", "code", "ret"), required=True)
    data = result.get("data")
    if type(data) is not dict:
        raise MusicPromotionError("音乐推历史响应结构无效", error_source="response")
    _check_codes(data, ("ret_code", "retCode"))
    history = data.get("has_free_light_record")
    if type(history) is not bool:
        raise MusicPromotionError("音乐推历史字段未经确认", error_source="response")
    return {"has_free_light_record": history, "request_succeeded": True,
            "reward_verified": False}
