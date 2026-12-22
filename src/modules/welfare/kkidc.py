"""白嫖服务器（kkidc）每日签到 + 积分记录查询。

移植自《白嫖服务器_签到.py》：登录后 Cookie（含 token 或 PHPSESSID）以
`kk_token` 多行保存。签到与积分查询都走站点自己的 proxy_curl 转发接口。
脚本原本没有广告相关逻辑。
"""
from __future__ import annotations

import json

import requests

NAME = "白嫖服务器"
GROUP = "签到"
DESCRIPTION = "kkidc 每日签到（proxy_curl 转发 /points/fronend/sign-in）并读取积分记录。"
ADS_REMOVED: list[str] = []
NOTES = ["每个账号一行 Cookie，可写成「备注#Cookie」；Cookie 需包含 token 或 PHPSESSID。"]

FIELDS = [
    {
        "key": "cookies",
        "label": "Cookie（每行一个账号）",
        "type": "textarea",
        "secret": True,
        "default": "",
        "placeholder": "token=...; PHPSESSID=...",
        "help": "留空保存表示保持已保存的内容不变。",
    },
]
DEFAULTS = {field["key"]: field.get("default", "") for field in FIELDS}

API = "https://my.kkidc.com/proxy_curl/curl.html"
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36 Edg/133.0.0.0"),
    "Accept-Encoding": "gzip, deflate, br, zstd",
    "sec-ch-ua-platform": '"Android"',
    "x-csrf-token": "47814b88fe41cc9e0128e87c65d9818e40e36842",
    "sec-ch-ua": '"Android WebView";v="141", "Not?A_Brand";v="8", "Chromium";v="141"',
    "sec-ch-ua-mobile": "?1",
    "x-requested-with": "XMLHttpRequest",
    "origin": "https://my.kkidc.com",
    "sec-fetch-site": "same-origin",
    "sec-fetch-mode": "cors",
    "sec-fetch-dest": "empty",
    "referer": "https://my.kkidc.com/points/index.html",
    "accept-language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7",
    "priority": "u=1, i",
}


def parse_accounts(raw: str) -> list[tuple[str, str]]:
    accounts = []
    for index, line in enumerate(str(raw or "").splitlines(), 1):
        text = line.strip()
        if not text:
            continue
        if "#" in text:
            name, cookie = text.split("#", 1)
            name, cookie = name.strip(), cookie.strip()
        else:
            name, cookie = f"账号{index}", text
        if cookie:
            accounts.append((name or f"账号{index}", cookie))
    return accounts


def _post(cookie: str, payload: dict) -> dict:
    headers = {**HEADERS, "Cookie": cookie}
    response = requests.post(API, data=payload, headers=headers, timeout=20)
    response.raise_for_status()
    data = response.json()
    return data if isinstance(data, dict) else {}


def _sign(cookie: str) -> str:
    data = _post(cookie, {"url": "/points/fronend/sign-in", "method": "POST", "params": ""})
    return str(data.get("msg") or data.get("message") or ("签到成功" if data.get("code") == 0 else "签到状态未知"))


def _records(cookie: str) -> dict:
    return _post(cookie, {
        "url": "/points/fronend/get-score-records",
        "method": "GET",
        "params": json.dumps({"page": 1, "size": 10, "opt_type": 1}, separators=(",", ":")),
    })


def _login_expired(data: dict) -> bool:
    msg = str(data.get("msg") or data.get("message") or "")
    url = str(data.get("url") or "")
    return ("/passport/login" in url or "登录" in msg
            and any(word in msg for word in ("超时", "重新登录", "未登录")))


def verify_cookie(cookie: str) -> tuple[bool, str]:
    """调积分记录接口确认 Cookie 登录态；未登录时接口仍返回 code=0，需要看 msg / data。"""
    cookie = str(cookie or "").strip()
    if not cookie:
        return False, ""
    try:
        data = _records(cookie)
    except Exception:  # noqa: BLE001
        return False, ""
    if not isinstance(data, dict) or _login_expired(data):
        return False, ""
    if data.get("code") != 0 or not isinstance(data.get("data"), dict):
        return False, ""
    return True, ""


def _summarize_records(data: dict) -> dict:
    if not isinstance(data, dict):
        return {"ok": False, "score": None, "records": [], "error": "积分查询返回格式异常"}
    if data.get("code") != 0 or _login_expired(data):
        return {"ok": False, "score": None, "records": [],
                "error": str(data.get("msg") or data.get("message") or "积分查询失败")}
    body = data.get("data")
    rows = (body.get("list") or []) if isinstance(body, dict) else []
    records = []
    for item in rows[:10]:
        records.append({
            "remark": str(item.get("detail_remark") or ""),
            "value": item.get("score_value"),
            "time": str(item.get("create_time") or "").replace("T", " ").split("+")[0],
        })
    score = rows[0].get("new_score") if rows else None
    return {"ok": True, "score": score, "records": records, "error": ""}


def run(config: dict, log) -> dict:
    accounts = parse_accounts(config.get("cookies", ""))
    if not accounts:
        return {"ok": False, "summary": "未配置 Cookie", "error": "请先在配置中填写 kkidc 的 Cookie（每行一个）", "accounts": []}
    log(f"共 {len(accounts)} 个账号")
    results = []
    for name, cookie in accounts:
        log(f"[{name}] 开始签到")
        try:
            sign_msg = _sign(cookie)
            log(f"[{name}] 签到结果：{sign_msg}")
            record = _summarize_records(_records(cookie))
            if record["ok"]:
                log(f"[{name}] 我的积分：{record['score']}")
            else:
                log(f"[{name}] {record['error']}")
            results.append({"name": name, "sign_msg": sign_msg, "score": record["score"],
                            "records": record["records"], "error": record["error"]})
        except Exception as exc:  # noqa: BLE001
            log(f"[{name}] 请求失败：{exc}")
            results.append({"name": name, "sign_msg": "请求失败", "score": None, "records": [], "error": str(exc)})
    ok_count = sum(1 for row in results if not row.get("error"))
    summary = f"{ok_count}/{len(results)} 个账号完成"
    return {"ok": ok_count > 0, "summary": summary, "accounts": results}


def status(config: dict, log) -> dict:
    accounts = parse_accounts(config.get("cookies", ""))
    if not accounts:
        raise ValueError("未配置 Cookie")
    rows = []
    for name, cookie in accounts:
        data = _summarize_records(_records(cookie))
        log(f"[{name}] " + (f"积分 {data['score']}" if data["ok"] else data["error"]))
        rows.append({"name": name, "score": data["score"], "records": data["records"], "error": data["error"]})
    return {"accounts": rows}