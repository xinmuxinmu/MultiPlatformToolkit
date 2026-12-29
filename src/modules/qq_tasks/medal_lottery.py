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


class LotteryError(Exception):
    def __init__(self, message, *, changed=False, readback=None):
        super().__init__(message)
        self.changed = changed
        self.readback = readback or {}


def _count(value):
    if type(value) is int and 0 <= value <= 100:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,3}", value) and int(value) <= 100:
        return int(value)
    raise LotteryError("抽奖球数量字段未经确认")


def _call(client, method, params):
    try:
        result = client._medal_call(MODULE, method, params)
        if (not isinstance(result, (list, tuple)) or len(result) != 2
                or type(result[0]) is not int):
            raise ValueError
        return result
    except Exception:
        raise LotteryError("抽抽乐 HTTP 响应未确认，未重试") from None


def lottery_status(client, medal_id: str) -> dict:
    """只读：返回普通/超会奖池的剩余抽奖球。"""
    code, data = _call(client, "GetLotteryTicket", {"MedalID": str(medal_id)})
    if code != 0 or not isinstance(data, dict):
        raise LotteryError(f"抽奖球状态读取失败（code={code}）")
    normal = data.get("NormalTicket")
    super_ticket = data.get("SuperTicket")
    if not isinstance(normal, dict) or not isinstance(super_ticket, dict):
        raise LotteryError("抽奖球状态结构异常")
    play_id = str(normal.get("PlayID") or "")
    super_play = str(super_ticket.get("PlayID") or "")
    for value in (play_id, super_play):
        if value and not _PLAY_RE.fullmatch(value):
            raise LotteryError("抽奖活动标识格式异常")
    state = {
        "play_id": play_id,
        "super_play_id": super_play,
        "normal": _count(normal.get("Cnt")),
        "super": _count(super_ticket.get("Cnt")),
    }
    if ((state["normal"] and not play_id) or (state["super"] and not super_play)
            or (play_id and play_id == super_play)):
        raise LotteryError("已有抽奖球的奖池归属未确认")
    return state


def _transition(before, after, drawn=None):
    """Check both pools after each draw, including newly granted free balls."""
    bonus = {}
    for pool, key in (("normal", "play_id"), ("super", "super_play_id")):
        if before[key] and before[key] != after[key]:
            raise LotteryError("抽奖活动已变化，已停止且未继续抽奖")
        expected = before[pool] - int(pool == drawn)
        if after[pool] < expected or (pool == drawn and after[pool] != expected):
            raise LotteryError("抽奖后剩余数量与预期不一致，已停止")
        bonus[pool] = after[pool] - expected
    return bonus


