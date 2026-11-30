"""Bounded, offline-only summaries of TT-data-a v5 event bodies.

The input is an already-isolated HTTP entity, not an HTTP export or a ZIP.
No request is sent and no decrypted document, credential, seed, key, IV,
identity or private session handle is returned. Public track IDs are emitted
only when a caller supplies an explicit allowlist from public track metadata.
Reported duration fields retain their original units and can overlap. They
are historical evidence and never establish task credit or completion.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
import zlib

__all__ = ("summarize_app_log", "summarize_app_log_response")

MAX_ENCRYPTED_BYTES = 2 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = 4 * 1024 * 1024
MAX_EVENTS = 2000
MAX_PUBLIC_TRACK_IDS = 500
MAX_SUMMARY_GROUPS = 256
MAX_PARAMS_JSON_CHARS = 256 * 1024
MAX_JSON_DEPTH = 64
MAX_REPORTED_DURATION = 7 * 24 * 60 * 60 * 1000

_PREFIX = bytes((116, 99, 5, 16, 0, 0))
# Public TTEncrypt-v5 format constant; this is not captured account material.
_FORMAT_CONST = bytes((
    77, 212, 194, 230, 184, 49, 98, 9, 14, 82, 179, 199, 166, 115, 59, 164,
    28, 178, 70, 43, 130, 154, 181, 138, 25, 107, 57, 219, 87, 23, 117, 36,
    244, 155, 175, 127, 8, 232, 214, 141, 38, 167, 46, 55, 193, 169, 90, 47,
    31, 5, 165, 24, 146, 174, 242, 148, 151, 50, 182, 42, 56, 170, 221, 88,
))
_EVENT_NAMES = frozenset((
    "audio_play", "audio_play_start", "audio_over", "audio_finish",
    "audio_play_end", "audio_resume", "play_session_events",
    "audio_session_sync_duration_tech", "comment_add", "group_share",
    "tobsdk_livesdk_fansclub_task_card_show",
    "tobsdk_livesdk_fans_club_support_show",
    "tobsdk_livesdk_fans_club_support_click",
))
_DURATION_KEYS = frozenset((
    "duration", "duration_v2", "group_duration", "total_duration",
    "play_duration", "v_duration", "vduration", "audio_duration",
    "cache_duration", "cached_duration", "cur_cache_duration",
    "double_listening_duration_ms", "setter_duration_ms", "foreground_dur",
    "background_dur", "group_foreground_dur", "group_background_dur",
    "landscape_mode_duration", "watch_dur",
))
_PARAMETER_KEYS = _DURATION_KEYS | frozenset((
    "group_id", "item_id", "song_id", "track_id", "music_id",
    "artist_id", "play_session_id", "play_sess", "track_extra_info",
    "task_id", "task_type", "task_status", "current_value",
    "duration_pct", "group_duration_pct", "start_place", "end_place",
    "play_action_type", "play_reason", "pause_reason", "over_operation",
    "finish_reason", "is_play_success", "is_success", "is_preview",
    "is_cached", "is_app_foreground", "has_seek", "media_type",
    "group_type", "operation", "scene", "is_main_thread",
))
_TRACK_KEYS = ("group_id", "item_id", "song_id", "track_id", "music_id")
_TASK_CODES = frozenset((1, 2, 3, 9997, 11000, 11001, 11002, 11003, 11004, 11005, 601832))


class _InvalidLog(ValueError):
    pass


def _reject(code):
    raise _InvalidLog(code)


def _unique_object(pairs):
    output = {}
    for key, value in pairs:
        if key in output:
            _reject("json_invalid")
        output[key] = value
    return output


def _finite_float(text):
    value = float(text)
    if not math.isfinite(value):
        _reject("json_invalid")
    return value


def _json_value(text):
    try:
        depth = 0
        quoted = escaped = False
        for character in text:
            if quoted:
                if escaped:
                    escaped = False
                elif character == "\\":
                    escaped = True
                elif character == '"':
                    quoted = False
            elif character == '"':
                quoted = True
            elif character in "[{":
                depth += 1
                if depth > MAX_JSON_DEPTH:
                    _reject("json_invalid")
            elif character in "]}":
                depth -= 1
                if depth < 0:
                    _reject("json_invalid")
        return json.loads(text, object_pairs_hook=_unique_object,
                          parse_float=_finite_float,
                          parse_constant=lambda _: _reject("json_invalid"))
    except (UnicodeError, ValueError, RecursionError):
        _reject("json_invalid")


def _public_tracks(values):
    if type(values) not in (tuple, list, set, frozenset) or len(values) > MAX_PUBLIC_TRACK_IDS:
        _reject("invalid_track_allowlist")
    output = set()
    for value in values:
        if type(value) is not str or not re.fullmatch(r"[0-9]{1,32}", value):
            _reject("invalid_track_allowlist")
        output.add(value)
    return output


def _decoded_json(raw):
    if type(raw) is not bytes:
        _reject("invalid_input")
    if len(raw) > MAX_ENCRYPTED_BYTES:
        _reject("input_limit")
    if len(raw) < 54 or raw[:6] != _PREFIX or (len(raw) - 38) % 16:
        _reject("invalid_envelope")
    material = hashlib.sha512(hashlib.sha512(raw[6:38]).digest() + _FORMAT_CONST).digest()
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError:
        _reject("decoder_unavailable")
    try:
        decryptor = Cipher(algorithms.AES(material[:16]), modes.CBC(material[16:32])).decryptor()
        padded = decryptor.update(raw[38:]) + decryptor.finalize()
    except ValueError:
        _reject("invalid_ciphertext")
    padding = padded[-1]
    if not 1 <= padding <= 16 or padded[-padding:] != bytes((padding,)) * padding:
        _reject("padding_invalid")
    plaintext = padded[:-padding]
    if len(plaintext) < 64:
        _reject("digest_invalid")
    compressed = plaintext[64:]
    if not hmac.compare_digest(plaintext[:64], hashlib.sha512(compressed).digest()):
        _reject("digest_invalid")
    try:
        inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
        decoded = inflater.decompress(compressed, MAX_DECOMPRESSED_BYTES + 1)
    except zlib.error:
        _reject("gzip_invalid")
    if len(decoded) > MAX_DECOMPRESSED_BYTES or inflater.unconsumed_tail:
        _reject("decompression_limit")
    if not inflater.eof:
        _reject("gzip_invalid")
    if inflater.unused_data:
        _reject("gzip_trailing_data")
    return _json_value(decoded.decode("utf-8", errors="strict")), len(compressed), len(decoded)


def _number(value):
    if type(value) in (int, float):
        number = value
    elif type(value) is str and len(value) <= 24 and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
        number = float(value) if "." in value else int(value)
    else:
        return None
    if not math.isfinite(number) or not 0 <= number <= MAX_REPORTED_DURATION:
        return None
    return number


def summarize_app_log(raw: bytes, *, known_track_ids=()):
    """Verify one entity and return only an allowlisted historical summary.

    ``known_track_ids`` must come from independently read public song metadata.
    Unknown/ambiguous IDs and arbitrary event/parameter names are suppressed.
    A failure always returns empty events and statistics, never partial data.
    This API does not expose decoded JSON or provide an encryption/send path.
    """
    output = {"ok": False, "historical": True, "source": "offline_capture",
              "format": "tt_data_a_v5", "task_credit_verified": False,
              "metric_units": "as_reported", "error": "", "stats": {}, "events": []}
    try:
        tracks = _public_tracks(known_track_ids)
        payload, compressed_size, decoded_size = _decoded_json(raw)
        if not isinstance(payload, dict) or not isinstance(payload.get("event_v3"), list):
            _reject("invalid_payload")
        items = payload["event_v3"]
        if len(items) > MAX_EVENTS:
            _reject("event_limit")
        groups = {}
        ignored = ambiguous = 0
        for item in items:
            if not isinstance(item, dict) or type(item.get("event")) is not str or item["event"] not in _EVENT_NAMES:
                ignored += 1
                continue
            params = item.get("params", {})
            if isinstance(params, str):
                if len(params) > MAX_PARAMS_JSON_CHARS:
                    _reject("params_limit")
                params = _json_value(params)
            if not isinstance(params, dict):
                ignored += 1
                continue
            matches = {str(params[key]) for key in _TRACK_KEYS
                       if type(params.get(key)) in (str, int) and str(params[key]) in tracks}
            public_track = next(iter(matches)) if len(matches) == 1 else ""
            ambiguous += len(matches) > 1
            codes = tuple(sorted({int(value) for key in ("task_type", "task_id")
                                  if (value := _number(params.get(key))) in _TASK_CODES}))
            group_key = (item["event"], public_track, codes)
            if group_key not in groups:
                if len(groups) >= MAX_SUMMARY_GROUPS:
                    _reject("summary_limit")
                groups[group_key] = {"event": item["event"], "public_track_id": public_track,
                                     "task_codes": list(codes), "count": 0,
                                     "parameter_keys": set(), "metrics": {}}
            group = groups[group_key]
            group["count"] += 1
            group["parameter_keys"].update(_PARAMETER_KEYS.intersection(params))
            for key in _DURATION_KEYS.intersection(params):
                value = _number(params[key])
                if value is None:
                    continue
                metric = group["metrics"].setdefault(key, {"count": 0, "min": value, "max": value})
                metric["count"] += 1
                metric["min"] = min(metric["min"], value)
                metric["max"] = max(metric["max"], value)
        summaries = []
        for key in sorted(groups):
            group = groups[key]
            group["parameter_keys"] = sorted(group["parameter_keys"])
            group["metrics"] = dict(sorted(group["metrics"].items()))
            summaries.append(group)
        output.update(ok=True, events=summaries, stats={
            "input_bytes": len(raw), "compressed_bytes": compressed_size,
            "decoded_bytes": decoded_size, "event_count": len(items),
            "recognized_event_count": len(items) - ignored, "ignored_event_count": ignored,
            "ambiguous_track_event_count": ambiguous, "summary_count": len(summaries),
        })
    except _InvalidLog as exc:
        output["error"] = str(exc)
    except (UnicodeError, ValueError, RecursionError, OverflowError):
        output["error"] = "invalid_payload"
    return output


def summarize_app_log_response(request_raw: bytes, response_raw: bytes):
    """Summarize a captured receipt without returning decrypted private data.

    Both arguments must be isolated HTTP entities. The verified TT-data request
    supplies the ASCII AES-256 key and CBC IV for this paired response. A single
    bounded gzip member and strict JSON object are required after full PKCS#7
    verification. Only an exact ``message == "success"`` receipt is accepted;
    the optional authentication/login flags are emitted only for integer 0/1.
    Acceptance establishes log collection only, never task credit or playback.
    No HTTP parsing, network operation, encryption or send path is provided.
    """
    output = {"accepted": False, "historical": True, "source": "offline_capture",
              "task_credit_verified": False, "error": ""}
    try:
        if type(request_raw) is not bytes or type(response_raw) is not bytes:
            _reject("invalid_input")
        if max(len(request_raw), len(response_raw)) > MAX_ENCRYPTED_BYTES:
            _reject("input_limit")
        if not response_raw or len(response_raw) % 16:
            _reject("invalid_response_envelope")
        request, _, _ = _decoded_json(request_raw)
        if not isinstance(request, dict):
            _reject("invalid_payload")
        key, iv = request.get("key"), request.get("iv")
        if type(key) is not str or len(key) != 32 or type(iv) is not str or len(iv) != 16:
            _reject("response_key_invalid")
        try:
            key, iv = key.encode("ascii"), iv.encode("ascii")
        except UnicodeError:
            _reject("response_key_invalid")
        try:
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        except ImportError:
            _reject("decoder_unavailable")
        try:
            decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
            padded = decryptor.update(response_raw) + decryptor.finalize()
        except ValueError:
            _reject("invalid_ciphertext")
        padding = padded[-1]
        if not 1 <= padding <= 16 or padded[-padding:] != bytes((padding,)) * padding:
            _reject("padding_invalid")
        compressed = padded[:-padding]
        try:
            inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
            decoded = inflater.decompress(compressed, MAX_DECOMPRESSED_BYTES + 1)
        except zlib.error:
            _reject("gzip_invalid")
        if len(decoded) > MAX_DECOMPRESSED_BYTES or inflater.unconsumed_tail:
            _reject("decompression_limit")
        if not inflater.eof:
            _reject("gzip_invalid")
        if inflater.unused_data:
            _reject("gzip_trailing_data")
        response = _json_value(decoded.decode("utf-8", errors="strict"))
        if not isinstance(response, dict) or type(response.get("message")) is not str:
            _reject("invalid_payload")
        if response["message"] != "success":
            _reject("response_not_accepted")
        output["accepted"] = True
        for name in ("user_is_auth", "user_is_login"):
            value = response.get(name)
            if type(value) is int and value in (0, 1):
                output[name] = value
    except _InvalidLog as exc:
        output["error"] = str(exc)
    except (UnicodeError, ValueError, RecursionError, OverflowError):
        output["error"] = "invalid_payload"
    return output
