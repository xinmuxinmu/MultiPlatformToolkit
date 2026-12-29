"""金蛋普通签到的 HTTP 契约，不游玩、不看广告、不消费免费次数。

官方 app.612228f7.js 的普通按钮使用 type=1、ad=null。日期判断沿用
前端的 UTC 日桶；Status(st=0) 独立核对 coinCnt 和未开局状态。
核对实际金币配置，不能用 rewardId 冒充 giftPlatType。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
from pathlib import Path
import re
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse


_ORIGIN = "https://apigame.y.qq.com"
_APP_ID = "30000038"
_REFERER = "https://game.y.qq.com/tmegames/goldeggs_qm/index.html"
_SESSION = "/minigame/open/v1/quickSession"
_API = "/game_zjd.Api/"
_CFG = {"verReward": 0, "ver": 0, "verSkin": 0}
# This is the frontend's isCoin(giftPlatType), not a reward-ID allowlist.
_COIN_TYPES = frozenset((2429, 2446, 2447, 2448))
_UA = ("Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/120.0 Mobile Safari/537.36 "
       "QQJSSDK/1.3 /ANDROIDQQMUSIC/11050108 QQMusic/11.5.1.8 H5/1")


class GoldenEggError(Exception):
    """Only safe diagnostics; changed means a submitted write may have applied."""

    def __init__(self, message, *, changed=False, readback=None,
                 error_source=None, error_code=None):
        super().__init__(message)
        self.changed = changed
        self.readback = readback or {}
        self.error_source = error_source
        self.error_code = error_code


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never replay authenticated requests at a redirect target.
        return None


def _number(value, *, positive=False):
    if isinstance(value, str):
        if not value.isascii() or not value.isdigit() or len(value) > 16:
            raise GoldenEggError("金蛋数字字段未确认")
        value = int(value)
    if (type(value) is not int or not int(positive) <= value <= 2**53 - 1):
        raise GoldenEggError("金蛋数字字段未确认")
    return value


def _signature(url, body, headers, session_key):
    auth = sorted(k.lower() + ":" + str(v) for k, v in headers.items()
                  if k.lower().startswith("x-gopen-") and k.lower() != "x-gopen-sign")
    parsed = urlparse(url)
    canonical = "\n".join(["POST", headers["Accept"], headers["Content-Type"],
                            body, "\n".join(auth), parsed.path + "?" + parsed.query])
    try:
        key = base64.b64decode(session_key + "===", validate=False)
        if not key:
            raise ValueError
        return hmac.new(key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()
    except Exception:
        raise GoldenEggError("金蛋会话签名未建立") from None


class GoldenEggHTTP:
    """Fixed app, Referer and endpoint set; no redirects or automatic retries."""

    APP_ID = None
    REFERER = None

    def __init__(self, cookie, user_agent=_UA, *, clock=time.time):
        if not isinstance(cookie, str) or not cookie:
            raise GoldenEggError("金蛋缺少现有登录态")
        self.cookie, self.user_agent, self.clock = cookie, user_agent, clock
        self.app_id = self.APP_ID or _APP_ID
        self.referer = self.REFERER or _REFERER
        self._write_attempted = False
        response = self._post(_SESSION, {"appid": self.app_id, "platid": 4})
        session = response.get("data") if isinstance(response, dict) else None
        if (not isinstance(response, dict) or response.get("error_code") != 0
                or not isinstance(session, dict)
                or any(not isinstance(session.get(k), str) or not session[k]
                       for k in ("openid", "session_key"))):
            raise GoldenEggError("金蛋会话未建立")
        self.session = session

    def _post(self, path, data, headers=None, *, changed=False):
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        heads = {"Cookie": self.cookie, "User-Agent": self.user_agent,
                 "Content-Type": "application/json", "Origin": "https://game.y.qq.com",
                 "Referer": self.referer, **(headers or {})}
        request = urllib.request.Request(_ORIGIN + path, data=body.encode("utf-8"),
                                         headers=heads)
        try:
            with urllib.request.build_opener(_NoRedirect()).open(request, timeout=20) as response:
                # Cfg is small; bound invalid or unexpected response bodies as well.
                raw = response.read(2 * 1024 * 1024 + 1)
                if len(raw) > 2 * 1024 * 1024:
                    raise ValueError
                result = json.loads(raw)
        except urllib.error.HTTPError as exc:
            code = exc.code if type(exc.code) is int else None
            raise GoldenEggError("金蛋 HTTP 请求失败，未重试", changed=changed,
                                 error_source="http", error_code=code) from None
        except Exception:
            # Exception text and response bodies can contain credentials or private URLs.
            raise GoldenEggError("金蛋请求结果未确认，未重试", changed=changed,
                                 error_source="transport") from None
        if not isinstance(result, (dict, list)):
            raise GoldenEggError("金蛋响应结构未确认", changed=changed)
        if isinstance(result, dict):
            if result.get("verifyUrl"):
                raise GoldenEggError("金蛋需要官方验证，已停止", changed=changed,
                                     error_source="verification")
            for key in ("error_code", "code", "errCode"):
                if key in result:
                    try:
                        code = _number(result[key])
                    except GoldenEggError:
                        raise GoldenEggError("金蛋错误状态未确认", changed=changed) from None
                    if code:
                        raise GoldenEggError("金蛋接口未成功，未重试", changed=changed,
                                             error_source="api", error_code=code)
        # HTTP getters return top-level fields. {code,data} is the JavaScript SDK wrapper.
        return result

    def request(self, path, data):
        valid = False
        if path == _API + "SignInInfo":
            valid = type(data) is dict and data == {}
        elif path == _API + "Status":
            valid = (type(data) is dict and set(data) == {"st"}
                     and type(data["st"]) is int and data["st"] == 0)
        elif path == _API + "Cfg":
            valid = (type(data) is dict and set(data) == set(_CFG)
                     and all(type(v) is int and v == 0 for v in data.values()))
        elif path == _API + "SignIn":
            valid = (type(data) is dict and set(data) == {"type", "rewards", "ad"}
                     and type(data["type"]) is int and data["type"] == 1
                     and data["ad"] is None and isinstance(data["rewards"], str)
                     and 0 < len(data["rewards"]) <= 700
                     and re.fullmatch(r"[1-9][0-9]{0,15}(?:,[1-9][0-9]{0,15}){1,39}",
                                      data["rewards"]) is not None
                     and len(data["rewards"].split(",")) % 2 == 0)
        if not valid:
            raise GoldenEggError("金蛋接口或参数不在已核实范围")
        is_write = path == _API + "SignIn"
        if is_write:
            if self._write_attempted:
                raise GoldenEggError("金蛋本次已经提交，禁止重复签到", changed=True)
            # Set before I/O: timeout, malformed JSON and API errors never permit replay.
            self._write_attempted = True
        return self._authenticated_post(path, data, changed=is_write)

    def _authenticated_post(self, path, data, *, changed=False):
        """Internal transport for callers that have validated their endpoint contract."""
        now = self.clock()
        route = path + "?t=" + str(int(now * 1000))
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        headers = {"Accept": "application/json", "Content-Type": "application/json",
                   "X-GOpen-App-Id": self.app_id, "X-GOpen-Id": self.session["openid"],
                   "X-GOpen-Ts": str(int(now + .5)),
                   "X-GOpen-Session-Key": self.session["session_key"]}
        headers["X-GOpen-Sign"] = _signature(_ORIGIN + route, body, headers,
                                              self.session["session_key"])
        return self._post(route, data, headers, changed=changed)


def _rewards(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 20:
        raise GoldenEggError("金蛋奖励预览不完整")
    result, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            raise GoldenEggError("金蛋奖励预览不完整")
        reward, number = _number(row.get("rewardId"), positive=True), _number(row.get("num"), positive=True)
        if reward in seen:
            raise GoldenEggError("金蛋奖励编号重复")
        seen.add(reward)
        result.append((reward, number))
    return tuple(result)


def _sign_in_rewards(response):
    # Live raw HTTP returns {rewards: [...]}. Older SDK fixtures contain the
    # array directly. Do not accept unrelated {code, data} wrappers as rewards.
    if isinstance(response, dict) and set(response) == {"rewards"}:
        response = response["rewards"]
    return _rewards(response)


def _now(clock):
    now = clock()
    if type(now) not in (int, float) or not math.isfinite(now) or not 0 < now <= 2**53 - 1:
        raise GoldenEggError("金蛋本地时间未确认")
    return now


def _info(data, now):
    if not isinstance(data, dict):
        raise GoldenEggError("金蛋签到状态不完整")
    count, last = _number(data.get("signCnt")), _number(data.get("lastTime"))
    ts = _number(data.get("ts"), positive=True)
    if (count > 7 or last > ts or (count == 0) != (last == 0)
            or abs(ts - now) > 300 or ts // 86400 != int(now // 86400)):
        raise GoldenEggError("金蛋签到时间或次数未确认")
    return {"count": count, "last": last, "ts": ts}


def _day_rewards(data, day):
    days = data.get("signIns")
    if (type(day) is not int or not 1 <= day <= 7 or not isinstance(days, list)
            or len(days) != 7 or not isinstance(days[day - 1], dict)):
        raise GoldenEggError("金蛋当日奖励预览不完整")
    return _rewards(days[day - 1].get("rewards"))


def _day_one_rewards(data):
    return _day_rewards(data, 1)


def _coin_amount(config, rewards):
    gifts = config.get("gm") if isinstance(config, dict) else None
    if not isinstance(gifts, dict):
        raise GoldenEggError("金蛋奖励配置不完整")
    amount = 0
    for reward, number in rewards:
        gift = gifts.get(str(reward))
        if not isinstance(gift, dict):
            raise GoldenEggError("金蛋奖励不属于已核实的金币类型")
        kind = _number(gift.get("giftPlatType"), positive=True)
        # Current QQ Music configs use platform type 128 and a PR-Cloud gift
        # named 金币. The existing money-tree mapper verifies this shared coin
        # unit independently through the same golden-egg Status.coinCnt.
        from modules.qq_tasks.moneytree_actions import _gift_unit
        shared_coin = kind == 128 and _gift_unit(gift) == "coin"
        configured_id = _number(gift.get("rewardId"))
        # The official getGiftDataById indexes gm by the preview reward ID.
        # Current shared-coin entries carry rewardId=0 as a default field.
        if (configured_id != reward and not (configured_id == 0 and shared_coin)
                or kind not in _COIN_TYPES and not shared_coin):
            raise GoldenEggError("金蛋奖励不属于已核实的金币类型")
        amount += _number(gift.get("giftNum"), positive=True) * number
    return _number(amount, positive=True)


def _status(data):
    if not isinstance(data, dict):
        raise GoldenEggError("金蛋独立余额状态不完整")
    balance = _number(data.get("coinCnt"))
    free = _number(data.get("dayFreePlayCnt"))
    if _number(data.get("status")) != 0:
        raise GoldenEggError("金蛋当前不是已核实的空闲状态")
    return {"balance": balance, "status": 0, "free_plays": free}


def read_coin_balance(http):
    """Read only the shared coin counter shown by the golden-egg Status API.

    Unlike ``_status`` this does not assume the golden-egg daily state; the
    caller only needs the account coin balance and must not consume gameplay.
    """
    data = http.request(_API + "Status", {"st": 0})
    if not isinstance(data, dict):
        raise GoldenEggError("金蛋独立余额状态不完整")
    return _number(data.get("coinCnt"))


def coin_balance_from_cookie(cookie, user_agent=_UA):
    return read_coin_balance(GoldenEggHTTP(cookie, user_agent))


def _safe_error(exc, stage):
    item = {"stage": stage}
    source, code = getattr(exc, "error_source", None), getattr(exc, "error_code", None)
    if source in ("http", "api", "transport", "verification"):
        item["source"] = source
    if type(code) is int:
        item["code"] = code
    return item


def _result(state, *, changed=False, verified=False, rewards=(), readback=None, reason=None):
    result = {"state": state, "changed": changed, "verified": verified,
              "rewards": [{"rewardId": str(reward), "num": number}
                          for reward, number in rewards], "readback": readback or {}}
    if reason:
        result["reason"] = reason
    return result


def claim_free_sign_in(http, clock=time.time, *, reserve=None):
    """One current-day ordinary claim, then independent state and coin readback.

    Unsupported configurations and days return without a write. Any submission
    uncertainty returns unconfirmed. This function never resubmits or loops days.
    The production wrapper supplies an account/day-bound persistent reservation.
    """
    readback = {"errors": []}
    stage = "sign_in_info"
    try:
        started = _now(clock)
        raw_info = http.request(_API + "SignInInfo", {})
        before = _info(raw_info, _now(clock))
        day = before["ts"] // 86400
        readback["sign_count_before"] = before["count"]
        readback["utc_day"] = day
        if before["last"] and before["last"] // 86400 == day:
            return _result("already_signed", verified=True, readback=readback)
        if before["count"] == 7:
            return _result("all_days_signed", verified=True, readback=readback)
        claim_day = before["count"] + 1
        readback["claim_day"] = claim_day
        stage = "reward_preview"
        rewards = _day_rewards(raw_info, claim_day)
        stage = "reward_config"
        config = http.request(_API + "Cfg", dict(_CFG))
        amount = _coin_amount(config, rewards)
        readback["expected_coin_increase"] = amount
        stage = "status_before"
        status_before = _status(http.request(_API + "Status", {"st": 0}))
        readback.update(balance_before=status_before["balance"],
                        free_plays_before=status_before["free_plays"],
                        game_status_before=status_before["status"])
        stage = "write_time"
        now = _now(clock)
        if (now < started or now - started > 300 or abs(now - before["ts"]) > 300
                or int(now // 86400) != day):
            raise GoldenEggError("金蛋签到临近或已经跨日")
        stage = "submission_journal"
        if reserve is not None and reserve(day) is not True:
            return _result("unconfirmed", reason="previous_submission_unverified", readback=readback)
        stage = "write_time"
        now = _now(clock)
        if (now < started or now - started > 300 or abs(now - before["ts"]) > 300
                or int(now // 86400) != day):
            raise GoldenEggError("金蛋签到临近或已经跨日")
    except Exception as exc:
        readback["errors"].append(_safe_error(exc, stage))
        return _result("unsupported", reason=stage + "_unverified", readback=readback)

    response_matches = False
    try:
        response = http.request(_API + "SignIn", {"type": 1,
                                "rewards": ",".join(str(value) for pair in rewards for value in pair),
                                "ad": None})
        response_matches = _sign_in_rewards(response) == rewards
        if not response_matches:
            readback["errors"].append({"stage": "sign_in_response"})
    except Exception as exc:
        readback["errors"].append(_safe_error(exc, "sign_in_response"))
    readback["response_rewards_confirmed"] = response_matches
    readback["sign_in_confirmed"] = False
    readback["balance_confirmed"] = False
    # Always attempt both independent reads, even when the write or first read failed.
    try:
        raw_after = http.request(_API + "SignInInfo", {})
        after = _info(raw_after, _now(clock))
        readback["sign_count_after"] = after["count"]
        readback["sign_in_confirmed"] = (
            after["count"] == claim_day and after["ts"] // 86400 == day
            and before["ts"] <= after["last"] <= after["ts"]
            and after["last"] // 86400 == day
            and _day_rewards(raw_after, claim_day) == rewards)
    except Exception as exc:
        readback["errors"].append(_safe_error(exc, "sign_in_readback"))
    try:
        status_after = _status(http.request(_API + "Status", {"st": 0}))
        readback.update(balance_after=status_after["balance"],
                        free_plays_after=status_after["free_plays"],
                        game_status_after=status_after["status"])
        now = _now(clock)
        readback["balance_confirmed"] = (
            status_after["balance"] == status_before["balance"] + amount
            and status_after["free_plays"] == status_before["free_plays"]
            and started <= now <= started + 300 and int(now // 86400) == day)
    except Exception as exc:
        readback["errors"].append(_safe_error(exc, "balance_readback"))
    verified = (response_matches and readback["sign_in_confirmed"]
                and readback["balance_confirmed"])
    return _result("signed" if verified else "unconfirmed", changed=True, verified=verified,
                   rewards=rewards if verified else (), readback=readback)


def _reserve_submission(client, day, journal_dir):
    account = str(getattr(client, "uin", ""))
    if not re.fullmatch(r"[1-9][0-9]{0,19}", account):
        raise GoldenEggError("金蛋账号未确认，未提交签到")
    if journal_dir is None:
        from app.paths import DATA_ROOT
        journal_dir = DATA_ROOT / "qq_tasks" / "golden_egg_runs"
    key = hashlib.sha256(json.dumps([account, day], separators=(",", ":")).encode()).hexdigest()
    path = Path(journal_dir) / (key + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as handle:
            json.dump({"submitted": True}, handle)
    except FileExistsError:
        return False
    return True


def perform_free_sign_in(client, *, journal_dir=None, clock=time.time):
    """Reuse the saved login only; keep the dedicated golden-egg session in memory."""
    http = GoldenEggHTTP(client.cookie, getattr(client, "user_agent", _UA), clock=clock)
    return claim_free_sign_in(http, clock=clock,
                              reserve=lambda day: _reserve_submission(client, day, journal_dir))
