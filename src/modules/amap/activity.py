"""Official UGC reads and parent reward commands through its JSONP adapter.

The ordinary website account and UGC authentication remain separate checks.
Private execution metadata and received-record identifiers are internal only.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import math
import re
import time
from urllib.parse import urlsplit

import httpx

PROXY_URL = "https://wb.amap.com/channel.php"
INDEX_URL = "https://sns.amap.com/ws/activity/promotion/general/info"
BONUS_URL = "https://sns.amap.com/ws/activity/basic/task_center/bonus_list"
REWARD_URL = "https://sns.amap.com/ws/activity/basic/task_center/v3/reward/recv"
CALLBACK = "_aosJsonpRequest1"
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_REWARD_RECORDS = 1000
SHANGHAI = timezone(timedelta(hours=8))
# Public campaign selection, not an account, login credential or HTTP signature.
# This is a specific UGC campaign, not the whole Daren task center.
BUILTIN_ACTIVITY_ID = "act_5d63084c"
BUILTIN_ACTIVITY_NAME = "写评打车阶梯活动"


class AmapError(ValueError):
    """A public diagnostic, never a raw HTTP or captured error message."""


def now():
    return datetime.now(SHANGHAI).isoformat(timespec="seconds")


def validate_context(value):
    if not isinstance(value, dict) or set(value) - {"act_id", "scene"}:
        raise AmapError("活动配置格式无效。")
    act_id, scene = value.get("act_id", ""), value.get("scene", "")
    if (not isinstance(act_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", act_id)
            or not isinstance(scene, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{0,128}", scene)):
        raise AmapError("活动入口参数无效。")
    return {"act_id": act_id, "scene": scene}


def builtin_context():
    """Return a fresh built-in selection; no user file or captured fields."""
    return {"act_id": BUILTIN_ACTIVITY_ID, "scene": ""}


def _text(value, limit=160):
    return re.sub(r"[\x00-\x1f\x7f]", "", value).strip()[:limit] if isinstance(value, str) else ""


def _number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and 0 <= value <= 10 ** 12:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,12}", value):
        return int(value)
    return None


def _date_text(value):
    return _text(str(value), 40) if type(value) in (str, int) else ""


def _identifier(value):
    if type(value) not in (str, int):
        return ""
    value = str(value)
    return value if re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value) else ""


def _identity(value):
    if not isinstance(value, dict) or not _identifier(value.get("uid")):
        raise AmapError("请先校验高德登录状态。")
    cookies = value.get("cookies")
    if not isinstance(cookies, list) or len(cookies) > 200:
        raise AmapError("高德登录会话格式无效。")
    return _identifier(value["uid"]), cookies


def _cookie_header(cookies, clock):
    """Apply browser cookie scope to the fixed proxy without widening it.

    Playwright represents domain cookies with a leading dot. A bare domain is
    host-only unless an explicit boolean hostOnly=False was preserved.
    """
    target = urlsplit(PROXY_URL)
    selected = []
    for index, cookie in enumerate(cookies):
        if not isinstance(cookie, dict):
            continue
        domain = cookie.get("domain")
        if not isinstance(domain, str) or domain.lower() not in {
                "amap.com", ".amap.com", "wb.amap.com", ".wb.amap.com"}:
            continue
        domain = domain.lower()
        host_only = cookie.get("hostOnly", not domain.startswith("."))
        if type(host_only) is not bool:
            continue
        domain = domain.lstrip(".")
        host = target.hostname or ""
        if ((host_only and host != domain) or
                (not host_only and host != domain and not host.endswith("." + domain))):
            continue
        path = cookie.get("path")
        if not isinstance(path, str) or not path.startswith("/") or any(ord(c) < 32 for c in path):
            continue
        if not (target.path == path or (target.path.startswith(path) and
                (path.endswith("/") or target.path[len(path):].startswith("/")))):
            continue
        secure = cookie.get("secure", False)
        if type(secure) is not bool or (secure and target.scheme != "https"):
            continue
        expires = cookie.get("expires", -1)
        if (type(expires) not in (int, float) or not -1 <= expires <= 253402300799
                or not math.isfinite(expires)):
            continue
        if expires != -1 and expires <= clock:
            continue
        name, value = cookie.get("name"), cookie.get("value")
        if not isinstance(name, str) or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,128}", name):
            continue
        if (not isinstance(value, str) or len(value) > 8192 or
                any(ord(c) < 33 or ord(c) > 126 or c in '";,' + chr(92) for c in value)):
            continue
        selected.append((-len(path), index, name + "=" + value))
    header = "; ".join(item[2] for item in sorted(selected))
    if len(header) > 64 * 1024:
        raise AmapError("高德登录会话超出读取限制。")
    return header


def _execution_metadata(data, context, authenticated):
    act_data = data.get("actData")
    common = act_data.get("common") if isinstance(act_data, dict) else None
    rounds = common.get("roundList") if isinstance(common, dict) else None
    first_round = rounds[0] if isinstance(rounds, list) and rounds and isinstance(rounds[0], dict) else {}
    steps = first_round.get("stepList")
    first_step = steps[0] if isinstance(steps, list) and steps and isinstance(steps[0], dict) else {}
    material = data.get("actMaterial")
    config = material.get("ugc_comment_task") if isinstance(material, dict) else None
    user_status, act_status = _number(data.get("userActStatus")), _number(data.get("actStatus"))
    task_id = _identifier(first_step.get("task_id"))
    round_id = _identifier(first_round.get("roundId"))
    # The official frontend permits an absent field; explicit invalid states stay blocked.
    activity_allows_claim = "actStatus" not in data or act_status in (1, 2)
    can_claim = bool(authenticated and data.get("isLogin") is True and user_status == 3
                     and activity_allows_claim and task_id and round_id)
    return {"activity_id": context["act_id"], "scene": context["scene"],
            "round_id": round_id, "parent_task_id": task_id,
            "user_act_status": user_status, "act_status": act_status,
            "act_recv": _number(config.get("actRecv")) if isinstance(config, dict) else None,
            "authenticated": bool(authenticated and data.get("isLogin") is True),
            "can_claim_parent": can_claim}


def normalize_activity(data):
    """Normalize official UGC activity state without inventing Daren progress."""
    logged_in = data.get("isLogin") is True
    act_data = data.get("actData")
    common = act_data.get("common") if isinstance(act_data, dict) else None
    rounds = common.get("roundList") if isinstance(common, dict) else None
    available = logged_in and isinstance(rounds, list)
    material = data.get("actMaterial")
    config = material.get("ugc_comment_task") if isinstance(material, dict) else None
    task_name = _text(config.get("act_name"), 160) if isinstance(config, dict) else ""
    tasks = []
    for group in rounds[:100] if available else []:
        if not isinstance(group, dict) or not isinstance(group.get("stepList"), list):
            continue
        for step in group["stepList"][:100]:
            if not isinstance(step, dict) or len(tasks) >= 200:
                continue
            current, total = _number(step.get("finishedNum")), _number(step.get("totalNeedNum"))
            has_progress = current is not None and total is not None
            completed = (_number(step.get("status")) in (1, 2)
                         or (has_progress and total > 0 and current >= total))
            tasks.append({
                "title": _text(step.get("stepName")) or _text(group.get("roundName")) or "活动任务",
                "progress": {"current": current, "total": total} if has_progress else None,
                "status": ("官方显示已完成" if completed
                           else "进行中" if has_progress and total > 0 else "状态未知"),
                "source": "official_ugc_activity", "can_execute": False,
                "reason": "来自官方写评活动的个人任务进度；该活动的执行方式尚未核验。",
            })
    return {
        "name": _text(data.get("actName")), "task_name": task_name,
        "observed_at": now(),
        "source": "official_http_snapshot", "credential_mode": "anonymous",
        "is_login": logged_in, "task_data_available": available, "tasks": tasks,
        "start_time": _date_text(data.get("actStartTime")),
        "end_time": _date_text(data.get("actEndTime")),
        "stale": False, "error": "",
    }


class ActivityClient:
    def __init__(self, *, transport=None, clock=None):
        self.transport = transport
        self.clock = clock or time.time

    def _request(self, url, method, logical, cookie_header=""):
        # Neither caller-controlled URLs nor HTTP redirects may receive identity.
        if (url, method) not in {(INDEX_URL, "get"), (BONUS_URL, "get"), (REWARD_URL, "post")}:
            raise AmapError("不支持该高德活动请求。")
        params = {"aoscommon": "1", "callback": CALLBACK, "urlname": url,
                  "param": json.dumps(logical, separators=(",", ":")), "method": method}
        headers = {"Cookie": cookie_header} if cookie_header else {}
        try:
            with httpx.Client(timeout=20, follow_redirects=False, trust_env=False, transport=self.transport) as client:
                # Published JSONP: HTTP GET carries the logical method in query.
                with client.stream("GET", PROXY_URL, params=params, headers=headers) as response:
                    if response.status_code != 200:
                        raise AmapError("官方活动服务暂时不可用。")
                    raw = bytearray()
                    for chunk in response.iter_bytes():
                        raw.extend(chunk)
                        if len(raw) > MAX_RESPONSE_BYTES:
                            raise AmapError("官方活动响应超出读取限制。")
            text = raw.decode("utf-8-sig").strip()
            match = re.fullmatch(re.escape(CALLBACK) + r"\s*\((.*)\)\s*;?", text, re.S)
            if not match:
                raise AmapError("官方活动响应格式不匹配。")
            payload = json.loads(match[1])
            if isinstance(payload, dict) and isinstance(payload.get("content"), str):
                payload = json.loads(payload["content"])
            if not isinstance(payload, dict) or _number(payload.get("code")) is None:
                raise AmapError("官方活动响应格式不匹配。")
            return payload
        except AmapError:
            raise
        except (httpx.HTTPError, ValueError, UnicodeError, RecursionError):
            raise AmapError("读取官方活动失败，请稍后重试。") from None

    def _session(self, identity, *, require_cookie=False):
        uid, cookies = _identity(identity)
        header = _cookie_header(cookies, self.clock())
        if require_cookie and not header:
            raise AmapError("当前登录会话未授权高德活动域，请重新登录后核验。")
        return uid, header

    def read(self, context, identity=None):
        """Read public metadata, optionally attempting scoped UGC authentication."""
        context = validate_context(context)
        uid, header = self._session(identity) if identity is not None else ("", "")
        logical = [{"ts": int(self.clock() * 1000), "sign": 1}, {"uid": uid},
                   {"act_id": context["act_id"]}, {"act_type": "act_detail_v2"},
                   {"models": ""}, {"scene": context["scene"]}]
        payload = self._request(INDEX_URL, "get", logical, header)
        if _number(payload.get("code")) != 1:
            raise AmapError("官方活动查询未成功，未更新任务进度。")
        if not isinstance(payload.get("data"), dict):
            raise AmapError("官方活动未返回可用资料。")
        data = payload["data"]
        if (("actId" in data and str(data["actId"]) != context["act_id"])
                or ("actType" in data and data["actType"] != "act_detail_v2")):
            raise AmapError("官方返回的活动与所选入口不匹配。")
        result = normalize_activity(data)
        if identity is not None:
            result["credential_mode"] = "authenticated"
            if not header:
                # A uid parameter alone is not proof that this website session
                # authenticated to the separate UGC service.
                result.update(is_login=False, task_data_available=False, tasks=[])
            result["_execution"] = _execution_metadata(data, context, bool(header))
        return result

    def bonus_records(self, context, identity):
        """Internal received-reward snapshot; not a public state response."""
        context = validate_context(context)
        uid, header = self._session(identity, require_cookie=True)
        # tid is app info, never uid. The official loader uses empty when absent.
        tid = _identifier(identity.get("tid"))
        logical = [{"uid": uid}, {"tid": tid, "sign": 1},
                   {"act_id": context["act_id"]}, {"scene": context["scene"]}]
        payload = self._request(BONUS_URL, "get", logical, header)
        if _number(payload.get("code")) != 1:
            raise AmapError("官方奖励记录查询未成功，未确认领取结果。")
        data = payload.get("data")
        rows = data.get("bonusList") if isinstance(data, dict) else None
        if not isinstance(rows, list) or len(rows) > MAX_REWARD_RECORDS:
            raise AmapError("官方奖励记录格式无效或超出读取限制。")
        records = []
        for item in rows:
            if not isinstance(item, dict):
                raise AmapError("官方奖励记录格式无效。")
            records.append({"record_id": _identifier(item.get("record_id_str")),
                            "award_id": _identifier(item.get("bonus_id_str")),
                            "name": _text(item.get("name")),
                            "reward_time": _number(item.get("rewardTime")),
                            "bonus_type": _number(item.get("bonusType"))})
        return {"records": records, "record_ids": {item["record_id"] for item in records if item["record_id"]}}

    def claim_parent(self, context, identity, task_id):
        """Send one parent claim; code 1 means accepted, never verified receipt.

        The caller must use a fresh authenticated read's can_claim_parent gate
        and confirm the outcome through a fresh index and bonus-record read.
        """
        context = validate_context(context)
        uid, header = self._session(identity, require_cookie=True)
        task_id = _identifier(task_id)
        if not task_id:
            raise AmapError("官方父任务标识无效，未发送领取请求。")
        logical = [{"act_id": context["act_id"], "sign": 1}, {"scene": context["scene"]},
                   {"task_id": task_id, "sign": 1}, {"task_type": "parent"},
                   {"tier": 1}, {"uid": uid}]
        payload = self._request(REWARD_URL, "post", logical, header)
        code = _number(payload.get("code"))
        reason = {1: "accepted", 1323: "already_claimed", 1336: "incomplete",
                  1302: "task_missing", 1322: "activity_ended", 1334: "activity_expired",
                  14: "login_required", 155: "ineligible", 171: "different_device",
                  232: "different_device"}.get(code, "business_error")
        return {"accepted": code == 1, "code": code, "reason": reason}
