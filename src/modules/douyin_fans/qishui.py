"""Independent, host-scoped Qishui HTTP session and read-only content adapter.

Capture imports never create a live session. Request signatures, device claims,
playback reports and outbound social actions are deliberately not synthesized.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import time
from urllib.parse import parse_qsl

import httpx

API_HOST = "api3-lq.qishui.com"
PC_API_HOST = "api.qishui.com"
TASK_HOST = "webcast.amemv.com"
SESSION_FORMAT = "qishui_http_session_v1"
MAX_SESSION_BYTES = 1_048_576
_HEADERS = {
    "cookie", "user-agent", "accept", "x-tt-token", "x-ss-cookie",
    "x-tt-token-supplement", "x-luna-api-version", "sdk-version",
    "passport-sdk-version", "x-webcast-sdk-version", "x-common-params-v2",
}
_COMMON_PARAMS = {"channel", "os_version", "version_name", "device_type",
                  "build_number", "version_code", "language", "ac"}
_PUBLIC_FALLBACK_MAX_SEEDS = 8
_PUBLIC_FALLBACK_TARGET_TRACKS = 8


def _read_session_bytes(path):
    if not isinstance(path, str) or not path:
        raise ValueError("请先配置本机汽水会话文件。")
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(MAX_SESSION_BYTES + 1)
    except (OSError, ValueError, UnicodeError):
        raise ValueError("汽水会话文件无法读取。") from None
    if len(raw) > MAX_SESSION_BYTES:
        raise ValueError("汽水会话文件超出大小限制。")
    return raw


def session_scope(path):
    """A local snapshot key; it never claims to identify a logged-in listener."""
    try:
        raw = _read_session_bytes(path)
    except ValueError:
        raw = ("unavailable:" + str(path or "")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _clean_service(raw, host):
    if not isinstance(raw, dict):
        return None
    headers = {}
    values = raw.get("headers")
    for key, value in values.items() if isinstance(values, dict) else ():
        if (isinstance(key, str) and key.lower() in _HEADERS
                and isinstance(value, str) and len(value) <= 32768
                and value.isascii()
                and not any(ord(char) < 32 or ord(char) == 127 for char in value)):
            headers[key.lower()] = value
    cookies = []
    rows = raw.get("cookies")
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict):
            continue
        # Parent-domain cookies naturally cover this fixed service host. Keep
        # their recorded domain; never relabel one service's cookies as another.
        domain = row.get("domain")
        parent = {API_HOST: "qishui.com", PC_API_HOST: "qishui.com",
                  TASK_HOST: "amemv.com"}.get(host)
        allowed_domains = {host, "." + host, parent, "." + parent} if parent else set()
        if not isinstance(domain, str) or domain.lower() not in allowed_domains:
            continue
        domain = domain.lower()
        name, value = row.get("name"), row.get("value")
        expires = row.get("expires", -1)
        if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_~-]{1,128}", name)
                or not isinstance(value, str) or not value or len(value) > 32768
                or not value.isascii()
                or any(ord(c) < 32 or c in ";\x7f" for c in value)
                or type(expires) not in (int, float) or not math.isfinite(expires)
                or 0 < expires <= time.time()):
            continue
        cookies.append({"name": name, "value": value, "domain": domain, "path": "/"})
    params = {}
    values = raw.get("common_params")
    for key, value in values.items() if isinstance(values, dict) else ():
        if key in _COMMON_PARAMS and type(value) in (str, int) and len(str(value)) <= 128:
            if not any(ord(c) < 32 or ord(c) == 127 for c in str(value)):
                params[key] = value
    authenticated_material = cookies or any(headers.get(key) for key in
        ("cookie", "x-tt-token", "x-ss-cookie"))
    if not authenticated_material:
        return None
    return {"host": host, "headers": headers, "cookies": cookies, "common_params": params}


def load_session(path, *, expected_scope=None):
    raw = _read_session_bytes(path)
    scope = hashlib.sha256(raw).hexdigest()
    if expected_scope is not None and scope != expected_scope:
        raise ValueError("汽水会话文件已变化，请重新读取本地状态后再刷新。")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeError, RecursionError):
        raise ValueError("汽水会话需要有效的 JSON 文件。") from None
    if not isinstance(data, dict) or data.get("format") != SESSION_FORMAT:
        raise ValueError("汽水会话格式不匹配；抓包 ZIP 只能导入历史记录。")
    expires = data.get("expires_at")
    if expires is not None:
        try:
            expiry = datetime.fromisoformat(str(expires).replace("Z", "+00:00"))
            if expiry.tzinfo is None or expiry <= datetime.now(timezone.utc):
                raise ValueError
        except (ValueError, TypeError, OverflowError):
            raise ValueError("汽水会话已过期或有效期无法确认。") from None
    services = data.get("services")
    services = services if isinstance(services, dict) else {}
    cleaned = {host: value for host in (API_HOST, TASK_HOST, PC_API_HOST)
               if (value := _clean_service(services.get(host), host))}
    if not cleaned:
        raise ValueError("汽水会话未提供指定主机的可用凭据。")
    # No caller-supplied label can safely serve as proof of listener identity.
    return {"scope": scope, "session_label": "汽水独立本机会话", "services": cleaned,
            "identity_verified": False}


def _id(value):
    return str(value) if type(value) in (str, int) and re.fullmatch(r"[0-9]{1,32}", str(value)) else ""


def _safe_text(value, secrets=(), limit=180):
    if not isinstance(value, str):
        return ""
    for secret in secrets:
        if secret:
            value = value.replace(secret, "[已隐藏]")
    return re.sub(r"[\x00-\x1f\x7f]", "", value).strip()[:limit]


def _service_secrets(service):
    headers = service.get("headers", {})
    secrets = list(headers.values())
    for value in list(secrets):
        secrets.extend(part.split("=", 1)[1].strip() for part in value.split(";") if "=" in part)
    # Native client context is forwarded verbatim, but its individual values
    # must also be hidden if a server echoes one in an identifier or message.
    context = headers.get("x-common-params-v2", "")
    secrets.extend(part.split("=", 1)[1] for part in context.split("&") if "=" in part)
    secrets.extend(value for _, value in parse_qsl(context, keep_blank_values=True))
    secrets.extend(row["value"] for row in service.get("cookies", []))
    return sorted({v for v in secrets if len(v) >= 4}, key=len, reverse=True)


def _public_id(value, secrets):
    identifier = _id(value)
    return identifier if identifier and _safe_text(identifier, secrets) == identifier else ""


def parse_artist(payload, artist_id, *, secrets=()):
    """Visited artist metadata is content, never the listener's identity."""
    artist = payload.get("artist_info") if isinstance(payload, dict) else None
    if not isinstance(artist, dict) or _public_id(artist.get("id"), secrets) != artist_id:
        return {}
    user = artist.get("user")
    return {"id": artist_id, "name": _safe_text(artist.get("name"), secrets),
            "anchor_uid": _public_id(user.get("id"), secrets) if isinstance(user, dict) else ""}


