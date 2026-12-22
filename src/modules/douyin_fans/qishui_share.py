"""Observed Luna conversation sharing protocol, with no automatic recipient.

Candidates and the card are private, ephemeral caller data. This module never
selects a conversation, retries a send, increments share counters, or equates
an accepted message with fan-task credit. The caller journals approved intent.
"""
from __future__ import annotations

import json
import re

from .qishui import _public_id, _service_secrets
from .qishui_actions import _confirmed_structure, _receipt, _request, _service


RECIPIENTS_PATH = "/luna/share/user_list"
MEDIA_PATH = "/luna/media_v2"
SEND_PATH = "/luna/im/send"
_CARD_KEYS = {"music_id", "music_author_name", "aweType", "music_cover", "music_name"}
_EMPTY_COVER = {"width": 0, "data_size": 0, "url_list": [""], "height": 0}
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_PRIVATE_TEXT = re.compile(r"https?://|(?:token|session|cookie|authorization)\s*[:=]", re.I)


def _positive_id(value):
    return _receipt(str(value)) if type(value) in (str, int) else ""


def _name(value, *, secrets=(), label=False):
    if not isinstance(value, str) or len(value) > 512:
        return ""
    try:
        value.encode("utf-8")
    except UnicodeError:
        return ""
    if label:
        value = _CONTROL.sub("", value).strip()
        for secret in secrets:
            if secret:
                value = value.replace(secret, "[已隐藏]")
    elif _CONTROL.search(value) or any(secret and secret in value for secret in secrets):
        return ""
    if not value.strip() or _PRIVATE_TEXT.search(value):
        return ""
    return value[:180] if label else value


def _codes(payload):
    """Preserve absent codes; an explicit malformed/nonzero code cannot pass."""
    if not isinstance(payload, dict):
        return []
    containers = [payload]
    if isinstance(payload.get("status_info"), dict):
        containers.append(payload["status_info"])
    return [container[key] for container in containers
            for key in ("status_code", "error_code", "code") if key in container]


def _rejected(payload):
    return any(type(code) is int and code != 0 for code in _codes(payload))


def _confirmed(payload, attempt):
    return (_confirmed_structure(payload, attempt)
            and ("status_info" not in payload or isinstance(payload["status_info"], dict))
            and all(type(code) is int and code == 0 for code in _codes(payload))
            and ("error" not in payload or payload["error"] is None or payload["error"] is False
                 or type(payload["error"]) is str and payload["error"] == ""))


def fetch_recipients(service, transport=None):
    """Read conversation candidates only; personal users are never returned.

    conversation_id is the private conversation short ID, not a public key.
    A valid response with no eligible conversations is available with [].
    """
    out = {"available": False, "candidates": [], "attempts": []}
    service = _service(service)
    if not service:
        return out
    payload, attempt = _request("POST", RECIPIENTS_PATH, service,
        body={"scene": "share", "count": 25}, transport=transport)
    out["attempts"].append(attempt)
    if not _confirmed(payload, attempt):
        attempt["message"] = "分享候选会话响应未能确认，未选择或发送。"
        return out
    rows = payload.get("user_list")
    if (not isinstance(rows, list) or len(rows) > 200
            or any(not isinstance(row, dict) for row in rows)):
        attempt["message"] = "分享候选列表结构无法确认。"
        return out
    secrets = _service_secrets(service)
    seen = {}
    for row in rows:
        conversation = row.get("conversation_brief")
        if not isinstance(conversation, dict) or "user_brief" in row:
            continue
        if type(conversation.get("type")) is not int or conversation["type"] != 2:
            continue
        identifier = _positive_id(conversation.get("short_id"))
        label = _name(conversation.get("name"), secrets=secrets, label=True)
        if not identifier or not _public_id(identifier, secrets) or not label:
            continue
        if identifier in seen and seen[identifier] != label:
            attempt["message"] = "同一候选会话存在不同名称，未提供可发送目标。"
            return out
        seen[identifier] = label
    out.update(available=True, candidates=[{"conversation_id": key, "label": label}
                                           for key, label in seen.items()])
    attempt["message"] = "已读取候选会话；需明确选择，不自动发送。"
    return out


