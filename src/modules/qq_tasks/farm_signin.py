"""农场普通日签只领取当天基础奖励，按实际发放到的道具、种子或金币验收。"""
from __future__ import annotations

import time

from .farm_actions import (FARM_TASK_TYPE, FarmClient, FarmError, _same_singer, _sign_in_page,
                           _sign_in_rewards, parse_farm_target)
from .farm_quests import _gold_assets
from .farm_rewards import _number, _seed_totals, claim_free_season_pass

_API = "/game_smanor.Api/"
# 预览可能为箱子，由服务端直接发放内容。这里只读库存，不额外开箱。
_BOXES = {1007: (100, 2, "优良种子袋"), 1008: (100, 3, "稀有种子袋"),
          1011: (101, 2, "优良道具箱")}


def _stock(farm, kind):
    if kind == 2:
        return _gold_assets(farm.request(_API + "RefreshItem", {"type": 8}))
    if kind == 100:
        return _seed_totals(farm.request(_API + "SeedList", {}))
    rows = farm.request(_API + "PropList", {}).get("items")
    if not isinstance(rows, list):
        raise FarmError("农场道具库存未确认")
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise FarmError("农场道具库存未确认")
        key = _number(row.get("id"), positive=True)
        if key in result or type(row.get("lock")) is not bool:
            raise FarmError("农场道具库存未确认")
        result[key] = _number(row.get("num"))
    return result


def _config_rows(config, key):
    group = config.get(key)
    rows = group.get(key) if isinstance(group, dict) else None
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise FarmError("农场基础签到奖励配置不完整，未签到")
    return rows


def _preview(farm, expected):
    if len(expected) != 1:
        raise FarmError("农场基础签到奖励组合未确认，未签到")
    item = expected[0]
    kind, key, count = item["itemType"], item["itemId"], item["itemNum"]
    if (kind, key) in ((2, 886), (101, 41)):
        return kind, {key}, count
    if kind != 104 or key not in _BOXES:
        raise FarmError("农场基础签到奖励类型未确认，未签到")
    kind, grade, name = _BOXES[key]
    config = farm.request(_API + "Cnf", {"vPlant": 0, "vBase": 0})
    boxes = [row for row in _config_rows(config, "propBoxCnfList") if row.get("id") == key]
    if len(boxes) != 1 or boxes[0].get("rarity") != grade or boxes[0].get("nameCn") != name:
        raise FarmError("农场签到箱子或品质配置已变化，未签到")
    if kind == 100:
        allowed = {p["pId"] for p in _config_rows(config, "plants")
                   if type(p.get("pId")) is int and p.get("type") == grade}
    else:
        allowed = {p["id"] for p in _config_rows(config, "propCnfList")
                   if type(p.get("id")) is int and p.get("rarity") == grade}
    if not allowed:
        raise FarmError("农场签到箱子内容未确认，未签到")
    return kind, allowed, count


