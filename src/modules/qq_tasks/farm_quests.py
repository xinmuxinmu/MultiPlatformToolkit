"""农场普通任务领奖：只处理已核实的任务 16/17，不完成条件或消耗资源。"""
from __future__ import annotations

from .farm_actions import FarmError, _same_singer


_API = "/game_smanor.Api/"
_SUPPORT = "/singer_fans.SingerFansApi/GetSupportHome"
_LIST_PARAM = {"cateGoryType": 1, "activityType": 0}
_EXPECTED = ((2, 886, 10), (2, 1014, 10))
_EXPECTED_17 = ((2, 886, 20), (2, 1014, 10))
_EXPECTED_18 = ((2, 1014, 20), (100, 12, 2))
_SUPPORT_FIELDS = ("supportValue", "level", "maxLevel",
                   "currentLevelValue", "nextLevelValue")
_PROOF_PARTS = ("token", "proof", "credential", "signature", "verify",
                "sdk", "advert", "adid", "adsession", "payment")


class QuestRewardError(FarmError):
    """仅暴露安全状态；写请求一经提交，changed 就禁止调用方重放。"""

    def __init__(self, message, *, changed=False, readback=None,
                 error_source=None, error_code=None, quest_id=16):
        super().__init__(message, changed=changed, error_source=error_source,
                         error_code=error_code)
        self.readback = readback or {}
        self.farm_quest = _result("unconfirmed" if changed else "failed",
                                  changed=changed, readback=self.readback, quest_id=quest_id)


def _result(state, *, claimed=0, changed=False, verified=False, readback=None,
            quest_id=16, rewards=_EXPECTED):
    result = {"state": state, "quest_id": quest_id, "claimed_tasks": claimed,
              "changed": changed, "verified": verified,
              "rewards": _public_rewards(rewards) if claimed else []}
    if readback is not None:
        result["readback"] = readback
    return result


def _number(value, *, positive=False, integer_only=False):
    if type(value) is str and not integer_only:
        if not value.isascii() or not value.isdigit() or len(value) > 16:
            raise QuestRewardError("农场任务数字字段无效，未重复领取")
        value = int(value)
    if type(value) is not int or not int(positive) <= value <= 2**53 - 1:
        raise QuestRewardError("农场任务数字字段无效，未重复领取")
    return value


def _safe_error(exc, stage):
    result = {"stage": stage}
    if getattr(exc, "error_source", None) in ("http", "api", "transport", "verification"):
        result["source"] = exc.error_source
    if type(getattr(exc, "error_code", None)) is int:
        result["code"] = exc.error_code
    return result


def _no_proof_fields(value, depth=0):
    # 只检查，不转发或记录服务端未知字段。请求正文从六个已验证字段重建。
    if depth > 8:
        raise QuestRewardError("农场任务结构过深，未领取")
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or any(part in key.casefold() for part in _PROOF_PARTS):
                raise QuestRewardError("农场任务含未核实的凭证字段，未领取")
            _no_proof_fields(item, depth + 1)
    elif isinstance(value, list):
        if len(value) > 1000:
            raise QuestRewardError("农场任务列表过长，未领取")
        for item in value:
            _no_proof_fields(item, depth + 1)


def _rewards(rows):
    if not isinstance(rows, list) or len(rows) > 100:
        raise QuestRewardError("农场任务奖励预览不完整，未重复领取")
    counts = {}
    for row in rows:
        if (not isinstance(row, dict)
                or set(row) != {"itemType", "itemId", "itemNum", "Bid", "cts", "score"}):
            raise QuestRewardError("农场任务奖励含未核实字段，未重复领取")
        kind = _number(row["itemType"], positive=True, integer_only=True)
        item = _number(row["itemId"], positive=True, integer_only=True)
        count = _number(row["itemNum"], positive=True)
        if (row["cts"] != [] or row["score"] != ""
                or _number(row["Bid"], integer_only=True) != 0 or (kind, item) in counts):
            raise QuestRewardError("农场任务奖励格式未经核实，未重复领取")
        counts[kind, item] = count
    return tuple((kind, item, count) for (kind, item), count in sorted(counts.items()))


