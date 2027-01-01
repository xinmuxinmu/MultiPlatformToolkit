"""飞花免费轨领奖，核对档位及库存。日常任务只处理明确直接发放的种子。"""
from __future__ import annotations

import time

from .farm_actions import FarmError, _same_singer


_API = "/game_smanor.Api/"
_ACTIVITY = 1
_ALLOWED = (104, 1018)
# 直接发放的赛季种子：274 天山雪莲（赛季 8）、319（2027-01 赛季 9 预览奖励）。
# 与乐迷花 212 和需要展开的赛季种子袋分开核对。
_DIRECT_SEEDS = ((100, 274), (100, 319))


class SeasonPassError(FarmError):
    """只携带安全状态；changed 表示写请求可能已生效，不允许重放。"""

    def __init__(self, message, *, changed=False, readback=None,
                 error_source=None, error_code=None):
        super().__init__(message, changed=changed, error_source=error_source,
                         error_code=error_code)
        self.readback = readback or {}
        self.season_pass = {
            "state": "unconfirmed" if changed else "failed",
            "claimed_tiers": 0, "rewards": [], "changed": changed,
            "verified": False, "readback": self.readback,
        }


def _number(value, *, positive=False):
    if isinstance(value, bool):
        raise SeasonPassError("通行证数字字段无效，未重复领取")
    if isinstance(value, str):
        if not value.isascii() or not value.isdigit() or len(value) > 16:
            raise SeasonPassError("通行证数字字段无效，未重复领取")
        value = int(value)
    if not isinstance(value, int) or value < int(positive) or value > 2**53 - 1:
        raise SeasonPassError("通行证数字字段无效，未重复领取")
    return value


def _safe_error(exc, stage):
    source = getattr(exc, "error_source", None)
    code = getattr(exc, "error_code", None)
    item = {"stage": stage}
    if source in ("http", "api", "transport", "verification"):
        item["source"] = source
    if isinstance(code, int) and not isinstance(code, bool):
        item["code"] = code
    return item


def _result(state, *, tiers=0, rewards=None, changed=False, verified=False, readback=None):
    result = {"state": state, "claimed_tiers": tiers, "rewards": rewards or [],
              "changed": changed, "verified": verified}
    if readback is not None:
        result["readback"] = readback
    return result


def _reward_list(rows, *, allowed=False):
    if not isinstance(rows, list) or len(rows) > 100:
        raise SeasonPassError("通行证奖励预览不完整，未重复领取")
    counts = {}
    for row in rows:
        if not isinstance(row, dict):
            raise SeasonPassError("通行证奖励预览不完整，未重复领取")
        kind = _number(row.get("itemType"), positive=True)
        item = _number(row.get("itemId"), positive=True)
        count = _number(row.get("itemNum"), positive=True)
        if (row.get("cts") != [] or row.get("score") != ""
                or _number(row.get("Bid")) != 0
                or (allowed and (kind, item) != _ALLOWED and (kind, item) not in _DIRECT_SEEDS)):
            raise SeasonPassError("通行证奖励超出已核对的免费范围，未重复领取")
        counts[kind, item] = counts.get((kind, item), 0) + count
    return tuple((kind, item, count) for (kind, item), count in sorted(counts.items()))


def _public_rewards(rewards):
    return [{"itemType": kind, "itemId": item, "itemNum": count}
            for kind, item, count in rewards]


def _response_shape(data):
    """仅固定字段存在性、JSON类型和公开奖励编号，不保存原响应。"""
    result = {"type": type(data).__name__}
    if not isinstance(data, dict):
        return result
    known = ("rewards", "rewardArr", "code", "errCode", "error_code", "message")
    result["fields"] = [key for key in known if key in data]
    result["other_field_count"] = sum(key not in known for key in data)
    if "rewards" not in data:
        return result
    rewards = data["rewards"]
    result["rewards_type"] = type(rewards).__name__
    if not isinstance(rewards, list):
        return result
    result["rewards_count"] = len(rewards)
    result["reward_items"] = []
    for row in rewards[:20]:
        item = {"type": type(row).__name__}
        if isinstance(row, dict):
            item["fields"] = [key for key in ("itemType", "itemId", "itemNum", "Bid", "cts", "score")
                              if key in row]
            for key in ("itemType", "itemId", "itemNum"):
                try:
                    item[key] = _number(row.get(key), positive=True)
                except SeasonPassError:
                    pass
        result["reward_items"].append(item)
    return result


def _seed_totals(data):
    if (not isinstance(data, dict) or not isinstance(data.get("seeds"), list)
            or len(data["seeds"]) > 10000):
        raise SeasonPassError("种子诊断列表不完整")
    result = {}
    for row in data["seeds"]:
        if not isinstance(row, dict):
            raise SeasonPassError("种子诊断列表不完整")
        plant, count = _number(row.get("pId"), positive=True), _number(row.get("num"))
        result[plant] = result.get(plant, 0) + count
    return result


