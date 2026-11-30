"""One observed share-action report, without forwarding a message to anyone.

The caller must verify the live artist/track and persist intent before calling.
A confirmed response acknowledges this report only, never fan-task credit.
"""
from __future__ import annotations

import json

from .qishui import _public_id, _service_secrets
from .qishui_actions import _confirmed_structure, _receipt, _request, _service


SHARE_ACTION_PATH = "/luna/count/shared"
SHARE_PLATFORM = "aweme"
SHARE_SOURCE = "fans_club_music_share_task"


def validate_track_id(value):
    identifier = _receipt(str(value)) if type(value) in (str, int) else ""
    if not identifier:
        raise ValueError("请选择有效的分享动作歌曲。")
    return identifier


def _codes(payload):
    if not isinstance(payload, dict):
        return []
    containers = [payload]
    if isinstance(payload.get("status_info"), dict):
        containers.append(payload["status_info"])
    return [container[key] for container in containers
            for key in ("status_code", "error_code", "code") if key in container]


def submit_share_action(*, track_id, service, transport=None):
    """Make one count/shared POST; no recipients, messages, retries or credit claim."""
    out = {"accepted": False, "ambiguous": False, "attempts": [],
           "message": "歌曲或汽水会话未能确认，未提交分享动作。"}
    service = _service(service)
    if not service:
        return out
    try:
        track_id = validate_track_id(track_id)
    except ValueError:
        return out
    if not _public_id(track_id, _service_secrets(service)):
        return out
    payload, attempt = _request("POST", SHARE_ACTION_PATH, service, body={
        "items": [{"item_id": int(track_id), "item_type": "track"}],
        "share_platform": SHARE_PLATFORM,
        "extra": json.dumps({"share_source": SHARE_SOURCE}, separators=(",", ":")),
    }, transport=transport)
    out["attempts"].append(attempt)
    codes = _codes(payload)
    rejected = any(type(code) is int and code != 0 for code in codes)
    accepted = (_confirmed_structure(payload, attempt)
                and isinstance(payload.get("status_info"), dict)
                and all(type(code) is int and code == 0 for code in codes)
                and ("error" not in payload or payload["error"] is None or payload["error"] is False
                     or type(payload["error"]) is str and payload["error"] == ""))
    out.update(accepted=accepted, ambiguous=not accepted and not rejected,
               message="分享动作接口已确认响应；是否计入任务须独立复查。" if accepted else
                       "分享动作接口未确认成功；结果不明确时只可复查，不自动重试。")
    attempt["message"] = out["message"]
    return out
