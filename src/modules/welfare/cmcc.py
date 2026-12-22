"""中国移动 App 每日签到 + 累计/连签奖励领取。

移植自《移动签到脚本 cmcc_checkin.py》：
GET /qwhdsso/login 取 sid → POST appTokenLogin（jwt 续期优先，失败回落 app_token）
→ 活动页取会话令牌 → markstatus 查状态 → domark 签到 → taskAward 领奖。
无广告逻辑。
"""
from __future__ import annotations

import json
import random
import re
import ssl
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter

from . import core

NAME = "中国移动"
GROUP = "签到"
DESCRIPTION = "中国移动 App「签到领流量」每日签到，并领取累计 / 连签奖励。"
ADS_REMOVED: list[str] = []
NOTES = [
    "app_token、provinceCode、cityCode 需从中国移动 App 抓包 appTokenLogin 请求体照抄。",
    "jwt 会缓存在本机，长期有效；只有同时出现「jwt 续期失败」和「登录失败」才需要重新抓包。",
]

FIELDS = [
    {"key": "app_token", "label": "app_token（抓包获取）", "type": "textarea", "secret": True, "default": "",
     "placeholder": "POST wx.10086.cn/qwhdsso/appTokenLogin 请求体里的 token"},
    {"key": "phone", "label": "手机号", "type": "text", "secret": True, "default": ""},
    {"key": "province_code", "label": "provinceCode", "type": "text", "default": "731",
     "help": "照抄抓包请求体，例如湖南 731、浙江 571。"},
    {"key": "city_code", "label": "cityCode", "type": "text", "default": "0731",
     "help": "照抄抓包请求体，例如长沙 0731、嘉兴 0573。"},
    {"key": "claim_enable", "label": "签到后领取累计/连签奖励", "type": "bool", "default": True},
    {"key": "carrier_operator", "label": "carrierOperator", "type": "text", "default": "002"},
    {"key": "app_version_code", "label": "appVersionCode", "type": "text", "default": "12.5.2"},
    {"key": "activity_id", "label": "活动 ID", "type": "text", "default": "1021122301"},
    {"key": "channel_id", "label": "渠道 ID", "type": "text", "default": "P00000109876"},
]
DEFAULTS = {field["key"]: field.get("default", "") for field in FIELDS}

BASE = "https://wx.10086.cn"
SSO_LOGIN = BASE + "/qwhdsso/login"
API_MARK = BASE + "/qwhdhub/api/mark"

USER_AGENT = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) "
              "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148/wkwebview "
              "leadeon/12.5.2/CMCCIT")


class LegacyTLSAdapter(HTTPAdapter):
    """wx.10086.cn 只接受老式 TLS 套件，Python 默认套件会被拒。"""

    def init_poolmanager(self, *args, **kwargs):
        ctx = ssl.create_default_context()
        ctx.set_ciphers("DEFAULT@SECLEVEL=1")
        kwargs["ssl_context"] = ctx
        return super().init_poolmanager(*args, **kwargs)


def act_url(cfg: dict) -> str:
    return f"{BASE}/qwhdhub/qwhdmark/{cfg.get('activity_id')}?channelId={cfg.get('channel_id')}"


def validate(cfg: dict) -> str | None:
    token = str(cfg.get("app_token") or "").strip()
    phone = str(cfg.get("phone") or "").strip()
    if not token:
        return "缺少 app_token：请填写抓包得到的 token"
    if not phone or not re.fullmatch(r"1\d{10}", phone):
        return "缺少合法手机号（11 位）"
    return None


def jwt_cache_path(phone: str) -> Path:
    return core.HOME / f".cmcc_jwt_cache_{phone[-4:]}.json"


def load_jwt_cache(phone: str) -> tuple[str, float] | None:
    try:
        data = json.loads(jwt_cache_path(phone).read_text("utf-8"))
        if data.get("phone") != phone:
            return None
        if time.time() - data.get("saved_at", 0) < 30 * 86400 and data.get("jwt"):
            return data["jwt"], data.get("first_seen") or data.get("saved_at", time.time())
    except Exception:
        pass
    return None