def claim_daily(farm, singer, clock):
    _same_singer(farm, singer)
    page = farm.request(_API + "SignInPage", {})
    date, count, signed, day = _sign_in_page(page, clock)
    if signed:
        return {"state": "already_signed", "rewards": []}
    expected = _sign_in_rewards(day.get("rewardArr"))
    kind, allowed, amount = _preview(farm, expected)
    before = _stock(farm, kind)
    _same_singer(farm, singer)
    # 预检期间若已过午夜，不领取另一天尚未核对的奖励。
    if clock() >= int(page["todayEndTs"]):
        raise FarmError("农场签到已跨日，未提交")
    failures, rewards = [], []
    accepted = status_confirmed = inventory_confirmed = False
    failure_source = failure_code = None

    def failed(exc, message):
        nonlocal failure_source, failure_code
        if isinstance(exc, FarmError):
            failure_source = failure_source or exc.error_source
            failure_code = failure_code if failure_code is not None else exc.error_code
            if type(exc.error_code) is int:
                message += f"（code={exc.error_code}）"
        failures.append(message)

    response = None
    try:
        response = farm.request(_API + "SignIn", {})
    except Exception as exc:
        failed(exc, "签到提交响应未确认")
    try:
        if not isinstance(response, dict):
            raise ValueError
        rewards = _sign_in_rewards(response.get("rewardArr"))
        if (_number(response.get("signedCount")) != count + 1
                or any(r["itemType"] != kind or r["itemId"] not in allowed for r in rewards)
                or sum(r["itemNum"] for r in rewards) != amount):
            raise FarmError("返回奖励与当天的签到预览不一致")
        accepted = True
    except Exception as exc:
        failed(exc, "签到返回奖励未确认")
    # A failed or incomplete response still gets independent reads.  These
    # never cause another SignIn request, and cannot replace a missing receipt.
    try:
        after_date, after_count, after_signed, _ = _sign_in_page(farm.request(_API + "SignInPage", {}), clock)
        status_confirmed = bool(after_date == date and after_signed and after_count == count + 1)
    except Exception as exc:
        failed(exc, "签到日期或状态回读未确认")
    try:
        _same_singer(farm, singer)
        after = _stock(farm, kind)
        inventory_confirmed = bool(accepted and all(
            after.get(r["itemId"], 0) - before.get(r["itemId"], 0) == r["itemNum"] for r in rewards))
    except Exception as exc:
        failed(exc, "签到歌手或库存回读未确认")
    if failures or not (accepted and status_confirmed and inventory_confirmed):
        readback = {"response_confirmed": accepted, "status_confirmed": status_confirmed,
                    "inventory_confirmed": inventory_confirmed}
        raise FarmError("农场基础签到已提交，结果尚未完整确认，未重复签到。" + "、".join(failures),
                        changed=True, farm_sign_in={"state": "unconfirmed", "rewards": [],
                                                   "readback": readback},
                        error_source=failure_source, error_code=failure_code) from None
    return {"state": "signed", "rewards": rewards}


def _reward_text(rewards):
    names = {(2, 886): "农场金币", (100, 274): "天山雪莲种子", (101, 68): "遮阳伞",
             (101, 41): "催熟剂"}
    totals = {}
    for row in rewards:
        kind, key = row["itemType"], row["itemId"]
        name = names.get((kind, key), "种子" if kind == 100 else "道具")
        totals[name] = totals.get(name, 0) + row["itemNum"]
    return "、".join(f"{name} +{count}" for name, count in totals.items())


def run_selected_rewards(client, views, selected, checked):
    """按本轮已核对的勋章入口领取独立奖励。即使乐迷花已完成也可领取。"""
    from .core import QQ_UA
    if selected is not None and FARM_TASK_TYPE not in selected:
        return None
    targets = [v for v in views if v.get("type") == FARM_TASK_TYPE and v.get("verified") is True
               and v.get("capability") == "auto" and v.get("run_status") != "failed"]
    if len(targets) != 1:
        return None
    try:
        singer = parse_farm_target({"TaskType": FARM_TASK_TYPE, "BtnJumpURL": targets[0].get("url")})
    except FarmError:
        return None
    if singer in checked:
        return None
    checked.add(singer)
    logs = []
    result = {"done": 0, "fail": 0, "logs": logs}
    try:
        farm = FarmClient(client.cookie, QQ_UA)
        _same_singer(farm, singer)
    except FarmError as exc:
        result["fail"] = 1
        logs.append(("warn", f"农场奖励未领取，{exc}"))
        return result
    for key, title, action in (
        ("signin", "农场基础签到", lambda: claim_daily(farm, singer, time.time)),
        ("season", "农场免费通行证", lambda: claim_free_season_pass(farm, singer, direct_only=True)),
    ):
        try:
            item = action()
        except FarmError as exc:
            result[key] = {"state": "unconfirmed" if exc.changed else "failed", "verified": False}
            result["fail"] += 1
            logs.append(("warn", f"{title}未确认，{exc}"))
            if exc.changed or exc.error_source == "verification":
                break
            continue
        state = item["state"]
        confirmed = state == "signed" or (state == "claimed" and item.get("verified") is True)
        rewards = item["rewards"] if confirmed else []
        result[key] = {"state": state, "verified": confirmed or state in ("already_signed", "nothing_available"),
                       "rewards": rewards}
        if confirmed:
            result["done"] += 1
            logs.append(("success", f"{title}已核实到账，{_reward_text(rewards)}（独立奖励）"))
        elif state == "already_signed":
            logs.append(("info", "农场今天已签到"))
        elif state == "nothing_available":
            logs.append(("info", "农场免费通行证暂无待领奖励"))
        else:
            logs.append(("info", f"{title}没有符合自动领取条件的奖励"))
    return result
