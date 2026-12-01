"""乐迷抽抽乐：只用账号已有抽奖球抽取，逐次回读剩余次数确认。

官方页面 https://i2.y.qq.com/n3/client/pages/medal_collection_new/lottery.html
的抽奖流程是 GenerateBillNo 取流水号，再 DrawLottery 提交。

两个奖池各自有 PlayID：NormalTicket 是幸运奖池，SuperTicket 是超会奖池。
累计抽奖进度攒满会赠送超会奖池球，所以两个池都要处理，但绝不购买次数。
每次抽奖后重新读 GetLotteryTicket，确认对应奖池确实 -1，对不上立刻停止。
"""
from __future__ import annotations

import random
import re
import time


MODULE = "music.medalLotteryMachine.MedalLotteryMachineSrv"
MAX_DRAWS = 20          # 单个奖池单次执行最多抽多少个球
DRAW_INTERVAL = (0.8, 1.6)
_BILL_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_PLAY_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
POOLS = (("normal", "幸运奖池"), ("super", "超会奖池"))


class LotteryError(Exception):
    pass


def _count(value):
    if type(value) is int and 0 <= value <= 100:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,3}", value):
        return int(value)
    raise LotteryError("抽奖球数量字段未经确认")


def lottery_status(client, medal_id: str) -> dict:
    """只读：返回普通/超会奖池的剩余抽奖球。"""
    code, data = client._medal_call(MODULE, "GetLotteryTicket",
                                    {"MedalID": str(medal_id)})
    if code != 0 or not isinstance(data, dict):
        raise LotteryError(f"抽奖球状态读取失败（code={code}）")
    normal = data.get("NormalTicket") or {}
    super_ticket = data.get("SuperTicket") or {}
    if not isinstance(normal, dict) or not isinstance(super_ticket, dict):
        raise LotteryError("抽奖球状态结构异常")
    play_id = str(normal.get("PlayID") or "")
    super_play = str(super_ticket.get("PlayID") or "")
    for value in (play_id, super_play):
        if value and not _PLAY_RE.fullmatch(value):
            raise LotteryError("抽奖活动标识格式异常")
    return {
        "play_id": play_id,
        "super_play_id": super_play,
        "normal": _count(normal.get("Cnt", 0)),
        "super": _count(super_ticket.get("Cnt", 0)),
    }


def _draw_pool(client, medal_id: str, pool: str, label: str, play_id: str,
               count: int, max_draws: int) -> tuple[int, list[str]]:
    """在单个奖池里抽到没有球为止；每次抽完都回读该池剩余。"""
    played, prizes = 0, []
    for index in range(min(count, max_draws)):
        code, bill = client._medal_call(MODULE, "GenerateBillNo",
                                        {"MedalID": medal_id})
        bill_no = (bill or {}).get("BillNo") if isinstance(bill, dict) else None
        if code != 0 or not isinstance(bill_no, str) or not _BILL_RE.fullmatch(bill_no):
            raise LotteryError(f"{label}抽奖流水号生成失败，已停止且未继续抽奖")
        code, result = client._medal_call(MODULE, "DrawLottery", {
            "MedalID": medal_id, "PlayID": play_id, "BillNo": bill_no})
        if code != 0:
            raise LotteryError(f"{label}抽奖被拒绝（code={code}）")
        if not isinstance(result, dict):
            raise LotteryError(f"{label}抽奖响应缺少结果，已停止")
        played += 1
        for item in (result.get("PrizeList") or []):
            if isinstance(item, dict):
                desc = str(item.get("Desc") or "").strip()
                if desc:
                    prizes.append(desc)
                elif item.get("PicURL"):
                    prizes.append("获得奖品")
        state = lottery_status(client, medal_id)
        left = state[pool]
        # 当前奖池必须严格按次递减；赠送发生在另一个池（普通抽奖送超会球）。
        if left != count - played:
            raise LotteryError(f"{label}抽奖后剩余数量与预期不一致，已停止")
        if left == 0:
            break
        if index + 1 < min(count, max_draws):
            time.sleep(random.uniform(*DRAW_INTERVAL))
    return played, prizes


def play_free_lottery(client, medal_id: str, *, max_draws: int = MAX_DRAWS) -> dict:
    """使用已有抽奖球抽奖（含超会奖池）；不购买、不看广告换球。"""
    mid = str(medal_id)
    if type(max_draws) is not int or not 1 <= max_draws <= MAX_DRAWS:
        raise LotteryError("抽奖次数上限无效")
    before = lottery_status(client, mid)
    plans = []
    if before["normal"] > 0 and before["play_id"]:
        plans.append(("normal", "幸运奖池", before["play_id"], before["normal"]))
    if before["super"] > 0 and before["super_play_id"]:
        plans.append(("super", "超会奖池", before["super_play_id"], before["super"]))
    if not plans:
        return {"ok": True, "played": 0, "normal_played": 0, "super_played": 0,
                "before": before, "after": before, "prizes": [],
                "msg": "今日没有可用抽奖球"}
    played = normal_played = super_played = 0
    prizes: list[str] = []
    for pool, label, play_id, count in plans:
        got, list_prizes = _draw_pool(client, mid, pool, label, play_id, count, max_draws)
        prizes.extend(list_prizes)
        played += got
        if pool == "super":
            super_played += got
        else:
            normal_played += got
    after = lottery_status(client, mid)
    # 抽满进度时服务端会赠送超会奖池球，所以「剩余变多」是正常的赠送；
    # 只有「剩余比预期还少」才说明多抽了，必须停止。
    expected_normal = before["normal"] - normal_played
    expected_super = before["super"] - super_played
    if after["normal"] != expected_normal or after["super"] < expected_super:
        raise LotteryError("抽奖后服务端剩余抽奖球与本次结果不一致")
    bonus_super = after["super"] - expected_super
    parts = []
    if normal_played:
        parts.append(f"幸运奖池 {normal_played} 个")
    if super_played:
        parts.append(f"超会奖池 {super_played} 个")
    tail = f"，抽中 {'、'.join(prizes[:4])}" if prizes else ""
    bonus = f"，服务端另赠超会球 {bonus_super} 个" if bonus_super else ""
    return {"ok": True, "played": played, "normal_played": normal_played,
            "super_played": super_played, "bonus_super": bonus_super,
            "before": before, "after": after, "prizes": prizes,
            "msg": f"使用 {' + '.join(parts)} 抽奖球，剩余幸运 {after['normal']} / "
                   f"超会 {after['super']}{bonus}{tail}"}
