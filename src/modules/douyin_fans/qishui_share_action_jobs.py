"""Durable, one-shot share-action reports with separate 11005 verification.

This journal is deliberately separate from conversation-sharing selections and
jobs. There is no recipient selection or message-send dependency in this flow.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import re

from . import qishui, qishui_jobs, qishui_listening_jobs, qishui_share_action


_SHANGHAI = timezone(timedelta(hours=8))
_FORMAT = "qishui_share_action_job_v1"
_OPERATION = "count_shared"
_ACTIVE = {"share_action_preflight", "share_action_dispatching", "share_action_pending"}
_PUBLIC_FIELDS = ("request_id", "status", "accepted", "ambiguous", "task_counter_increased",
                  "task_complete", "counter_before", "counter_after", "observed_date",
                  "verification_observed_date", "counter_comparable", "message",
                  "created_at", "updated_at")


class _Blocked(ValueError):
    """A bounded local preflight explanation, safe for public diagnostics."""


def _now():
    return datetime.now(_SHANGHAI)


def _definitely_not_dispatched(record):
    """Only this terminal state proves the action never reached its POST."""
    return (isinstance(record, dict) and record.get("format") == _FORMAT
            and record.get("operation") == _OPERATION
            and record.get("status") == "share_action_blocked"
            and record.get("accepted") is False and record.get("ambiguous") is False)


def _reserve_action(path, record, directory):
    """Transfer an unsubmitted reservation under the enclosing scope lock."""
    reservation = {"format": _FORMAT, "request_id": record["request_id"]}
    try:
        qishui_jobs._write(path, reservation, exclusive=True)
        return
    except FileExistsError:
        pass
    old_reservation = qishui_jobs._read(path)
    request_id = (old_reservation or {}).get("request_id")
    if (not isinstance(old_reservation, dict) or old_reservation.get("format") != _FORMAT
            or not isinstance(request_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", request_id)):
        raise _Blocked("同日曲目占位记录无法核对，未重复提交；请复查原请求。")
    old_path = directory / ("share-action-job-" + qishui_jobs._digest(request_id) + ".json")
    previous = qishui_jobs._read(old_path)
    if (not _definitely_not_dispatched(previous) or previous.get("request_id") != request_id
            or any(previous.get(key) != record.get(key)
                   for key in ("scope", "track_id", "payload_hash", "observed_date"))):
        raise _Blocked("同日同曲目已有动作记录，已阻止重复提交；请复查原请求。")
    # Keep the old job as evidence. Only ownership changes, atomically and
    # while no second action in this scope can reach its dispatch.
    qishui_jobs._write(path, reservation)


def validate_share_action_request(value, *, recheck=False):
    required = {"request_id"} if recheck else {"request_id", "track_id"}
    if not isinstance(value, dict) or set(value) != required:
        raise ValueError("分享动作需要请求标识和曲目；只读复查仅需要请求标识。")
    identifier = value.get("request_id")
    if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", identifier):
        raise ValueError("分享动作请求标识无效。")
    result = {"request_id": identifier}
    if not recheck:
        if not isinstance(value.get("track_id"), str):
            raise ValueError("请以字符串提供歌曲标识。")
        result["track_id"] = qishui_share_action.validate_track_id(value["track_id"])
    return result


def _scope(config):
    pinned = config.get("_session_scope")
    if not isinstance(pinned, str) or not re.fullmatch(r"[a-f0-9]{64}", pinned):
        raise ValueError("请先固定本机汽水会话，再提交或复查分享动作。")
    for key in ("qishui_artist_id", "qishui_anchor_uid"):
        if not isinstance(config.get(key), str) or not re.fullmatch(r"[1-9][0-9]{0,31}", config[key]):
            raise ValueError("请先配置并核对目标歌手和粉丝团。")
    return qishui_jobs._scope(config)


def _session(config, *, require_api=True):
    session = qishui.load_session(config.get("qishui_session_file", ""),
                                  expected_scope=config["_session_scope"])
    if session.get("scope") != config["_session_scope"]:
        raise ValueError("分享动作会话指纹不匹配。")
    required = (qishui.API_HOST, qishui.TASK_HOST) if require_api else (qishui.TASK_HOST,)
    if any(host not in session.get("services", {}) for host in required):
        raise ValueError("分享动作需要 API 和任务服务各自会话；复查需要任务会话。")
    return session


def _tasks(config, session):
    return qishui_jobs._fetch_tasks(config, session["services"][qishui.TASK_HOST])


def _progress(value):
    if not isinstance(value, dict):
        return None
    completed, total = value.get("completed_num"), value.get("total_num")
    if type(completed) is not int or type(total) is not int or not 0 <= completed <= total or total <= 0:
        return None
    return {"completed_num": completed, "total_num": total}


def _counter(listed):
    if not isinstance(listed, dict) or listed.get("ok") is not True:
        return None
    rows = listed.get("tasks")
    if not isinstance(rows, list):
        return None
    matched = [row for row in rows if isinstance(row, dict)
               and type(row.get("api_task_type")) is int and row["api_task_type"] == 11005]
    return _progress(matched[0].get("progress")) if len(matched) == 1 else None


def _fresh(listed):
    if not isinstance(listed, dict):
        return False
    observed = qishui_jobs._observed_time(listed.get("observed_at"))
    now = _now()
    return (observed is not None and listed.get("observed_date") == now.date().isoformat()
            and observed.astimezone(_SHANGHAI).date().isoformat() == listed["observed_date"]
            and abs((now - observed).total_seconds()) <= 300)


def _bundle(record, *, content=None, listed=None, attempts=()):
    job = {key: record[key] for key in _PUBLIC_FIELDS if key in record}
    return {"result": {"status": record["status"], "verified": False,
                        "message": record["message"], "share_action_job": job},
            "share_action_job": job, "content": content or {}, "listed": listed or {},
            "attempts": list(attempts)}


def _verify(record, config, session):
    try:
        listed = _tasks(config, session)
    except Exception:
        listed = {}
    if not isinstance(listed, dict):
        listed = {}
    before, after = _progress(record.get("counter_before")), _counter(listed)
    baseline = qishui_jobs._observed_time(record.get("baseline_observed_at"))
    observed = qishui_jobs._observed_time(listed.get("observed_at"))
    comparable = (before is not None and after is not None and _fresh(listed)
                  and listed.get("observed_date") == record.get("observed_date")
                  and baseline is not None and observed is not None and observed >= baseline
                  and before["total_num"] == after["total_num"])
    record.update(counter_after=after if comparable else None,
                  task_counter_increased=after["completed_num"] > before["completed_num"] if comparable else None,
                  task_complete=after["completed_num"] >= after["total_num"] if comparable else None)
    if record.get("accepted") is True:
        record["status"] = "share_action_counter_increased" if record.get("task_counter_increased") else "share_action_accepted"
        record["message"] = ("分享动作接口已确认响应；配置的 11005 任务计数已增加。"
                             if record.get("task_counter_increased") else
                             "分享动作接口已确认响应；尚未确认同日 11005 任务计数增加，可只读复查。")
    elif record.get("ambiguous") is True:
        record.update(status="share_action_ambiguous", message="分享动作结果不明确，已阻止重发；本次仅只读复查任务。")
    else:
        record["message"] = "本请求未确认分享动作成功；本次只读复查，未再次提交。"
    comparison_note = qishui_jobs._comparison_note(record, listed, comparable)
    if comparison_note and record.get("accepted") is True:
        record["message"] = "原分享动作回执保留；本次读取的任务日期已变化。"
    record["message"] += comparison_note
    record["message"] += " 动作回执不等于任务完成；两服务本人身份关联与奖励归因尚未验证。"
    record["updated_at"] = _now().isoformat(timespec="seconds")
    return listed


def _new_record(scope, payload):
    timestamp = _now().isoformat(timespec="seconds")
    return {"format": _FORMAT, "operation": _OPERATION, "request_id": payload["request_id"],
            "scope": scope, "payload_hash": qishui_jobs._digest([_OPERATION, payload["track_id"]]),
            "track_id": payload["track_id"], "status": "share_action_preflight",
            "accepted": False, "ambiguous": False, "counter_before": None, "counter_after": None,
            "task_counter_increased": None, "task_complete": None, "observed_date": None,
            "created_at": timestamp, "updated_at": timestamp,
            "message": "分享动作意图已保存；尚未确认提交，不会自动重发。"}


def _lock_failure_result(directory, scope, payload, *, before_execution, create=True):
    path = directory / ("share-action-job-" + qishui_jobs._digest(payload["request_id"]) + ".json")
    record = qishui_jobs._read(path)
    if record is not None:
        if (record.get("format") != _FORMAT or record.get("operation") != _OPERATION
                or record.get("request_id") != payload["request_id"] or record.get("scope") != scope
                or record.get("payload_hash") != qishui_jobs._digest([_OPERATION, payload["track_id"]])):
            raise ValueError("分享动作记录与本次操作、会话或目标不匹配。")
        return _bundle(record)
    record = _new_record(scope, payload)
    if before_execution and create:
        record.update(status="share_action_blocked",
                      message="此会话的分享执行锁尚不可用，本请求未提交；可在空闲后重新开始。")
        try:
            qishui_jobs._write(path, record, exclusive=True)
            return _bundle(record)
        except FileExistsError:
            return _lock_failure_result(directory, scope, payload, before_execution=True, create=False)
        except OSError:
            pass
    return _bundle({**record, "status": "share_action_pending", "ambiguous": True,
                    "message": "分享执行记录或执行锁尚未确认，请保留原请求并复查；未追加提交。"})


def execute_share_action(config, payload, *, journal_root, recheck=False, execution_allowed=None):
    """Serialize dispatch and reservation recovery; existing requests stay one-shot."""
    payload = validate_share_action_request(payload, recheck=recheck)
    if recheck:
        return _execute_share_action(config, payload, journal_root=journal_root, recheck=True,
                                     execution_allowed=execution_allowed)
    scope = _scope(config)
    directory = Path(journal_root) / scope / "share-action-v1"
    entered, outcome = False, None
    try:
        with qishui_listening_jobs._process_lock(directory):
            entered = True
            outcome = _execute_share_action(config, payload, journal_root=journal_root,
                                            execution_allowed=execution_allowed)
    except qishui_listening_jobs._Blocked:
        return _lock_failure_result(directory, scope, payload, before_execution=not entered)
    except OSError:
        if outcome is not None:
            return outcome
        return _lock_failure_result(directory, scope, payload, before_execution=not entered)
    return outcome


def _execute_share_action(config, payload, *, journal_root, recheck=False, execution_allowed=None):
    """Journal one live count/shared action; duplicate/ambiguous intents never send again.

    First payload: {request_id, track_id}; recheck payload: {request_id}.
    Config requires a pinned session fingerprint plus artist/anchor identifiers.
    The same song may be reserved only once per server-observed date and scope.
    """
    payload = validate_share_action_request(payload, recheck=recheck)
    scope = _scope(config)
    directory = Path(journal_root) / scope / "share-action-v1"
    path = directory / ("share-action-job-" + qishui_jobs._digest(payload["request_id"]) + ".json")
    try:
        record = qishui_jobs._read(path)
    except ValueError:
        raise ValueError("分享动作执行记录无法核对，已停止以避免重复提交。") from None
    if record is not None:
        if (record.get("format") != _FORMAT or record.get("operation") != _OPERATION
                or record.get("request_id") != payload["request_id"] or record.get("scope") != scope):
            raise ValueError("分享动作记录与本次操作、会话或目标不匹配。")
        if not recheck:
            if record.get("payload_hash") != qishui_jobs._digest([_OPERATION, payload["track_id"]]):
                raise ValueError("相同请求标识不能用于其他分享动作歌曲。")
            return _bundle(record)
    elif recheck:
        raise ValueError("当前会话和目标下没有此分享动作记录，未提交任何动作。")
    else:
        record = _new_record(scope, payload)
        try:
            qishui_jobs._write(path, record, exclusive=True)
        except FileExistsError:
            return _bundle({**record, "status": "share_action_pending", "message": "此分享动作请求已登记，请只读复查。"})
        except OSError:
            return _bundle({**record, "status": "share_action_blocked", "message": "操作意图无法持久保存，未提交分享动作。"})
    content, listed, attempts = {}, {}, []
    if recheck:
        try:
            session = _session(config, require_api=False)
            updated = dict(record)
            listed = _verify(updated, config, session)
            if record["status"] in _ACTIVE:
                updated["message"] += " 原执行记录可能仍由其他进程持有，本次未改写该记录。"
            else:
                qishui_jobs._write(path, updated)
        except (ValueError, OSError):
            return _bundle({**record, "message": "本次只读复查或本地保存未能完成，原动作记录保持不变；没有再次提交。"},
                           listed=listed, attempts=listed.get("attempts") or [])
        return _bundle(updated, listed=listed, attempts=listed.get("attempts") or [])
    try:
        if not qishui_jobs._execution_permitted(execution_allowed):
            raise _Blocked("汽水执行开关已关闭或连接目标已变化，未提交分享动作。")
        session = _session(config)
        content = qishui.fetch_content_with_fallback(config["qishui_artist_id"],
            session["services"][qishui.API_HOST], track_id=payload["track_id"],
            anchor_uid=config["qishui_anchor_uid"])
        attempts.extend(content.get("attempts") or [])
        artist = content.get("artist") or {}
        if artist.get("id") != config["qishui_artist_id"] or artist.get("anchor_uid") != config["qishui_anchor_uid"]:
            raise _Blocked("实时歌手资料与粉丝团目标未能交叉核对，未提交动作。")
        if not any(isinstance(track, dict) and track.get("id") == payload["track_id"]
                   and config["qishui_artist_id"] in track.get("artist_ids", []) for track in content.get("tracks", [])):
            raise _Blocked("实时曲目页没有确认该歌曲属于目标歌手，未提交动作。")
        listed = _tasks(config, session)
        attempts.extend(listed.get("attempts") or [])
        before = _counter(listed)
        if before is None or not _fresh(listed):
            raise _Blocked("尚未读取今天唯一有效的 11005 分享任务计数，未提交动作。")
        record.update(counter_before=before, observed_date=listed["observed_date"],
                      baseline_observed_at=listed.get("observed_at"))
        if before["completed_num"] >= before["total_num"]:
            record.update(status="share_action_not_needed", task_complete=True,
                          message="官方分享任务已经完成，没有重复提交分享动作。")
            qishui_jobs._write(path, record)
            return _bundle(record, content=content, listed=listed, attempts=attempts)
        # Re-read only the local session before dispatch to catch account drift.
        session = _session(config)
        if not _fresh(listed):
            raise _Blocked("提交前任务观测已过期，未提交分享动作。")
        if not qishui_jobs._execution_permitted(execution_allowed):
            raise _Blocked("汽水执行开关已关闭或连接目标已变化，未提交分享动作。")
        reservation = directory / ("reserved-" + listed["observed_date"] + "-" + record["payload_hash"] + ".json")
        _reserve_action(reservation, record, directory)
        record.update(status="share_action_dispatching", ambiguous=True,
                      message="分享动作已登记为可能提交；不确定结果时禁止重发。")
        qishui_jobs._write(path, record)
    except Exception as exc:
        # No outbound action was attempted. Keep errors generic when they did
        # not originate in the bounded preflight checks above.
        message = str(exc) if isinstance(exc, _Blocked) else "预检或执行记录保存失败，未提交分享动作。"
        record.update(status="share_action_blocked", ambiguous=False, message=message)
        try:
            qishui_jobs._write(path, record)
        except OSError:
            pass
        return _bundle(record, content=content, listed=listed, attempts=attempts)
    if not qishui_jobs._execution_permitted(execution_allowed):
        record.update(status="share_action_blocked", accepted=False, ambiguous=False,
                      message="汽水执行开关已关闭或连接目标已变化，未提交分享动作；此请求不会重发。")
        try:
            qishui_jobs._write(path, record)
        except OSError:
            pass
        return _bundle(record, content=content, listed=listed, attempts=attempts)
    try:
        submitted = qishui_share_action.submit_share_action(track_id=payload["track_id"],
                                                           service=session["services"][qishui.API_HOST])
    except Exception:
        submitted = None
    submitted = submitted if isinstance(submitted, dict) else {}
    attempts.extend(submitted.get("attempts") or [])
    accepted = submitted.get("accepted") is True and submitted.get("ambiguous") is False
    record.update(accepted=accepted, ambiguous=not accepted and (submitted.get("ambiguous") is not False
                  or submitted.get("accepted") is True),
                  status="share_action_accepted" if accepted else "share_action_rejected",
                  message="分享动作响应已确认，正在独立读取任务状态。" if accepted else
                          "接口未确认分享动作成功，没有自动重试。")
    try:
        qishui_jobs._write(path, record)
    except OSError:
        return _bundle({**record, "message": "动作请求已尝试，但结果保存失败；已保留可能提交记录，禁止重发，请只读复查。"},
                       content=content, listed=listed, attempts=attempts)
    durable = dict(record)
    listed = _verify(record, config, session)
    attempts.extend(listed.get("attempts") or [])
    try:
        qishui_jobs._write(path, record)
    except OSError:
        return _bundle({**durable, "message": "动作响应记录已保存，任务复查结果暂未保存；没有重发，可继续只读复查。"},
                       content=content, listed=listed, attempts=attempts)
    return _bundle(record, content=content, listed=listed, attempts=attempts)
