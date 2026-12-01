"""One explicitly requested Luna comment and bounded read-only comment checks.

The caller owns authorization, intent journaling and task-state verification.
This adapter never retries, synthesizes signatures or treats a receipt as task
credit. A returned receipt_id is private journal data, not public diagnostics.
"""
from __future__ import annotations

import hashlib
import re
from urllib.parse import parse_qsl

import httpx

from .qishui import API_HOST, _clean_service, _id, _public_id, _service_secrets


BASE_URL = "https://" + API_HOST
COMMENT_PATH = "/luna/comments/create"
COMMENTS_PATH = "/luna/comments"
# A local bound for a single approved comment; not a claimed platform limit.
MAX_COMMENT_CHARS = 300
MAX_RESPONSE_BYTES = 1_048_576
MAX_COMMENT_PREFLIGHT_PAGES = 5


def _service(value):
    if not isinstance(value, dict) or value.get("host") != API_HOST:
        return None
    return _clean_service(value, API_HOST)


def _receipt(value):
    return value if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,31}", value) else ""


def validate_comment(track_id, text):
    """Return the normalized track ID or raise a safe, offline-only error.

    Text is checked but preserved exactly, so it can be matched to the caller's
    approved intent. The length bound is local, not an asserted service rule.
    """
    normalized = _id(track_id)
    if not normalized or int(normalized) <= 0:
        raise ValueError("请选择有效的汽水作品 ID。")
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_COMMENT_CHARS:
        raise ValueError(f"请明确提供 1 至 {MAX_COMMENT_CHARS} 字的评论内容。")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text):
        raise ValueError("评论内容包含不支持的控制字符。")
    try:
        text.encode("utf-8")
    except UnicodeError:
        raise ValueError("评论内容包含无效文本编码。") from None
    return normalized


def _routing_aid(headers):
    """Read the current Luna context without importing a captured route."""
    try:
        values = [value for key, value in parse_qsl(
            headers.get("x-common-params-v2", ""), keep_blank_values=True,
            strict_parsing=True, max_num_fields=256) if key == "aid"]
    except ValueError:
        return None
    # This adapter's query is fixed to Luna. Ambiguous or conflicting context
    # must not become a new routing assertion or a guessed fallback value.
    return values[0] if len(values) == 1 and values[0] == "8478" else None


def _request(method, path, service, *, query=None, body=None, transport=None):
    """Issue exactly one request and retain only safe diagnostic metadata."""
    attempt = {"method": method, "endpoint": BASE_URL + path, "http_status": None,
               "business_code": None, "body_kind": "network_error",
               "response_bytes": None, "message": ""}
    headers = {"user-agent": "Mozilla/5.0", **service["headers"]}
    routing_aid = _routing_aid(headers)
    if routing_aid is not None:
        headers["x-ss-dp"] = routing_aid
    if body is not None:
        headers["content-type"] = "application/json; encoding=utf-8"
    params = {**service["common_params"], "aid": 8478, "app_name": "luna",
              "device_platform": "iphone", **(query or {})}
    jar = httpx.Cookies()
    for row in service["cookies"]:
        jar.set(row["name"], row["value"], domain=row["domain"], path="/")
    try:
        with httpx.Client(base_url=BASE_URL, headers=headers, cookies=jar,
                          timeout=httpx.Timeout(20, connect=8), follow_redirects=False,
                          transport=transport) as client:
            request = client.build_request(method, path, params=params,
                                           **({"json": body} if body is not None else {}))
            if body is not None:
                # Bind the fresh integrity header to HTTPX's actual UTF-8 JSON
                # bytes, including its escaping and whitespace choices.
                request.headers["x-ss-stub"] = hashlib.md5(request.content).hexdigest().upper()
            response = client.send(request)
    except (httpx.HTTPError, ValueError, UnicodeError, RecursionError) as exc:
        attempt["message"] = "汽水请求未能确认响应：" + type(exc).__name__
        return None, attempt
    attempt["http_status"] = response.status_code
    attempt["response_bytes"] = len(response.content)
    if response.is_redirect:
        attempt.update(body_kind="redirect", message="接口返回跳转，未携带凭据跟随。")
        return None, attempt
    if len(response.content) > MAX_RESPONSE_BYTES:
        attempt.update(body_kind="oversize", message="响应超出核对范围，未采用返回内容。")
        return None, attempt
    if not response.content.strip():
        attempt.update(body_kind="empty", message="接口返回空正文，不能确认响应内容；未重试。")
        return None, attempt
    try:
        payload = response.json()
    except (ValueError, UnicodeError, RecursionError) as exc:
        attempt.update(body_kind="invalid_json",
                       message="接口响应无法核对：" + type(exc).__name__)
        return None, attempt
    attempt["body_kind"] = "json" if 200 <= response.status_code < 300 else "http_error"
    if isinstance(payload, dict) and type(payload.get("status_code")) is int:
        attempt["business_code"] = payload["status_code"]
    return payload, attempt