def _public_rewards(rewards):
    return [{"itemType": kind, "itemId": item, "itemNum": count}
            for kind, item, count in rewards]


def _task(task):
    if (not isinstance(task, dict) or not isinstance(task.get("cnf"), dict)
            or not isinstance(task.get("data"), dict)):
        raise QuestRewardError("农场普通任务结构不完整，未重复领取")
    _no_proof_fields(task)
    cnf, data = task["cnf"], task["data"]
    quest_id = _number(cnf.get("id"), positive=True, integer_only=True)
    if (quest_id != _number(data.get("id"), positive=True, integer_only=True)
            or not isinstance(data.get("isReward"), bool)
            or not isinstance(data.get("roundIsOver"), bool)
            or cnf.get("platRewards") != []
            or task.get("platRewards", []) != [] or data.get("platRewards", []) != []):
        raise QuestRewardError("农场任务编号或平台奖励状态未经确认，未重复领取")
    param = cnf.get("questParam")
    if not isinstance(param, str) or not 1 <= len(param) <= 128:
        raise QuestRewardError("农场任务条件格式无效，未重复领取")
    return {"id": quest_id,
            "kind": _number(cnf.get("questType"), positive=True, integer_only=True),
            "param": param, "liveness": _number(cnf.get("liveness")),
            "finish": _number(data.get("finishCount"), integer_only=True),
            "claimed": data["isReward"], "over": data["roundIsOver"],
            "rewards": _rewards(cnf.get("rewardArr"))}


def _quest_list(data):
    if (not isinstance(data, dict) or type(data.get("cateGoryType")) is not int
            or data["cateGoryType"] != 1 or type(data.get("activityType")) is not int
            or data["activityType"] != 0):
        raise QuestRewardError("农场普通任务分类不匹配，未重复领取")
    season = data.get("seasonId")
    round_id = data.get("round")
    if (type(season) is not int or not 0 <= season <= 2_147_483_647
            or type(round_id) is not str or len(round_id) != 6
            or not round_id.isascii() or not round_id.isdigit()):
        raise QuestRewardError("农场任务赛季或轮次未经确认，未重复领取")
    return (season, round_id), _task(data.get("dailyQuestList"))


def _gold_assets(data):
    if (not isinstance(data, dict) or not isinstance(data.get("assert"), list)
            or not 1 <= len(data["assert"]) <= 1000):
        raise QuestRewardError("农场金币资产列表不完整，未重复领取")
    result = {}
    for row in data["assert"]:
        if not isinstance(row, dict):
            raise QuestRewardError("农场金币资产列表不完整，未重复领取")
        item = _number(row.get("id"), positive=True, integer_only=True)
        amount = _number(row.get("num"))
        if item in result:
            raise QuestRewardError("农场金币资产编号重复，未重复领取")
        result[item] = amount
    if 886 not in result:
        raise QuestRewardError("农场金币资产缺失，未重复领取")
    return result


def _support_assets(data, singer):
    if (not isinstance(data, dict) or not isinstance(data.get("singer"), dict)
            or type(data["singer"].get("singerId")) is not int
            or data["singer"]["singerId"] != singer or not isinstance(data.get("support"), dict)):
        raise QuestRewardError("农场应援棒资产或守护歌手未确认，未重复领取")
    amount = _number(data.get("supportStickNum"), integer_only=True)
    support = tuple(_number(data["support"].get(field), integer_only=True)
                    for field in _SUPPORT_FIELDS)
    return amount, support