def play_free_lottery(client, medal_id: str, *, max_draws: int = MAX_DRAWS) -> dict:
    """使用已有及本轮赠送的免费球，两池分别限次，不购买或伪造广告奖励。"""
    mid = str(medal_id)
    if type(max_draws) is not int or not 1 <= max_draws <= MAX_DRAWS:
        raise LotteryError("抽奖次数上限无效")
    before = lottery_status(client, mid)
    if not before["normal"] and not before["super"]:
        return {"ok": True, "played": 0, "normal_played": 0, "super_played": 0,
                "before": before, "after": before, "prizes": [],
                "msg": "今日没有可用抽奖球"}
    played_by_pool = {"normal": 0, "super": 0}
    bonuses = {"normal": 0, "super": 0}
    state = before
    idle_read = False
    submitted = set()
    prizes: list[str] = []
    while True:
        pool = next((key for key in ("normal", "super")
                     if state[key] > 0 and played_by_pool[key] < max_draws), None)
        if pool is None:
            if idle_read:
                break
            # One independent reread also catches a delayed progress bonus.
            try:
                after = lottery_status(client, mid)
            except LotteryError as exc:
                raise LotteryError(str(exc), changed=bool(submitted),
                                   readback={"normal": state["normal"],
                                             "super": state["super"]}) from None
            try:
                bonus = _transition(state, after)
            except LotteryError as exc:
                raise LotteryError(str(exc), changed=bool(submitted),
                                   readback={"normal": after["normal"],
                                             "super": after["super"]}) from None
            for key in bonuses:
                bonuses[key] += bonus[key]
            state, idle_read = after, True
            continue
        label = "幸运奖池" if pool == "normal" else "超会奖池"
        play_id = state["play_id" if pool == "normal" else "super_play_id"]
        try:
            code, bill = _call(client, "GenerateBillNo", {"MedalID": mid})
        except LotteryError as exc:
            raise LotteryError(str(exc), changed=bool(submitted),
                               readback={"normal": state["normal"],
                                         "super": state["super"]}) from None
        bill_no = bill.get("BillNo") if isinstance(bill, dict) else None
        if (code != 0 or not isinstance(bill_no, str) or not _BILL_RE.fullmatch(bill_no)
                or bill_no in submitted):
            raise LotteryError(f"{label}抽奖流水号未确认或已用过，已停止",
                               changed=bool(submitted),
                               readback={"normal": state["normal"], "super": state["super"]})
        submitted.add(bill_no)
        error, result = None, None
        try:
            code, result = _call(client, "DrawLottery", {
                "MedalID": mid, "PlayID": play_id, "BillNo": bill_no})
            if code != 0:
                error = f"{label}抽奖被拒绝（code={code}），未重试"
            elif not isinstance(result, dict):
                error = f"{label}抽奖响应缺少结果，已停止"
        except LotteryError as exc:
            error = str(exc)
        # Always reread once after a submitted draw, including a lost response.
        try:
            after = lottery_status(client, mid)
        except LotteryError:
            raise LotteryError("抽抽乐已提交，剩余次数未确认，未继续抽奖", changed=True) from None
        if error:
            raise LotteryError(error, changed=True, readback={"normal": after["normal"],
                                                              "super": after["super"]})
        try:
            bonus = _transition(state, after, pool)
        except LotteryError as exc:
            raise LotteryError(str(exc), changed=True, readback={"normal": after["normal"],
                                                                "super": after["super"]}) from None
        for key in bonuses:
            bonuses[key] += bonus[key]
        played_by_pool[pool] += 1
        state = after
        prize_list = result.get("PrizeList")
        for item in prize_list if isinstance(prize_list, list) else []:
            if isinstance(item, dict):
                desc = str(item.get("Desc") or "").strip()
                if desc:
                    prizes.append(desc)
                elif item.get("PicURL"):
                    prizes.append("获得奖品")
        if any(state[key] and played_by_pool[key] < max_draws for key in played_by_pool):
            time.sleep(random.uniform(*DRAW_INTERVAL))
    after = state
    normal_played, super_played = played_by_pool["normal"], played_by_pool["super"]
    played = normal_played + super_played
    bonus_super = bonuses["super"]
    parts = []
    if normal_played:
        parts.append(f"幸运奖池 {normal_played} 个")
    if super_played:
        parts.append(f"超会奖池 {super_played} 个")
    tail = f"，抽中 {'、'.join(prizes[:4])}" if prizes else ""
    bonus = f"，服务端另赠超会球 {bonus_super} 个" if bonus_super else ""
    if bonuses["normal"]:
        bonus += f"，另赠幸运球 {bonuses['normal']} 个"
    limited = any(after[key] and played_by_pool[key] >= max_draws for key in played_by_pool)
    limit_note = "，已达本轮上限，保留剩余免费球" if limited else ""
    return {"ok": True, "played": played, "normal_played": normal_played,
            "super_played": super_played, "bonus_super": bonus_super,
            "bonus_normal": bonuses["normal"], "limited": limited,
            "before": before, "after": after, "prizes": prizes,
            "msg": f"使用 {' + '.join(parts)} 抽奖球，剩余幸运 {after['normal']} / "
                   f"超会 {after['super']}{bonus}{tail}{limit_note}"}
