"""摇钱树普通签到的 HTTP 协议；未知奖励在写入前停止。

支持通过本游戏 Config 证实的 800 水滴奖励，以及 giftName=金币、
giftPlatType=128、giftId 为 PR-Cloud-* 的 QQ 音乐金币奖励（以金蛋
Status.coinCnt 作为独立余额回读）。无广告、补签、浇水、摇树、水池、
购买或兑换分支。
"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit


_ORIGIN = "https://apigame.y.qq.com"
_ENTRY = "https://game.y.qq.com/tmegames/moneytree_qm/index.html"
_APP_ID = "30000037"
_API = "/game_tree.Api/"
_VERSION_KEYS = ("v_base", "v_gift", "v_tree", "v_template", "v_theme")
_SECTION_KEYS = ("base", "reward", "tree", "template", "theme")
_VERSION_DEFAULTS = dict(v_base=0, v_gift=0, v_tree=0, v_template="", v_theme="")
_TZ = timezone(timedelta(hours=8))


class MoneyTreeError(Exception):
    def __init__(self, message, *, changed=False, error_source=None, error_code=None):
        super().__init__(message)
        self.changed = changed
        self.error_source, self.error_code = error_source, error_code


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _number(value, *, minimum=0, maximum=2**53 - 1):
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 16:
        value = int(value)
    if type(value) is not int or not minimum <= value <= maximum:
        raise MoneyTreeError("摇钱树数字状态无效，未重复操作")
    return value


def _signature(url, body, headers, session_key):
    auth = sorted(k.lower() + ":" + str(v) for k, v in headers.items()
                  if k.lower().startswith("x-gopen-") and k.lower() != "x-gopen-sign")
    parsed = urlsplit(url)
    canonical = "\n".join(("POST", headers["Accept"], headers["Content-Type"], body,
                            "\n".join(auth), parsed.path + ("?" + parsed.query if parsed.query else "")))
    try:
        key = base64.b64decode(session_key + "=" * (-len(session_key) % 4), validate=True)
        if not key:
            raise ValueError
    except Exception:
        raise MoneyTreeError("摇钱树会话凭证无效") from None
    return hmac.new(key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()


def _details(state, detail, now):
    if not isinstance(state, dict) or not isinstance(detail, dict):
        raise MoneyTreeError("摇钱树签到状态不完整")
    server_time = _number(state.get("t"), minimum=1)
    if abs(server_time - now) > 300:
        raise MoneyTreeError("摇钱树服务器时间未确认")
    try:
        date = datetime.fromtimestamp(server_time, _TZ)
    except (ValueError, OverflowError, OSError):
        raise MoneyTreeError("摇钱树服务器日期无效") from None
    wait = _number(detail.get("waitState"), maximum=5)
    lock = _number(detail.get("lockExpireTime", 0))
    rows = detail.get("checkInList")
    if not isinstance(rows, list) or len(rows) != 7:
        raise MoneyTreeError("摇钱树签到周历不完整")
    days = {}
    for row in rows:
        if not isinstance(row, dict):
            raise MoneyTreeError("摇钱树签到周历无效")
        day = _number(row.get("weekDay"), minimum=1, maximum=7)
        if day in days:
            raise MoneyTreeError("摇钱树签到周历重复")
        days[day] = (_number(row.get("checkInState"), maximum=1), row)
    return {"server_time": server_time, "date": date.date().isoformat(),
            "date_number": date.strftime("%Y%m%d"), "week_day": date.isoweekday(),
            "wait": wait, "lock": lock, "days": days}


def _eligible(info):
    if info["wait"] not in (1, 3) or info["lock"] > info["server_time"]:
        return False
    expected = 0 if info["wait"] == 1 else 1
    if info["days"][info["week_day"]][0] != expected:
        raise MoneyTreeError("摇钱树普通签到与周历状态不一致")
    return True


class MoneyTreeHTTP:
    """固定 appId、固定方法、单次请求；凭证仅存于实例内存。"""

    def __init__(self, client):
        from .core import QQ_UA
        self._cookie = getattr(client, "cookie", None)
        self._user_agent = getattr(client, "user_agent", QQ_UA)
        if (not isinstance(self._cookie, str) or not 1 <= len(self._cookie) <= 65536
                or any(ord(c) < 32 or ord(c) == 127 for c in self._cookie)
                or not isinstance(self._user_agent, str) or not self._user_agent
                or any(ord(c) < 32 or ord(c) == 127 for c in self._user_agent)):
            raise MoneyTreeError("摇钱树现有登录参数无效")
        # The official no-cache getters use numeric v for the first three
        # sections, but opaque string version for template and theme.
        self._versions = dict(_VERSION_DEFAULTS)
        self.reward_map = {}
        self.check_in_date = "20260101"
        self._state = self._detail = None
        self._state_observed_at = None
        self._submitted = False
        response = self._post("/minigame/open/v1/quickSession",
                              {"appid": _APP_ID, "platid": 4})
        self._session = response.get("data")
        if (not isinstance(self._session, dict)
                or any(not isinstance(self._session.get(key), str)
                       or not self._session[key] or len(self._session[key]) > 4096
                       or any(ord(c) < 32 or ord(c) == 127 for c in self._session[key])
                       for key in ("session_key", "openid"))):
            raise MoneyTreeError("摇钱树独立会话未建立")

    def _post(self, path, data, headers=None, *, changed=False):
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        heads = {"Cookie": self._cookie, "User-Agent": self._user_agent,
                 "Origin": "https://game.y.qq.com", "Referer": _ENTRY,
                 "Content-Type": "application/json", **(headers or {})}
        request = urllib.request.Request(_ORIGIN + path, data=body, headers=heads, method="POST")
        try:
            with urllib.request.build_opener(_NoRedirect()).open(request, timeout=20) as response:
                if response.status != 200:
                    raise MoneyTreeError("摇钱树 HTTP 响应未确认", changed=changed,
                                         error_source="http", error_code=response.status)
                raw = response.read(3_000_001)
                if len(raw) > 3_000_000:
                    raise ValueError
                result = json.loads(raw)
        except urllib.error.HTTPError as exc:
            raise MoneyTreeError("摇钱树 HTTP 请求失败，未重试", changed=changed,
                                 error_source="http", error_code=exc.code) from None
        except MoneyTreeError:
            raise
        except Exception:
            raise MoneyTreeError("摇钱树响应未确认，未重试", changed=changed,
                                 error_source="transport") from None
        if not isinstance(result, dict):
            raise MoneyTreeError("摇钱树返回结构异常", changed=changed)
        if any(result.get(key) for key in ("verifyUrl", "verify_url")):
            raise MoneyTreeError("摇钱树需要官方验证，已停止", changed=changed,
                                 error_source="verification")
        for key in ("code", "error_code", "errCode"):
            if key in result and not ((type(result[key]) is int and result[key] == 0)
                                      or (type(result[key]) is str and result[key] == "0")):
                code = result[key] if type(result[key]) is int else None
                raise MoneyTreeError("摇钱树接口返回错误，未重试", changed=changed,
                                     error_source="api", error_code=code)
        return result

    def request(self, method, data=None):
        expected = {"StateDetail": {"logic_version": 2}, "CheckInDetail": {},
                    "Assets": {}, "Config": self._versions}
        changed = method == "CheckIn"
        if changed:
            if (not isinstance(data, dict) or set(data) != {"weekDay", "type", "ad"}
                    or type(data.get("weekDay")) is not int or not 1 <= data["weekDay"] <= 7
                    or type(data.get("type")) is not int or data["type"] != 1
                    or data.get("ad") is not None or self._submitted):
                raise MoneyTreeError("摇钱树仅允许一次普通签到")
            now = time.time()
            if self._state_observed_at is None or not 0 <= now - self._state_observed_at <= 30:
                raise MoneyTreeError("摇钱树签到前状态已过期")
            state = dict(self._state) if isinstance(self._state, dict) else {}
            state["t"] = _number(state.get("t"), minimum=1) + int(now - self._state_observed_at)
            info = _details(state, self._detail, now)
            if (not _eligible(info) or data["weekDay"] != info["week_day"]
                    or info["date_number"] < self.check_in_date):
                raise MoneyTreeError("摇钱树普通签到资格已改变")
            if _preview(info, self._detail, self.reward_map)[1] is None:
                raise MoneyTreeError("摇钱树奖励单位尚未确认，未签到")
        elif method not in expected:
            raise MoneyTreeError("摇钱树接口不在普通签到核对范围")
        elif data is not None and (not isinstance(data, dict) or data != expected[method]
                or any(type(value) is not type(expected[method][key])
                       for key, value in data.items())):
            raise MoneyTreeError("摇钱树只读请求参数无效")
        else:
            data = dict(expected[method])
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        path = _API + method + "?t=" + str(int(time.time() * 1000))
        headers = {"Accept": "application/json", "Content-Type": "application/json",
                   "X-GOpen-App-Id": _APP_ID, "X-GOpen-Id": self._session["openid"],
                   "X-GOpen-Ts": str(int(time.time() + .5)),
                   "X-GOpen-Session-Key": self._session["session_key"],
                   "x-gopen-game-opt-ver": json.dumps(self._versions, separators=(",", ":"))}
        headers["X-GOpen-Sign"] = _signature(_ORIGIN + path, body, headers, self._session["session_key"])
        if changed:
            self._submitted = True
        result = self._post(path, data, headers, changed=changed)
        if method == "StateDetail":
            self._state = result
            self._state_observed_at = time.time()
        elif method == "CheckInDetail":
            self._detail = result
        elif method == "Config":
            versions = dict(self._versions)
            for key, section in zip(_VERSION_KEYS, _SECTION_KEYS):
                row = result.get(section)
                field = "version" if key in ("v_template", "v_theme") else "v"
                if isinstance(row, dict) and field in row:
                    value = row[field]
                    if field == "v":
                        value = _number(value, maximum=2**31 - 1)
                    elif (not isinstance(value, str) or len(value) > 256
                          or any(ord(c) < 32 or ord(c) == 127 for c in value)):
                        raise MoneyTreeError("摇钱树配置版本无效")
                    versions[key] = value
            self._versions = versions
            reward = result.get("reward")
            if isinstance(reward, dict) and isinstance(reward.get("rewardMap"), dict):
                self.reward_map = reward["rewardMap"]
            base = result.get("base", {})
            check = base.get("checkIn", {}) if isinstance(base, dict) else {}
            date = check.get("checkInDate") if isinstance(check, dict) else None
            if date is not None:
                if not isinstance(date, str) or len(date) != 8 or not date.isascii() or not date.isdigit():
                    raise MoneyTreeError("摇钱树签到启用日期无效")
                self.check_in_date = date
        return result

    def coin_balance(self):
        """Read the QQ Music coin counter via golden-egg Status (read-only)."""
        from modules.qq_tasks.golden_egg import GoldenEggError, coin_balance_from_cookie
        try:
            return coin_balance_from_cookie(self._cookie, self._user_agent)
        except GoldenEggError:
            raise MoneyTreeError("摇钱树金币余额读取未确认") from None


def _gift_unit(gift):
    if not isinstance(gift, dict):
        return None
    raw_id = gift.get("giftId")
    try:
        if _number(raw_id, minimum=1) == 800:
            return "water" if gift.get("giftName") in (None, "", "水滴") else None
    except MoneyTreeError:
        pass
    if (isinstance(raw_id, str) and raw_id.startswith("PR-Cloud-")
            and gift.get("giftName") == "金币"
            and gift.get("giftPlatType") in (128, "128")):
        return "coin"
    return None


def _preview(info, detail, reward_map):
    row = info["days"][info["week_day"]][1]
    reward = row.get("checkInReward") if info["wait"] == 1 else detail.get("optHour")
    if not isinstance(reward, dict):
        raise MoneyTreeError("摇钱树普通签到奖励预览不完整")
    reward_id = _number(reward.get("rewardId"), minimum=1)
    count = _number(reward.get("rewardCnt"), minimum=1)
    public = [{"rewardId": reward_id, "rewardCount": count}]
    configured = reward_map.get(str(reward_id)) if isinstance(reward_map, dict) else None
    gifts = configured.get("rewards") if isinstance(configured, dict) else None
    if not isinstance(gifts, list) or not 1 <= len(gifts) <= 50:
        return public, None
    total, unit = 0, None
    for gift in gifts:
        kind = _gift_unit(gift)
        if kind is None or (unit is not None and kind != unit):
            return public, None
        try:
            total += _number(gift.get("giftNum"), minimum=1) * count
        except MoneyTreeError:
            return public, None
        unit = kind
    if unit is None:
        return public, None
    return public, {"unit": unit, "expected": _number(total, minimum=1)}


def _water(data):
    if not isinstance(data, dict) or not isinstance(data.get("assets"), list):
        raise MoneyTreeError("摇钱树水滴资产列表不完整")
    seen, total = set(), 0
    for row in data["assets"]:
        if not isinstance(row, dict):
            raise MoneyTreeError("摇钱树资产行无效")
        asset = _number(row.get("assetId"), minimum=1)
        count = _number(row.get("assetNum"))
        if asset in seen:
            raise MoneyTreeError("摇钱树资产编号重复")
        seen.add(asset)
        if asset == 800:
            total = count
    return total


def _coin(http):
    reader = getattr(http, "coin_balance", None)
    if not callable(reader):
        raise MoneyTreeError("摇钱树金币余额读取未确认")
    try:
        return _number(reader())
    except MoneyTreeError:
        raise
    except Exception:
        raise MoneyTreeError("摇钱树金币余额读取未确认") from None


def _result(state, *, changed=False, verified=False, rewards=None, readback=None):
    return {"state": state, "changed": changed, "verified": verified,
            "rewards": rewards or [], "readback": readback or {}}


def _safe_error(exc, stage):
    item = {"stage": stage}
    source, code = getattr(exc, "error_source", None), getattr(exc, "error_code", None)
    if source in ("http", "api", "transport", "verification"):
        item["source"] = source
    if type(code) is int:
        item["code"] = code
    return item


def claim_free_sign_in(http, clock=time.time):
    """只对已证实的水滴或金币普通奖励提交一次，并独立核对状态及余额。

    调用方先读取 Config；配置未知时只读返回 unsupported_reward。未知写结果
    一律 changed=True / unconfirmed，即使读回余额增加也不重放。
    """
    state = http.request("StateDetail", {"logic_version": 2})
    detail = http.request("CheckInDetail", {})
    before = _details(state, detail, clock())
    summary = {"date": before["date"], "week_day": before["week_day"],
               "wait_before": before["wait"]}
    if not _eligible(before):
        return _result("not_available", readback=summary)
    enabled = getattr(http, "check_in_date", "20260101")
    if not isinstance(enabled, str) or len(enabled) != 8 or not enabled.isascii() or not enabled.isdigit():
        raise MoneyTreeError("摇钱树签到启用日期未确认")
    if before["date_number"] < enabled:
        return _result("not_available", readback=summary)
    rewards, plan = _preview(before, detail, getattr(http, "reward_map", {}))
    if plan is None:
        summary["reason"] = "reward_unit_unconfirmed"
        return _result("unsupported_reward", rewards=rewards, readback=summary)
    unit, expected = plan["unit"], plan["expected"]
    if unit == "water":
        inventory = _water(http.request("Assets", {}))
    else:
        inventory = _coin(http)
    summary.update(unit=unit, asset_id=800 if unit == "water" else "coin",
                   inventory_before=inventory, expected_delta=expected)
    response, errors = None, []
    try:
        response = http.request("CheckIn", {"weekDay": before["week_day"], "type": 1, "ad": None})
    except Exception as exc:
        errors.append(_safe_error(exc, "CheckIn"))
    after_raw = {}
    for method, data in (("StateDetail", {"logic_version": 2}), ("CheckInDetail", {}), ("Assets", {})):
        try:
            after_raw[method] = http.request(method, data)
        except Exception as exc:
            errors.append(_safe_error(exc, method))
    response_ok = False
    try:
        rows = response.get("rewardList") if isinstance(response, dict) else None
        if isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict):
            actual = [{"rewardId": _number(rows[0].get("rewardId"), minimum=1),
                       "rewardCount": _number(rows[0].get("rewardCount"), minimum=1)}]
            response_ok = actual == rewards
    except MoneyTreeError:
        pass
    summary["response_reward_matches"] = response_ok
    confirmed = False
    after = None
    final_inventory = None
    try:
        after = _details(after_raw.get("StateDetail"), after_raw.get("CheckInDetail"), clock())
        if unit == "water":
            final_inventory = _water(after_raw.get("Assets"))
    except MoneyTreeError:
        errors.append({"stage": "readback_schema"})
    if after is not None and unit == "coin":
        try:
            final_inventory = _coin(http)
        except MoneyTreeError:
            errors.append({"stage": "coin_balance"})
    if after is not None and final_inventory is not None:
        delta = final_inventory - inventory
        summary.update(wait_after=after["wait"], inventory_after=final_inventory, inventory_delta=delta,
                       day_state_after=after["days"][before["week_day"]][0])
        confirmed = (after["date"] == before["date"] and after["wait"] in (2, 4, 5)
                     and after["days"][before["week_day"]][0] == 1 and delta == expected
                     and response_ok and not errors)
    if errors:
        summary["errors"] = errors
    return _result("claimed" if confirmed else "unconfirmed", changed=True, verified=confirmed,
                   rewards=rewards, readback=summary)


def perform_free_sign_in(client):
    """独立入口；只读取一次官方配置，失败即停止，不提交签到。"""
    http = MoneyTreeHTTP(client)
    http.request("Config")
    return claim_free_sign_in(http)
