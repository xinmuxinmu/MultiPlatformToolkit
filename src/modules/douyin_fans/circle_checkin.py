"""Original Fandom check-in, explicitly separate from Qishui music tasks."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from urllib.parse import urlsplit


_SHANGHAI = timezone(timedelta(hours=8))
_NOTICE = "使用此前已绑定的原粉丝圈会话；与汽水扫码会话独立。圈子签到结果不代表汽水任务9997奖励已确认。"


def _now():
    return datetime.now(_SHANGHAI)


def _context(config):
    from . import core
    from .credentials import resolve_circle_binding

    if config.get("provider") != "qishui":
        return None, "此入口用于汽水界面中的独立原粉丝圈签到。"
    if not config.get("native_auth_file"):
        return None, "未配置此前已绑定的原粉丝圈会话；汽水扫码登录不能代替该会话。"
    try:
        url = core.official_url(config.get("circle_url", ""))
    except ValueError:
        return None, "未保存有效的原粉丝圈官方分享链接。"
    if urlsplit(url).path.rstrip("/") != "/share/microapp":
        return None, "独立 HTTP 签到需要原粉丝圈的小程序官方分享链接。"
    if any(not re.fullmatch(r"[0-9]{1,32}", str(config.get(key) or ""))
           for key in ("qishui_artist_id", "qishui_anchor_uid")):
        return None, "请先保存有效的目标歌手与主播，供圈子签到前核对。"
    binding = resolve_circle_binding(config["native_auth_file"], core.shared_accounts()["accounts"])
    if binding is None:
        return None, "原粉丝圈会话未能唯一匹配此前已验证的绑定账号，或其原域凭据已失效。"
    fields = ("provider", "artist", "circle_url", "native_auth_file",
              "qishui_artist_id", "qishui_anchor_uid", "qishui_session_file", "_session_scope")
    scope = hashlib.sha256(json.dumps(
        [binding["scope"], [config.get(key, "") for key in fields]],
        ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    return {**binding, "scope": scope}, _NOTICE


def pin_config(config, *, required=True):
    """Pin the uniquely verified circle binding, or record why it is missing.

    The daily check-in stays available even when the historical binding file is
    gone.  Callers that still require a hard gate (e.g. tests or other flows)
    keep the original ``required=True`` behaviour; the queued check-in uses
    ``required=False`` so the worker can return an explicit diagnosis instead
    of failing before it is started.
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
             "source": "original_bound_circle_session", "notice": _NOTICE}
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
               "source": "original_bound_circle_session", "notice": _NOTICE,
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
        return finish("circle_binding_changed", "原粉丝圈绑定会话已变化或尚未核对，未提交签到。")
    receipt["_scope"] = context["scope"]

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
    session = context["session"]
    response = fetch_circle(
        fandom_id, account_id=context["account_id"], cookies=session["cookies"],
        headers=session["headers"], common_params=session["common_params"],
        checkin=True, expected_anchor_uid=config["qishui_anchor_uid"],
        before_checkin=still_current)
    probe = copy.deepcopy(response["probe"])
    probe.pop("account_id", None)
    probe.update(credential_source="account_bound_native_circle_session",
                 authenticated=response.get("authenticated") is True)
    result = {**response["result"], "operation": "circle_checkin"}
    probe["message"] = result["message"]
    receipt.update(result=result, probe=probe,
                   authenticated=response.get("authenticated") is True,
                   signed_today=response.get("signed_today"))
    return receipt