def _response_shape(response):
    """只保留固定字段类型和合法公开奖励编号，禁止复制未知键、原文或绑定值。"""
    result = {"type": type(response).__name__}
    if not isinstance(response, dict):
        return result
    known = ("cateGoryType", "activityType", "rewardArr", "platRewards",
             "dailyInfo", "newDailySimpleInfo", "seasonId", "round",
             "code", "errCode", "error_code", "message")
    result["fields"] = {key: type(response[key]).__name__ for key in known if key in response}
    result["other_field_count"] = sum(key not in known for key in response)
    rewards = response.get("rewardArr")
    if isinstance(rewards, list):
        result["reward_count"] = len(rewards)
        result["reward_items"] = []
        for row in rewards[:20]:
            item = {"type": type(row).__name__}
            if isinstance(row, dict):
                item["fields"] = {key: type(row[key]).__name__
                    for key in ("itemType", "itemId", "itemNum", "Bid", "cts", "score")
                    if key in row}
                for key in ("itemType", "itemId", "itemNum"):
                    try:
                        item[key] = _number(row.get(key), positive=True)
                    except QuestRewardError:
                        pass
            result["reward_items"].append(item)
    task = response.get("dailyInfo")
    if isinstance(task, dict):
        result["dailyInfo_fields"] = {key: type(task[key]).__name__
                                       for key in ("cnf", "data", "firstAllNum") if key in task}
        for field in ("cnf", "data"):
            item = task.get(field)
            if isinstance(item, dict):
                result[field + "_fields"] = {key: type(item[key]).__name__
                    for key in ("id", "questType", "questParam", "finishCount",
                                "isReward", "roundIsOver", "rewardArr", "platRewards") if key in item}
                try:
                    result[field + "_id"] = _number(item.get("id"), positive=True, integer_only=True)
                except QuestRewardError:
                    pass
    return result


def _claim_response(response, expected=_EXPECTED):
    if (not isinstance(response, dict) or type(response.get("cateGoryType")) is not int
            or response["cateGoryType"] != 1 or response.get("platRewards", []) != []
            or ("activityType" in response and
                (type(response["activityType"]) is not int or response["activityType"] != 0))
            or _rewards(response.get("rewardArr")) != expected):
        raise QuestRewardError("农场普通任务领奖响应未经确认")
    return _task(response.get("dailyInfo"))


def _readback(farm, singer, binding, before_task, gold_before, support_before, response_task,
              *, quest_id=16, rewards=_EXPECTED):
    gold_gain = next(count for kind, item, count in rewards if (kind, item) == (2, 886))
    stick_gain = next(count for kind, item, count in rewards if (kind, item) == (2, 1014))
    result = {"complete": False, "singer_confirmed": False, "binding_confirmed": False,
              "task_confirmed": False, "assets_confirmed": False,
              "gold_confirmed": False, "support_sticks_confirmed": False,
              "support_state_unchanged": False, "errors": []}
    try:
        _same_singer(farm, singer)
        result["singer_confirmed"] = True
    except Exception as exc:
        result["errors"].append(_safe_error(exc, "singer_after"))
    try:
        after_binding, task = _quest_list(farm.request(_API + "GetQuestList", dict(_LIST_PARAM)))
        result["binding_confirmed"] = after_binding == binding
        result["task_id_after"] = task["id"]
        same_claimed = (task["id"] == quest_id and task["claimed"]
                        and all(task[key] == before_task[key] for key in
                                ("kind", "param", "liveness", "finish", "rewards")))
        advanced = task["id"] > quest_id and not task["over"]
        result["task_transition"] = ("claimed" if same_claimed else
                                     "advanced" if advanced else "unconfirmed")
        result["task_confirmed"] = (result["binding_confirmed"]
                                    and response_task is not None and task == response_task
                                    and (same_claimed or advanced))
    except Exception as exc:
        result["errors"].append(_safe_error(exc, "quest_after"))
    try:
        after = _gold_assets(farm.request(_API + "RefreshItem", {"type": 8}))
        expected = dict(gold_before)
        expected[886] += gold_gain
        result.update(gold_before=gold_before[886], gold_after=after[886],
                      gold_delta=after[886] - gold_before[886], gold_confirmed=after == expected)
    except Exception as exc:
        result["errors"].append(_safe_error(exc, "gold_after"))
    try:
        after, support_state = _support_assets(farm.request(_SUPPORT, {}), singer)
        amount, previous_state = support_before
        result.update(support_sticks_before=amount, support_sticks_after=after,
                      support_sticks_delta=after - amount, support_sticks_confirmed=after == amount + stick_gain,
                      support_state_unchanged=support_state == previous_state)
    except Exception as exc:
        result["errors"].append(_safe_error(exc, "support_after"))
    result["assets_confirmed"] = (result["gold_confirmed"] and result["support_sticks_confirmed"]
                                   and result["support_state_unchanged"])
    result["complete"] = (result["singer_confirmed"] and result["task_confirmed"]
                           and result["assets_confirmed"] and not result["errors"])
    return result


