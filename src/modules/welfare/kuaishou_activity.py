"""用户已有快手 App 活动会话的独立只读查询，不参与网页登录或任务上报。"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re

import httpx

_BASIC_INFO = {
    "kuaishou": "https://encourage.kuaishou.com/rest/wd/encourage/account/basicInfo",
    "nebula": "https://nebula.kuaishou.com/rest/n/nebula/activity/earn/overview/basicInfo",
}
_VARIANTS = {"KUAISHOU": "kuaishou", "NEBULA": "nebula"}
_LABELS = {"kuaishou": "快手普通版", "nebula": "快手极速版"}
_COOKIE_NAME = re.compile(r"[A-Za-z0-9_.-]+")
_UID = re.compile(r"[1-9][0-9]{0,31}")


class ActivityError(Exception):
    """Only fixed public messages; upstream bodies and credentials stay private."""


def _user_id(value) -> str:
    return str(value) if type(value) in (str, int) and _UID.fullmatch(str(value)) else ""


def parse_app_accounts(raw: str) -> list[dict]:
    if raw is None or raw == "":
        return []
    if not isinstance(raw, str):
        raise ActivityError("App 活动会话格式无效，请填写备注#Cookie，每行一个账号")
    accounts, seen = [], set()
    for line in raw.split("\n"):
        line = line.removesuffix("\r")
        if not line.strip():
            continue
        if any(ord(char) < 32 or ord(char) == 127 for char in line):
            raise ActivityError("App 活动会话包含无效控制字符")
        line = line.strip()
        if line.count("#") > 1:
            raise ActivityError("App 活动会话仅支持备注#Cookie，请去掉脚本的额外字段")
        name, separator, cookie = line.partition("#")
        if not separator:
            cookie, name = name, ""
        cookie = cookie.strip()
        if not cookie or any(ord(char) < 32 or ord(char) > 126 for char in cookie):
            raise ActivityError("App 活动会话包含无效 Cookie 字符")
        values = {}
        for part in cookie.split(";"):
            if not part.strip():
                continue
            key, equals, value = part.strip().partition("=")
            if (not equals or not _COOKIE_NAME.fullmatch(key) or not value
                    or key in values):
                raise ActivityError("App 活动会话的 Cookie 字段无效或重复")
            values[key] = value
        uid = _user_id(values.get("userId"))
        variant = _VARIANTS.get(values.get("kpn", "").upper())
        if not uid or not values.get("kuaishou.api_st") or not variant:
            raise ActivityError("App 活动会话需含有效 userId、kuaishou.api_st 和 kpn（KUAISHOU 或 NEBULA）")
        account_key = variant, uid
        if account_key in seen:
            raise ActivityError("App 活动会话存在同版本重复账号，请每个账号只保留一行")
        seen.add(account_key)
        name = "".join(char for char in name.strip() if ord(char) >= 32)[:80]
        accounts.append({"name": name or _LABELS[variant] + "账号" + uid[-4:],
                         "user_id": uid, "variant": variant, "cookie": cookie})
    return accounts


def _amount(value, *, coin: bool):
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ActivityError("活动余额字段缺失或无效，未将未知余额记为零")
    text = str(value)
    if len(text) > 64:
        raise ActivityError("活动余额字段缺失或无效，未将未知余额记为零")
    try:
        amount = Decimal(text)
    except InvalidOperation:
        raise ActivityError("活动余额字段缺失或无效，未将未知余额记为零") from None
    if (not amount.is_finite() or amount < 0 or amount.adjusted() > 18
            or amount.as_tuple().exponent < -8
            or (coin and amount != amount.to_integral_value())):
        raise ActivityError("活动余额字段缺失或无效，未将未知余额记为零")
    return int(amount) if coin else format(amount, "f")


def query_account(account: dict, transport=None) -> dict:
    # Revalidate before constructing a request. Host and endpoint are fixed.
    if not isinstance(account, dict):
        raise ActivityError("App 活动账号无效")
    checked = parse_app_accounts(account.get("cookie", ""))
    if (len(checked) != 1 or checked[0]["variant"] != account.get("variant")
            or checked[0]["user_id"] != account.get("user_id")):
        raise ActivityError("App 活动会话与所选账号不一致")
    variant = checked[0]["variant"]
    try:
        with httpx.Client(transport=transport, timeout=httpx.Timeout(8, connect=8),
                          follow_redirects=False, trust_env=False) as client:
            response = client.get(_BASIC_INFO[variant], headers={
                "User-Agent": "kwai-android aegon/3.56.0",
                "Accept": "application/json", "Cookie": checked[0]["cookie"],
            })
    except httpx.HTTPError:
        raise ActivityError("App 活动余额查询网络异常，本次未取得查询结果") from None
    status = response.status_code
    if status != 200:
        raise ActivityError(f"App 活动余额查询未完成（HTTP {status}），已停止本次查询")
    try:
        body = response.json(parse_float=Decimal)
    except (ValueError, UnicodeError):
        raise ActivityError("App 活动余额查询返回无效 JSON（HTTP 200）") from None
    if not isinstance(body, dict):
        raise ActivityError("App 活动余额响应结构无效（HTTP 200）")
    code = body.get("result")
    if type(code) in (str, int) and str(code) == "50":
        raise ActivityError("App 活动余额查询被官方请求校验拒绝（HTTP 200，业务码 50），已停止本次查询")
    if type(code) not in (str, int) or str(code) != "1":
        detail = f"，业务码 {code}" if type(code) is int and 0 <= code <= 999999999 else ""
        raise ActivityError(f"App 活动余额查询未获确认（HTTP 200{detail}）")
    data = body.get("data")
    if not isinstance(data, dict):
        raise ActivityError("App 活动余额响应缺少有效数据（HTTP 200）")
    user = data.get("userData")
    identity_verified = False
    if isinstance(user, dict) and "userId" in user:
        uid = _user_id(user["userId"])
        if not uid or uid != checked[0]["user_id"]:
            raise ActivityError("App 活动余额返回的账号身份与所选账号不一致")
        identity_verified = True
    coin_key, cash_key = (("coinAmount", "cashAmountDisplay") if variant == "kuaishou"
                          else ("totalCoin", "allCash"))
    wallet = {"coin": _amount(data.get(coin_key), coin=True),
              "cash": _amount(data.get(cash_key), coin=False)}
    return {"wallet": wallet, "balance_observed": True,
            "identity_verified": identity_verified, "variant_label": _LABELS[variant]}
