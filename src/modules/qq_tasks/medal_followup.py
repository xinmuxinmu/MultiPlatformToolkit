"""定时任务结束后的有限复核。仅接续新开放的免费浏览及已暂停的普通乐迷花。"""
from __future__ import annotations

import hashlib
import json

from modules.qq_tasks import core
from modules.qq_tasks.farm_actions import FARM_TASK_TYPE, FarmError, parse_farm_target, resume_free_flowers


# 相对本轮结束时间。错过多个检查点时只做一轮，不连续补发。
CHECK_MINUTES = (2, 30, 180)


def enabled(config):
    return (config.get("schedule_enabled") is True and bool(config.get("cookie"))
            and all(config.get(key, True) is True for key in (
                "schedule_followup", "medal_enable", "medal_tasks_enable", "auto_all_free")))


def _key(value):
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:32]


def scope(config, run_id):
    """仅保存本轮专用的比较值，凭据和任务入口均不落入定时记录。"""
    selected = config.get("medal_selected_ids")
    if isinstance(selected, list):
        selected = sorted(set(map(str, selected)))
    return _key(json.dumps([run_id, config.get("cookie"), selected], ensure_ascii=False))


def _progress(views):
    free = [t for t in views if t["capability"] != "paid"]
    return {"done": sum(t["done"] is True for t in views), "total": len(views),
            "nonpaid_done": sum(t["done"] is True for t in free), "nonpaid_total": len(free)}


def totals(plan):
    return {key: sum(row["progress"][key] for row in plan["targets"].values())
            for key in ("done", "total", "nonpaid_done", "nonpaid_total")}


def build_plan(config, run_id, summary):
    if not run_id or not enabled(config) or "error" in summary:
        return None
    selected = config.get("medal_selected_ids")
    if selected is not None and not isinstance(selected, list):
        return None
    wanted = None if selected is None else set(map(str, selected))
    targets = {}
    for row in (summary.get("medal") or {}).get("medals", []):
        mid = str(row.get("id") or "")
        views = row.get("tasks") or []
        if (not mid or row.get("unselected") or "task_verified" not in row
                or (wanted is not None and mid not in wanted)):
            continue
        blocked = set(row.get("blocked_visit_ids", []))
        visits, farms = {}, {}
        for view in views:
            key = _key(view["id"])
            if view["id"] in blocked:
                visits[key] = view["type"]
            if (view.get("waiting_for_flowers") is True and view["type"] == FARM_TASK_TYPE
                    and view.get("run_status") == "pending" and 0 <= view["finish"] < view["need"] <= 3):
                try:
                    singer = parse_farm_target({"TaskType": FARM_TASK_TYPE, "BtnJumpURL": view["url"]})
                except FarmError:
                    continue
                farms[key] = [singer, view["finish"], view["need"]]
        seen = {_key(t["id"]) for t in views} | {_key(v) for v in row.get("seen_task_ids", [])}
        targets[_key(mid)] = {"seen": sorted(seen), "blocked": visits, "farms": farms,
                              "read_only": row["task_verified"] is not True or not views, "pending": {},
                              "progress": _progress(views)}
    plan = {"targets": targets, "run_id": run_id, "scope": scope(config, run_id)}
    progress = totals(plan)
    return plan if (progress["nonpaid_done"] < progress["nonpaid_total"]
                    or any(t["read_only"] for t in targets.values())) else None


def _candidates(rows, target):
    """旧任务即使曾从列表消失，也不因再次出现而重做。"""
    if target["read_only"]:
        return {}
    seen = set(target["seen"])
    blocked = target["blocked"]
    candidates = {}
    for task in rows:
        raw_id = task.get("TaskID")
        if type(raw_id) not in (str, int) or not raw_id or not str(raw_id).strip():
            continue
        key = _key(raw_id)
        typ = task.get("TaskType")
        new = key not in seen
        seen.add(key)
        wait_type = blocked.pop(key, None)
        if core._task_done(task):
            target["farms"].pop(key, None)
            continue
        capability = core._task_capability(task)[0]
        if typ in core.REPORT_TASK_TYPES and (new or wait_type == typ):
            if capability == "unavailable":
                blocked[key] = typ
            elif core._eligible_visit(task):
                candidates[key] = task
        elif key in target["farms"] and typ == FARM_TASK_TYPE and capability == "auto":
            candidates[key] = task
        else:
            target["farms"].pop(key, None)
    target["seen"] = sorted(seen)
    return candidates


def _process(client, mid, target, stats, current):
    rows = client.task_list(mid)
    if not rows:
        raise core.QQError("复核未返回任务")
    attempted = False
    pending = target["pending"]
    for key, task in _candidates(rows, target).items():
        finish = core._number(task.get("AchievedTimes"), -1)
        need = core._number(task.get("TotalTimes"))
        if not 0 <= finish < need:
            continue
        if not current():
            return
        typ = task["TaskType"]
        try:
            if typ == FARM_TASK_TYPE:
                # 先移除续作资格。写入结果不明、歌手或目标变化时均不重新加入。
                singer, previous, goal = target["farms"].pop(key)
                if parse_farm_target(task) != singer or finish < previous or goal != need:
                    continue
                result = resume_free_flowers(client, task, current)
                if result.get("changed") is False:
                    target["farms"][key] = [singer, finish, goal]
                    continue
                stats["harvested"] += result["harvested"]
                if result["harvested"]:
                    pending[key] = typ
                    expected = finish + result["harvested"]
                    if expected < goal and result.get("stop_reason"):
                        # 下次必须先看到此前的收获已计入勋章，才可继续种收。
                        target["farms"][key] = [singer, expected, goal]
            else:
                client.visit_task(task)
                if not current():
                    return
                stats["visits"] += 1
                ok, _ = client.report_task(mid, task)
                if not ok:
                    stats["action_errors"] += 1
                else:
                    pending[key] = typ
        except (core.QQError, FarmError):
            stats["action_errors"] += 1
        attempted = True
    if attempted:
        if not current():
            return
        rows = client.task_list(mid)
        if not rows:
            raise core.QQError("补做后未返回任务")
    views = [core._task_view(t) for t in rows]
    target["progress"] = _progress(views)
    for view in views:
        key = _key(view["id"])
        if key not in pending:
            continue
        if pending[key] != view["type"]:
            del pending[key]
        elif view["done"]:
            del pending[key]
            stats["confirmed"] += 1


def check(config, plan, current):
    """执行一轮。逐枚保留上次已确认进度，异常内容不进入日志和调度记录。"""
    stats = dict(visits=0, harvested=0, confirmed=0, action_errors=0, read_errors=0)
    try:
        client = core.MusicClient(config["cookie"])
        available = {_key(str(m["id"])): str(m["id"]) for m in client.medals()}
    except core.QQError:
        stats["read_errors"] = len(plan["targets"])
        return stats
    for key, target in plan["targets"].items():
        if not current():
            break
        if key not in available:
            stats["read_errors"] += 1
            continue
        try:
            _process(client, available[key], target, stats, current)
        except core.QQError:
            stats["read_errors"] += 1
    return stats