def save_jwt_cache(phone: str, jwt: str) -> None:
    if not jwt:
        return
    try:
        path = jwt_cache_path(phone)
        first_seen = time.time()
        try:
            old = json.loads(path.read_text("utf-8"))
            if old.get("phone") == phone and old.get("first_seen"):
                first_seen = old["first_seen"]
        except Exception:
            pass
        path.write_text(json.dumps({"jwt": jwt, "phone": phone, "first_seen": first_seen, "saved_at": time.time()}),
                        "utf-8")
    except Exception:
        pass


def exchange_session(cfg: dict, log):
    """换取活动会话，返回 (session, referer)。优先用缓存 jwt，失效再用 app_token。"""
    s = requests.Session()
    s.trust_env = False
    s.mount("https://", LegacyTLSAdapter())
    s.headers.update({"user-agent": USER_AGENT, "accept-language": "zh-CN,zh-Hans;q=0.9"})
    url = act_url(cfg)
    r = s.get(SSO_LOGIN, params={"dlwmh": "true", "actUrl": url}, timeout=30)
    r.raise_for_status()
    m = re.search(r"loginPath\s*=\s*'([^']+)'", r.text)
    if not m:
        raise RuntimeError("登录页未返回 sid，SSO 入口可能已变更")
    login_url = BASE + "/qwhdsso" + m.group(1)
    phone = str(cfg.get("phone") or "").strip()
    base_body = {
        "provinceCode": str(cfg.get("province_code") or ""),
        "cityCode": str(cfg.get("city_code") or ""),
        "userCheckId": format(int(phone), "x"),
        "carrierOperator": str(cfg.get("carrier_operator") or "002"),
        "appVersionCode": str(cfg.get("app_version_code") or "12.5.2"),
        "took": random.randint(120, 900),
    }
    resp = None
    cached = load_jwt_cache(phone)
    if cached:
        jwt_str, first_seen = cached
        r = s.post(login_url, json={**base_body, "jwtToken": jwt_str, "token": ""}, timeout=30)
        try:
            cand = r.json()
        except ValueError:
            cand = {}
        if cand.get("code") == "SUCCESS":
            resp = cand
            log(f"jwt 续期成功，凭证链已 {(time.time() - first_seen) / 86400:.1f} 天")
        else:
            log(f"jwt 续期失败({cand.get('msg')})，回落 app_token 引导")
    if resp is None:
        r = s.post(login_url, json={**base_body, "jwtToken": None, "token": str(cfg.get("app_token") or "").strip()},
                   timeout=30)
        resp = r.json()
        if resp.get("code") != "SUCCESS":
            raise RuntimeError(f"appTokenLogin 失败: {resp.get('code')} {resp.get('msg')} —— 通常是 app_token 过期，请重新抓包更新凭证")
    data = resp["data"]
    save_jwt_cache(phone, data.get("jwt"))
    url = data["url"]
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != "wx.10086.cn":
        raise ValueError(f"活动页 URL 不在白名单: {url!r}")
    r = s.get(url, timeout=30, allow_redirects=False)
    r.raise_for_status()
    if not any(n.endswith("SESSION_TOKEN") for n in s.cookies.keys()):
        raise RuntimeError("未取得活动会话令牌，会话兑换失败")
    return s, url


def api_headers(referer: str) -> dict:
    return {
        "accept": "*/*",
        "content-type": "application/json;charset=UTF-8",
        "origin": BASE,
        "referer": referer,
        "login-check": "1",
        "x-requested-with": "XMLHttpRequest",
    }


def query_markstatus(s: requests.Session, referer: str) -> dict:
    r = s.post(f"{API_MARK}/mark31/markstatus", json={}, headers=api_headers(referer), timeout=30)
    r.raise_for_status()
    resp = r.json()
    if resp.get("code") != "SUCCESS":
        raise PermissionError(f"markstatus 失败: {resp.get('code')} {resp.get('msg')}")
    return resp.get("data") or {}


def do_mark(s: requests.Session, referer: str, date: str) -> dict:
    r = s.post(f"{API_MARK}/mark31/domark", json={"date": date}, headers=api_headers(referer), timeout=30)
    r.raise_for_status()
    return r.json()