def _claim_free_quest(farm, singer, quest_id, quest_kind, rewards):
    """受限公共包装器提供参数；不允许通过任意任务编号拓展写入范围。"""
    try:
        if (quest_id, quest_kind, rewards) not in ((16, 2, _EXPECTED), (17, 3, _EXPECTED_17)):
            raise QuestRewardError("农场任务超出已核实的 16/17 范围，未领取")
        if type(singer) is not int or not 0 < singer <= 2_147_483_647:
            raise QuestRewardError("农场守护歌手编号无效，未领取")
        _same_singer(farm, singer)
        binding, task = _quest_list(farm.request(_API + "GetQuestList", dict(_LIST_PARAM)))
        if task["id"] != quest_id:
            return _result("outside_verified_scope", verified=True, quest_id=quest_id)
        if task["kind"] != quest_kind or task["param"] != "1" or task["liveness"] != 0:
            raise QuestRewardError(f"农场任务 {quest_id} 条件超出已核实范围，未领取")
        if task["rewards"] != rewards:
            raise QuestRewardError(f"农场任务 {quest_id} 奖励超出已核实范围，未领取")
        if task["claimed"] or task["over"] or task["finish"] < 1:
            return _result("nothing_available", verified=True, quest_id=quest_id)
        if task["finish"] != 1:
            raise QuestRewardError(f"农场任务 {quest_id} 进度超出已核实范围，未领取")
        gold = _gold_assets(farm.request(_API + "RefreshItem", {"type": 8}))
        support = _support_assets(farm.request(_SUPPORT, {}), singer)
        _same_singer(farm, singer)
    except QuestRewardError as exc:
        exc.farm_quest["quest_id"] = quest_id
        raise
    except Exception as exc:
        safe = _safe_error(exc, "preview")
        raise QuestRewardError("农场免费任务预检失败，未领取",
                               error_source=safe.get("source"), error_code=safe.get("code"),
                               quest_id=quest_id) from None

    season, round_id = binding
    payload = {"cateGoryType": 1, "activityType": 0, "seasonId": season,
               "questId": quest_id, "currentValue": task["finish"], "round": round_id}
    response_task, failure, shape = None, None, {"type": "unavailable"}
    try:
        response = farm.request(_API + "QuestFinishReward", payload)
        shape = _response_shape(response)
        response_task = _claim_response(response, rewards)
    except Exception as exc:
        failure = _safe_error(exc, "claim")
    readback = _readback(farm, singer, binding, task, gold, support, response_task,
                         quest_id=quest_id, rewards=rewards)
    readback["response_shape"] = shape
    if failure is not None or not readback["complete"]:
        if failure is not None:
            readback["errors"].insert(0, failure)
        raise QuestRewardError("农场任务领奖已提交，结果尚未完整确认，未重复领取",
                               changed=True, readback=readback,
                               error_source=(failure or {}).get("source"),
                               error_code=(failure or {}).get("code"), quest_id=quest_id) from None
    return _result("claimed", claimed=1, changed=True, verified=True, readback=readback,
                   quest_id=quest_id, rewards=rewards)


