"""Independent Fandom circle check-in.

Credentials default to the shared Douyin login already managed by the
抖音聊天 module.  A previously bound native circle session is optional and
kept only as the preferred source when it is present and still valid; the
legacy capture file is never required.
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from urllib.parse import urlsplit


_SHANGHAI = timezone(timedelta(hours=8))
_NOTICE = ("使用抖音账号登录态（已绑定的原生粉丝圈会话可用时优先，否则使用抖音聊天模块当前登录的抖音账号）；"
           "与汽水扫码会话独立。圈子签到结果不代表汽水任务9997奖励已确认。")
_SOURCE_NOTICES = {
    "account_bound_native_circle_session":
        "使用已绑定的原生粉丝圈会话；与汽水扫码会话独立。圈子签到结果不代表汽水任务9997奖励已确认。",
    "shared_account_session":
        "使用抖音聊天模块当前登录的抖音账号会话；与汽水扫码会话独立。圈子签到结果不代表汽水任务9997奖励已确认。",
}
_SHARED = "shared_account_session"
_LEGACY = "account_bound_native_circle_session"


def _now():
    return datetime.now(_SHANGHAI)


def _source_notice(source):
    return _SOURCE_NOTICES.get(source, _NOTICE)


def _shared_circle_binding():
    """Use the shared Douyin login instead of a legacy capture file.

    The account choice mirrors the Douyin HTTP provider: reuse the module's
    active account when it exists; otherwise accept a single account only.
    """
    from . import core

    state = core.shared_accounts()
    accounts = [item for item in state.get("accounts", []) if isinstance(item, dict)]
    active = str(state.get("active") or "")
    chosen = next((item for item in accounts if item.get("id") == active), None)
    if chosen is None:
        if len(accounts) != 1:
            return None, ("抖音聊天模块没有可唯一确定的已登录抖音账号，"
                          "请先登录并将用于签到的账号设为当前账号；未提交签到。")
        chosen = accounts[0]
    account_id = str(chosen.get("id") or "")
    uid = str(chosen.get("uid") or "")
    if (not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", account_id)
            or not re.fullmatch(r"[0-9]{1,32}", uid)):
        return None, "共享抖音账号缺少完整的账号标识，无法核对圈子签到身份；未提交签到。"
    credentials = core._http_credentials({"account_id": account_id})
    headers = credentials.get("headers") if isinstance(credentials, dict) else None
    cookie = headers.get("Cookie") if isinstance(headers, dict) else None
    if (not isinstance(credentials, dict) or credentials.get("source") != _SHARED
            or not isinstance(cookie, str) or not cookie):
        return None, ("抖音聊天模块中该账号的登录 Cookie 不完整或已过期，"
                      "请重新登录本人抖音账号；未提交签到。")
    session = {"cookies": copy.deepcopy(credentials.get("cookies") or []),
               "headers": {"Cookie": cookie}, "common_params": {},
               "source": _SHARED}
    scope_data = {"account_id": account_id, "uid": uid, "session": session}
    scope = hashlib.sha256(json.dumps(scope_data, sort_keys=True, ensure_ascii=False,
                                      separators=(",", ":")).encode("utf-8")).hexdigest()
    return {"account_id": account_id, "uid": uid, "session": session, "scope": scope}, None


def _context(config):
    from . import core
    from .credentials import resolve_circle_binding

    if config.get("provider") != "qishui":
        return None, "此入口用于汽水界面中的独立原粉丝圈签到。"
    try:
        url = core.official_url(config.get("circle_url", ""))
    except ValueError:
        return None, "未保存有效的原粉丝圈官方分享链接。"
    if urlsplit(url).path.rstrip("/") != "/share/microapp":
        return None, "独立 HTTP 签到需要原粉丝圈的小程序官方分享链接。"
    if any(not re.fullmatch(r"[0-9]{1,32}", str(config.get(key) or ""))
           for key in ("qishui_artist_id", "qishui_anchor_uid")):
        return None, "请先保存有效的目标歌手与主播，供圈子签到前核对。"
    binding = None
    if config.get("native_auth_file"):
        binding = resolve_circle_binding(config["native_auth_file"], core.shared_accounts()["accounts"])
    if binding is None:
        # The legacy capture file is optional.  When it is absent or no
        # longer verifiable, sign with the account already logged in to the
        # 抖音聊天 module instead of asking the user to restore old files.
        binding, problem = _shared_circle_binding()
        if binding is None:
            return None, problem
    fields = ("provider", "artist", "circle_url", "native_auth_file",
              "qishui_artist_id", "qishui_anchor_uid", "qishui_session_file", "_session_scope")
    scope = hashlib.sha256(json.dumps(
        [binding["scope"], [config.get(key, "") for key in fields]],
        ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    return {**binding, "scope": scope}, _source_notice(binding["session"]["source"])


def pin_config(config, *, required=True):
    """Pin the verified credential binding, or record why none is available.

    The daily check-in stays available even when the historical binding file is
    gone and no shared Douyin login exists.  Callers that still require a hard
    gate keep the original ``required=True`` behaviour; the queued check-in
    uses ``required=False`` so the worker can return an explicit diagnosis
    instead of failing before it is started.
    """
    context, message = _context(config)
    if context is None:
        if required:
            raise ValueError(message)
        return {**config, "_circle_checkin_unavailable": message}
    return {**config, "_circle_checkin_scope": context["scope"]}


def public_state(config, receipt=None):
    """Expose an independent, dated result without account IDs or credentials."""
    context, message = _context(config)
    value = {"available": context is not None, "message": message,
             "source": context["session"]["source"] if context else "",
             "notice": _NOTICE}
    if context is None:
        # Keep the check-in entry permanently usable: surface only the latest
        # explicit "binding unavailable" diagnosis, never a historical success.
        if isinstance(receipt, dict):
            result = receipt.get("result")
            if (isinstance(result, dict)
                    and result.get("status") == "circle_binding_unavailable"):
                value["result"] = copy.deepcopy(result)
                value["message"] = result.get("message") or message
                for key in ("checked_at", "observed_date"):
                    if isinstance(receipt.get(key), str):
                        value[key] = receipt[key]
                value["historical"] = value.get("observed_date") != _now().date().isoformat()
        return value
    if (not isinstance(receipt, dict)
            or receipt.get("_scope") != context["scope"]):
        return value
    value.update(copy.deepcopy({key: item for key, item in receipt.items()
                                if key not in {"_scope", "available"}}))
    historical = value.get("observed_date") != _now().date().isoformat()
    value["historical"] = historical
    if historical:
        value["signed_today"] = None
        value["result"] = {**(value.get("result") or {}), "verified": False,
                           "historical": True, "operation": "circle_checkin",
                           "message": "原粉丝圈签到为历史记录，请重新核对今日日历。"}
    value["message"] = (value.get("result") or {}).get("message") or message
    return value


def execute(config):
    """Check the official target, submit at most once, then verify persisted state."""
    from . import core
    from .http_client import fetch_circle

    checked = _now()
    receipt = {"checked_at": checked.isoformat(timespec="seconds"),
               "observed_date": checked.date().isoformat(),
               "source": _LEGACY, "notice": _NOTICE,
               "probe": {"checked_at": checked.isoformat(timespec="seconds"), "attempts": []}}

    def finish(status, message):
        receipt["result"] = {"status": status, "verified": False,
                             "operation": "circle_checkin", "message": message}
        return receipt

    context, message = _context(config)
    expected_scope = config.get("_circle_checkin_scope")
    if context is None:
        return finish("circle_binding_unavailable", message)
    if not expected_scope or context["scope"] != expected_scope:
        return finish("circle_binding_changed", "抖音账号登录态或已绑定会话已变化，尚未核对，未提交签到。")
    receipt["_scope"] = context["scope"]
    session = context["session"]
    receipt["source"] = session["source"]
    receipt["notice"] = message

    def still_current():
        current = core._effective_config(core.load_config())
        latest, _ = _context(current)
        return bool(latest and latest["scope"] == expected_scope
                    and _now().date() == checked.date())

    if not still_current():
        return finish("context_changed", "排队后配置、会话或日期已变化，未提交签到。")
    try:
        entry = core.resolve_share_url(config["circle_url"])
    except Exception:
        return finish("share_unavailable", "原粉丝圈官方分享入口未能核对，未提交签到。")
    fandom_id = str(entry.get("fandom_id") or "")
    if (entry.get("source") != "official_public_share_ssr"
            or entry.get("page_path") != "pages/fandom_detail/index"
            or not re.fullmatch(r"[0-9]{1,32}", fandom_id)
            or str(entry.get("music_aid") or "") != config.get("qishui_artist_id")):
        return finish("target_mismatch", "官方分享入口未确认同一目标歌手和圈子，未提交签到。")
    if not still_current():
        return finish("context_changed", "圈子请求前配置或会话已变化，未提交签到。")
    response = fetch_circle(
        fandom_id, account_id=context["account_id"], cookies=session["cookies"],
        headers=session["headers"], common_params=session["common_params"],
        checkin=True, expected_anchor_uid=config["qishui_anchor_uid"],
        before_checkin=still_current)
    probe = copy.deepcopy(response["probe"])
    probe.pop("account_id", None)
    probe.update(credential_source=session["source"],
                 authenticated=response.get("authenticated") is True)
    result = {**response["result"], "operation": "circle_checkin"}
    probe["message"] = result["message"]
    receipt.update(result=result, probe=probe,
                   authenticated=response.get("authenticated") is True,
                   signed_today=response.get("signed_today"))
    return receipt