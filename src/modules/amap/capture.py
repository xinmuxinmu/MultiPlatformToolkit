"""Inspect exported HTTP records without exposing captured values or making requests."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit
import zipfile

MAX_ENTRIES = 500
MAX_RECORD_BYTES = 8 * 1024 * 1024
MAX_TOTAL_BYTES = 64 * 1024 * 1024
MAX_COMPRESSION_RATIO = 200
_NL = bytes([10])
_CRLF = bytes([13, 10])
_ACTIVITY = ("c3-activity.amap.com", "/app/amap-h5/2026UgcActivity/index.html")
_CONFIG = ("m5.amap.com", "/ws/shield/frogserver/aocs/updatable/1")
_TELEMETRY = {
    ("m5-x.amap.com", "/ws/shield/alc/collect"),
    ("m5-x.amap.com", "/ws/shield/amapstream/upload"),
    ("awaken.amap.com", "/ws/h5_log"),
    ("fp.amap.com", "/ws/shield/location/fp/reports"),
    ("mdap.alipay.com", "/loggw/logUpload.do"),
    ("wgo.mmstat.com", "/aes.1.1"),
    ("m5.amap.com", "/ws/feature/preheat/bootevent"),
}
_MGW = ("mobilegw.alipay.com", "/mgw.htm")
_PUBLIC = _TELEMETRY | {_ACTIVITY, _CONFIG, _MGW}
_HOSTS = {host for host, _ in _PUBLIC} | {
    "aos-comment.amap.com", "store.is.autonavi.com", "gw.alicdn.com",
    "www.qchannel01.cn",
}
_TASK_KEYS = {"tasks", "tasklist", "task_list", "missionlist", "mission_list", "missions"}


class CaptureError(ValueError):
    """A fixed, non-sensitive diagnostic suitable for CLI output."""


def _head_body(block):
    matches = [(block.find(marker), marker) for marker in (_CRLF * 2, _NL * 2)]
    matches = [(offset, marker) for offset, marker in matches if offset >= 0]
    if not matches:
        return block, b""
    offset, marker = min(matches, key=lambda item: item[0])
    return block[:offset], block[offset + len(marker):]


def _headers(head):
    result = {}
    for line in head.splitlines()[1:]:
        if b":" in line:
            key, value = line.split(b":", 1)
            result[key.decode("ascii", "ignore").strip().lower()] = value.strip()
    return result


def _task_candidate(body, content_type):
    if b"json" not in content_type and body.lstrip()[:1] not in (b"{", b"["):
        return False
    try:
        data = json.loads(body)
    except (ValueError, UnicodeError, RecursionError):
        return False
    stack, visited = [data], 0
    while stack and visited < 100000:
        item = stack.pop()
        visited += 1
        if isinstance(item, dict):
            if any(isinstance(k, str) and k.lower() in _TASK_KEYS
                   and isinstance(v, (list, dict)) for k, v in item.items()):
                return True
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False


def _record(raw):
    divider = re.search(b"(?m)^-{20,}" + bytes([13]) + b"?$", raw)
    if not divider:
        return None
    left, right = raw[:divider.start()], raw[divider.end():]
    request_head, _ = _head_body(left)
    request_line = next((line.split() for line in request_head.splitlines()
                         if line.split()[:1] in ([b"GET"], [b"POST"], [b"PUT"],
                                                [b"DELETE"], [b"PATCH"], [b"HEAD"])), [])
    status = re.search(b"(?m)^HTTP/[0-9.]+ +([0-9]{3})", right)
    if len(request_line) < 2 or not status:
        return None
    try:
        url = urlsplit(request_line[1].decode("ascii"))
        host = (url.hostname or "").lower()
        if url.scheme not in ("http", "https") or not host:
            return None
    except (ValueError, UnicodeError):
        return None
    response_head, body = _head_body(right[status.start():])
    headers = _headers(response_head)
    content_type = headers.get("content-type", b"").lower()
    endpoint = (host, "/" + url.path.lstrip("/"))
    code, category = status.group(1).decode("ascii"), "unknown"
    if endpoint in _TELEMETRY or (endpoint == _MGW and
            _headers(request_head).get("operation-type") == b"alipay.mobile.ic.report.pb"):
        category = "telemetry"
    elif content_type.startswith(b"image/"):
        category = "image"
    elif endpoint == _ACTIVITY and code == "304":
        category = "cached_activity_html304"
    elif endpoint == _CONFIG:
        category = "config"
    official = host in {"amap.com", "autonavi.com"} or host.endswith((".amap.com", ".autonavi.com"))
    candidate = (category == "unknown" and official and code.startswith("2")
                 and _task_candidate(body, content_type))
    return host if host in _HOSTS else "other", endpoint, code, category, candidate


def analyze_capture(path):
    """Return only fixed diagnostics, aggregate counts and approved public endpoints."""
    statuses, categories, endpoints = Counter(), Counter(), Counter()
    inspected = invalid = candidates = total = 0
    try:
        with zipfile.ZipFile(Path(path)) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ENTRIES:
                raise CaptureError("zip_entry_limit")
            if any(entry.flag_bits & 1 for entry in entries):
                raise CaptureError("encrypted_zip_rejected")
            for entry in entries:
                if (entry.is_dir() or not entry.filename.endswith("_request_response.txt")
                        or entry.filename.startswith("__MACOSX/")
                        or entry.filename.rsplit("/", 1)[-1].startswith("._")):
                    continue
                if entry.file_size > MAX_RECORD_BYTES:
                    raise CaptureError("zip_record_size_limit")
                total += entry.file_size
                if total > MAX_TOTAL_BYTES:
                    raise CaptureError("zip_total_size_limit")
                if entry.file_size / max(1, entry.compress_size) > MAX_COMPRESSION_RATIO:
                    raise CaptureError("zip_compression_ratio_limit")
                with archive.open(entry) as stream:
                    raw = stream.read(min(entry.file_size + 1, MAX_RECORD_BYTES + 1))
                if len(raw) != entry.file_size:
                    raise CaptureError("zip_record_size_mismatch")
                inspected += 1
                record = _record(raw)
                if record is None:
                    invalid += 1
                    continue
                host, endpoint, status, category, candidate = record
                statuses[status] += 1
                categories[category] += 1
                endpoints[(host, endpoint[1] if endpoint in _PUBLIC else "", category)] += 1
                candidates += bool(candidate)
    except CaptureError:
        raise
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError):
        raise CaptureError("invalid_or_unreadable_zip") from None
    return {
        "ok": True, "inspected_entries": inspected, "http_record_count": sum(statuses.values()),
        "unparsed_entries": invalid, "status_counts": dict(sorted(statuses.items())),
        "category_counts": dict(sorted(categories.items())), "candidate_task_json_count": candidates,
        "endpoints": [dict(host=h, category=c, count=n, **({"path": p} if p else {}))
                      for (h, p, c), n in sorted(endpoints.items())],
        "historical_capture": True, "realtime_verified": False, "task_completion_verified": False,
        "diagnostics": ["offline_capture_is_not_live_state", "task_query_not_verified",
                        "task_action_receipt_not_verified", "reward_readback_not_verified"],
    }


def context_from_capture(path):
    """Development helper only; the production integration uses built-in selection."""
    from .activity import AmapError, validate_context
    contexts, total = set(), 0
    try:
        with zipfile.ZipFile(Path(path)) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ENTRIES:
                raise AmapError("抓包条目过多。")
            for entry in entries:
                if (entry.is_dir() or entry.filename.startswith("__MACOSX/")
                        or entry.filename.rsplit("/", 1)[-1].startswith("._")
                        or not entry.filename.endswith("_request_response.txt")):
                    continue
                if (entry.flag_bits & 1 or entry.file_size > MAX_RECORD_BYTES
                        or entry.file_size / max(1, entry.compress_size) > MAX_COMPRESSION_RATIO):
                    raise AmapError("抓包文件超出读取限制。")
                total += entry.file_size
                if total > MAX_TOTAL_BYTES:
                    raise AmapError("抓包文件超出读取限制。")
                with archive.open(entry) as stream:
                    prefix = stream.read(min(entry.file_size, 16384))
                match = re.search(rb"\A(?:Request\r?\n)?GET +(https://[^ \r\n]+) +HTTP/[0-9.]+\r?$", prefix, re.M)
                if not match:
                    continue
                url = urlsplit(match[1].decode("ascii"))
                if ((url.hostname, url.path) != _ACTIVITY or url.username
                        or url.password or url.port not in (None, 443) or url.fragment):
                    continue
                query = parse_qs(url.query, max_num_fields=50, keep_blank_values=True)
                if len(query.get("actId", [])) != 1 or len(query.get("scene", [])) > 1:
                    continue
                context = validate_context({"act_id": query["actId"][0],
                                            "scene": query.get("scene", [""])[0]})
                contexts.add((context["act_id"], context["scene"]))
    except AmapError:
        raise
    except (OSError, ValueError, UnicodeError, zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError):
        raise AmapError("无法读取活动入口。") from None
    if len(contexts) > 1:
        raise AmapError("抓包包含多个不同活动，无法自动确定目标。")
    if not contexts:
        return {}
    act_id, scene = contexts.pop()
    return {"act_id": act_id, "scene": scene}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Inspect an Amap HTTP capture offline.")
    parser.add_argument("capture_zip")
    args = parser.parse_args(argv)
    try:
        result = analyze_capture(args.capture_zip)
    except CaptureError as error:
        result = {"ok": False, "error": str(error)}
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