def _activity(data, now):
    if not isinstance(data, dict) or not isinstance(data.get("pls"), list):
        raise SeasonPassError("飞花活动列表不完整，未领取通行证奖励")
    if abs(_number(data.get("tn"), positive=True) - now) > 300:
        raise SeasonPassError("飞花活动时间尚未确认，未领取通行证奖励")
    rows = data["pls"]
    if any(not isinstance(row, dict) for row in rows):
        raise SeasonPassError("飞花活动列表不完整，未领取通行证奖励")
    matches = [row for row in rows if _number(row.get("aid")) == _ACTIVITY]
    if not matches:
        return None
    if len(matches) != 1:
        raise SeasonPassError("飞花活动绑定不唯一，未领取通行证奖励")
    row = matches[0]
    season = _number(row.get("seasonId"), positive=True)
    start = _number(row.get("begT"), positive=True)
    end = _number(row.get("endT"), positive=True)
    if start >= end:
        raise SeasonPassError("飞花活动时段无效，未领取通行证奖励")
    if not start <= now < end:
        return None
    return season, end


def _fly_info(data, season):
    if (not isinstance(data, dict) or _number(data.get("aid")) != _ACTIVITY
            or _number(data.get("seasonId"), positive=True) != season
            or not isinstance(data.get("warOrderIsOpen"), bool)):
        raise SeasonPassError("飞花通行证赛季绑定未确认，未重复领取")
    return data["warOrderIsOpen"]


def _preview(data, end, now):
    if (not isinstance(data, dict) or not isinstance(data.get("payState"), bool)
            or not isinstance(data.get("orderList"), list)
            or not 1 <= len(data["orderList"]) <= 500):
        raise SeasonPassError("通行证完整预览缺失，未重复领取")
    if (abs(_number(data.get("st"), positive=True) - now) > 300
            or _number(data.get("endTs"), positive=True) != end or now >= end):
        raise SeasonPassError("通行证赛季时间未确认，未重复领取")
    result, seen = [], set()
    for row in data["orderList"]:
        if not isinstance(row, dict):
            raise SeasonPassError("通行证档位预览不完整，未重复领取")
        level = _number(row.get("progressId"), positive=True)
        progress = _number(row.get("progress"))
        required = _number(row.get("progressConf"))
        claimed, paid_claimed = row.get("rewardState"), row.get("payRewardState")
        if (level in seen or not isinstance(claimed, bool)
                or not isinstance(paid_claimed, bool)
                or (claimed and progress < required)
                or (paid_claimed and (not data["payState"] or progress < required))):
            raise SeasonPassError("通行证档位状态不一致，未重复领取")
        seen.add(level)
        free = _reward_list(row.get("rewards"))
        paid = _reward_list(row.get("payRewards"))
        eligible = progress >= required and not claimed
        if eligible:
            if not free:
                raise SeasonPassError("通行证可领奖档位缺少奖励，未重复领取")
            _reward_list(row["rewards"], allowed=True)
        result.append({"level": level, "progress": progress, "required": required,
                       "claimed": claimed, "paid_claimed": paid_claimed,
                       "free": free, "paid": paid, "eligible": eligible})
    return sorted(result, key=lambda row: row["level"]), data["payState"]


def _inventory(data):
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise SeasonPassError("赛季种子袋库存不完整，未重复领取")
    total, seen = 0, set()
    for row in data["items"]:
        if not isinstance(row, dict):
            raise SeasonPassError("赛季种子袋库存不完整，未重复领取")
        item = _number(row.get("id"), positive=True)
        count = _number(row.get("num"))
        if (item in seen or not isinstance(row.get("lock"), bool)
                or not isinstance(row.get("boxContent"), list)):
            raise SeasonPassError("赛季种子袋库存结构未确认，未重复领取")
        seen.add(item)
        if item == _ALLOWED[1]:
            if row["lock"] or row["boxContent"]:
                raise SeasonPassError("赛季种子袋库存属性未确认，未重复领取")
            total += count
    return total


