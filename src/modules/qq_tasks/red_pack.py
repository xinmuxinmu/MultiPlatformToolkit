"""荣誉榜抢红包：只抢列表里明确可抢的，逐次回读剩余次数。

官方 star_detail 页的抢红包流程：
  GetRedPackEntryStatus   读今日剩余抢红包次数（LeftGrabCnt）
  GetRedPackList          首屏与向前翻旧页均为 Direction=2，Status=2 可抢
  GrabRedPack             提交 {MedalID, RedPackID, RetryCnt}
抢到的判定看 Result==2（Grabbed），并回读 LeftGrabCnt 是否递减。
"""
from __future__ import annotations

import re
import time


MODULE = "music.medalHall.MedalHallRedPackSrv"
GRAB_INTERVAL = (1.2, 2.2)
STATUS_CAN_GRAB = 2
RESULT_GRABBED = 2
RESULT_NOTHING = 1
_ID_RE = re.compile(r"[0-9A-Za-z]{1,64}")


class RedPackError(Exception):
    def __init__(self, message, *, partial=None):
        super().__init__(message)
        self.partial = partial or {}


def _int(value):
    if type(value) is int and 0 <= value <= 1_000_000_000:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,9}", value):
        return int(value)
    raise RedPackError("红包数值状态不完整，未继续抢取")


def entry_status(client, medal_id: str) -> dict:
    code, data = client._medal_call(MODULE, "GetRedPackEntryStatus",
                                    {"MedalID": str(medal_id)})
    if type(code) is not int or code != 0 or not isinstance(data, dict):
        raise RedPackError(f"红包入口状态读取失败（code={code if type(code) is int else '未知'}）")
    return {"left": _int(data.get("LeftGrabCnt")), "packs": _int(data.get("PackNum")),
            "status": _int(data.get("Status"))}


def redpack_page(client, medal_id: str, *, direction: int = 2, page_size: int = 6,
                 last_pos: str = "", first: bool = True) -> dict:
    """Keep the ordinary-list cursor separate from merged singer packets."""
    params = {
        "MedalID": str(medal_id), "PageSize": page_size,
        "Direction": direction, "LastPos": last_pos}
    if first:
        params["IsFirst"] = True
    code, data = client._medal_call(MODULE, "GetRedPackList", params)
    if type(code) is not int or code != 0 or not isinstance(data, dict):
        raise RedPackError(f"红包列表读取失败（code={code if type(code) is int else '未知'}）")
    ordinary, singer = data.get("RedPackList"), data.get("SingerPackList", [])
    # The live service emits JSON null for an empty singer list. The official
    # page also treats present null lists as empty arrays. A missing ordinary
    # list still leaves the response shape unconfirmed.
    if "RedPackList" in data and ordinary is None:
        ordinary = []
    if singer is None:
        singer = []
    if not isinstance(ordinary, list) or not isinstance(singer, list):
        raise RedPackError("红包列表状态不完整，未继续抢取")
    rows, statuses = [], {}
    for item in ordinary + singer:
        if not isinstance(item, dict):
            raise RedPackError("红包列表项目状态不完整，未继续抢取")
        pack_id = str(item.get("ID") or "")
        if not _ID_RE.fullmatch(pack_id):
            raise RedPackError("红包编号状态不完整，未继续抢取")
        status = _int(item.get("Status"))
        if pack_id in statuses:
            if statuses[pack_id] != status:
                raise RedPackError("红包列表重复项目状态冲突，未继续抢取")
            continue
        statuses[pack_id] = status
        rows.append({"id": pack_id, "status": status,
                     "nick": str(item.get("Nick") or ""),
                     "name": str(item.get("Name") or "")})
    cursor = ordinary[0].get("Pos") if ordinary else None
    if (not isinstance(cursor, str) or not cursor or len(cursor) > 4096
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in cursor)):
        cursor = None
    more = data.get("HasMore")
    return {"packs": rows, "has_more": more if type(more) is bool else None,
            "cursor": cursor}


def redpack_list(client, medal_id: str, *, direction: int = 2, page_size: int = 6) -> list[dict]:
    return redpack_page(client, medal_id, direction=direction, page_size=page_size)["packs"]