def parse_tracks(payload, artist_id, *, secrets=()):
    rows, wrapped = _track_rows(payload)
    if rows is None:
        return []
    tracks, seen = [], set()
    for row in rows:
        track = row.get("track") if wrapped and isinstance(row, dict) else row
        if not isinstance(track, dict):
            continue
        track_id = _public_id(track.get("id"), secrets)
        artists = track.get("artists")
        ids = [_public_id(a.get("id"), secrets) for a in artists if isinstance(a, dict)] if isinstance(artists, list) else []
        if not track_id or track_id in seen or artist_id not in ids:
            continue
        duration = track.get("duration")
        tracks.append({"id": track_id, "name": _safe_text(track.get("name"), secrets),
                       "duration_ms": duration if type(duration) is int and 0 < duration < 86400000 else None,
                       "artist_ids": [v for v in ids if v]})
        seen.add(track_id)
    return tracks


def _track_rows(payload):
    """Support the two catalogue shapes observed in capture and live reads."""
    if not isinstance(payload, dict):
        return None, False
    wrapped = "track_wrappers" in payload
    rows = payload.get("track_wrappers" if wrapped else "tracks")
    if not isinstance(rows, list) or len(rows) > 200:
        return None, wrapped
    return rows, wrapped


def _read_artist_page(client, artist_id, params, *, tracks=False, limit=4 * 1024 * 1024):
    """Retry only zero-byte 200s on these two fixed, read-only artist pages."""
    path = f"/luna/artists/{artist_id}/" + ("tracks" if tracks else "info")
    page = {"count": 50, "cursor": "", "sort_type": 0, "passthrough": {}}
    delays = (0, 1, 3)
    for retry, delay in enumerate(delays):
        if delay:
            time.sleep(delay)
        with client.stream("POST" if tracks else "GET", path, params=params,
                           **({"json": page} if tracks else {})) as response:
            body = bytearray()
            for chunk in response.iter_bytes(chunk_size=65536):
                body.extend(chunk)
                if len(body) > limit:
                    break
            if response.status_code != 200 or body or retry == len(delays) - 1:
                return response.status_code, body, retry