def _business_error(payload):
    return (isinstance(payload, dict) and type(payload.get("status_code")) is int
            and payload["status_code"] != 0)


def _confirmed_structure(payload, attempt):
    return (attempt["body_kind"] == "json" and isinstance(payload, dict)
            and ("status_code" not in payload or type(payload["status_code"]) is int
                 and payload["status_code"] == 0))


def submit_comment(*, track_id, text, service, transport=None):
    """POST one exact approved text; ambiguous results are never retried.

    The caller must persist its intent before calling and must not expose the
    private receipt_id publicly. Acceptance is neither moderation nor task
    progress verification. No credential or captured comment is imported here.
    """
    out = {"accepted": False, "receipt_id": "", "ambiguous": False, "visible": None,
           "attempts": [], "message": "评论内容、作品或汽水会话不能确认，未提交。"}
    service = _service(service)
    if not service:
        return out
    try:
        track_id = validate_comment(track_id, text)
    except ValueError:
        return out
    secrets = _service_secrets(service)
    if not _public_id(track_id, secrets) or any(secret in text for secret in secrets):
        return out
    body = {"reply_to_reply_id": "", "group_id": track_id,
            "ab_param": '{"enable_sticker":0}', "reply_to_user_id": "",
            "comment_type": 0, "text_extra": [], "group_type": 0,
            "hashtags": [], "text": text}
    payload, attempt = _request("POST", COMMENT_PATH, service, body=body, transport=transport)
    out["attempts"].append(attempt)
    if _business_error(payload):
        out["message"] = attempt["message"] = "评论接口明确返回业务错误，未确认接受；未重试。"
        return out
    if _confirmed_structure(payload, attempt):
        receipt = _receipt(payload.get("created_comment"))
        detail = payload.get("view_detail")
        count = detail.get("count") if isinstance(detail, dict) else None
        # The server-issued comment receipt is the acceptance signal. A listed
        # count of 0 only means the new comment is not displayed yet (review or
        # cache delay), so visibility is recorded separately instead of turning
        # an accepted comment into an ambiguous one.
        visible = (count if type(count) is int else
                   int(count) if isinstance(count, str)
                   and re.fullmatch(r"0|[1-9][0-9]{0,8}", count) else None)
        if receipt and _public_id(receipt, secrets):
            out.update(accepted=True, receipt_id=receipt,
                       visible=visible >= 1 if visible is not None else False,
                       message="评论接口已返回有效提交回执；审核、可见性及任务计数仍待官方复查。")
            attempt["message"] = out["message"]
            return out
    out.update(ambiguous=True,
               message="已尝试一次提交，响应不足以确认是否接受；不要自动重试，以免重复评论。")
    if not attempt["message"]:
        attempt["message"] = out["message"]
    return out


def readback_comment(*, track_id, receipt_id, service, transport=None):
    """Read one captured time-sorted page; absence does not prove failure."""
    out = {"read_back": False, "visible": None, "page_complete": False,
           "availability": "unknown", "has_more": None,
           "attempts": [], "message": "作品、回执或汽水会话不能确认，未读取评论。"}
    service = _service(service)
    track_id, receipt_id = _id(track_id), _receipt(receipt_id)
    if not service or not track_id or int(track_id) <= 0 or not receipt_id:
        return out
    secrets = _service_secrets(service)
    if not _public_id(track_id, secrets) or not _public_id(receipt_id, secrets):
        return out
    query = {"ab_param": '{"enable_sticker":1}', "count": 20,
             "group_id": track_id, "group_type": 0, "sort_type": "time",
             "cursor": "", "image_strategy": 2}
    payload, attempt = _request("GET", COMMENTS_PATH, service, query=query, transport=transport)
    out["attempts"].append(attempt)
    if _business_error(payload):
        out.update(availability="error", message="评论列表返回业务错误，无法核对回执。")
    elif not _confirmed_structure(payload, attempt):
        out.update(availability="unavailable", message="评论列表响应不能确认，不能据此判断提交结果。")
    else:
        comments = payload.get("comments")
        if (not isinstance(comments, list) or len(comments) > 200
                or any(not isinstance(comment, dict) for comment in comments)):
            out.update(availability="invalid", message="评论页结构不能确认，不能据此判断提交结果。")
        else:
            found = any(_receipt(comment.get("id")) == receipt_id for comment in comments)
            out.update(read_back=found, visible=found, page_complete=payload.get("has_more") is False,
                       availability="page_read",
                       has_more=payload.get("has_more") if type(payload.get("has_more")) is bool else None,
                       message="已在此作品评论页找到提交回执；审核及任务计数仍需官方复查。" if found else
                               "本页未找到回执；列表分页和排序有限，不能据此判断发布失败或审核结果。")
    attempt["message"] = out["message"]
    return out