def fetch_share_track(*, track_id, artist_id, service, transport=None):
    """Build a private card from fresh media_v2 and verify the target artist.

    This reproduces the observed captured template: music_author_name equals
    the live track name, not asserted author metadata. The captured music_cover
    is the fixed empty cover below; no URL or signed query is invented/reused.
    """
    out = {"available": False, "track": {}, "card": {}, "attempts": []}
    service = _service(service)
    track_id, artist_id = _positive_id(track_id), _positive_id(artist_id)
    if not service or not track_id or not artist_id:
        return out
    secrets = _service_secrets(service)
    if not all(_public_id(value, secrets) for value in (track_id, artist_id)):
        return out
    payload, attempt = _request("POST", MEDIA_PATH, service, body={
        "scene": "comment_page_trackable", "scene_name": "",
        "media": [{"type": "track", "id": track_id}], "queue_type": ""}, transport=transport)
    out["attempts"].append(attempt)
    if not _confirmed(payload, attempt):
        attempt["message"] = "实时歌曲资料响应不能确认，未构造分享卡片。"
        return out
    rows = payload.get("media")
    if not isinstance(rows, list) or len(rows) > 50 or any(not isinstance(row, dict) for row in rows):
        return out
    matching = [row for row in rows if _positive_id(row.get("id")) == track_id and row.get("type") == "track"]
    if len(matching) != 1:
        return out
    entity = matching[0].get("entity")
    wrapper = entity.get("track_wrapper") if isinstance(entity, dict) else None
    track = wrapper.get("track") if isinstance(wrapper, dict) else None
    if not isinstance(track, dict) or _positive_id(track.get("id")) != track_id:
        return out
    artists = track.get("artists")
    if (not isinstance(artists, list) or not 1 <= len(artists) <= 50
            or any(not isinstance(artist, dict) for artist in artists)):
        return out
    artist_ids = list(dict.fromkeys(_positive_id(artist.get("id")) for artist in artists))
    if ("" in artist_ids or artist_id not in artist_ids
            or not all(_public_id(value, secrets) for value in artist_ids)):
        return out
    name = _name(track.get("name"), secrets=secrets)
    if not name:
        return out
    card = {"music_id": track_id, "music_author_name": name, "aweType": 8700,
            "music_cover": {**_EMPTY_COVER, "url_list": [""]}, "music_name": name}
    out.update(available=True, track={"id": track_id, "name": name, "artist_ids": artist_ids}, card=card)
    attempt["message"] = "已用实时曲目资料确认目标歌手并构造已观测格式的歌曲卡片。"
    return out


def validate_share(conversation_id, card):
    """Offline validation only; return None or raise a generic ValueError.

    Accept only the observed captured template, including its empty cover and
    track-name author field. This does not assert author metadata or freshness.
    """
    valid = (isinstance(conversation_id, str) and bool(_receipt(conversation_id))
             and type(card) is dict and set(card) == _CARD_KEYS)
    if valid:
        cover = card.get("music_cover")
        valid = (isinstance(card.get("music_id"), str) and bool(_receipt(card["music_id"]))
                 and type(card.get("aweType")) is int and card["aweType"] == 8700
                 and bool(_name(card.get("music_name")))
                 and card.get("music_author_name") == card["music_name"]
                 and type(cover) is dict and set(cover) == set(_EMPTY_COVER)
                 and all(type(cover.get(key)) is int and cover[key] == 0
                         for key in ("width", "height", "data_size"))
                 and type(cover.get("url_list")) is list and cover["url_list"] == [""])
    if not valid:
        raise ValueError("分享目标或实时歌曲卡片无效，未提交。")


def submit_share(*, conversation_id, card, service, transport=None):
    """Send exactly once to one explicit conversation, using no user_ids branch."""
    out = {"accepted": False, "ambiguous": False, "attempts": [],
           "message": "分享会话或实时歌曲卡片不能确认，未提交。"}
    service = _service(service)
    if not service:
        return out
    try:
        validate_share(conversation_id, card)
    except ValueError:
        return out
    secrets = _service_secrets(service)
    content = json.dumps(card, ensure_ascii=False, separators=(",", ":"))
    if not _public_id(conversation_id, secrets) or any(secret and secret in content for secret in secrets):
        return out
    payload, attempt = _request("POST", SEND_PATH, service, body={
        "scene": "share", "user_ids": [], "awe_type": 8700,
        "conv_short_ids": [conversation_id], "content": content, "msg_type": 87}, transport=transport)
    out["attempts"].append(attempt)
    if _rejected(payload):
        out["message"] = attempt["message"] = "分享接口明确返回业务错误，未确认接受；未重试。"
        return out
    if (_confirmed(payload, attempt) and type(payload.get("success_uids")) is list
            and payload["success_uids"] == [] and type(payload.get("success_conv_short_ids")) is list
            and payload["success_conv_short_ids"] == [conversation_id]):
        out.update(accepted=True, message="分享接口已确认指定会话的发送回执；任务计数仍待独立复查。")
    else:
        out.update(ambiguous=True, message="已尝试一次分享，响应不能确认目标会话是否接受；禁止自动重发。")
    attempt["message"] = out["message"]
    return out
