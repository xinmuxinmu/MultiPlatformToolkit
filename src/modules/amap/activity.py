"""Read the official UGC activity through its published browser JSONP adapter."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import re
import time

import httpx

PROXY_URL = "https://wb.amap.com/channel.php"
INDEX_URL = "https://sns.amap.com/ws/activity/promotion/general/info"
CALLBACK = "_aosJsonpRequest1"
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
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


def normalize_activity(data):
    """Keep activity metadata separate from the unverified Daren task center."""
    logged_in = data.get("isLogin") is True
    act_data = data.get("actData")
    common = act_data.get("common") if isinstance(act_data, dict) else None
    rounds = common.get("roundList") if isinstance(common, dict) else None
    available = logged_in and isinstance(rounds, list)
    tasks = []
    for group in rounds[:100] if available else []:
        if not isinstance(group, dict) or not isinstance(group.get("stepList"), list):
            continue
        for step in group["stepList"][:100]:
            if not isinstance(step, dict) or len(tasks) >= 200:
                continue
            current, total = _number(step.get("finishedNum")), _number(step.get("totalNeedNum"))
            tasks.append({
                "title": _text(step.get("stepName")) or _text(group.get("roundName")) or "活动任务",
                "progress": {"current": current, "total": total} if current is not None and total is not None else None,
                "status": "官方显示已完成" if _number(step.get("status")) in (1, 2) else "状态未知",
                "source": "official_ugc_activity", "can_execute": False,
                "reason": "该活动的执行方式尚未核验；不计入高德达人任务。",
            })
    return {
        "name": _text(data.get("actName")), "observed_at": now(),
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

    def read(self, context):
        context = validate_context(context)
        logical = [{"ts": int(self.clock() * 1000), "sign": 1}, {"uid": ""},
                   {"act_id": context["act_id"]}, {"act_type": "act_detail_v2"},
                   {"models": ""}, {"scene": context["scene"]}]
        params = {"aoscommon": "1", "callback": CALLBACK, "urlname": INDEX_URL,
                  "param": json.dumps(logical, separators=(",", ":")), "method": "get"}
        try:
            with httpx.Client(timeout=20, follow_redirects=False, trust_env=False, transport=self.transport) as client:
                with client.stream("GET", PROXY_URL, params=params) as response:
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
            if not isinstance(payload, dict) or type(payload.get("code")) not in (str, int) or str(payload["code"]) != "1":
                raise AmapError("官方活动查询未成功，未更新任务进度。")
            if not isinstance(payload.get("data"), dict):
                raise AmapError("官方活动未返回可用资料。")
            data = payload["data"]
            if (("actId" in data and str(data["actId"]) != context["act_id"])
                    or ("actType" in data and data["actType"] != "act_detail_v2")):
                raise AmapError("官方返回的活动与导入入口不匹配。")
            return normalize_activity(data)
        except AmapError:
            raise
        except (httpx.HTTPError, ValueError, UnicodeError, RecursionError):
            raise AmapError("读取官方活动失败，请稍后重试。") from None