def _readback(farm, singer, season, end, before, inventory, expected, clock, seed_before, *, direct_seed=None):
    """未知写结果也只读一次；单项失败不妨碍取得其余安全状态。"""
    result = {"complete": False, "singer_matches": False, "activity_matches": False,
              "reward_states_confirmed": False, "progress_unchanged": False,
              "inventory_before": inventory, "errors": []}
    try:
        _same_singer(farm, singer)
        result["singer_matches"] = True
    except Exception as exc:
        result["errors"].append(_safe_error(exc, "singer"))
    try:
        result["activity_matches"] = _fly_info(
            farm.request(_API + "FlyFlowerInfo", {"aid": _ACTIVITY}), season)
    except Exception as exc:
        result["errors"].append(_safe_error(exc, "activity"))
    try:
        after, pay = _preview(farm.request(_API + "SeasonPassInfo",
                                         {"seasonId": season}), end, clock())
        result["premium_locked"] = not pay
        wanted = {row["level"] for row in before if row["eligible"]}
        result["claimed_tiers"] = sum(row["claimed"] for row in after if row["level"] in wanted)
        result["reward_states_confirmed"] = (
            len(after) == len(before) and not pay
            and all(a["level"] == b["level"]
                    and a["claimed"] is (True if b["eligible"] else b["claimed"])
                    and a["paid_claimed"] is b["paid_claimed"]
                    for a, b in zip(after, before)))
        result["progress_unchanged"] = (len(after) == len(before) and all(
            all(a[key] == b[key] for key in ("level", "progress", "required", "free", "paid"))
            for a, b in zip(after, before)))
    except Exception as exc:
        result["errors"].append(_safe_error(exc, "pass_info"))
    try:
        if direct_seed:
            after_count = _seed_totals(farm.request(_API + "SeedList", {})).get(direct_seed[1], 0)
        else:
            after_count = _inventory(farm.request(_API + "PropList", {}))
        result.update(inventory_after=after_count, inventory_delta=after_count - inventory,
                      inventory_confirmed=after_count == inventory + expected)
    except Exception as exc:
        result["errors"].append(_safe_error(exc, "inventory"))
    result["complete"] = bool(not result["errors"] and all(result.get(key) is True for key in (
        "singer_matches", "activity_matches", "premium_locked", "reward_states_confirmed",
        "progress_unchanged", "inventory_confirmed")))
    if direct_seed:
        return result
    # 只读诊断：BOX预览可能被服务端直接展开。它不替代既有成功门槛。
    try:
        seed_after = _seed_totals(farm.request(_API + "SeedList", {}))
        diagnostic = {"after_total": sum(seed_after.values()), "verified": False}
        if seed_before is not None:
            changes = [{"pId": plant, "before": seed_before.get(plant, 0),
                        "after": seed_after.get(plant, 0),
                        "delta": seed_after.get(plant, 0) - seed_before.get(plant, 0)}
                       for plant in sorted(set(seed_before) | set(seed_after))
                       if seed_before.get(plant, 0) != seed_after.get(plant, 0)]
            diagnostic.update(before_total=sum(seed_before.values()), changes=changes[:20],
                              change_count=len(changes), verified=True)
        result["seed_readback"] = diagnostic
    except Exception as exc:
        result["seed_readback"] = {"verified": False, "error": _safe_error(exc, "seed_after")}
    return result


def claim_free_season_pass(farm, singer, *, clock=time.time, direct_only=False):
    """接口一次领取所有可领档位。奖励混合或不在核对范围内时整批保留。"""
    try:
        _same_singer(farm, singer)
        activity = _activity(farm.request(_API + "Activity", {"aid": -1}), clock())
        if activity is None:
            return _result("skipped")
        season, end = activity
        if not _fly_info(farm.request(_API + "FlyFlowerInfo", {"aid": _ACTIVITY}), season):
            return _result("skipped")
        rows, premium = _preview(farm.request(_API + "SeasonPassInfo",
                                             {"seasonId": season}), end, clock())
        if premium:
            return _result("skipped")
        eligible = [row for row in rows if row["eligible"]]
        if not eligible:
            return _result("nothing_available", verified=True)
        kinds = {reward[:2] for row in eligible for reward in row["free"]}
        single = next(iter(kinds)) if len(kinds) == 1 else None
        direct_seed = single if single in _DIRECT_SEEDS else None
        if not direct_seed and (direct_only or kinds != {_ALLOWED}):
            return _result("skipped")
        amount = sum(reward[2] for row in eligible for reward in row["free"])
        expected = ((*(direct_seed or _ALLOWED), amount),)
        seed_before, seed_error = None, None
        if direct_seed:
            inventory = _seed_totals(farm.request(_API + "SeedList", {})).get(direct_seed[1], 0)
        else:
            inventory = _inventory(farm.request(_API + "PropList", {}))
            try:
                seed_before = _seed_totals(farm.request(_API + "SeedList", {}))
            except Exception as exc:
                seed_error = _safe_error(exc, "seed_before")
        _same_singer(farm, singer)
    except SeasonPassError:
        raise
    except Exception as exc:
        safe = _safe_error(exc, "preview")
        raise SeasonPassError("免费通行证预检失败，未领取",
                              error_source=safe.get("source"), error_code=safe.get("code")) from None

    failure, response_shape = None, {"type": "unavailable"}
    try:
        response = farm.request(_API + "SeasonPassRewards", {"seasonId": season})
        response_shape = _response_shape(response)
        if not isinstance(response, dict) or _reward_list(response.get("rewards"), allowed=True) != expected:
            raise SeasonPassError("免费通行证返回奖励与完整预览不一致")
    except Exception as exc:
        failure = _safe_error(exc, "claim")
    readback = _readback(farm, singer, season, end, rows, inventory, amount, clock, seed_before,
                         direct_seed=direct_seed)
    readback["response_shape"] = response_shape
    if seed_error is not None:
        readback["seed_readback"]["preview_error"] = seed_error
    if failure is not None or not readback["complete"]:
        if failure is not None:
            readback["errors"].insert(0, failure)
        raise SeasonPassError("免费通行证领奖已提交，结果尚未完整确认，未重复领取",
                              changed=True, readback=readback,
                              error_source=(failure or {}).get("source"),
                              error_code=(failure or {}).get("code")) from None
    return _result("claimed", tiers=len(eligible), rewards=_public_rewards(expected),
                   changed=True, verified=True, readback=readback)