def claim_awards(s: requests.Session, referer: str, status_data: dict) -> list[str]:
    results = []
    for task in status_data.get("taskAwardChance") or []:
        tid = task.get("id")
        if not tid:
            continue
        resp = s.post(f"{API_MARK}/mark31/taskAward/{tid}", json={}, headers=api_headers(referer), timeout=30).json()
        data = resp.get("data") or {}
        if isinstance(data, dict) and data.get("prizeName"):
            results.append(f"任务{tid} 领到: {data['prizeName']}")
        else:
            results.append(f"任务{tid}: {resp.get('status') or resp.get('code')} {resp.get('msg')}")
        time.sleep(random.uniform(1, 2))
    return results


def _parse_status(status_data: dict, today: str) -> dict:
    userinfo = status_data.get("userinfo") or {}
    acc = userinfo.get("accumulateTimes", "?")
    signed_today = any(d.get("date") == today and d.get("status") == "1"
                       for d in status_data.get("markstatus") or [])
    chances = [{"id": t.get("id"), "num": t.get("num")} for t in (status_data.get("taskAwardChance") or [])
               if isinstance(t, dict) and t.get("id")]
    return {"accumulated": acc, "signed_today": signed_today, "chances": chances}


def run(config: dict, log) -> dict:
    err = validate(config)
    if err:
        return {"ok": False, "summary": "配置不完整", "error": err}
    today = datetime.now().strftime("%Y%m%d")
    phone = str(config.get("phone") or "").strip()
    log("换取活动会话…")
    s, referer = exchange_session(config, log)
    status_data = query_markstatus(s, referer)
    parsed = _parse_status(status_data, today)
    acc = parsed["accumulated"]
    log(f"当前累计签到 {acc} 天，今日{'已签' if parsed['signed_today'] else '未签'}")
    lines: list[str] = []
    sign_ok = True
    if parsed["signed_today"]:
        lines.append(f"今日已签到（累计 {acc} 天），无需操作")
    else:
        result = do_mark(s, referer, today)
        code, msg, status = result.get("code"), result.get("msg", ""), result.get("status", "")
        if code == "SUCCESS" or "已签" in msg or status == "HAVE_MARKED":
            prize = (result.get("data") or {}).get("markPrize") or {}
            try:
                acc = (query_markstatus(s, referer).get("userinfo") or {}).get("accumulateTimes", acc)
            except Exception:
                pass
            lines.append(f"签到成功！累计 {acc} 天" if status != "HAVE_MARKED" else f"今日已签到过，累计 {acc} 天")
            if prize.get("name"):
                lines.append(f"获得奖品: {prize.get('name')} {prize.get('prizeValue') or ''}")
        else:
            sign_ok = False
            lines.append(f"签到失败: {code} / {status} / {msg}")
    for line in lines:
        log(line)
    awards: list[str] = []
    if sign_ok and config.get("claim_enable", True):
        try:
            latest = query_markstatus(s, referer)
            if latest.get("taskAwardChance"):
                awards = claim_awards(s, referer, latest)
                for line in awards:
                    log(f"[领奖] {line}")
            else:
                log("[领奖] 当前无可领取的累计/连签奖励")
        except Exception as exc:  # noqa: BLE001
            log(f"[领奖] 尝试失败: {exc}")
    state = {"accumulated": acc, "signed_today": True if sign_ok else parsed["signed_today"],
             "phone_tail": phone[-4:], "awards": awards, "message": "；".join(lines)}
    return {"ok": sign_ok, "summary": "；".join(lines), "error": "" if sign_ok else lines[-1], **state}


def status(config: dict, log) -> dict:
    err = validate(config)
    if err:
        raise ValueError(err)
    today = datetime.now().strftime("%Y%m%d")
    s, referer = exchange_session(config, log)
    parsed = _parse_status(query_markstatus(s, referer), today)
    log(f"累计签到 {parsed['accumulated']} 天，今日{'已签' if parsed['signed_today'] else '未签'}，可领奖励 {len(parsed['chances'])} 项")
    return {"accumulated": parsed["accumulated"], "signed_today": parsed["signed_today"],
            "chances": parsed["chances"], "phone_tail": str(config.get("phone") or "")[-4:]}