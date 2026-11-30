"""Offline, bounded projection of ad-load responses; no network or reward action.

Only fixed field types, numeric status values and counts leave this module.
An HTTP response, an ad object or verify_str never proves a task was completed.
"""
from __future__ import annotations

import json
import math
import re

MAX_RESPONSE_BYTES = 64 * 1024
_MISSING = object()
_STATUS_KEYS = ("ret", "code", "ret_code", "status", "status_code",
                "result_code", "errcode", "error_code", "return_code")
_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]{0,9})\Z")


def _kind(value):
    if value is _MISSING:
        return "missing"
    if value is None:
        return "null"
    return {bool: "boolean", int: "integer", float: "number", str: "string",
            list: "array", dict: "object"}.get(type(value), "other")


def _status(value):
    result = {"type": _kind(value)}
    number = None
    if type(value) is int:
        number = value
    elif type(value) is str and _DECIMAL.fullmatch(value):
        number = int(value)
    if number is not None and -(2**31) <= number < 2**31:
        result["numeric_value"] = number
    return result


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("Non-JSON numeric constant")


def _finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Non-finite JSON number")
    return number


def project_ad_load_response(raw_bytes, http_status):
    """Discard raw content and proofs; report shape without declaring completion."""
    result = {
        "http_status": http_status if type(http_status) is int and 100 <= http_status <= 599 else None,
        "response_bytes": len(raw_bytes) if type(raw_bytes) is bytes else None,
        "json_object": False,
        "reward_verified": False,
    }
    if type(raw_bytes) is not bytes:
        result["parse_error"] = "invalid_input_type"
        return result
    if len(raw_bytes) > MAX_RESPONSE_BYTES:
        result["parse_error"] = "response_too_large"
        return result
    try:
        # Retain optional UTF-8 BOM support without auto-detecting UTF-16/32.
        payload = json.loads(raw_bytes.decode("utf-8-sig", errors="strict"),
                             object_pairs_hook=_unique_object,
                             parse_constant=_reject_constant, parse_float=_finite_float)
    except (ValueError, UnicodeError, RecursionError):
        result["parse_error"] = "invalid_json"
        return result
    result["root_type"] = _kind(payload)
    if type(payload) is not dict:
        return result
    result["json_object"] = True
    result["status_fields"] = {key: _status(payload[key])
                               for key in _STATUS_KEYS if key in payload}
    message = payload.get("msg", _MISSING)
    result["message"] = {"type": _kind(message)}
    if type(message) is str:
        result["message"]["length"] = len(message)

    positions = payload.get("rpt_msg_pos_ad_info", _MISSING)
    result["positions_type"] = _kind(positions)
    result["position_count"] = len(positions) if type(positions) is list else None
    result["ad_count"] = None
    result["ad_structure_complete"] = False
    result["verify_str_present"] = False
    if type(positions) is not list:
        return result

    complete = True
    object_count = 0
    invalid_positions = 0
    invalid_ads = 0
    list_types = {}
    for position in positions:
        if type(position) is not dict:
            complete = False
            invalid_positions += 1
            continue
        ads = position.get("rpt_msg_ad_info", _MISSING)
        kind = _kind(ads)
        list_types[kind] = list_types.get(kind, 0) + 1
        if type(ads) is not list:
            complete = False
            continue
        for ad in ads:
            if type(ad) is not dict:
                invalid_ads += 1
                complete = False
                continue
            object_count += 1
            base = ad.get("base")
            proof = base.get("verify_str") if type(base) is dict else None
            if type(proof) is str and proof.strip():
                result["verify_str_present"] = True
    result.update({
        "ad_list_types": list_types,
        "invalid_position_count": invalid_positions,
        "invalid_ad_count": invalid_ads,
        "ad_object_count": object_count,
        "ad_structure_complete": complete,
        "ad_count": object_count if complete else None,
    })
    return result