def grab_red_packs(client, medal_id: str, *, max_grabs: int | None = None) -> dict:
    """按剩余次数抢可抢红包；不重复抢同一个红包，失败不连环重试。"""
    mid = str(medal_id)
    if max_grabs is not None and (type(max_grabs) is not int or max_grabs < 0):
        raise RedPackError("红包提交上限无效，未执行")
    before = entry_status(client, mid)
    if before["left"] <= 0:
        return {"ok": True, "grabbed": [], "before": before, "after": before,
                "attempted": 0, "changed": False, "reward_verified": False,
                "msg": "今天没有可用的抢红包次数"}
    grabbed, seen, earned = [], set(), 0
    state, submitted = before, 0
    page, pending, cursors, pages = None, [], {""}, 0
    exhausted = False

    def fail(message, after=None):
        raise RedPackError(message, partial={"ok": False, "grabbed": list(grabbed),
                           "earned": earned, "before": before, "after": after or state,
                           "changed": submitted > 0, "reward_verified": False,
                           "attempted": submitted, "pages_read": pages,
                           "list_exhausted": False})

    while state["left"] > 0 and (max_grabs is None or submitted < max_grabs):
        if not pending:
            first, cursor = page is None, ""
            if page is not None:
                if page["has_more"] is False:
                    exhausted = True
                    break
                if page["has_more"] is None:
                    fail("红包翻页状态未确认，保留此前结果和剩余次数")
                cursor = page["cursor"]
                if cursor is None or cursor in cursors:
                    fail("红包翻页游标缺失或重复，保留此前结果和剩余次数")
                cursors.add(cursor)
            try:
                page = redpack_page(client, mid, last_pos=cursor, first=first)
                pages += 1
            except Exception:
                fail("红包列表回读失败，保留此前已确认结果")
            pending = [p for p in page["packs"]
                       if p["status"] == STATUS_CAN_GRAB and p["id"] not in seen]
            if not pending:
                continue
        target = pending.pop(0)
        seen.add(target["id"])
        submitted += 1
        error, data = None, None
        try:
            code, data = client._medal_call(MODULE, "GrabRedPack", {
                "MedalID": mid, "RedPackID": target["id"], "RetryCnt": 0})
            if type(code) is not int or code != 0:
                error = f"抢红包被拒绝（code={code if type(code) is int else '未知'}），未重试"
        except Exception:
            error = "抢红包响应未确认，未重试"
        try:
            after = entry_status(client, mid)
        except Exception:
            fail("抢红包已提交，剩余次数独立回读失败，未继续抢取")
        if error:
            fail(error, after)
        if not isinstance(data, dict):
            fail("抢红包响应缺少结果，未继续抢取", after)
        try:
            result = _int(data.get("Result"))
            left = _int(data.get("LeftGrabCnt"))
        except RedPackError:
            fail("抢红包结果或次数不完整，未继续抢取", after)
        if result == RESULT_GRABBED:
            if left != state["left"] - 1 or after["left"] != left:
                fail("抢红包次数变化未核实，未记为抢到且未继续抢取", after)
            try:
                value = _int(data.get("FanValue"))
            except RedPackError:
                fail("抢红包已消耗次数，奖励结果未确认，未继续抢取", after)
            earned += value
            grabbed.append(f"{target['nick'] or '乐迷'}的红包（乐迷值+{value}）"
                           if value else f"{target['nick'] or '乐迷'}的红包")
        elif result in (RESULT_NOTHING, 3):
            if left != state["left"] or after["left"] != left:
                fail("红包未抢到但次数已变化，保留待核对，未继续抢取", after)
        else:
            fail("抢红包返回未知结果，未继续抢取", after)
        state = after
        if left == 0 or max_grabs is not None and submitted >= max_grabs:
            break
        time.sleep(sum(GRAB_INTERVAL) / 2)
    after = state
    limited = state["left"] > 0 and max_grabs is not None and submitted >= max_grabs
    common = {"ok": True, "grabbed": grabbed, "before": before, "after": after,
              "attempted": submitted, "changed": submitted > 0, "reward_verified": False,
              "pages_read": pages, "list_exhausted": exhausted, "limit_reached": limited}
    suffix = f"，本次提交上限已达到，仍有 {after['left']} 次未处理" if limited else ""
    if not grabbed:
        return {**common, "msg": ("当前列表没有可抢的红包" if exhausted else "本次没有确认抢到红包") + suffix}
    return {**common, "earned": earned,
            "msg": f"已核实抢到 {len(grabbed)} 个红包，接口返回 {earned} 乐迷值，资产尚未独立核实" + suffix}