def claim_free_quest16(farm, singer):
    """只领取已达标任务 16；单次写后只读回验，不完成种植条件。"""
    return _claim_free_quest(farm, singer, 16, 2, _EXPECTED)


def claim_free_quest17(farm, singer):
    """只领取已达标任务 17；单次写后只读回验，不执行收获或催熟。"""
    return _claim_free_quest(farm, singer, 17, 3, _EXPECTED_17)


def _seed_counts(data):
    if not isinstance(data, dict) or not isinstance(data.get("seeds"), list):
        raise QuestRewardError("农场种子库存不完整，未重复领取")
    counts = {}
    for row in data["seeds"]:
        if not isinstance(row, dict):
            raise QuestRewardError("农场种子库存不完整，未重复领取")
        pid, amount = _number(row.get("pId"), positive=True, integer_only=True), _number(row.get("num"))
        counts[pid] = counts.get(pid, 0) + amount
    return counts


def claim_free_quest18(farm, singer):
    """领取已完成的出售果实任务 18；出售条件必须已由独立流程完成。"""
    quest_id, rewards = 18, _EXPECTED_18
    try:
        if type(singer) is not int or not 0 < singer <= 2_147_483_647:
            raise QuestRewardError("农场守护歌手编号无效，未领取")
        _same_singer(farm, singer)
        binding, task = _quest_list(farm.request(_API + "GetQuestList", dict(_LIST_PARAM)))
        if task["id"] != quest_id:
            return _result("outside_verified_scope", verified=True, quest_id=quest_id, rewards=rewards)
        if task["kind"] != 4 or task["param"] != "1" or task["liveness"] != 0:
            raise QuestRewardError("农场任务 18 条件超出已核实范围，未领取")
        if task["rewards"] != rewards:
            raise QuestRewardError("农场任务 18 奖励超出已核实范围，未领取")
        if task["claimed"] or task["over"] or task["finish"] < 1:
            return _result("nothing_available", verified=True, quest_id=quest_id, rewards=rewards)
        if task["finish"] != 1:
            raise QuestRewardError("农场任务 18 进度超出已核实范围，未领取")
        gold_before = _gold_assets(farm.request(_API + "RefreshItem", {"type": 8}))
        support_before = _support_assets(farm.request(_SUPPORT, {}), singer)
        seeds_before = _seed_counts(farm.request(_API + "SeedList", {}))
        _same_singer(farm, singer)
    except QuestRewardError as exc:
        exc.farm_quest["quest_id"] = quest_id
        raise
    except Exception as exc:
        safe = _safe_error(exc, "preview")
        raise QuestRewardError("农场任务 18 领奖预检失败，未领取",
                               error_source=safe.get("source"), error_code=safe.get("code"),
                               quest_id=quest_id) from None

    season, round_id = binding
    payload = {"cateGoryType": 1, "activityType": 0, "seasonId": season,
               "questId": quest_id, "currentValue": task["finish"], "round": round_id}
    response_task, failure, shape = None, None, {"type": "unavailable"}
    try:
        response = farm.request(_API + "QuestFinishReward", payload)
        shape = _response_shape(response)
        response_task = _claim_response(response, rewards)
    except Exception as exc:
        failure = _safe_error(exc, "claim")

    readback = {"complete": False, "singer_confirmed": False, "binding_confirmed": False,
                "task_confirmed": False, "gold_unchanged": False,
                "support_sticks_confirmed": False, "support_state_unchanged": False,
                "seed_confirmed": False, "errors": []}
    try:
        _same_singer(farm, singer)
        readback["singer_confirmed"] = True
    except Exception as exc:
        readback["errors"].append(_safe_error(exc, "singer_after"))
    try:
        after_binding, after_task = _quest_list(farm.request(_API + "GetQuestList", dict(_LIST_PARAM)))
        readback["binding_confirmed"] = after_binding == binding
        same_claimed = (after_task["id"] == quest_id and after_task["claimed"]
                        and all(after_task[k] == task[k] for k in ("kind", "param", "liveness", "finish", "rewards")))
        advanced = after_task["id"] > quest_id and not after_task["over"]
        readback["task_transition"] = "claimed" if same_claimed else "advanced" if advanced else "unconfirmed"
        readback["task_confirmed"] = (readback["binding_confirmed"] and response_task is not None
                                       and after_task == response_task and (same_claimed or advanced))
    except Exception as exc:
        readback["errors"].append(_safe_error(exc, "quest_after"))
    try:
        gold_after = _gold_assets(farm.request(_API + "RefreshItem", {"type": 8}))
        readback.update(gold_before=gold_before[886], gold_after=gold_after[886],
                        gold_unchanged=gold_after == gold_before)
    except Exception as exc:
        readback["errors"].append(_safe_error(exc, "gold_after"))
    try:
        support_after = _support_assets(farm.request(_SUPPORT, {}), singer)
        readback.update(support_sticks_before=support_before[0], support_sticks_after=support_after[0],
                        support_sticks_delta=support_after[0] - support_before[0],
                        support_sticks_confirmed=support_after[0] == support_before[0] + 20,
                        support_state_unchanged=support_after[1] == support_before[1])
    except Exception as exc:
        readback["errors"].append(_safe_error(exc, "support_after"))
    try:
        seeds_after = _seed_counts(farm.request(_API + "SeedList", {}))
        expected_seeds = dict(seeds_before)
        expected_seeds[12] = expected_seeds.get(12, 0) + 2
        readback.update(seed_before=seeds_before.get(12, 0), seed_after=seeds_after.get(12, 0),
                        seed_confirmed=seeds_after == expected_seeds)
    except Exception as exc:
        readback["errors"].append(_safe_error(exc, "seed_after"))
    readback["complete"] = (readback["singer_confirmed"] and readback["task_confirmed"]
                            and readback["gold_unchanged"] and readback["support_sticks_confirmed"]
                            and readback["support_state_unchanged"] and readback["seed_confirmed"]
                            and not readback["errors"])
    readback["response_shape"] = shape
    if failure is not None or not readback["complete"]:
        if failure is not None:
            readback["errors"].insert(0, failure)
        raise QuestRewardError("农场任务 18 领奖已提交，结果尚未完整确认，未重复领取",
                               changed=True, readback=readback,
                               error_source=(failure or {}).get("source"),
                               error_code=(failure or {}).get("code"), quest_id=quest_id) from None
    return _result("claimed", claimed=1, changed=True, verified=True, readback=readback,
                   quest_id=quest_id, rewards=rewards)


