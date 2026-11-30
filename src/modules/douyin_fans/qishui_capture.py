"""Offline, bounded summaries of exported Qishui HTTP captures.

This module never extracts ZIP members, contacts a host, or returns a request.
Only public artist/track metadata and numerical historical task evidence leave
the parser. Captured login material and action content remain local variables.
"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
import hashlib
import json
from pathlib import PurePosixPath
import re
from urllib.parse import parse_qs, urlsplit
import zipfile

MAX_MEMBERS = 2000
MAX_RECORD_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 32 * 1024 * 1024
MAX_COMPRESSION_RATIO = 100
_TZ = timezone(timedelta(hours=8))
_ARTIST_PATH = re.compile(r"^/luna/artists/(\d{1,32})/(?:info|tracks|albums)/?$")
_REQUEST = re.compile(r"^(GET|POST|PUT|DELETE|PATCH|HEAD)\s+(https?://[^\s]+)\s*(?:HTTP/\d(?:\.\d)?)?$")
_RESPONSE = re.compile(r"^HTTP/\d(?:\.\d)?\s+(\d{3})(?:\s.*)?$")
_TASK_TITLES = {1: "送灯牌", 2: "观看直播", 3: "送礼物", 9997: "团热度打卡",
                11000: "为TA投稿作品", 11001: "去圈子发布讨论", 11002: "邀请好友签到",
                11003: "听TA的歌20分钟", 11004: "评论TA的歌曲4次", 11005: "分享TA的歌曲2次"}
_TASK_IDS = {1: "light", 2: "live", 3: "gift", 9997: "heat_checkin",
             11000: "publish", 11001: "discussion", 11002: "invite",
             11003: "listen", 11004: "comment", 11005: "share"}


def _number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and abs(value) <= 10 ** 16:
        return value
    if isinstance(value, str) and re.fullmatch(r"-?\d{1,16}", value):
        return int(value)
    return None


def _identifier(value):
    text = str(value) if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    return text if re.fullmatch(r"\d{1,32}", text) else ""


def _safe_text(value, secrets, limit=180):
    if not isinstance(value, str):
        return ""
    value = re.sub(r"[\x00-\x1f\x7f]", "", value)[:1000]
    for secret in secrets:
        if secret:
            value = value.replace(secret, "[已隐藏]")
    if re.search(r"(?:https?://|(?:token|session|cookie|authorization)\s*[:=])", value, re.I):
        return ""
    return value.strip()[:limit]


def _business_ok(payload):
    # Several Luna receipts have only status_info metadata and no business
    # code; do not invent one, but reject any explicit nonzero/invalid code.
    return isinstance(payload, dict) and ("status_code" not in payload or _number(payload["status_code"]) == 0)


def _headers(lines, start, end):
    headers = {}
    i = start
    while i < end and lines[i].strip():
        if ":" in lines[i]:
            key, value = lines[i].split(":", 1)
            headers[key.strip().lower()] = value.strip()
        i += 1
    while i < end and not lines[i].strip():
        i += 1
    return headers, i


def _json_body(lines, start, end):
    # Exporters append a separator and the next HTTP message. raw_decode
    # accepts that suffix, but never searches binary bodies for accidental JSON.
    text = "\n".join(lines[start:end]).lstrip()
    if not text.startswith(("{", "[")):
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(text)
        return value
    except (ValueError, RecursionError):
        return None


def _record(raw, record_number):
    try:
        lines = raw.decode("utf-8-sig").splitlines()
    except UnicodeError:
        return None
    request_at = next((i for i, line in enumerate(lines) if _REQUEST.fullmatch(line)), None)
    if request_at is None:
        return None
    match = _REQUEST.fullmatch(lines[request_at])
    try:
        url = urlsplit(match.group(2))
        if url.username or url.password or url.port not in (None, 80, 443):
            return None
    except ValueError:
        return None
    response_at = next((i for i in range(request_at + 1, len(lines)) if _RESPONSE.fullmatch(lines[i])), None)
    if response_at is None:
        response_at = len(lines)
    request_headers, request_body = _headers(lines, request_at + 1, response_at)
    response_headers, response_body = _headers(lines, response_at + 1, len(lines))
    response_match = _RESPONSE.fullmatch(lines[response_at]) if response_at < len(lines) else None
    secrets = []
    for key, value in request_headers.items():
        if any(word in key for word in ("token", "cookie", "authorization", "ticket", "session")) or key in {
                "x-argus", "x-gorgon", "x-helios", "x-khronos", "x-ladon", "x-medusa", "x-ss-stub"}:
            if len(value) >= 4:
                secrets.append(value)
            if "cookie" in key:
                secrets.extend(part.split("=", 1)[1].strip() for part in value.split(";")
                               if "=" in part and len(part.split("=", 1)[1].strip()) >= 4)
    return {"number": record_number, "method": match.group(1), "host": (url.hostname or "").lower(),
            "path": url.path, "query": parse_qs(url.query, max_num_fields=200),
            "request": _json_body(lines, request_body, response_at),
            "response": _json_body(lines, response_body, len(lines)),
            "status": int(response_match.group(1)) if response_match else None,
            "date": response_headers.get("date", ""), "secrets": secrets}


def _time(record):
    payload = record.get("response")
    payload = payload if isinstance(payload, dict) else {}
    extra = payload.get("extra")
    status = payload.get("status_info")
    choices = [(extra.get("now"), "extra.now")] if isinstance(extra, dict) else []
    if isinstance(status, dict):
        choices += [(status.get("now_ts_ms"), "status_info.now_ts_ms"), (status.get("now"), "status_info.now")]
    for value, source in choices:
        number = _number(value)
        if number is None:
            continue
        seconds = number / 1000 if number > 100_000_000_000 else number
        if 946684800 <= seconds <= 4102444800:
            date = datetime.fromtimestamp(seconds, timezone.utc).astimezone(_TZ)
            return date.isoformat(timespec="milliseconds"), date.date().isoformat(), source, date.timestamp()
    try:
        date = parsedate_to_datetime(record["date"])
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        date = date.astimezone(_TZ)
        if not 2000 <= date.year <= 2100:
            raise ValueError
        return date.isoformat(timespec="seconds"), date.date().isoformat(), "http_date", date.timestamp()
    except (TypeError, ValueError, OverflowError):
        return None, None, "unavailable", float("-inf")


def _safe_tasks(parsed):
    output = []
    seen_ids = set()
    for task in parsed.get("tasks", []) if isinstance(parsed, dict) else []:
        if not isinstance(task, dict):
            continue
        kind = _number(task.get("api_task_type"))
        if kind is None or kind < 0:
            continue
        progress = task.get("progress")
        completed = _number(progress.get("completed_num")) if isinstance(progress, dict) else None
        total = _number(progress.get("total_num")) if isinstance(progress, dict) else None
        progress = {"completed_num": completed, "total_num": total} if completed is not None and total is not None and min(completed, total) >= 0 else None
        title = _TASK_TITLES.get(kind, f"官方任务 {kind}")
        text = "\n".join(str(task.get(key, "")) for key in ("reference", "observed_text"))
        reward_match = re.search(r"(\d{1,6})\s*亲密度\s*/\s*(\d{1,6})\s*(分钟|条|次)", text)
        reward = {"intimacy": int(reward_match[1]), "count": int(reward_match[2]), "unit": reward_match[3]} if reward_match else None
        reference = f"{reward['intimacy']}亲密度/{reward['count']}{reward['unit']}" if reward else ""
        state = f"进度 {completed} / {total}" if progress else "历史记录未提供进度"
        base_id = _TASK_IDS.get(kind, f"http_task_{kind}")
        normalized_id = task.get("id")
        row_id = normalized_id if isinstance(normalized_id, str) and re.fullmatch(re.escape(base_id) + r"(?:_[0-9]{1,4})?", normalized_id) else base_id
        suffix = 2
        while row_id in seen_ids:
            row_id = f"{base_id}_{suffix}"
            suffix += 1
        seen_ids.add(row_id)
        output.append({"id": row_id, "api_task_type": kind,
                       "api_status": _number(task.get("api_status")), "title": title,
                       "kind": "paid" if kind in (1, 3) else "playback" if kind in (2, 11003) else "manual",
                       "progress": progress, "reward": reward, "reference": reference, "status": state,
                       "source": "offline_historical_capture", "observed_text": "\n".join(filter(None, (title, reference, state))),
                       "manual_url": "", "can_open": False, "can_open_entry": False,
                       "can_auto_checkin": False, "reason": "离线历史抓包，仅供核对，不执行任务。"})
    return output


def _intimacy(parsed):
    value = parsed.get("user_info", {})
    if not isinstance(value, dict):
        return {}
    allowed = ("intimacy", "level", "next_level_intimacy", "increased_intimacy_today", "temporary_intimacy")
    return {key: number for key in allowed if (number := _number(value.get(key))) is not None and number >= 0}


def analyze_capture(path, *, artist_id="", anchor_uid=""):
    """Return a safe historical summary; never return captured HTTP material.

    With more than one candidate artist or anchor, callers must supply the
    corresponding public target ID. Unreturned tasks never become zero values.
    """
    output = {"ok": False, "historical": True, "message": "尚未取得可验证的历史任务快照。",
              "target": {"artist_id": "", "anchor_uid": ""},
              "records": {"members": 0, "eligible": 0, "unique": 0, "duplicates": 0,
                          "parsed": 0, "ignored": 0, "task_snapshots": 0, "missing_task_snapshots": 0},
              "snapshots": [], "latest_snapshot": None, "latest_snapshot_status": "missing", "tracks": [],
              "coin_task": {"task_id": 601832, "domain": "qishui_coin", "observed": False,
                            "acknowledgements": [], "distinct_from_fans_task_type": 11003},
              "actions": {"play_requests": 0, "comment_create_receipts": 0, "share_receipts": 0}, "evidence": []}
    requested_artist, requested_anchor = _identifier(artist_id), _identifier(anchor_uid)
    if (artist_id and not requested_artist) or (anchor_uid and not requested_anchor):
        output["message"] = "目标公开ID格式无效，未读取抓包。"
        return output
    records, seen = [], set()
    stats = output["records"]
    try:
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
            stats["members"] = len(members)
            if len(members) > MAX_MEMBERS:
                raise ValueError("capture_limit")
            candidates = []
            total = 0
            for member in members:
                parts = PurePosixPath(member.filename.replace("\\", "/")).parts
                if member.is_dir() or "__MACOSX" in parts or not member.filename.lower().endswith(".txt"):
                    continue
                if member.flag_bits & 1 or member.file_size > MAX_RECORD_BYTES or member.file_size / max(1, member.compress_size) > MAX_COMPRESSION_RATIO:
                    raise ValueError("capture_limit")
                total += member.file_size
                if total > MAX_TOTAL_BYTES:
                    raise ValueError("capture_limit")
                candidates.append(member)
            stats["eligible"] = len(candidates)
            for ordinal, member in enumerate(candidates, 1):
                with archive.open(member) as stream:
                    raw = stream.read(MAX_RECORD_BYTES + 1)
                if len(raw) > MAX_RECORD_BYTES:
                    raise ValueError("capture_limit")
                digest = hashlib.sha256(raw).digest()
                if digest in seen:
                    stats["duplicates"] += 1
                    continue
                seen.add(digest)
                match = re.match(r"(\d{1,8})_", PurePosixPath(member.filename).name)
                record = _record(raw, int(match.group(1)) if match else ordinal)
                if record:
                    records.append(record)
            stats["unique"], stats["parsed"] = len(seen), len(records)
            stats["ignored"] = len(seen) - len(records)
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError, NotImplementedError, RecursionError):
        output["message"] = "抓包无法安全读取或超过离线解析限制，未采用任何任务状态。"
        return output
    artists = {match.group(1) for record in records
               if record["host"].endswith(".qishui.com") and (match := _ARTIST_PATH.fullmatch(record["path"]))}
    artist = requested_artist or (next(iter(artists)) if len(artists) == 1 else "")
    if not artist or artist not in artists:
        output["message"] = "歌手目标缺失或存在多个目标，请明确选择公开歌手ID。"
        return output
    task_records = []
    for record in records:
        if record["host"] != "webcast.amemv.com" or record["path"] != "/webcast/fansclub/homepage/":
            continue
        query = record["query"]
        if query.get("object_id") != [artist]:
            continue
        anchor = _identifier((query.get("anchor_id") or [""])[0])
        if anchor:
            task_records.append((record, anchor))
    anchors = {anchor for record, anchor in task_records if record["query"].get("source") == ["12"]}
    anchor = requested_anchor or (next(iter(anchors)) if len(anchors) == 1 else "")
    if (requested_anchor and requested_anchor not in anchors) or len(anchors) > 1 and not requested_anchor:
        output["message"] = "主播目标缺失或存在多个目标，未混合历史任务。"
        return output
    output["target"] = {"artist_id": artist, "anchor_uid": anchor}
    all_secrets = sorted({secret for record in records for secret in record["secrets"]}, key=len, reverse=True)
    tracks = {}
    for record in records:
        match = _ARTIST_PATH.fullmatch(record["path"])
        payload = record["response"]
        if not match or match.group(1) != artist or not record["host"].endswith(".qishui.com") or not _business_ok(payload) or record["status"] != 200:
            continue
        for wrapper in payload.get("track_wrappers", []) if isinstance(payload.get("track_wrappers"), list) else []:
            track = wrapper.get("track") if isinstance(wrapper, dict) else None
            if not isinstance(track, dict):
                continue
            tid, name = _identifier(track.get("id")), _safe_text(track.get("name"), all_secrets)
            duration = _number(track.get("duration"))
            if tid and name:
                tracks[tid] = {"id": tid, "name": name, "duration_ms": duration if duration is not None and duration >= 0 else None}
    output["tracks"] = sorted(tracks.values(), key=lambda value: value["id"])
    from .fans_tasks import parse_task_payload
    snapshots = []
    for record, item_anchor in task_records:
        if item_anchor != anchor or record["status"] != 200 or record["method"] != "GET":
            continue
        source = record["query"].get("source")
        payload = record["response"]
        data = payload.get("data") if isinstance(payload, dict) else None
        if source != ["12"] or not isinstance(data, dict) or not isinstance(data.get("user_task"), dict):
            stats["missing_task_snapshots"] += 1
            continue
        response_artist = _identifier(data.get("extra", {}).get("artist_id")) if isinstance(data.get("extra"), dict) else ""
        response_anchor = _identifier(data.get("club_info", {}).get("anchor_id")) if isinstance(data.get("club_info"), dict) else ""
        if (response_artist and response_artist != artist) or (response_anchor and response_anchor != anchor):
            continue
        parsed = parse_task_payload(payload, secrets=all_secrets, app_context="qishui")
        if not parsed.get("ok"):
            stats["missing_task_snapshots"] += 1
            continue
        tasks = _safe_tasks(parsed)
        observed, day, time_source, stamp = _time(record)
        snapshot = {"tasks": tasks, "observed_at": observed, "observed_date": day,
                    "observed_time_source": time_source, "intimacy": _intimacy(parsed),
                    "record_number": record["number"]}
        snapshots.append((stamp, record["number"], snapshot))
    snapshots.sort(key=lambda item: (item[0], item[1]))
    output["snapshots"] = [item[2] for item in snapshots]
    stats["task_snapshots"] = len(snapshots)
    known_snapshots = [item for item in snapshots if item[0] != float("-inf")]
    if known_snapshots:
        latest_time = known_snapshots[-1][0]
        tied = [item[2] for item in known_snapshots if item[0] == latest_time]
        # Export record numbers are not chronology. Conflicting snapshots with
        # the same server timestamp have no provable latest state.
        fingerprints = {json.dumps({"tasks": sorted(item["tasks"], key=lambda task: task["api_task_type"]),
                                    "intimacy": item["intimacy"]}, sort_keys=True, ensure_ascii=False) for item in tied}
        if len(fingerprints) == 1:
            output["latest_snapshot"] = tied[0]
            output["latest_snapshot_status"] = "available"
        else:
            output["latest_snapshot_status"] = "ambiguous"
    elif snapshots:
        output["latest_snapshot_status"] = "time_unavailable"
    for record in records:
        if not record["host"].endswith(".qishui.com") or record["status"] != 200:
            continue
        request, payload = record["request"], record["response"]
        if not _business_ok(payload):
            continue
        if record["path"] == "/luna/commerce/v2/commerce_info":
            treasure = payload.get("treasure")
            tasks = treasure.get("tasks") if isinstance(treasure, dict) else None
            if isinstance(tasks, dict) and isinstance(tasks.get("601832"), dict):
                output["coin_task"]["observed"] = True
        if not isinstance(request, dict) or record["method"] != "POST":
            continue
        if record["path"] == "/luna/action":
            actions = request.get("actions")
            if isinstance(actions, list) and any(isinstance(item, dict) and item.get("action_type") == "play" and _identifier(item.get("item_id")) in tracks for item in actions):
                output["actions"]["play_requests"] += 1
        elif record["path"] == "/luna/comments/create" and _identifier(request.get("group_id")) in tracks:
            if isinstance(payload.get("created_comment"), str) and re.fullmatch(r"[1-9]\d{0,31}", payload["created_comment"]):
                output["actions"]["comment_create_receipts"] += 1
        elif record["path"] == "/luna/count/shared":
            items = request.get("items")
            if isinstance(items, list) and any(isinstance(item, dict) and _identifier(item.get("item_id")) in tracks for item in items) and isinstance(payload.get("status_info"), dict):
                output["actions"]["share_receipts"] += 1
        elif record["path"] == "/luna/treasure/business/ack_time" and _number(request.get("task_id")) == 601832:
            if _number(payload.get("status_code")) != 0:
                continue
            observed, day, _, stamp = _time(record)
            ack = {"record_number": record["number"], "observed_at": observed, "observed_date": day}
            for field in ("total_play_duration", "incr_play_duration"):
                number = _number(request.get(field))
                if number is not None and number >= 0:
                    ack[field] = number
            number = _number(payload.get("did_server_duration"))
            if number is not None and number >= 0:
                ack["did_server_duration"] = number
            output["coin_task"]["acknowledgements"].append((stamp, ack))
    output["coin_task"]["acknowledgements"].sort(key=lambda item: (item[0], item[1]["record_number"]))
    output["coin_task"]["acknowledgements"] = [item[1] for item in output["coin_task"]["acknowledgements"]]
    output["ok"] = bool(snapshots)
    output["message"] = "已读取离线历史任务快照，不能代表当前任务状态。" if snapshots else output["message"]
    if output["latest_snapshot_status"] == "ambiguous":
        output["message"] = "相同服务端时间的历史任务快照存在冲突，不能指定最新快照。"
    elif output["latest_snapshot_status"] == "time_unavailable":
        output["message"] = "历史任务快照缺少可验证的服务端时间，不能指定最新快照。"
    output["evidence"] = ["任务进度仅采用同一目标且source=12的历史快照；缺失任务不等于零进度。",
                          "评论创建回执、分享收执与播放动作计数不等于任务完成。",
                          "金币任务601832与粉丝团亲密任务11003分开记录，不换算时长。",
                          "曲目duration是媒体完整时长，不作为实际听歌时长。"]
    return output
