"""QQ 音乐农场实际种收：使用普通乐迷花及每日免费种子，不付费或催熟。"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import random
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlparse


FARM_TASK_TYPE = "farm_game_plant_fan_flower"
_ORIGIN = "https://apigame.y.qq.com"
_APP_ID = "30000048"
_SINGER_PATH = "/singer_fans.SingerFansApi/GetCurrentSinger"
_SUPPORT_PATH = "/singer_fans.SingerFansApi/GetSupportHome"
_FARM_PATH = "/tmegames/plantgrow_qm/index.html"


class FarmError(Exception):
    def __init__(self, message, *, changed=False, farm_sign_in=None,
                 error_source=None, error_code=None, farm_quest=None):
        super().__init__(message)
        self.changed = changed
        self.farm_sign_in = farm_sign_in
        self.error_source = error_source
        self.error_code = error_code
        self.farm_quest = farm_quest


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Session establishment and signed writes must stay on their fixed URL.
        return None


def _int(value, default=-1):
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (ValueError, TypeError, OverflowError):
        return default


def parse_farm_target(task):
    if not isinstance(task, dict) or task.get("TaskType") != FARM_TASK_TYPE:
        raise FarmError("农场任务类型无效")
    url = task.get("BtnJumpURL")
    if not isinstance(url, str) or len(url) > 8192:
        raise FarmError("农场任务入口无效")
    for _ in range(3):
        if any(ord(c) < 32 or ord(c) == 127 for c in url):
            break
        try:
            p = urlparse(url.replace("&amp;", "&"))
            q = parse_qs(p.query, keep_blank_values=True, max_num_fields=64)
            if p.scheme in ("https", "http"):
                if (p.hostname != "game.y.qq.com" or p.path != _FARM_PATH
                        or p.username or p.password
                        or p.port not in (None, 443 if p.scheme == "https" else 80)):
                    break
                values = q.get("starId", [])
                if len(values) == 1 and values[0].isascii() and values[0].isdigit():
                    singer = int(values[0])
                    if 0 < singer <= 2_147_483_647:
                        return singer
                break
            if p.scheme != "qqmusic":
                break
            nested = q.get("url", []) + q.get("weburl", [])
            if len(nested) != 1:
                break
            url = nested[0]
        except (ValueError, TypeError):
            break
    raise FarmError("农场任务缺少有效的官方入口或守护歌手")


def _signature(url, body, headers, session_key):
    """官方 Cw：POST/Accept/Content-Type/body/排序认证头/path，HMAC-SHA256。"""
    auth = sorted(k.lower() + ":" + str(v) for k, v in headers.items()
                  if k.lower().startswith("x-gopen-") and k.lower() != "x-gopen-sign")
    p = urlparse(url)
    canonical = "\n".join(["POST", headers["Accept"], headers["Content-Type"],
                            body, "\n".join(auth), p.path + ("?" + p.query if p.query else "")])
    key = base64.b64decode(session_key + "===")
    return hmac.new(key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()


class FarmClient:
    def __init__(self, cookie, user_agent):
        self.cookie, self.user_agent = cookie, user_agent
        self.session = self._post(_ORIGIN + "/minigame/open/v1/quickSession",
                                  {"appid": _APP_ID, "platid": 4})
        if (self.session.get("error_code") != 0
                or not isinstance(self.session.get("data"), dict)):
            raise FarmError("农场会话未建立，请在官方页面确认状态")
        self.session = self.session["data"]
        if not all(isinstance(self.session.get(k), str) and self.session[k]
                   for k in ("session_key", "openid")):
            raise FarmError("农场会话响应缺少凭证")

    def _post(self, url, data, headers=None):
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        heads = {"Cookie": self.cookie, "User-Agent": self.user_agent,
                 "Content-Type": "application/json", "Origin": "https://game.y.qq.com",
                 "Referer": "https://game.y.qq.com" + _FARM_PATH, **(headers or {})}
        request = urllib.request.Request(url, data=body.encode("utf-8"), headers=heads)
        try:
            with urllib.request.build_opener(_NoRedirect()).open(request, timeout=20) as response:
                result = json.load(response)
        except urllib.error.HTTPError as exc:
            code = _int(exc.code)
            raise FarmError(f"农场 HTTP 请求失败（状态码 {code}），未重试",
                            error_source="http", error_code=code) from None
        except Exception:
            # HTTP 异常和响应正文可能包含会话凭证，禁止进入日志。
            raise FarmError("农场请求失败，未重试，请刷新确认进度",
                            error_source="transport") from None
        if not isinstance(result, dict):
            raise FarmError("农场返回结构异常")
        if result.get("verifyUrl") or _int(result.get("errCode"), 0) == 4606:
            raise FarmError("农场需要官方验证，已停止本次动作",
                            error_source="verification", error_code=4606)
        for key in ("error_code", "code", "errCode"):
            if key in result and _int(result[key]) != 0:
                code = _int(result[key])
                raise FarmError(f"农场接口返回错误（{key}={code}），已停止本次动作",
                                error_source="api", error_code=code)
        return result

    def request(self, path, data):
        if path not in (_SINGER_PATH, _SUPPORT_PATH) and path not in (
                "/game_smanor.Api/Cnf", "/game_smanor.Api/Lands",
                "/game_smanor.Api/SeedList", "/game_smanor.Api/Plant",
                "/game_smanor.Api/Tid", "/game_smanor.Api/Harvest",
                "/game_smanor.Api/ShopList", "/game_smanor.Api/FreeBuy",
                "/game_smanor.Api/SignInPage", "/game_smanor.Api/SignIn",
                "/game_smanor.Api/Activity", "/game_smanor.Api/FlyFlowerInfo",
                "/game_smanor.Api/SeasonPassInfo",
                "/game_smanor.Api/SeasonPassRewards", "/game_smanor.Api/PropList",
                "/game_smanor.Api/GetQuestList", "/game_smanor.Api/WarehouseList",
                "/game_smanor.Api/WarehouseSellAll",
                "/game_smanor.Api/QuestFinishReward", "/game_smanor.Api/RefreshItem"):
            raise FarmError("农场接口不在已验证范围")
        if path == _SUPPORT_PATH and data != {}:
            raise FarmError("农场应援棒仅允许读取当前歌手资产")
        if path == "/game_smanor.Api/RefreshItem" and (
                not isinstance(data, dict) or set(data) != {"type"}
                or type(data["type"]) is not int or data["type"] != 8):
            raise FarmError("农场资产仅允许读取当前余额")
        if path == "/game_smanor.Api/GetQuestList" and (
                not isinstance(data, dict) or set(data) != {"cateGoryType", "activityType"}
                or type(data["cateGoryType"]) is not int or data["cateGoryType"] not in (1, 3)
                or type(data["activityType"]) is not int or data["activityType"] != 0):
            raise FarmError("农场仅允许读取已核实的普通免费任务")
        if path == "/game_smanor.Api/QuestFinishReward":
            required = {"cateGoryType", "activityType", "seasonId",
                        "questId", "currentValue", "round"}
            if (not isinstance(data, dict) or set(data) != required
                    or any(type(data[key]) is not int for key in required - {"round"})
                    or data["cateGoryType"] != 1 or data["activityType"] != 0
                    or data["questId"] not in (16, 17, 18) or data["currentValue"] != 1
                    or not 0 <= data["seasonId"] <= 2_147_483_647
                    or not isinstance(data["round"], str) or len(data["round"]) != 6
                    or not data["round"].isascii() or not data["round"].isdigit()):
                raise FarmError("农场仅允许领取已核实的普通种收任务")
        if path in ("/game_smanor.Api/SignInPage", "/game_smanor.Api/SignIn") and data != {}:
            raise FarmError("农场基础签到仅允许空请求参数")
        if path == "/game_smanor.Api/Activity" and (
                not isinstance(data, dict) or set(data) != {"aid"}
                or type(data["aid"]) is not int or data["aid"] != -1):
            raise FarmError("农场活动仅允许读取当前活动")
        if path == "/game_smanor.Api/PropList" and data != {}:
            raise FarmError("农场道具库存仅允许空请求参数")
        if path == "/game_smanor.Api/WarehouseList" and data != {}:
            raise FarmError("农场果实仓库仅允许空请求参数")
        if path == "/game_smanor.Api/WarehouseSellAll":
            required = {"bids", "totalCoin", "tid", "guideId", "groups"}
            if not isinstance(data, dict) or set(data) != required:
                raise FarmError("农场出售请求字段未经核实，未出售")
            bids, groups = data["bids"], data["groups"]
            if (not isinstance(bids, list) or len(bids) != 1
                    or not isinstance(groups, list) or groups != []):
                raise FarmError("农场出售仅允许单批次单果实，未出售")
            row = bids[0]
            if (not isinstance(row, dict) or set(row) != {"bid", "num"}
                    or type(row["bid"]) is not int or row["bid"] <= 0
                    or type(row["num"]) is not int or row["num"] != 1
                    or type(data["totalCoin"]) is not int or data["totalCoin"] <= 0
                    or type(data["guideId"]) is not int or data["guideId"] not in (0, 3)
                    or not isinstance(data["tid"], str) or not data["tid"]
                    or len(data["tid"]) > 512):
                raise FarmError("农场出售参数未经核实，未出售")
        season_key = ("aid" if path == "/game_smanor.Api/FlyFlowerInfo" else
                      "seasonId" if path in ("/game_smanor.Api/SeasonPassInfo",
                                             "/game_smanor.Api/SeasonPassRewards") else None)
        if season_key and (not isinstance(data, dict) or set(data) != {season_key}
                           or type(data[season_key]) is not int
                           or not 0 < data[season_key] <= 2_147_483_647):
            raise FarmError("农场赛季请求仅允许已确认的活动或赛季编号")
        url = _ORIGIN + path + "?t=" + str(int(time.time() * 1000))
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        headers = {"Accept": "application/json", "Content-Type": "application/json",
                   "X-GOpen-App-Id": _APP_ID, "X-GOpen-Id": self.session["openid"],
                   "X-GOpen-Ts": str(int(time.time() + .5)),
                   "X-GOpen-Session-Key": self.session["session_key"]}
        headers["X-GOpen-Sign"] = _signature(url, body, headers, self.session["session_key"])
        return self._post(url, data, headers)


def _same_singer(farm, singer):
    if _int(farm.request(_SINGER_PATH, {}).get("singerId")) != singer:
        raise FarmError("农场当前守护歌手与所选勋章不同，未切换或种收")


def _rows(farm, method, key):
    data = farm.request("/game_smanor.Api/" + method, {"ver": 2} if method == "Lands" else {})
    rows = data.get(key)
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise FarmError("农场资源状态不完整，已停止本次动作")
    return rows


def _free_flower_ids(config):
    section = config.get("plants")
    plants = section.get("plants") if isinstance(section, dict) else None
    if not isinstance(plants, list):
        raise FarmError("农场缺少乐迷花配置，未种收")
    ids = set()
    for p in plants:
        if (isinstance(p, dict) and p.get("name") == "乐迷花"
                and _int(p.get("isOpen")) == 1 and _int(p.get("hCnt")) == 1
                and _int(p.get("lvCoinPrice")) == 0 and p.get("kbPack") == []
                and p.get("adPack") == [] and _int(p.get("adPackNum")) == 0
                and _int(p.get("pT")) == 0 and 0 < _int(p.get("baseT")) <= 90
                and _int(p.get("scene")) == 1 and _int(p.get("pId")) > 0):
            ids.add(_int(p["pId"]))
    return ids


def _seed_count(seeds, pid):
    return sum(max(0, _int(s.get("num"), 0)) for s in seeds
               if _int(s.get("pId")) == pid)


def _ordinary_seed(seeds, flower_ids):
    return next((s for s in seeds if _int(s.get("pId")) in flower_ids
                 and _int(s.get("num")) > 0 and _int(s.get("bId")) > 0
                 and s.get("cts") == [] and _int(s.get("score"), 0) <= 30), None)


def _claim_free_flower(farm, flower_ids, seeds, singer, clock):
    """官方 buyType=0 免费分支，每日仅领一颗；SeedList 独立确认到账。"""
    shop = farm.request("/game_smanor.Api/ShopList",
                        {"shopT": 18, "page": 0, "seasonId": 0, "guideId": 0})
    items = shop.get("seeds")
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise FarmError("免费乐迷花库存状态不完整，未领取")
    # round 使用服务端当前库存的原值；跨日的旧库存不能继续领取。
    round_value = shop.get("round")
    today = datetime.fromtimestamp(clock(), timezone(timedelta(hours=8))).strftime("%y%m%d")
    if not isinstance(round_value, str) or round_value != today:
        raise FarmError("免费乐迷花库存日期尚未确认，未领取")
    free = [i for i in items if i.get("name") == "乐迷花"
            and _int(i.get("oriId")) in flower_ids and _int(i.get("goodType")) == 1
            and _int(i.get("buyType")) == 0 and i.get("isKb") is False
            and _int(i.get("packId")) == 0 and _int(i.get("adId")) == 0
            and _int(i.get("adWatchCount")) == 0 and _int(i.get("num")) == 1
            and _int(i.get("dNum")) == 1 and _int(i.get("id")) > 0]
    item = next((i for i in free if _int(i.get("lNum")) == 1
                 and _int(i.get("alBuyNum")) == 0), None)
    if item is None:
        if free and all(_int(i.get("lNum")) == 0 and _int(i.get("alBuyNum")) == 1 for i in free):
            return seeds, 0, "今日免费种子已领完，暂无可种的普通乐迷花种子"
        if not items:
            return seeds, 0, "商店未返回种子，暂无可种的普通乐迷花种子"
        return seeds, 0, "暂无可种的普通乐迷花种子，商店未确认可领的免费库存"
    _same_singer(farm, singer)
    tid = farm.request("/game_smanor.Api/Tid", {}).get("tid")
    if not isinstance(tid, str) or not tid or len(tid) > 512:
        raise FarmError("未取得免费领取流水，未领取乐迷花")
    try:
        # 官方免费按钮仅进入 FreeBuy；展示用 priceCoin/priceKb 不参与请求。
        farm.request("/game_smanor.Api/FreeBuy",
                     {"tid": tid, "shopT": 18, "gId": _int(item["id"]),
                      "round": round_value})
        after = _rows(farm, "SeedList", "seeds")
        pid = _int(item["oriId"])
        if _seed_count(after, pid) != _seed_count(seeds, pid) + 1:
            raise FarmError("免费乐迷花已提交领取，库存尚未确认，未重复领取")
    except FarmError as exc:
        raise FarmError(str(exc), changed=True) from None
    return after, 1, ""


def _sign_in_page(page, clock):
    """只接受当前北京时间的完整签到状态，不把弹窗或补签字段当成签到。"""
    if not isinstance(page, dict):
        raise FarmError("农场签到状态不完整，未签到")
    now = clock()
    zone = timezone(timedelta(hours=8))
    today = datetime.fromtimestamp(now, zone)
    date = (_int(page.get("year")), _int(page.get("month")),
            _int(page.get("currentDay")))
    server_ts = _int(page.get("serverTs"))
    expected_end = int((today.replace(hour=0, minute=0, second=0, microsecond=0)
                        + timedelta(days=1)).timestamp())
    if (date != (today.year, today.month, today.day)
            or abs(server_ts - now) > 300
            or _int(page.get("todayEndTs")) != expected_end
            or _int(page.get("endTs")) < expected_end):
        raise FarmError("农场签到日期尚未确认，未签到")
    signed = page.get("todaySigned")
    count = _int(page.get("signedCount"))
    rows = page.get("dayList")
    if not isinstance(signed, bool) or count < 0 or not isinstance(rows, list):
        raise FarmError("农场签到状态不完整，未签到")
    current = [row for row in rows if isinstance(row, dict)
               and _int(row.get("day")) == today.day]
    if (len(current) != 1 or not isinstance(current[0].get("isSigned"), bool)
            or current[0]["isSigned"] is not signed):
        raise FarmError("农场今日签到状态不一致，未签到")
    return date, count, signed, current[0]


def _sign_in_rewards(rows):
    """只保留公开奖励类型、道具和数量，不将账号响应写进结果。"""
    if not isinstance(rows, list) or not rows or len(rows) > 100:
        raise FarmError("农场基础签到奖励未确认")
    amounts = {}
    for row in rows:
        if not isinstance(row, dict):
            raise FarmError("农场基础签到奖励未确认")
        kind, item, num = (_int(row.get(key)) for key in
                           ("itemType", "itemId", "itemNum"))
        if min(kind, item, num) <= 0:
            raise FarmError("农场基础签到奖励未确认")
        amounts[kind, item] = amounts.get((kind, item), 0) + num
    return [{"itemType": kind, "itemId": item, "itemNum": num}
            for (kind, item), num in sorted(amounts.items())]


def claim_free_daily_sign_in(farm, singer, *, clock=time.time):
    """只领取当天基础奖励，并核对实际道具、种子或金币的库存变化。"""
    from .farm_signin import claim_daily
    return claim_daily(farm, singer, clock)


def _quest_reward_message(farm_quest):
    if (not farm_quest or farm_quest.get("state") != "claimed"
            or farm_quest.get("verified") is not True):
        return ""
    rewards = farm_quest.get("rewards") or []
    coins = sum(_int(item.get("itemNum"), 0) for item in rewards
                if item.get("itemType") == 2 and item.get("itemId") == 886)
    sticks = sum(_int(item.get("itemNum"), 0) for item in rewards
                 if item.get("itemType") == 2 and item.get("itemId") == 1014)
    return f"农场已达标免费任务已领奖（{coins} 金币、{sticks} 应援棒，独立奖励）；"


def _result(planted, harvested, changed, claimed=0, sign_in=None, season_pass=None,
            farm_quest=None, stop_reason="", cleared=0):
    sign_in = sign_in or {"state": "not_checked", "rewards": []}
    season_pass = season_pass or {"state": "not_checked", "claimed_tiers": 0,
                                  "rewards": [], "changed": False, "verified": False}
    farm_quest = farm_quest or {"state": "not_checked", "claimed_tasks": 0,
                                "rewards": [], "changed": False, "verified": False}
    prefix = {"signed": "农场基础签到已领取（独立奖励）；",
              "already_signed": "农场今日已签到；",
              "failed": "农场基础签到预检未通过，本次未领取；"}.get(sign_in["state"], "")
    if season_pass.get("state") == "claimed" and season_pass.get("verified") is True:
        prefix += f"农场免费通行证已领取 {season_pass['claimed_tiers']} 档（独立道具奖励）；"
    elif season_pass.get("state") == "failed":
        prefix += "农场免费通行证预检未通过，本次未领取；"
    if farm_quest.get("state") == "claimed" and farm_quest.get("verified") is True:
        prefix += _quest_reward_message(farm_quest)
    elif farm_quest.get("state") == "failed":
        prefix += "农场免费任务领奖预检未通过，本次未领取；"
    if cleared:
        prefix += "已收获 1 株成熟普通作物腾地，果实已入库。"
    progress = f"乐迷花免费领取 {claimed} 颗、实际种植 {planted} 朵、收获 {harvested} 朵"
    if stop_reason:
        progress = f"{progress}。{stop_reason}" if any((claimed, planted, harvested)) else stop_reason
    return {"ok": True, "planted": planted, "harvested": harvested, "stop_reason": stop_reason,
            "claimed": claimed, "changed": changed, "cleared": cleared,
            "farm_sign_in": sign_in, "season_pass": season_pass, "farm_quest": farm_quest,
            "msg": prefix + progress}


def run_free_farm(farm, singer, need, *, clock=time.time, sleep=time.sleep,
                  claim_season_rewards=False, claim_quest_rewards=False,
                  existing_only=False, can_continue=None, allow_harvest=False):
    """真实种收至多三朵，等待自然成熟；完成勋章仍须由调用方回读确认。"""
    need = min(3, max(0, _int(need, 0)))
    if not need:
        return _result(0, 0, False)
    _same_singer(farm, singer)
    config = farm.request("/game_smanor.Api/Cnf", {"vPlant": 0, "vBase": 0})
    flower_ids = _free_flower_ids(config)
    if not flower_ids:
        raise FarmError("农场未明确提供免费普通乐迷花，未种收")
    season_pass = None
    if claim_season_rewards:
        from modules.qq_tasks.farm_rewards import claim_free_season_pass
        try:
            season_pass = claim_free_season_pass(farm, singer, clock=clock)
        except FarmError as exc:
            if exc.changed:
                raise
            season_pass = {"state": "failed", "claimed_tiers": 0, "rewards": [],
                           "changed": False, "verified": False}
    farm_quest = None
    if claim_quest_rewards:
        from modules.qq_tasks.farm_quests import claim_free_quests
        try:
            farm_quest = claim_free_quests(farm, singer)
        except FarmError as exc:
            if exc.changed:
                raise
            farm_quest = {"state": "failed", "claimed_tasks": 0, "rewards": [],
                          "changed": False, "verified": False}
    planted = harvested = claimed = cleared = 0
    changed = bool((season_pass and season_pass.get("changed"))
                   or (farm_quest and farm_quest.get("changed")))
    claim_checked = False
    stop_reason = ""
    try:
        for _ in range(need):
            lands = _rows(farm, "Lands", "lds")
            flowers = [l for l in lands if _int(l.get("pId")) in flower_ids
                       and l.get("isUk") is True and l.get("lock") is False
                       and l.get("cts") == [] and _int(l.get("adPackId")) == 0
                       and _int(l.get("packId")) == 0 and _int(l.get("score"), 0) <= 30]
            land = min(flowers, key=lambda l: _int(l.get("endT"))) if flowers else None
            if land is None:
                usable = [l for l in lands if l.get("isUk") is True and l.get("lock") is False
                          and _int(l.get("pT", 0)) == 0 and _int(l.get("seq")) > 0]
                empty = next((l for l in usable if _int(l.get("pId")) == 0), None)
                if not usable or (empty is None and existing_only):
                    stop_reason = "没有可用空地，也没有可直接收获的普通乐迷花"
                    break
                # 满地时也先确认种子。只在已经有可种的普通乐迷花时才考虑腾地。
                seeds = _rows(farm, "SeedList", "seeds")
                seed = _ordinary_seed(seeds, flower_ids)
                if seed is None and existing_only:
                    stop_reason = "尚无补充的普通乐迷花种子"
                    break
                if seed is None and not claim_checked:
                    claim_checked = True
                    seeds, claimed, stop_reason = _claim_free_flower(farm, flower_ids, seeds, singer, clock)
                    changed = changed or claimed > 0
                    seed = _ordinary_seed(seeds, flower_ids)
                if seed is None:
                    stop_reason = stop_reason or "已领每日免费种子，暂无更多可种的普通种子"
                    break
                if empty is None:
                    if allow_harvest is not True or cleared:
                        stop_reason = "没有可用空地，普通乐迷花种子已保留，未收取其他作物"
                        break
                    from .farm_plot import make_flower_plot
                    empty, cleared, stop_reason = make_flower_plot(
                        farm, singer, config, lands, clock=clock, can_continue=can_continue)
                    changed = changed or bool(cleared)
                    if empty is None:
                        break
                    seed = _ordinary_seed(_rows(farm, "SeedList", "seeds"), flower_ids)
                    if seed is None:
                        stop_reason = "普通乐迷花种子库存已变化，未继续种植"
                        break
                seq, pid = _int(empty["seq"]), _int(seed["pId"])
                _same_singer(farm, singer)
                if can_continue is not None and not can_continue():
                    raise FarmError("自动复核已停止，未继续种植")
                rd = int((clock() * 1000) % 10_000_000 + 1_000_000 * seq
                         + 10_000_000 * random.random())
                changed = True
                farm.request("/game_smanor.Api/Plant", {"seq": seq, "pId": pid,
                             "bId": _int(seed["bId"]), "rd": rd, "guideId": 0, "meta": {}})
                planted += 1
                land = next((l for l in _rows(farm, "Lands", "lds")
                             if _int(l.get("seq")) == seq and _int(l.get("pId")) == pid
                             and _int(l.get("rd")) == rd), None)
                if land is None:
                    raise FarmError("乐迷花种植已提交，地块尚未确认，未重复种植")
            seq, pid = _int(land.get("seq")), _int(land.get("pId"))
            if seq <= 0 or _int(land.get("begT")) <= 0 or _int(land.get("endT")) <= 0:
                raise FarmError("乐迷花生长状态不完整，未收获")
            remaining = _int(land["endT"]) - clock()
            if remaining > 90:
                stop_reason = "乐迷花还需超过 90 秒自然成熟，本次未催熟"
                break
            if remaining > 0:
                # 等待真实生长，不调用催熟或修改时间/收获凭证。
                wait = remaining + 1
                while wait > 0:
                    interval = min(30, wait)
                    sleep(interval)
                    wait -= interval
                    if can_continue is not None and not can_continue():
                        raise FarmError("自动复核已停止，待自然成熟后再收获")
            current = next((l for l in _rows(farm, "Lands", "lds")
                            if _int(l.get("seq")) == seq), {})
            if (current.get("lock") is not False or _int(current.get("pId")) != pid
                    or _int(current.get("begT")) != _int(land["begT"])
                    or not 0 < _int(current.get("endT")) <= clock()):
                raise FarmError("乐迷花成熟状态尚未确认，未收获")
            _same_singer(farm, singer)
            tid = farm.request("/game_smanor.Api/Tid", {}).get("tid")
            if not isinstance(tid, str) or not tid or len(tid) > 512:
                raise FarmError("未取得有效收获流水，未收获")
            if can_continue is not None and not can_continue():
                raise FarmError("自动复核已停止，未继续收获")
            changed = True
            result = farm.request("/game_smanor.Api/Harvest", {"seq": seq, "pId": pid,
                                  "guideId": 0, "tid": tid, "ver": 1})
            if _int(result.get("errCode")) != 0 or result.get("verifyUrl"):
                raise FarmError("乐迷花收获未确认或需官方验证，未重试")
            after = next((l for l in _rows(farm, "Lands", "lds")
                          if _int(l.get("seq")) == seq), {})
            if _int(after.get("pId")) != 0:
                raise FarmError("乐迷花收获已提交，地块尚未确认，未重复收获")
            harvested += 1
        if (harvested or cleared) and claim_quest_rewards:
            from modules.qq_tasks.farm_quests import claim_after_growth
            farm_quest = claim_after_growth(farm, singer, farm_quest,
                                            planted=planted, harvested=harvested + cleared)
    except FarmError as exc:
        progress = ("已收获 1 株成熟普通作物腾地，果实已入库。" if cleared else "")
        if claimed:
            progress += "已确认领取 1 颗免费乐迷花种子。"
        raise FarmError(_quest_reward_message(farm_quest) + progress + str(exc),
                        changed=changed or exc.changed, farm_quest=exc.farm_quest or farm_quest,
                        error_source=exc.error_source, error_code=exc.error_code) from None
    return _result(planted, harvested, changed, claimed, season_pass=season_pass,
                   farm_quest=farm_quest, stop_reason=stop_reason, cleared=cleared)


def perform_free_farm(client, task, *, allow_harvest=False):
    singer = parse_farm_target(task)
    need = max(0, _int(task.get("TotalTimes"), 0) - _int(task.get("AchievedTimes"), 0))
    if not need:
        return _result(0, 0, False)
    # 复用账号现有登录态，独立游戏会话只保存在本次执行内存中。
    farm = FarmClient(client.cookie, getattr(client, "user_agent",
                      "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120.0 Mobile Safari/537.36"))
    # 通行证首次实测档位已变已领，但道具库存未增加；保留独立排障入口，
    # 未确认到账前不在日常种收中再次尝试。
    return run_free_farm(farm, singer, need, claim_quest_rewards=True,
                         allow_harvest=allow_harvest)


def resume_free_flowers(client, task, can_continue):
    """仅接续已有普通乐迷花的种收，不再领种、签到或领取农场奖励。"""
    singer = parse_farm_target(task)
    need = _int(task.get("TotalTimes"), 0) - _int(task.get("AchievedTimes"), 0)
    if not 0 < need <= 3 or not can_continue():
        return _result(0, 0, False)
    from modules.qq_tasks.core import QQ_UA
    return run_free_farm(FarmClient(client.cookie, QQ_UA), singer, need,
                         existing_only=True, can_continue=can_continue)
