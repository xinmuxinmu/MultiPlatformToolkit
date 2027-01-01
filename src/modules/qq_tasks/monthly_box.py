"""勋章当月宝箱。仅领取已经解锁的普通乐迷值，单次提交后核对每个档位。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
import time

_SERVICE = "music.medalHall.MedalTreasureBoxSrv"
_BEIJING = timezone(timedelta(hours=8))


class BoxError(Exception):
    pass


def _uint(value):
    if type(value) is not int or value < 0:
        raise BoxError("宝箱数值未确认")
    return value


def _snapshot(client, mid, clock):
    code, data = client._medal_call(_SERVICE, "GetBoxHomePage", {"MedalID": mid, "BoxID": "", "From": ""})
    if code != 0 or not isinstance(data, dict):
        raise BoxError("当月宝箱读取失败")
    if data.get("BoxStatus") != 1 or not data.get("BoxID"):
        return None
    now = clock()
    local = datetime.fromtimestamp(now, _BEIJING)
    box = data["BoxID"]
    # 2026-12 的服务端 BoxID 为 3100-2026-12，2027-01 变为 3100-2027-1（月份不补零）。
    month = re.fullmatch(re.escape(mid) + r"-([0-9]{4})-([0-9]{1,2})", box)
    related = data.get("RelatedMedal")
    end = str(data.get("EndTs"))
    if (not isinstance(related, dict) or str(related.get("MedalID")) != mid
            or not month or int(month.group(1)) != local.year or int(month.group(2)) != local.month
            or not re.fullmatch(r"[0-9]{10}", end) or int(end) <= now
            or _uint(data.get("BoxStatus")) != 1 or _uint(related.get("State")) not in (1, 2)):
        raise BoxError("宝箱月份或所属勋章未确认")
    exp = _uint(data.get("CurBoxExp"))
    rows = data.get("LevelItems")
    if not isinstance(rows, list) or len(rows) > 200:
        raise BoxError("宝箱档位不完整")
    rewards, seen, levels, limits = {}, set(), set(), []
    for tier in rows:
        if not isinstance(tier, dict):
            raise BoxError("宝箱档位不完整")
        level = _uint(tier.get("Level"))
        minimum = _uint(tier.get("MinBoxExp"))
        if not level or level in levels:
            raise BoxError("宝箱档位不唯一")
        levels.add(level)
        for track in ("NormalRewards", "SuperRewards"):
            entries = tier.get(track)
            if not isinstance(entries, list):
                raise BoxError("宝箱奖励归属不明确")
            for item in entries:
                if not isinstance(item, dict):
                    raise BoxError("宝箱奖励格式有变")
                rid = item.get("ID")
                if not isinstance(rid, str) or not rid or rid in seen:
                    raise BoxError("宝箱奖励编号不唯一")
                seen.add(rid)
                if (track != "NormalRewards" or item.get("CategID") != "fan_value"
                        or item.get("Name") != "乐迷值" or _uint(item.get("Sp")) != 0):
                    continue
                if (not re.fullmatch(re.escape(box) + rf"@{level}-[0-9]{{1,20}}", rid)
                        or not 1 <= _uint(item.get("Num")) <= 1000000
                        or _uint(item.get("Status")) not in (0, 1, 2, 3)):
                    raise BoxError("普通乐迷值奖励格式有变")
                if item["Status"] == 1 and exp < minimum:
                    raise BoxError("宝箱经验与可领状态不符")
                if exp < minimum and item["Status"] == 0:
                    limits.append(minimum)
                rewards[rid] = (item["Status"], item["Num"], minimum)
    return {"box": box, "end": int(end), "exp": exp, "next": min(limits, default=0), "rewards": rewards}


def claim_available(client, medal_id, *, clock=time.time):
    """不打开购买、抽奖、上月补领或超级宝箱。不给本地状态填充未经确认的奖项。"""
    mid = str(medal_id)
    if not re.fullmatch(r"[1-9][0-9]{0,18}", mid):
        return {"state": "skipped"}
    try:
        before = _snapshot(client, mid, clock)
    except Exception:
        return {"state": "error", "msg": "当月宝箱读取或校验失败，未提交领奖"}
    if not before:
        return {"state": "skipped"}
    ids = [rid for rid, row in before["rewards"].items() if row[0] == 1]
    progress = {"exp": before["exp"], "next": before["next"]}
    if not ids:
        note = f"，经验 {before['exp']}/{before['next']}" if before["next"] else ""
        return {"state": "nothing_available", **progress, "msg": "当月宝箱暂无可领的普通乐迷值" + note}
    if clock() >= before["end"]:
        return {"state": "skipped"}
    accepted = False
    try:
        code, result = client._medal_call(_SERVICE, "ClaimBoxRewards", {"RewardIDs": ids})
        answers = result.get("MapResult") if isinstance(result, dict) else None
        accepted = (code == 0 and isinstance(answers, dict) and set(answers) == set(ids)
                    and all(type(n) is int and n == 0 for n in answers.values()))
    except Exception:
        pass  # 未知写入也只允许查询，不重发。
    try:
        after = _snapshot(client, mid, clock)
        if (accepted and after and before["box"] == after["box"] and before["end"] == after["end"]
                and after["exp"] >= before["exp"] and all(
                    after["rewards"].get(key) == (2, *before["rewards"][key][1:]) for key in ids)):
            amount = sum(before["rewards"][key][1] for key in ids)
            return {"state": "claimed", "verified": True, "count": len(ids), "amount": amount,
                    "exp": after["exp"], "next": after["next"],
                    "msg": f"当月宝箱已确认领取 {len(ids)} 项普通奖励，共 {amount} 乐迷值"}
    except Exception:
        pass
    return {"state": "unconfirmed", "verified": False, **progress,
            "msg": "当月宝箱领奖已提交，未能核实所有奖励，未重复提交"}
