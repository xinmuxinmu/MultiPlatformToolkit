"""音乐家族（乐迷家族）每周荣誉值阶梯奖励领取。

官方家族页 family_index.html 的领奖逻辑：读 GetFamilyDailyLevelRewards 拿到
每一档的 Status，把可领的档位按从高到低（「从后往前」）顺序领取，每次领取
消耗一次 ClaimChance。ClaimFamilyDailyLevelRewards 需要 FamilyID / MedalID /
RewardID / Level 四个字段，缺 Level 会返回 10000。
"""
from __future__ import annotations

import re
import time


MODULE = "music.medalHall.MedalFamilyTaskSrv"
MAX_CLAIMS = 3
CLAIM_INTERVAL = 1.5
STATUS_UNREACHED = 0     # 荣誉值未达标
STATUS_CLAIMABLE = 1     # 可领取
STATUS_CLAIMED = 2       # 已领取
STATUS_WAITING = 3       # 已达档但本周次数已用完
_ID_RE = re.compile(r"[0-9A-Za-z_\-@.]{1,128}")


class FamilyError(Exception):
    pass


def _int(value, default=0):
    if type(value) is int:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,12}", value):
        return int(value)
    return default


def family_rewards(client, medal_id: str, family_id: str) -> dict:
    """只读：本周荣誉值与各档领取状态。"""
    code, data = client._medal_call(MODULE, "GetFamilyDailyLevelRewards",
                                    {"FamilyID": family_id, "MedalID": str(medal_id)})
    if code != 0 or not isinstance(data, dict):
        raise FamilyError(f"家族奖励状态读取失败（code={code}）")
    rewards = []
    for item in (data.get("LevelRewards") or []):
        if not isinstance(item, dict):
            continue
        rewards.append({"level": _int(item.get("Level")),
                        "need": _int(item.get("HonorNeed")),
                        "status": _int(item.get("Status")),
                        "reward_id": str(item.get("RewardID") or ""),
                        "desc": str(item.get("Desc") or "")})
    rewards.sort(key=lambda row: row["level"])
    return {"honor": _int(data.get("WeekHonorValue")), "cur_level": _int(data.get("CurLevel")),
            "chance": _int(data.get("ClaimChance")), "rewards": rewards}


def claim_family_rewards(client, medal_id: str, *, family_id: str,
                         max_claims: int = MAX_CLAIMS) -> dict:
    """按「从后往前」（高档次优先）领取可领奖励，逐次回读确认。"""
    mid = str(medal_id)
    fid = str(family_id or "").strip()
    if not fid or not _ID_RE.fullmatch(fid):
        raise FamilyError("家族 ID 未配置（家族页分享链接里的 family_id）")
    before = family_rewards(client, mid, fid)
    claimed = []
    seen = set()
    for _ in range(max(0, min(max_claims, MAX_CLAIMS))):
        state = family_rewards(client, mid, fid)
        pending = [row for row in state["rewards"]
                   if row["status"] == STATUS_CLAIMABLE and row["reward_id"]
                   and row["reward_id"] not in seen]
        if not pending or state["chance"] <= 0:
            break
        # 从后往前：本周荣誉值达标且可领的最高档优先。
        target = max(pending, key=lambda row: row["level"])
        code, data = client._medal_call(MODULE, "ClaimFamilyDailyLevelRewards", {
            "FamilyID": fid, "MedalID": mid,
            "RewardID": target["reward_id"], "Level": target["level"]})
        if code != 0:
            if code in (24093, 24094):
                break
            raise FamilyError(f"家族奖励领取被拒绝（code={code}）")
        seen.add(target["reward_id"])
        claimed.append(f"第{target['level']}档（{target['desc']}）")
        time.sleep(CLAIM_INTERVAL)
        # 领取后必须能在服务端看到状态变化，否则立即停止，避免重复领取同一档。
        check = family_rewards(client, mid, fid)
        now = next((row for row in check["rewards"]
                    if row["reward_id"] == target["reward_id"]), None)
        if now is None:
            raise FamilyError("领取后无法确认该档奖励状态")
        if now["status"] == STATUS_CLAIMABLE and check["chance"] >= state["chance"]:
            raise FamilyError("领取后服务端状态与领取次数都没有变化，已停止")
    after = family_rewards(client, mid, fid)
    if not claimed:
        return {"ok": True, "claimed": [], "family_id": fid, "before": before,
                "after": after, "msg": "没有可领取的家族奖励"}
    return {"ok": True, "claimed": claimed, "family_id": fid, "before": before,
            "after": after,
            "msg": f"领取 {'、'.join(claimed)}，本周荣誉值 {after['honor']}"}
