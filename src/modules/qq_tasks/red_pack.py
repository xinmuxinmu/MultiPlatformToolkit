"""荣誉榜抢红包：只抢列表里明确可抢的，逐次回读剩余次数。

官方 star_detail 页的抢红包流程：
  GetRedPackEntryStatus   读今日剩余抢红包次数（LeftGrabCnt）
  GetRedPackList          读列表（Direction=1/2 均为有效排序，Status=2 可抢）
  GrabRedPack             提交 {MedalID, RedPackID, RetryCnt}
抢到的判定看 Result==2（Grabbed），并回读 LeftGrabCnt 是否递减。
"""
from __future__ import annotations

import re
import time


MODULE = "music.medalHall.MedalHallRedPackSrv"
MAX_GRABS = 5
GRAB_INTERVAL = (1.2, 2.2)
STATUS_CAN_GRAB = 2
RESULT_GRABBED = 2
RESULT_NOTHING = 1
_ID_RE = re.compile(r"[0-9A-Za-z]{1,64}")


class RedPackError(Exception):
    pass


def _int(value, default=0):
    if type(value) is int:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,9}", value):
        return int(value)
    return default


def entry_status(client, medal_id: str) -> dict:
    code, data = client._medal_call(MODULE, "GetRedPackEntryStatus",
                                    {"MedalID": str(medal_id)})
    if code != 0 or not isinstance(data, dict):
        raise RedPackError(f"红包入口状态读取失败（code={code}）")
    return {"left": _int(data.get("LeftGrabCnt")), "packs": _int(data.get("PackNum")),
            "status": _int(data.get("Status"))}


def redpack_list(client, medal_id: str, *, direction: int = 1, page_size: int = 6) -> list[dict]:
    """direction=1 按时间倒序、2 按新到旧之外的另一排序，两者都能拿到列表。"""
    code, data = client._medal_call(MODULE, "GetRedPackList", {
        "MedalID": str(medal_id), "PageSize": page_size,
        "Direction": direction, "IsFirst": True, "LastPos": ""})
    if code != 0 or not isinstance(data, dict):
        raise RedPackError(f"红包列表读取失败（code={code}）")
    rows = []
    for item in (data.get("RedPackList") or []) + (data.get("SingerPackList") or []):
        if not isinstance(item, dict):
            continue
        pack_id = str(item.get("ID") or "")
        if not _ID_RE.fullmatch(pack_id):
            continue
        rows.append({"id": pack_id, "status": _int(item.get("Status")),
                     "nick": str(item.get("Nick") or ""),
                     "name": str(item.get("Name") or "")})
    return rows


def grab_red_packs(client, medal_id: str, *, max_grabs: int = MAX_GRABS) -> dict:
    """按剩余次数抢可抢红包；不重复抢同一个红包，失败不连环重试。"""
    mid = str(medal_id)
    before = entry_status(client, mid)
    if before["left"] <= 0:
        return {"ok": True, "grabbed": [], "before": before, "after": before,
                "msg": "今天没有可用的抢红包次数"}
    grabbed, seen, earned = [], set(), 0
    rounds = max(0, min(max_grabs, before["left"], MAX_GRABS))
    for _ in range(rounds):
        packs = [p for p in redpack_list(client, mid)
                 if p["status"] == STATUS_CAN_GRAB and p["id"] not in seen]
        if not packs:
            break
        target = packs[0]
        code, data = client._medal_call(MODULE, "GrabRedPack", {
            "MedalID": mid, "RedPackID": target["id"], "RetryCnt": 0})
        if code != 0:
            raise RedPackError(f"抢红包被拒绝（code={code}）")
        seen.add(target["id"])
        result = _int((data or {}).get("Result"), -1)
        if result == RESULT_GRABBED:
            value = _int((data or {}).get("FanValue"))
            earned += value
            grabbed.append(f"{target['nick'] or '乐迷'}的红包（乐迷值+{value}）"
                           if value else f"{target['nick'] or '乐迷'}的红包")
        elif result == RESULT_NOTHING:
            break
        left = _int((data or {}).get("LeftGrabCnt"), -1)
        if left == 0:
            break
        time.sleep(sum(GRAB_INTERVAL) / 2)
    after = entry_status(client, mid)
    if not grabbed:
        return {"ok": True, "grabbed": [], "before": before, "after": after,
                "msg": "没有可抢的红包"}
    return {"ok": True, "grabbed": grabbed, "earned": earned, "before": before,
            "after": after,
            "msg": f"抢到 {len(grabbed)} 个红包，乐迷值+{earned}"}
