"""普通乐迷花需要空地时，最多收获一株已成熟的普通单季作物。"""
from __future__ import annotations

from .farm_actions import FarmError, _rows, _same_singer

_API = "/game_smanor.Api/"


def _number(value):
    if type(value) is int and value >= 0:
        return value
    if type(value) is str and value.isascii() and value.isdigit() and len(value) <= 16:
        return int(value)
    return -1


def _normal_soil(row):
    return (row.get("isUk") is True and row.get("lock") is False
            and _number(row.get("seq")) > 0 and _number(row.get("pT")) == 0)


def _eligible_plants(config):
    crops, seen = {}, set()
    for crop in config["plants"]["plants"]:
        if not isinstance(crop, dict):
            continue
        pid = _number(crop.get("pId"))
        if pid in seen:
            crops.pop(pid, None)
            continue
        seen.add(pid)
        if (pid <= 0 or _number(crop.get("type")) not in (1, 2)
                or not all(_number(crop.get(k)) == 1 for k in ("isOpen", "isVisible", "hCnt"))
                or not all(_number(crop.get(k)) == 0 for k in (
                    "scene", "pT", "lvCoinPrice", "adPackNum", "reBaseT"))
                or crop.get("kbPack") != [] or crop.get("adPack") != []
                or _number(crop.get("baseT")) <= 0):
            continue
        crops[pid] = (_number(crop["type"]), _number(crop["baseT"]))
    return crops


def _candidate(row, crops, now):
    if not (_normal_soil(row) and _number(row.get("pId")) in crops
            and 0 < _number(row.get("begT")) < _number(row.get("endT")) <= now
            and _number(row.get("rd")) > 0):
        return False
    return (all(row.get(k) is False for k in ("gift", "adGift", "isPlantRank"))
            and all(row.get(k) == [] for k in ("cts", "essences", "propIds", "ctsId", "showMaxCtsIds"))
            and all(_number(row.get(k)) == 0 for k in (
                "score", "hCnt", "adPackId", "packId", "kbLv", "adLv", "aH", "sfSt", "plantRankShow")))


def _warehouse(farm, pid):
    data = farm.request(_API + "WarehouseList", {})
    cap, rows = data.get("cap"), data.get("items")
    if not isinstance(cap, dict) or not isinstance(rows, list):
        raise FarmError("仓库状态不完整，未继续种收")
    capacity, used = _number(cap.get("bagCap")), _number(data.get("curBagCap"))
    if not 0 <= used <= capacity:
        raise FarmError("仓库容量未确认，未继续种收")
    count = 0
    for row in rows:
        if not isinstance(row, dict) or min(_number(row.get(k)) for k in ("id", "num")) <= 0:
            raise FarmError("仓库果实数量未确认，未继续种收")
        if _number(row["id"]) == pid:
            count += _number(row["num"])
    return capacity - used, count


def _same_crop(row, original):
    return all(_number(row.get(k)) == _number(original.get(k))
               for k in ("seq", "pId", "begT", "endT", "rd"))


def make_flower_plot(farm, singer, config, lands, *, clock, can_continue=None):
    """在有普通花种子、没有空地且明确允许腾地时调用。返回地块、腾地数和暂停原因。"""
    crops = _eligible_plants(config)
    options = [row for row in lands if _candidate(row, crops, clock())]
    if not options:
        return None, 0, "没有可用空地，也没有可安全收获的成熟普通单季作物，种子已保留"
    original = min(options, key=lambda row: (*crops[_number(row["pId"])], _number(row["seq"])))
    seq, pid = _number(original["seq"]), _number(original["pId"])
    space, count = _warehouse(farm, pid)
    if space < 2:
        return None, 0, "仓库不足以存放作物和乐迷花，种子已保留，未出售果实"
    _same_singer(farm, singer)
    current = _rows(farm, "Lands", "lds")
    empty = next((row for row in current if _normal_soil(row) and _number(row.get("pId")) == 0), None)
    if empty is not None:
        return empty, 0, ""
    same = [row for row in current if _number(row.get("seq")) == seq]
    if (len(same) != 1 or not _same_crop(same[0], original)
            or not _candidate(same[0], crops, clock())):
        return None, 0, "地块或作物发生变化，未腾地，种子已保留"
    tid = farm.request(_API + "Tid", {}).get("tid")
    if not isinstance(tid, str) or not 0 < len(tid) <= 512:
        raise FarmError("未取得有效收获流水，未腾地")
    if can_continue is not None and not can_continue():
        raise FarmError("任务已停止，未腾地")
    try:
        result = farm.request(_API + "Harvest", {"seq": seq, "pId": pid, "guideId": 0,
                                                 "tid": tid, "ver": 1})
        if _number(result.get("errCode")) != 0 or result.get("verifyUrl"):
            raise FarmError("普通作物收获未确认，未重复收获")
        _same_singer(farm, singer)
        after = [row for row in _rows(farm, "Lands", "lds") if _number(row.get("seq")) == seq]
        if (len(after) != 1 or not _normal_soil(after[0]) or _number(after[0].get("pId")) != 0):
            raise FarmError("已提交普通作物收获，空地未确认，未继续种植")
        free, final = _warehouse(farm, pid)
        if final != count + 1 or free < 1:
            raise FarmError("已提交普通作物收获，果实到账或仓库余量未确认，未继续种植")
    except FarmError as exc:
        raise FarmError(str(exc), changed=True, error_source=exc.error_source,
                        error_code=exc.error_code) from None
    return after[0], 1, ""
