"""Read the official live-fans task list without executing any task.

The caller binds credentials to the intended account. Shared Douyin cookies
are passed explicitly in the Cookie header; a domain-scoped jar is never
silently re-scoped. No server object, schema URL or credential is returned.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import re
import time

import httpx


BASE_URL = "https://webcast.amemv.com"
TASK_PATH = "/webcast/fansclub/homepage/"
_TASKS = {
    9997: ("heat_checkin", "checkin"),
    1: ("light", "paid"),
    3: ("gift", "paid"),
    2: ("live", "playback"),
    11000: ("publish", "manual"),
    11001: ("discussion", "manual"),
    11002: ("invite", "manual"),
    11003: ("listen", "playback"),
    11004: ("comment", "manual"),
    11005: ("share", "manual"),
}
_FORBIDDEN_HEADERS = {"host", "proxy-authorization", "content-length", "connection", "transfer-encoding"}
_COMMON_PARAMS = {"channel", "os_version", "version_name", "device_type",
                  "build_number", "version_code", "language", "ac"}
_USER_INFO_FIELDS = ("intimacy", "increased_intimacy_today", "level", "next_level_intimacy")
_SHANGHAI = timezone(timedelta(hours=8))


def _integer(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"-?\d{1,20}", value):
        return int(value)
    return None


def _text(value, limit=600, secrets=()):
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return ""
    text = str(value)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[已隐藏]")
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text).strip()[:limit]


def _secrets(headers, cookies):
    values = set()
    for name, value in headers.items():
        lowered = name.lower()
        if lowered in {"cookie", "x-ss-cookie"}:
            values.add(value)
            values.update(part.split("=", 1)[1].strip() for part in value.split(";") if "=" in part)
        elif ("token" in lowered or lowered.startswith("bd-ticket-guard-") or lowered in {
                "authorization", "x-tma-host-sessionid", "session-tlb-tag",
                "x-argus", "x-gorgon", "x-helios", "x-khronos", "x-ladon", "x-medusa"}):
            values.add(value)
    for cookie in cookies if isinstance(cookies, (list, tuple)) else ():
        if isinstance(cookie, dict) and isinstance(cookie.get("value"), str):
            values.add(cookie["value"])
    return sorted((value for value in values if len(value) >= 4), key=len, reverse=True)


def _target_cookies(value):
    jar = httpx.Cookies()
    for cookie in value if isinstance(value, (list, tuple)) else ():
        if not isinstance(cookie, dict):
            continue
        domain = str(cookie.get("domain") or "").lower().lstrip(".")
        if domain not in {"webcast.amemv.com", "amemv.com"}:
            continue
        name, content = cookie.get("name"), cookie.get("value")
        if not isinstance(name, str) or not name or not isinstance(content, str):
            continue
        expires = cookie.get("expires", cookie.get("expirationDate", -1))
        if isinstance(expires, (int, float)) and expires > 0 and expires <= time.time():
            continue
        path = cookie.get("path")
        jar.set(name, content, domain=str(cookie["domain"]),
                path=path if isinstance(path, str) and path.startswith("/") else "/")
    return jar


def _task(item, index, secrets):
    if not isinstance(item, dict):
        return None
    task_type = _integer(item.get("task_type"))
    task_id, kind = _TASKS.get(task_type, (f"http_task_{task_type}" if task_type is not None else f"http_task_unknown_{index}", "manual"))
    title = _text(item.get("title"), 180, secrets) or (f"官方任务 {task_type}" if task_type is not None else "官方任务")
    description = _text(item.get("description"), 600, secrets)
    button = item.get("button")
    button_text = _text(button.get("content"), 100, secrets) if isinstance(button, dict) else ""
    completed, total = _integer(item.get("completed_num")), _integer(item.get("total_num"))
    progress = None
    progress_text = ""
    if completed is not None and total is not None and completed >= 0 and total >= 0:
        progress = {"completed_num": completed, "total_num": total}
        if total > 0:
            progress_text = f"进度 {completed} / {total}"
    status = " · ".join(part for part in (progress_text, button_text) if part)
    if not status:
        status = description or "官方接口未提供可读进度"
    reason = {
        "paid": "涉及灯牌、礼物或钻石消费，仅显示官方进度，程序不执行。",
        "playback": "需本人真实观看并由官方计时；这里只读取官方进度，不上报或伪造时长。",
        "checkin": "任务入口状态不等于签到结果；今日签到以圈子资料及日历复查为准。",
        "manual": "需本人在官方客户端核对并完成；程序仅读取任务状态，不自动发布、邀请或消费。",
    }[kind]
    reason = {
        "listen": "需真实播放该歌手歌曲；设备实测时长、上报回执与官方累计进度分开核对，不伪造时长。",
        "comment": "评论需明确指定作品和内容；创建回执、评论可见性与官方任务计数分别核对，回执本身不等于任务奖励。",
        "share": "分享动作与实际发送分开核对；歌曲需明确选择，统计回执不等于已发送，完成以官方任务计数为准。",
    }.get(task_id, reason)
    return {
        "id": task_id, "title": title, "reference": description, "kind": kind,
        "status": status, "source": "official_http_snapshot",
        "observed_text": "\n".join(part for part in (title, description, progress_text, button_text) if part),
        "progress": progress, "manual_url": "", "can_open": False,
        # No server-provided task schema is trusted as a deep link. Known free
        # tasks can still open the configured circle entry for manual handling.
        "can_open_entry": task_id in {"heat_checkin", "live", "publish", "discussion", "invite"},
        "can_auto_checkin": False, "reason": reason,
        "api_task_type": task_type, "api_status": _integer(item.get("status")),
    }


TASK_LOGIN_REQUIRED_MESSAGE = "官方任务接口明确返回未登录，请重新登录任务会话后再读取；任务状态未知，不能视为进度清零。"


def _empty_result(app_context):
    return {"ok": False, "tasks": [], "availability": "unknown",
            "app_context": app_context, "observed_at": None, "observed_date": None,
            "observed_time_source": None, "user_info": {},
            "authentication_required": False, "message": "尚未取得官方粉丝任务。"}


def _set_observed_time(output, observed, source):
    observed = observed.astimezone(_SHANGHAI)
    output.update(observed_at=observed.isoformat(timespec="seconds"),
                  observed_date=observed.date().isoformat(), observed_time_source=source)


def _payload_observed_time(output, payload):
    extra = payload.get("extra")
    now = _integer(extra.get("now")) if isinstance(extra, dict) else None
    if now is None or now <= 0:
        return
    try:
        observed = datetime.fromtimestamp(now / 1000 if now >= 100_000_000_000 else now,
                                          tz=timezone.utc)
        _set_observed_time(output, observed, "extra.now")
    except (ValueError, OverflowError, OSError):
        return


def parse_task_payload(payload, *, secrets=(), app_context="douyin"):
    """Normalize a task response without adopting credentials or schema URLs.

    A missing user_task is an unavailable snapshot, not zero progress. Dates
    come only from the response's server timestamp, never the local clock.
    """
    output = _empty_result(app_context)
    if app_context not in ("douyin", "qishui"):
        output.update(availability="invalid", message="不支持的粉丝任务应用上下文。")
        return output
    if not isinstance(payload, dict):
        output.update(availability="invalid", message="任务接口 JSON 结构不能确认业务状态。")
        return output
    code = _integer(payload.get("status_code"))
    if code != 0:
        data = payload.get("data")
        if (code == 20003 and isinstance(data, dict)
                and data.get("message") == "User doesn't login"):
            message = TASK_LOGIN_REQUIRED_MESSAGE
            output["authentication_required"] = True
        else:
            message = ("官方任务接口尚未确认登录。" if code == 8
                       else "任务接口返回业务错误，未采用任务状态。")
        output.update(availability="error", message=message)
        return output
    _payload_observed_time(output, payload)
    data = payload.get("data")
    if data is not None and not isinstance(data, dict):
        output.update(availability="invalid", message="任务接口 data 结构不能确认。")
        return output
    data = data or {}
    user_info = data.get("user_info")
    if isinstance(user_info, dict):
        output["user_info"] = {key: number for key in _USER_INFO_FIELDS
                               if (number := _integer(user_info.get(key))) is not None and number >= 0}
    if data.get("user_task") is None:
        output.update(availability="missing", message="任务接口未返回 user_task，任务状态未知，不能视为进度清零。")
        return output
    tasks = data["user_task"]
    items = tasks.get("items") if isinstance(tasks, dict) else None
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        output.update(availability="invalid", message="任务接口未提供可确认的 user_task.items 列表。")
        return output
    if len(items) > 200:
        output.update(availability="invalid", message="任务列表超出可核对范围，未采用返回状态。")
        return output
    normalized = [_task(item, index, secrets) for index, item in enumerate(items)]
    # Unknown or repeated types still need stable distinct row identities.
    seen = set()
    for task in normalized:
        original = task["id"]
        suffix = 2
        while task["id"] in seen:
            task["id"] = f"{original}_{suffix}"
            suffix += 1
        seen.add(task["id"])
    output.update(ok=True, tasks=normalized, availability="available",
                  message=f"已读取 {len(normalized)} 项官方粉丝任务；状态和进度按本次接口记录显示。")
    return output


def _common_params(value):
    if not isinstance(value, dict):
        return {}
    return {key: item for key, item in value.items()
            if key in _COMMON_PARAMS and type(item) in (str, int)
            and len(str(item)) <= 100 and not any(ord(char) < 32 for char in str(item))}


def fetch_tasks(live_fans_club_info, *, headers=None, cookies=None, transport=None,
                app_context="douyin", common_params=None):
    """Read an exact anchor's task list in Douyin or captured Luna context.

    Douyin retains its existing fans_type requirement. Qishui requires
    artist_id, anchor_uid and room_id and never invents a fansclub_mode.
    """
    output = {**_empty_result(app_context), "attempts": []}
    if app_context not in ("douyin", "qishui"):
        output.update(availability="invalid", message="不支持的粉丝任务应用上下文。")
        return output
    if not isinstance(live_fans_club_info, dict):
        output["message"] = "圈子资料未提供有效的粉丝团入口。"
        return output
    anchor = str(live_fans_club_info.get("anchor_uid") or "")
    raw_room = live_fans_club_info.get("room_id")
    room = (str(raw_room or "") if app_context == "douyin" else
            str(raw_room) if raw_room is not None else "")
    artist = str(live_fans_club_info.get("artist_id") or "")
    mode = _integer(live_fans_club_info.get("fans_type"))
    valid_anchor = re.fullmatch(r"\d{1,32}", anchor)
    valid_room = re.fullmatch(r"\d{1,32}", room)
    if not valid_anchor or (app_context == "douyin" and (
            (room and not valid_room) or mode is None or mode < 0)) or (
            app_context == "qishui" and (not valid_room or not re.fullmatch(r"\d{1,32}", artist))):
        output["message"] = "粉丝团入口参数不能确认，未猜测主播或任务类型。"
        return output
    params = {**_common_params(common_params), "anchor_id": anchor,
              "anchor_open_id": anchor, "room_id": room}
    if app_context == "qishui":
        params.update(source=12, aid=8478, app_name="luna", device_platform="iphone",
                      request_scene=1, biz_id=1, action=1, object_id=artist)
    else:
        params.update(source=2, fansclub_mode=mode, aid=1128, device_platform="android")
    request_headers = {"user-agent": "Mozilla/5.0"}
    if isinstance(headers, dict):
        request_headers.update({key.lower(): str(value) for key, value in headers.items()
                                if isinstance(key, str) and key.lower() not in _FORBIDDEN_HEADERS
                                and isinstance(value, (str, int))})
    secrets = _secrets(request_headers, cookies)
    attempt = {"method": "GET", "endpoint": BASE_URL + TASK_PATH,
               "http_status": None, "body_kind": "network_error",
               "business_code": None, "message": ""}
    output["attempts"].append(attempt)

    def failed(message):
        output["message"] = attempt["message"] = message
        return output

    try:
        with httpx.Client(base_url=BASE_URL, headers=request_headers,
                          cookies=_target_cookies(cookies), timeout=httpx.Timeout(18, connect=8),
                          follow_redirects=False, transport=transport) as client:
            response = client.get(TASK_PATH, params=params)
    except (httpx.HTTPError, ValueError, UnicodeError) as exc:
        return failed("官方任务请求没有完成：" + type(exc).__name__)
    attempt["http_status"] = response.status_code
    if response.is_redirect:
        attempt["body_kind"] = "redirect"
        return failed("任务接口返回跳转，未携带凭据跟随。")
    if not response.content.strip():
        attempt["body_kind"] = "empty"
        return failed("任务接口响应为空，不能确认任务状态。")
    if len(response.content) > 2 * 1024 * 1024:
        attempt["body_kind"] = "oversize"
        return failed("任务接口响应过大，未采用返回状态。")
    try:
        payload = response.json()
    except (ValueError, UnicodeDecodeError, RecursionError):
        attempt["body_kind"] = "html" if response.text.lstrip().lower().startswith(("<!doctype html", "<html")) else "text"
        return failed("任务接口没有返回可验证的 JSON 数据。")
    attempt["body_kind"] = "json"
    code = _integer(payload.get("status_code")) if isinstance(payload, dict) else None
    attempt["business_code"] = code
    if response.is_error:
        return failed("任务接口 HTTP 请求未通过，未采用返回状态。")
    if app_context == "qishui" and code == 0:
        data = payload.get("data")
        data = data if isinstance(data, dict) else {}
        extra, club = data.get("extra"), data.get("club_info")
        for container, key, expected in ((extra, "artist_id", artist), (club, "anchor_id", anchor),
                                         (club, "anchor_open_id", anchor)):
            # The live Luna response can supply the exact numeric anchor_id
            # and an empty optional anchor_open_id. Empty is unavailable, not
            # a conflicting identity; a nonempty mismatch still fails closed.
            if key == "anchor_open_id" and isinstance(container, dict) and container.get(key) in (None, ""):
                continue
            if isinstance(container, dict) and key in container and str(container[key]) != expected:
                output["availability"] = "invalid"
                return failed("任务响应的歌手或主播与所选目标不符，未采用任务状态。")
    output.update(parse_task_payload(payload, secrets=secrets, app_context=app_context))
    if output["observed_at"] is None:
        try:
            observed = parsedate_to_datetime(response.headers.get("Date", ""))
            if observed.tzinfo is not None:
                _set_observed_time(output, observed, "http_date")
        except (ValueError, TypeError, OverflowError):
            pass
    attempt["message"] = output["message"]
    return output
