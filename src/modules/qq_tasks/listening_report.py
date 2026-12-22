"""Read-only server listening counters; never imply medal credit.

The GetBar request was observed in an independently published implementation
and then verified with the existing web-session transport. No native client,
device identity, playback event, reward request or condition report is used.
Only numeric counters and verification flags leave this module; identities and
raw account responses are discarded.
"""
from __future__ import annotations


class ListeningReportError(Exception):
    pass


def _counter(value):
    if type(value) is not int or not 0 <= value <= 2**53 - 1:
        raise ListeningReportError("服务端听歌计数字段未经确认")
    return value


def _identity(value):
    if type(value) is int and value > 0:
        try:
            value = str(value)
        except (ValueError, OverflowError):
            raise ListeningReportError("服务端听歌报告账号绑定未确认") from None
    if type(value) is not str or not value.isascii() or not value.isdecimal():
        raise ListeningReportError("服务端听歌报告账号绑定未确认")
    normalized = value.lstrip("0")
    if not normalized:
        raise ListeningReportError("服务端听歌报告账号绑定未确认")
    return normalized


def get_daily_listening_report(client):
    """Query server-selected current-day counters with the saved web login.

    listenTimeSec is the server field name. listenCnt is returned as a count,
    without interpreting it as complete songs or task completions. Unknown
    fields, chart values, names, dates, profile data and tokens are excluded.
    The response identity must match the saved session before counters leave
    this function. HTTP/RPC success and anonymous zero counters are insufficient.
    """
    expected_identity = _identity(getattr(client, "uin", None))
    try:
        code, data = client._medal_call(
            "music.individuation.ListenReportSvr", "GetBar",
            {"type": 1, "optionType": 1, "token": "",
             "uin": "", "version": "v2"})
    except Exception:
        raise ListeningReportError("服务端听歌报告 HTTP 查询失败") from None
    if (type(code) is not int or code != 0 or not isinstance(data, dict)
            or not isinstance(data.get("listenTime"), dict)):
        raise ListeningReportError("服务端听歌报告响应未确认成功")
    user_info = data.get("userInfo")
    if (not isinstance(user_info, dict)
            or _identity(user_info.get("uin")) != expected_identity):
        raise ListeningReportError("服务端听歌报告账号绑定未确认")
    counters = data["listenTime"]
    result = {"listen_seconds": _counter(counters.get("listenTimeSec")),
              "account_binding_verified": True}
    if "listenCnt" in counters:
        result["listen_count"] = _counter(counters["listenCnt"])
    if "activeHour" in counters:
        result["active_hour"] = _counter(counters["activeHour"])
    return result


def compare_listening_reports(before, after):
    """Compare aggregate counters, without attributing a change to one probe.

    Reports can update asynchronously or reset when the server day changes.
    A nonzero delta is still not proof of a particular track or medal credit.
    """
    if not isinstance(before, dict) or not isinstance(after, dict):
        raise ListeningReportError("缺少可核对的服务端听歌报告")
    if (before.get("account_binding_verified") is not True
            or after.get("account_binding_verified") is not True):
        raise ListeningReportError("服务端听歌报告账号绑定未确认，未比较计数")
    first = _counter(before.get("listen_seconds"))
    last = _counter(after.get("listen_seconds"))
    result = {"before_seconds": first, "after_seconds": last,
              "counter_advanced": last > first,
              "counter_decreased": last < first,
              "delta_seconds": last - first if last >= first else None,
              "account_binding_verified": True,
              "track_attributed": False, "medal_verified": False}
    if "listen_count" in before and "listen_count" in after:
        first_count = _counter(before["listen_count"])
        last_count = _counter(after["listen_count"])
        result["delta_count"] = last_count - first_count if last_count >= first_count else None
    return result