def _aggregate(results, state=None):
    counts = {}
    for result in results:
        for reward in result["rewards"]:
            key = reward["itemType"], reward["itemId"]
            counts[key] = counts.get(key, 0) + reward["itemNum"]
    claimed = sum(result["claimed_tasks"] for result in results)
    return {"state": state or ("claimed" if claimed else "nothing_available"),
            "quest_ids": [result["quest_id"] for result in results],
            "claimed_tasks": claimed, "changed": any(result["changed"] for result in results),
            "verified": bool(results) and all(result["verified"] for result in results),
            "rewards": _public_rewards(tuple((kind, item, amount)
                for (kind, item), amount in sorted(counts.items()))), "quests": results}


def claim_free_quests(farm, singer):
    """顺序检查且至多领取 16/17 各一次，任何异常立即停止，不遍历后续任务。"""
    results = []
    for claim in (claim_free_quest16, claim_free_quest17):
        try:
            results.append(claim(farm, singer))
        except QuestRewardError as exc:
            results.append(exc.farm_quest)
            state = ("unconfirmed" if exc.changed else
                     "partial" if any(result["changed"] for result in results) else "failed")
            exc.farm_quest = _aggregate(results, state)
            # 后项预检失败也不能抹去前项已经发生的写入。
            exc.changed = exc.farm_quest["changed"]
            raise
    return _aggregate(results)