def preflight_comment_text(*, track_id, text, service, max_pages=3, transport=None):
    """Look for exact text in bounded, time-sorted public comment pages.

    This GET-only check makes no claim about the author's identity. False is
    returned only after a valid terminal page; unavailable, malformed or bounded
    partial scans remain unknown. Even a terminal listing is not proof that an
    older or moderated submission never existed. No comment, user or cursor is
    returned to public diagnostics.
    """
    out = {"exact_text_exists": None, "scan_complete": False, "pages_read": 0,
           "has_more": None, "availability": "unknown", "attempts": [],
           "message": "作品、内容、汽水会话或分页上限不能确认，未读取评论。"}
    service = _service(service)
    if (not service or type(max_pages) is not int
            or not 1 <= max_pages <= MAX_COMMENT_PREFLIGHT_PAGES):
        return out
    try:
        track_id = validate_comment(track_id, text)
    except ValueError:
        return out
    secrets = _service_secrets(service)
    if not _public_id(track_id, secrets) or any(secret in text for secret in secrets):
        return out
    cursor, seen = "", {""}
    for page_index in range(max_pages):
        query = {"ab_param": '{"enable_sticker":1}', "count": 20,
                 "group_id": track_id, "group_type": 0, "sort_type": "time",
                 "cursor": cursor, "image_strategy": 2}
        payload, attempt = _request("GET", COMMENTS_PATH, service, query=query, transport=transport)
        out["attempts"].append(attempt)
        if _business_error(payload):
            out.update(availability="error", message="评论列表返回业务错误，不能完成重复内容核对。")
        elif not _confirmed_structure(payload, attempt):
            out.update(availability="unavailable", message="评论列表响应不能确认，重复内容核对结果未知。")
        else:
            comments = payload.get("comments")
            if (not isinstance(comments, list) or len(comments) > 200
                    or any(not isinstance(comment, dict)
                           or not isinstance(comment.get("content"), str) for comment in comments)):
                out.update(availability="invalid", message="评论页结构不能确认，重复内容核对结果未知。")
            else:
                out["pages_read"] += 1
                has_more = payload.get("has_more")
                out["has_more"] = has_more if type(has_more) is bool else None
                if any(comment["content"] == text for comment in comments):
                    out.update(exact_text_exists=True, scan_complete=has_more is False,
                               availability="text_found",
                               message="评论页中已找到完全相同内容；未判断作者身份，应避免重复提交。")
                elif has_more is False:
                    out.update(exact_text_exists=False, scan_complete=True, availability="complete",
                               message="本次有效分页中未找到完全相同内容；不代表不存在历史或审核中的提交。")
                elif has_more is not True:
                    out.update(availability="invalid_pagination",
                               message="评论分页状态不能确认，重复内容核对结果未知。")
                else:
                    next_cursor = payload.get("cursor")
                    if (not isinstance(next_cursor, str) or not next_cursor
                            or len(next_cursor) > 4096 or next_cursor in seen
                            or any(ord(char) < 32 or ord(char) == 127 for char in next_cursor)
                            or any(secret in next_cursor for secret in secrets)):
                        out.update(availability="invalid_pagination",
                                   message="评论分页游标不能安全继续，重复内容核对结果未知。")
                    else:
                        seen.add(next_cursor)
                        cursor = next_cursor
                        out.update(availability="partial",
                                   message="本页未找到完全相同内容，仍有后续分页需要核对。")
                        if page_index + 1 == max_pages:
                            out.update(availability="page_limit",
                                       message="已到本次评论分页核对上限，未遍历的内容仍未知。")
                        attempt["message"] = out["message"]
                        continue
        attempt["message"] = out["message"]
        break
    return out