def fetch_content(artist_id, service, *, transport=None):
    """Fetch the first captured artist catalogue page; POST here is a read."""
    out = {"artist": {}, "tracks": [], "attempts": [], "catalogue_complete": False,
           "artist_available": False, "tracks_available": False}
    artist_id = _id(artist_id)
    if not artist_id or not isinstance(service, dict) or service.get("host") != API_HOST:
        return out
    # Revalidate even an internal adapter argument. A task-host session must
    # never be relabelled by copying its Cookie header or cookie jar here.
    service = _clean_service(service, API_HOST)
    if not service:
        return out
    headers = {"user-agent": "Mozilla/5.0", **service["headers"]}
    jar = httpx.Cookies()
    for row in service["cookies"]:
        jar.set(row["name"], row["value"], domain=row["domain"], path="/")
    secrets = _service_secrets(service)
    params = {**service["common_params"], "aid": 8478, "app_name": "luna", "device_platform": "iphone"}
    endpoints = [("GET", f"/luna/artists/{artist_id}/info"),
                 ("POST", f"/luna/artists/{artist_id}/tracks")]
    with httpx.Client(base_url="https://" + API_HOST, headers=headers, cookies=jar,
                      timeout=httpx.Timeout(18, connect=8), follow_redirects=False, transport=transport) as client:
        for method, path in endpoints:
            attempt = {"method": method, "endpoint": "https://" + API_HOST + path,
                       "http_status": None, "business_code": None, "body_kind": "network_error",
                       "response_bytes": None, "message": ""}
            out["attempts"].append(attempt)
            try:
                status, body, retries = _read_artist_page(client, artist_id, params, tracks=method == "POST")
            except httpx.HTTPError as exc:
                attempt["message"] = "汽水内容请求未能核对：" + type(exc).__name__
                continue
            attempt.update(http_status=status, response_bytes=len(body))
            if retries:
                attempt["empty_retries"] = retries
            if status != 200:
                attempt.update(body_kind="redirect" if 300 <= status < 400 else "http_error",
                               message="内容请求未通过，未采用响应。")
                continue
            if len(body) > 4 * 1024 * 1024:
                attempt.update(body_kind="oversize", message="内容响应过大，未采用。")
                continue
            if not body:
                attempt.update(body_kind="empty", message="内容接口未返回正文，不能确认歌曲或任务完成。")
                continue
            try:
                payload = json.loads(body)
            except (ValueError, UnicodeError, RecursionError):
                attempt.update(body_kind="invalid_json", message="内容响应不是可核对的 JSON，未采用。")
                continue
            attempt["body_kind"] = "json"
            if not isinstance(payload, dict):
                attempt["message"] = "内容 JSON 结构不能确认。"
                continue
            code = payload.get("status_code")
            if type(code) is int:
                attempt["business_code"] = code
            if "status_code" in payload and (type(code) is not int or code != 0):
                attempt["message"] = "内容接口未确认业务成功。"
                continue
            if "status_info" in payload and not isinstance(payload["status_info"], dict):
                attempt["message"] = "内容接口状态结构不能确认。"
                continue
            if method == "GET":
                out["artist"] = parse_artist(payload, artist_id, secrets=secrets)
                out["artist_available"] = bool(out["artist"])
            else:
                out["tracks"] = parse_tracks(payload, artist_id, secrets=secrets)
                rows, wrapped = _track_rows(payload)
                out["tracks_available"] = (rows is not None and all(
                    isinstance(row, dict) and (not wrapped or isinstance(row.get("track"), dict))
                    for row in rows))
            attempt["message"] = "已读取歌手资料。" if method == "GET" and out["artist"] else (
                "已读取曲目页；整曲时长不是已收听时长。" if out["tracks"] and method == "POST" else "内容结构或目标未能确认。")
    return out


def fetch_content_with_fallback(artist_id, service, *, capture_path=None, track_id=None,
                                anchor_uid=None, transport=None):
    """Verify a live partial song list when the native catalogue has no body.

    A capture supplies only a public lookup identifier. The anonymous official
    page must independently verify current song IDs and artist ownership; its
    metadata never grants playback permission or proves task progress.
    """
    kwargs = {"transport": transport} if transport is not None else {}
    native = fetch_content(artist_id, service, **kwargs)
    if not isinstance(native, dict):
        return native
    if native.get("tracks_available") or native.get("tracks"):
        return native
    artist_id = _id(artist_id)
    artist = native.get("artist") or {}
    if (not artist_id or not native.get("artist_available")
            or not isinstance(artist, dict) or artist.get("id") != artist_id
            or anchor_uid is not None and artist.get("anchor_uid") != anchor_uid):
        return native
    endpoint = f"https://{API_HOST}/luna/artists/{artist_id}/tracks"
    attempts = native.get("attempts") or []
    catalogue_attempts = [row for row in attempts if isinstance(row, dict)
                          and row.get("method") == "POST" and row.get("endpoint") == endpoint]
    if (len(catalogue_attempts) != 1 or catalogue_attempts[0].get("http_status") != 200
            or catalogue_attempts[0].get("body_kind") != "empty"):
        return native
    if not isinstance(service, dict) or service.get("host") != API_HOST:
        return native
    cleaned = _clean_service(service, API_HOST)
    if not cleaned:
        return native
    secrets = _service_secrets(cleaned)
    explicit_seed = _public_id(track_id, secrets) if track_id is not None else ""
    seeds = [explicit_seed] if explicit_seed else []
    if track_id is None and not explicit_seed and capture_path:
        from .qishui_capture import analyze_capture

        report = analyze_capture(capture_path, artist_id=artist_id)
        if not isinstance(report, dict):
            return native
        target = report.get("target") or {}
        if report.get("ok") and isinstance(target, dict) and target.get("artist_id") == artist_id:
            for row in report.get("tracks", []):
                if not isinstance(row, dict):
                    continue
                seed = _public_id(row.get("id"), secrets)
                if seed and seed not in seeds:
                    seeds.append(seed)
                if len(seeds) >= _PUBLIC_FALLBACK_MAX_SEEDS:
                    break
    if not seeds:
        return native
    from .qishui_public_content import fetch_content as fetch_public_content

    public_attempts, public_tracks, seen = [], [], set()
    for seed in seeds:
        public = fetch_public_content(artist_id, seed, secrets=secrets, **kwargs)
        if not isinstance(public, dict):
            continue
        public_attempts.extend(public.get("attempts") or [])
        if public.get("tracks_available") and public.get("tracks"):
            for track in public["tracks"]:
                track_id_value = track.get("id") if isinstance(track, dict) else None
                if not isinstance(track_id_value, str) or track_id_value in seen:
                    continue
                seen.add(track_id_value)
                public_tracks.append(track)
        if len(public_tracks) >= _PUBLIC_FALLBACK_TARGET_TRACKS:
            break
    out = {**native, "attempts": [*attempts, *public_attempts]}
    if public_tracks:
        out.update(tracks=public_tracks, tracks_available=True, catalogue_complete=False,
                   source="official_public_share", tracks_source="official_public_share")
    return out
